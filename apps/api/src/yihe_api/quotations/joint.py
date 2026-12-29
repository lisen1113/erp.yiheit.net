from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from yihe_api.audit.service import Actor
from yihe_api.auth.router import DB
from yihe_api.errors import ApiError, ErrorCode
from yihe_api.idempotency.service import FinalFailure, Success
from yihe_api.master_data.customer_models import CustomerProfile
from yihe_api.master_data.customer_router import enabled
from yihe_api.master_data.models import BusinessPartner
from yihe_api.master_data.router import Idempotency
from yihe_api.pricing import service as pricing
from yihe_api.pricing.policy import business_date
from yihe_api.products import rates
from yihe_api.products.router import execute
from yihe_api.rbac.router import Current, current_principal

from . import margin
from .approval_log import digest, last, record
from .low_price import validate
from .models import ApprovalEvent as Event
from .models import Line, Quotation, Revision, SalesOrder
from .router import PATH, authorized

router = APIRouter(prefix="/quotations", tags=["quotation-approval"])


@dataclass(frozen=True)
class Facts:
    company: UUID
    customer: UUID
    revision: UUID
    observed: datetime
    expires: datetime
    evidence: UUID
    # Reconciled T035 amounts, excluding the prospective quote.
    ar: Decimal | None
    holds: Decimal | None
    overdue: Decimal | None
    policy: UUID | None
    standard_text: str | None
    standard_account: bool | None
    prepayment: Decimal | None
    minimum_prepayment: Decimal | None
    installments: bool | None
    changed_nodes: bool | None
    major: bool | None


def locked_facts(db: Session, q: Quotation, v: Revision) -> Facts | None:
    """Only a trusted reconciled adapter under customer locks may supply these."""
    return None


def required(
    f: Facts | None, v: Revision, limit: Decimal, days: int
) -> dict[str, list[str] | None]:
    dual = ["finance", "business"]
    term = v.header.get("payment_days")
    gates: dict[str, list[str] | None] = dict(credit=None, terms=None, special=None)
    if term is not None and v.header.get("baseline_days") == days:
        gates["terms"] = dual if term > days or v.header["payment_origin"] != "standard" else []
    if f is None:
        return gates
    if (
        f.ar is not None
        and f.holds is not None
        and f.overdue is not None
        and 0 <= f.overdue <= f.ar
        and f.holds >= 0
    ):
        gates["credit"] = (["excess"] if f.ar + f.holds + v.amount_incl_tax > limit else []) + (
            ["overdue"] if f.overdue > 0 else []
        )
    if (
        f.policy
        and f.standard_text
        and f.prepayment is not None
        and f.minimum_prepayment is not None
        and 0 <= f.prepayment <= 1
        and 0 <= f.minimum_prepayment <= 1
        and all(
            type(x) is bool for x in (f.standard_account, f.installments, f.changed_nodes, f.major)
        )
    ):
        if f.prepayment < f.minimum_prepayment or f.major:
            gates["special"] = dual
        elif (
            not f.standard_account
            or f.installments
            or f.changed_nodes
            or f.standard_text != v.header["payment_terms"]
        ):
            gates["special"] = ["finance"]
        else:
            gates["special"] = []
    return gates


def floor_valid(db: Session, v: Revision, row: Line) -> bool:
    price = pricing.read_price_snapshot(db, v.company_id, row.price_snapshot_id)
    if not price or price.sku_id != row.sku_id:
        return False
    d = price.decision
    if d.get("document_line_version_id") != str(row.id) or "min_floor_price_excl_tax" not in d:
        return False
    floor = d["min_floor_price_excl_tax"]
    if floor is None or row.unit_price >= Decimal(str(floor)) * (
        1 + row.tax_rate if v.tax_inclusive else Decimal(1)
    ):
        return d.get("low_price_approval_status") == "NOT_REQUIRED"
    if not v.header.get("low_request_id") or d.get("low_price_approval_status") != "APPROVED":
        return False
    e = last(db, v.company_id, UUID(v.header["low_request_id"]), "low")
    if not e or e.action != "low_bound" or e.snapshot["revision"] != str(v.id):
        return False
    i = str(row.line_no)
    sig = e.snapshot["signatures"].get(i)
    if (
        not sig
        or e.snapshot["ids"][i] != str(row.id)
        or sig["id"] != d.get("low_price_approval_id")
    ):
        return False
    try:
        validate(db, v.company_id, e.snapshot, i, UUID(sig["by"]), sig["reason"])
    except (ApiError, FinalFailure):
        return False
    return True


def assess(db: Session, q: Quotation, v: Revision) -> dict[str, Any]:
    c = v.company_id
    pair = db.execute(
        select(CustomerProfile, BusinessPartner)
        .join(BusinessPartner, CustomerProfile.business_partner_id == BusinessPartner.id)
        .where(
            CustomerProfile.company_id == c,
            BusinessPartner.company_id == c,
            CustomerProfile.id == q.customer_id,
            ~CustomerProfile.is_deleted,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if not pair or not enabled(*pair):
        raise ApiError(ErrorCode.CONFLICT)
    partner = pair[1]
    f = locked_facts(db, q, v)
    now = datetime.now(UTC)
    if f is not None and (
        not isinstance(f, Facts)
        or not f.evidence
        or (f.company, f.customer, f.revision) != (c, q.customer_id, v.id)
        or not f.observed <= now < f.expires
    ):
        f = None
    needs = required(f, v, partner.credit_limit, partner.payment_terms_days)
    evt = db.scalar(margin.history(c, v.id).limit(1))
    rule = margin.active(db, c)
    rows = list(
        db.scalars(
            select(Line)
            .where(Line.company_id == c, Line.quotation_version_id == v.id)
            .order_by(Line.line_no)
        )
    )
    needs["floor"] = [] if rows and all(floor_valid(db, v, x) for x in rows) else None
    needs["margin"] = (
        []
        if evt and rule and evt.rule_id == rule.id and evt.status in ("CLEARED", "APPROVED")
        else None
    )
    credit = dict(limit=str(partner.credit_limit), amount=str(v.amount_incl_tax))
    if f and needs["credit"] is not None:
        assert f.ar is not None and f.holds is not None
        total = f.ar + f.holds + v.amount_incl_tax
        credit.update(
            ar=str(f.ar),
            holds=str(f.holds),
            overdue=str(f.overdue),
            total=str(total),
            excess=str(max(Decimal(0), total - partner.credit_limit)),
            expires=f.expires.isoformat(),
            reference=str(f.evidence),
        )
    return dict(
        needs=needs,
        credit=credit,
        days=v.header.get("payment_days"),
        baseline=partner.payment_terms_days,
        origin=v.header.get("payment_origin"),
        payment=v.header["payment_terms"],
        margin_event=str(evt.id) if evt else None,
        rule=str(rule.id) if rule else None,
        facts=digest(f),
        revision=str(v.id),
        version=v.version_no,
        customer=str(q.customer_id),
        special_basis=dict(
            policy=str(f.policy),
            standard=f.standard_text,
            prepayment=str(f.prepayment),
            minimum=str(f.minimum_prepayment),
            installments=f.installments,
            changed_nodes=f.changed_nodes,
            standard_account=f.standard_account,
            major=f.major,
        )
        if f
        else None,
        content=digest([v.header, [(x.id, x.price_snapshot_id, x.amount_incl_tax) for x in rows]]),
    )


def states(b: dict[str, Any], votes: dict[str, str]) -> dict[str, str]:
    return {
        k: "unknown"
        if levels is None
        else "not_required"
        if not levels
        else "approved"
        if all(f"{k}.{level}" in votes for level in levels)
        else "pending"
        for k, levels in b["needs"].items()
    }


def current(db: Session, v: Revision) -> Event | None:
    q = db.scalar(
        select(Quotation)
        .where(
            Quotation.id == v.quotation_id,
            Quotation.company_id == v.company_id,
            ~Quotation.is_deleted,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        not q
        or q.version_no != v.version_no
        or not v.valid_until
        or v.valid_until < business_date()
    ):
        return None
    e = last(db, v.company_id, v.id, "joint")
    if not e or e.snapshot["status"] != "approved" or e.snapshot["basis"] != assess(db, q, v):
        return None
    return e


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision_id: UUID
    version_no: int = Field(ge=0)
    action: Literal["submit", "approve", "reject", "withdraw"]
    gate: (
        Literal[
            "credit.excess",
            "credit.overdue",
            "terms.finance",
            "terms.business",
            "special.finance",
            "special.business",
        ]
        | None
    ) = None
    reason: str = Field(min_length=1, max_length=100)


def access(
    db: Session, p: Current, id: UUID, rid: UUID, lock: bool = False
) -> tuple[Quotation, Revision]:
    q = authorized(db, p, id, lock)
    v = db.get(Revision, rid)
    if not v or v.quotation_id != id or v.company_id != q.company_id:
        raise ApiError(ErrorCode.NOT_FOUND)
    return q, v


@router.get("/{id}/approval")
def view(
    id: UUID, revision_id: UUID, db: DB, principal: Current, response: Response
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    q, v = access(db, principal, id, revision_id, True)
    e = last(db, v.company_id, v.id, "joint")
    b = assess(db, q, v)
    stale = (
        q.version_no != v.version_no
        or not v.valid_until
        or v.valid_until < business_date()
        or bool(e and e.snapshot["basis"] != b)
    )
    votes = e.snapshot["votes"] if e and not stale else {}

    def permitted(code: str) -> bool:
        try:
            margin.check(db, principal, id, code)
        except ApiError:
            return False
        return True

    return dict(
        special=b["special_basis"]
        if permitted("quotation.terms_finance") or permitted("quotation.terms_business")
        else None,
        version_no=e.version_no if e else 0,
        status="stale" if stale else e.snapshot["status"] if e else "draft",
        gates=states(b, votes),
        pending=[
            f"{k}.{level}"
            for k, levels in b["needs"].items()
            for level in levels or []
            if f"{k}.{level}" not in votes
        ],
        days=b["days"],
        baseline=b["baseline"],
        credit=b["credit"] if permitted("quotation.credit_review") else None,
    )


@router.post("/{id}/approval")
def decide(
    id: UUID, data: Command, db: DB, principal: Current, request: Request, key: Idempotency
) -> Response:
    rates.lock_company(db, principal.user.company_id)
    p = current_principal(request, db)
    access(db, p, id, data.revision_id)
    if data.action in ("approve", "reject"):
        if not data.gate:
            raise ApiError(ErrorCode.VALIDATION_ERROR)
        margin.check(db, p, id, "quotation.approve")
        role = data.gate.split(".")[1]
        margin.check(
            db,
            p,
            id,
            "quotation." + ("credit_review" if role in ("overdue", "excess") else "terms_" + role),
        )
    elif data.gate:
        raise ApiError(ErrorCode.VALIDATION_ERROR)

    def work(tx: Session, a: Actor) -> Success:
        q, v = access(tx, p, id, data.revision_id, True)
        prev = last(tx, a.company_id, v.id, "joint")
        if (
            q.version_no != v.version_no
            or (prev.version_no if prev else 0) != data.version_no
            or tx.scalar(select(SalesOrder.id).where(SalesOrder.quotation_id == id))
        ):
            raise FinalFailure(ErrorCode.VERSION_CONFLICT)
        uid = str(a.user_id)
        old = prev.snapshot if prev else {}
        if data.action == "withdraw":
            if uid != old.get("applicant") or old["status"] not in ("approved", "pending"):
                raise ApiError(ErrorCode.FORBIDDEN)
            snap = dict(old, status="withdrawn")
        else:
            if not v.valid_until or v.valid_until < business_date():
                raise FinalFailure(ErrorCode.CONFLICT)
            b = assess(tx, q, v)
            if data.action == "submit":
                if old and old["status"] in ("approved", "pending") and old["basis"] == b:
                    raise FinalFailure(ErrorCode.CONFLICT)
                votes: dict[str, str] = {}
                if old and old["status"] in ("approved", "pending"):
                    before = old["basis"]
                    # Preserve only demonstrably independent decisions.
                    if (
                        before["content"] == b["content"]
                        and before["customer"] == b["customer"]
                        and uid == old["applicant"]
                    ):
                        for k, person in old["votes"].items():
                            if (
                                k.startswith("credit.")
                                and before["credit"] == b["credit"]
                                and before["baseline"] == b["baseline"]
                                and before["facts"] == b["facts"]
                            ):
                                votes[k] = person
                            if (
                                k.startswith(("special.", "terms."))
                                and before["special_basis"] == b["special_basis"]
                                and before["baseline"] == b["baseline"]
                            ):
                                votes[k] = person
                snap = dict(basis=b, votes=votes, applicant=uid, round=str(uuid4()))
            else:
                if not old or old["status"] != "pending" or old["basis"] != b or not data.gate:
                    raise FinalFailure(ErrorCode.VERSION_CONFLICT)
                gate, level = data.gate.split(".")
                votes = dict(old["votes"])
                if level not in (b["needs"][gate] or []) or data.gate in votes:
                    raise FinalFailure(ErrorCode.CONFLICT)
                if uid in (old["applicant"], str(q.created_by), str(v.created_by)) or (
                    gate != "credit"
                    and any(
                        k.startswith(gate + ".") and person == uid for k, person in votes.items()
                    )
                ):
                    raise ApiError(ErrorCode.FORBIDDEN)
                if data.action == "approve":
                    votes[data.gate] = uid
                snap = dict(old, votes=votes, gate=data.gate)
            snap["status"] = (
                "rejected"
                if data.action == "reject"
                else "approved"
                if all(s in ("approved", "not_required") for s in states(b, votes).values())
                else "pending"
            )
        event = record(
            tx,
            request,
            a,
            v.id,
            "joint",
            data.version_no,
            "joint_" + data.action,
            data.reason,
            snap,
        )
        return Success("quotation_approval", event.id)

    return execute(
        db,
        request,
        "decide",
        "quotation_approval",
        PATH + "/{id}/approval",
        data.model_dump(mode="json"),
        work,
        id,
    )
