"""Customer credit decisions. Only a locked, reconciled AR adapter may supply facts."""

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Any, Literal
from uuid import UUID, uuid4, uuid5

from fastapi import APIRouter, Request, Response
from pydantic import AwareDatetime, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from yihe_api.audit.service import Actor, Category, audit_change
from yihe_api.auth.router import DB
from yihe_api.errors import ApiError, ErrorCode
from yihe_api.idempotency.service import Success
from yihe_api.master_data.customer_models import CustomerProfile
from yihe_api.master_data.customer_router import enabled, joined
from yihe_api.master_data.router import Idempotency
from yihe_api.pricing.policy import business_date
from yihe_api.products.rates import lock_company
from yihe_api.products.router import execute
from yihe_api.rbac.router import Current, current_principal
from yihe_api.tracing import current_trace_id

from .lifecycle import Command, Denied, Facts, access
from .models import CreditEvent as E
from .models import OrderLine, SalesOrder

router = APIRouter(prefix="/sales-orders", tags=["sales-orders"])
ZERO = Decimal("0.00")


@dataclass(frozen=True)
class Ledger:
    company: UUID
    customer: UUID
    order: UUID
    version: int
    amount: Decimal
    days: int
    reference: UUID
    observed: datetime
    valid_until: datetime
    complete: bool
    # Open amounts keyed by posted AR identity, with contractual due dates.
    balances: dict[UUID, tuple[Decimal, date]]
    # Every active hold line, including explicit zeroes. Cumulative posted quantity,
    # never reduced by collection. Adapter reconciles reversals before attestation.
    converted: dict[UUID, Decimal]
    overdue_exception: UUID | None = None


def locked_ledger(db: Session, o: SalesOrder) -> Ledger | None:
    """Missing until AR can attest all balances and matched lines under shared locks."""
    return None


def customer_lock(db: Session, p: Current, o: SalesOrder) -> tuple[Decimal, int]:
    row = db.execute(
        joined(p, "view")
        .where(CustomerProfile.id == o.customer_id, CustomerProfile.company_id == o.company_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if not row or not enabled(row[0], row[1]):
        raise ApiError(ErrorCode.NOT_FOUND)
    return row[1].credit_limit, row[1].payment_terms_days


def portion(total: Decimal, qty: Decimal, done: Decimal) -> Decimal:
    if (
        not isinstance(done, Decimal)
        or not done.is_finite()
        or not ZERO <= done <= qty
        or done != done.quantize(Decimal("0.0001"))
    ):
        raise ValueError("invalid quantity")
    if done == qty:
        return total
    with localcontext() as ctx:
        ctx.prec = 60
        return (total * done / qty).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)


def exposure(
    o: SalesOrder,
    ledger: Ledger | None,
    holds: list[E],
    limit: Decimal,
    today: date,
    now: datetime,
    *,
    releasing: bool = False,
) -> dict[str, Any]:
    if (
        not ledger
        or ledger.complete is not True
        or (
            ledger.company,
            ledger.customer,
            ledger.order,
            ledger.version,
            ledger.amount,
            ledger.days,
        )
        != (o.company_id, o.customer_id, o.id, o.version_no, o.amount_incl_tax, o.payment_term_days)
        or not ledger.observed.tzinfo
        or not ledger.valid_until.tzinfo
        or not ledger.observed <= now < ledger.valid_until
        or not isinstance(ledger.reference, UUID)
    ):
        raise Denied(o.id, "CREDIT_UNKNOWN")
    ar = overdue = used = ZERO
    for key, (value, due) in ledger.balances.items():
        if (
            not isinstance(key, UUID)
            or not isinstance(value, Decimal)
            or not value.is_finite()
            or value < 0
            or value != value.quantize(Decimal(".01"))
            or type(due) is not date
        ):
            raise Denied(o.id, "AR_UNKNOWN")
        ar += value
        if due < today:
            overdue += value
    ids = set()
    for h in holds:
        if h.sales_order_id == o.id and not releasing:
            raise Denied(o.id, "ACTIVE_HOLD")
        for line in h.evidence["lines"]:
            lid = UUID(line["id"])
            if lid in ids or lid not in ledger.converted:
                raise Denied(o.id, "UNRECONCILED")
            ids.add(lid)
            amount = Decimal(line["amount"])
            try:
                used += amount - portion(amount, Decimal(line["qty"]), ledger.converted[lid])
            except ValueError:
                raise Denied(o.id, "UNRECONCILED") from None
    if ids != set(ledger.converted):
        raise Denied(o.id, "UNRECONCILED")
    total = ar + used + o.amount_incl_tax
    return dict(
        limit=str(limit),
        ar=str(ar),
        used=str(used),
        net=str(o.amount_incl_tax),
        total=str(total),
        excess=str(max(ZERO, total - limit)),
        overdue=str(overdue),
        days=o.payment_term_days,
        source=str(ledger.reference),
        as_of=ledger.observed.isoformat(),
    )


def record(
    db: Session,
    request: Request,
    actor: Actor,
    o: SalesOrder,
    kind: str,
    token: UUID,
    reason: str,
    info: dict[str, Any],
) -> None:
    item = E(
        company_id=o.company_id,
        customer_id=o.customer_id,
        sales_order_id=o.id,
        kind=kind,
        token=token,
        order_version=o.version_no,
        amount=o.amount_incl_tax,
        created_by=actor.user_id,
        updated_by=actor.user_id,
        evidence={**info, "trace": current_trace_id()},
        reason=reason,
    )
    db.add(item)
    db.flush()
    audit_change(
        db,
        request=request,
        actor=actor,
        company_id=o.company_id,
        category=Category.BUSINESS,
        action="credit." + kind,
        entity_type="sales_order",
        entity_id=o.id,
        metadata={"related_id": item.id},
    )


def history(db: Session, o: SalesOrder) -> list[E]:
    return list(
        db.scalars(
            select(E)
            .where(E.company_id == o.company_id, E.sales_order_id == o.id)
            .order_by(E.created_at.desc(), E.id.desc())
        )
    )


def holds(db: Session, o: SalesOrder) -> list[E]:
    released = select(E.token).where(
        E.company_id == o.company_id, E.customer_id == o.customer_id, E.kind == "release"
    )
    return list(
        db.scalars(
            select(E).where(
                E.company_id == o.company_id,
                E.customer_id == o.customer_id,
                E.kind == "hold",
                E.token.not_in(released),
            )
        )
    )


class ExceptionRequired(Denied):
    def __init__(self, o: SalesOrder, reason: str, info: dict[str, Any], token: UUID):
        super().__init__(o.id, "CREDIT_EXCEPTION_REQUIRED")
        self.related_request_id = token
        self.data = info
        self.note = reason
        self.version = o.version_no

    def audit_rejection(self, db: Session, request: Request, actor: Actor) -> None:
        # The order savepoint was rolled back. Company/customer locks precede it.
        o = db.get_one(SalesOrder, self.id, with_for_update=True)
        if (
            o.version_no != self.version
            or o.status != "pending_approval"
            or not self.related_request_id
        ):
            raise ApiError(ErrorCode.CONFLICT)
        record(db, request, actor, o, "request", self.related_request_id, self.note, self.data)
        super().audit_rejection(db, request, actor)


def evaluate(db: Session, o: SalesOrder, profile: tuple[Decimal, int]) -> dict[str, Any]:
    limit, days = profile
    ledger = locked_ledger(db, o)
    current = holds(db, o)
    expected = set(
        db.scalars(
            select(SalesOrder.id).where(
                SalesOrder.company_id == o.company_id,
                SalesOrder.customer_id == o.customer_id,
                SalesOrder.status.in_(("approved", "executing", "partial", "completed", "closed")),
            )
        )
    )
    if {x.sales_order_id for x in current} != expected:
        raise Denied(o.id, "HOLD_UNKNOWN")
    info = exposure(o, ledger, current, limit, business_date(), datetime.now(UTC))
    if not ledger or (
        Decimal(info["overdue"]) > 0 and not isinstance(ledger.overdue_exception, UUID)
    ):
        raise Denied(o.id, "OVERDUE_BLOCKED")
    info.update(
        customer_days=days,
        overdue_approval=str(ledger.overdue_exception) if ledger.overdue_exception else None,
    )
    return info


def same(old: dict[str, Any], info: dict[str, Any]) -> bool:
    return all(
        old[k] == info[k] for k in ("limit", "net", "days", "customer_days", "overdue_approval")
    ) and Decimal(info["total"]) <= Decimal(old["total"])


def check(
    db: Session,
    request: Request,
    actor: Actor,
    o: SalesOrder,
    lines: list[OrderLine],
    profile: tuple[Decimal, int],
    f: Facts,
    reason: str,
    submitter: UUID,
) -> dict[str, Any]:
    if o.payment_term_days > profile[1] and f.gates.get("terms") != "passed":
        raise Denied(o.id, "TERMS_REQUIRED")
    info = evaluate(db, o, profile)
    if Decimal(info["excess"]) > 0:
        rows = [e for e in history(db, o) if e.order_version == o.version_no]
        prior = next((e for e in rows if e.kind == "request"), None)
        decision = next(
            (e for e in rows if prior and e.kind == "decision" and e.token == prior.token), None
        )
        if prior and same(prior.evidence, info) and not decision:
            err = Denied(o.id, "CREDIT_PENDING")
            err.related_request_id = prior.token
            raise err
        if not (
            prior
            and decision
            and decision.evidence["approved"]
            and same(prior.evidence, info)
            and datetime.fromisoformat(decision.evidence["until"]) > datetime.now(UTC)
        ):
            raise ExceptionRequired(o, reason, {**info, "submitter": str(submitter)}, uuid4())
        info.update(approval=str(prior.token))
    token = uuid5(o.id, str(o.version_no))
    info.update(
        lines=[
            dict(id=str(x.id), qty=str(x.quantity), amount=str(x.amount_incl_tax)) for x in lines
        ]
    )
    record(db, request, actor, o, "hold", token, reason, info)
    return dict(hold=str(token), approval=info.get("approval"), source=info["source"])


def release(db: Session, request: Request, actor: Actor, o: SalesOrder, reason: str) -> None:
    active = [h for h in holds(db, o) if h.sales_order_id == o.id]
    if len(active) != 1:
        raise Denied(o.id, "HOLD_UNKNOWN")
    ledger = locked_ledger(db, o)
    if not ledger or any(
        ledger.converted.get(UUID(line["id"])) != ZERO for line in active[0].evidence["lines"]
    ):
        raise Denied(o.id, "CREDIT_RELEASE_UNKNOWN")
    exposure(o, ledger, holds(db, o), ZERO, business_date(), datetime.now(UTC), releasing=True)
    record(
        db, request, actor, o, "release", active[0].token, reason, {"source": str(ledger.reference)}
    )


class Decision(Command):
    request_id: UUID
    decision: Literal["approve", "reject"]
    valid_until: AwareDatetime | None = Field(default=None)


@router.get("/{id}/credit/history")
def credit_history(
    id: UUID, principal: Current, db: DB, response: Response
) -> list[dict[str, Any]]:
    o = access(db, principal, id, "credit_view")
    response.headers["Cache-Control"] = "private, no-store"
    return [
        dict(
            kind=x.kind,
            request_id=x.token,
            version_no=x.order_version,
            actor=x.created_by,
            at=x.created_at,
            reason=x.reason,
            **{k: v for k, v in x.evidence.items() if k not in ("lines", "trace")},
        )
        for x in history(db, o)
    ]


@router.post("/{id}/credit/decision")
def decide(
    id: UUID, data: Decision, db: DB, principal: Current, request: Request, key: Idempotency
) -> Response:
    lock_company(db, principal.user.company_id)
    p = current_principal(request, db)
    order = access(db, p, id, "credit_approve")
    access(db, p, id, "credit_view")
    profile = customer_lock(db, p, order)

    def work(tx: Session, actor: Actor) -> Success:
        o = access(tx, p, id, "credit_approve", True)
        rows = history(tx, o)
        a = next((e for e in rows if e.kind == "request"), None)
        if (
            not a
            or o.status != "pending_approval"
            or o.version_no != data.version_no
            or a.order_version != o.version_no
            or a.token != data.request_id
            or any(e.kind == "decision" and e.token == a.token for e in rows)
        ):
            raise Denied(id, "STALE_CREDIT_REQUEST")
        if actor.user_id in (o.created_by, a.created_by, UUID(a.evidence["submitter"])):
            raise ApiError(ErrorCode.FORBIDDEN)
        yes = data.decision == "approve"
        info: dict[str, Any] = {}
        if yes:
            info = evaluate(tx, o, profile)
            if (
                not data.valid_until
                or data.valid_until <= datetime.now(UTC)
                or not same(a.evidence, info)
                or Decimal(info["excess"]) <= 0
            ):
                raise Denied(id, "CREDIT_REVIEW_STALE")
        record(
            tx,
            request,
            actor,
            o,
            "decision",
            a.token,
            data.reason,
            {
                **info,
                "approved": yes,
                "until": data.valid_until.isoformat() if data.valid_until else None,
            },
        )
        return Success("credit_decision", a.token, status_code=200)

    return execute(
        db,
        request,
        "credit_decision",
        "sales_order",
        "/api/v1/sales-orders/{id}/credit/decision",
        data.model_dump(mode="json"),
        work,
        id,
    )
