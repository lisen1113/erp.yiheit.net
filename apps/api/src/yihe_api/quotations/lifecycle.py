"""Order lifecycle. External facts are read under lock, never supplied by callers."""

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from yihe_api.audit.service import Actor, Category, audit_change
from yihe_api.auth.router import DB
from yihe_api.errors import ApiError, ErrorCode
from yihe_api.idempotency.service import FinalFailure, Success
from yihe_api.master_data.customer_models import CustomerProfile
from yihe_api.master_data.customer_router import enabled, joined
from yihe_api.master_data.router import Idempotency
from yihe_api.products.rates import lock_company
from yihe_api.products.router import execute
from yihe_api.rbac.policy import scope_filters
from yihe_api.rbac.router import Current, current_principal

from .margin import active, history
from .models import DocumentRelation, Line, OrderEvent, OrderLine, Revision, SalesOrder

router = APIRouter(prefix="/sales-orders", tags=["sales-orders"])
Action = Literal["submit", "withdraw", "reject", "approve", "sync", "unapprove", "void", "close"]
TRANSITIONS = {
    "submit": ({"draft"}, "pending_approval", "pending"),
    "withdraw": ({"pending_approval"}, "draft", "withdrawn"),
    "reject": ({"pending_approval"}, "draft", "rejected"),
    "approve": ({"pending_approval"}, "approved", "approved"),
    "unapprove": ({"approved"}, "draft", "revoked"),
    "void": ({"draft"}, "void", "not_required"),
    "close": ({"completed"}, "closed", "approved"),
    "sync": ({"approved", "executing", "partial"}, "", "approved"),
}
DIMENSIONS = ("logistics", "receivable", "payment", "invoice")
GATES = {
    "approve": ("credit", "terms", "special", "low_price"),
    "unapprove": (
        "period",
        "reservation",
        "procurement",
        "shipment",
        "payment",
        "invoice",
        "credit_usage",
        "downstream",
    ),
    "void": ("period", "downstream"),
    "close": (
        "period",
        "delivery",
        "reservation",
        "downstream",
        "receivable",
        "payment",
        "invoice",
        "returns",
        "refunds",
        "disputes",
    ),
}


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    version_no: int = Field(ge=1, strict=True)
    reason: str = Field(min_length=1, max_length=500)


@dataclass(frozen=True)
class Facts:
    company: UUID
    customer: UUID
    order: UUID
    version: int
    amount: Decimal
    days: int
    reference: UUID
    observed_at: datetime
    gates: dict[str, str] = field(default_factory=dict)
    dimensions: dict[str, str] = field(default_factory=dict)
    sequence: int = 0
    started: bool = False
    delivered: dict[UUID, Decimal] = field(default_factory=dict)


def locked_facts(db: Session, order: SalesOrder, action: str) -> Facts | None:
    """Future adapters must lock and verify live approvals and signed cumulative evidence."""
    return None


class Denied(FinalFailure):
    def __init__(self, id: UUID, reason: str):
        self.id = id
        self.reason = reason
        super().__init__(ErrorCode.CONFLICT)

    def audit_rejection(self, db: Session, request: Request, actor: Actor) -> None:
        audit_change(
            db,
            request=request,
            actor=actor,
            company_id=actor.company_id,
            category=Category.BUSINESS,
            action="sales_order.blocked",
            entity_type="sales_order",
            entity_id=self.id,
            reason=self.reason,
        )


def matches(o: SalesOrder, f: Facts) -> bool:
    return (f.company, f.customer, f.order, f.version, f.amount, f.days) == (
        o.company_id,
        o.customer_id,
        o.id,
        o.version_no,
        o.amount_incl_tax,
        o.payment_term_days,
    )


def verify(o: SalesOrder, action: str, f: Facts | None) -> Facts:
    if not f or not matches(o, f):
        raise Denied(o.id, "UNVERIFIED_" + action.upper())
    for name in GATES.get(action, ()):
        allowed = {"passed", "not_applicable"}
        if name == "credit":
            allowed.add("exception_approved")
        if name in ("period", "delivery"):
            allowed = {"passed"}
        if f.gates.get(name) not in allowed:
            raise Denied(o.id, "BLOCKED_" + name.upper())
    return f


def progress(o: SalesOrder, lines: list[OrderLine], f: Facts, last: OrderEvent) -> list[str]:
    old = last.evidence.get("delivered", {})
    if (
        not f.started
        or f.sequence <= last.evidence.get("sequence", 0)
        or not lines
        or set(f.delivered) != {x.id for x in lines}
    ):
        raise Denied(o.id, "UNKNOWN_PROGRESS")
    for x in lines:
        qty = f.delivered[x.id]
        if (
            not isinstance(qty, Decimal)
            or not qty.is_finite()
            or not Decimal(old.get(str(x.id), "0")) <= qty <= x.quantity
        ):
            raise Denied(o.id, "INVALID_PROGRESS")
    steps = ["executing"] if o.status == "approved" else []
    if all(f.delivered[x.id] == x.quantity for x in lines):
        steps.append("completed")
    elif any(f.delivered.values()):
        steps.append("partial")
    elif not steps:
        raise Denied(o.id, "NO_PROGRESS")
    return steps


def access(db: Session, p: Current, id: UUID, action: str = "", lock: bool = False) -> SalesOrder:
    stmt = select(SalesOrder).where(SalesOrder.id == id, ~SalesOrder.is_deleted)
    for permission in {"view", "approve" if action == "reject" else action or "view"}:
        stmt = stmt.where(
            *scope_filters(
                p,
                "sales_order." + permission,
                SalesOrder.company_id,
                owner_employee=SalesOrder.salesperson_id,
            )
        )
    o = db.scalar(
        stmt.with_for_update().execution_options(populate_existing=True) if lock else stmt
    )
    if (
        not o
        or not db.execute(joined(p, "view").where(CustomerProfile.id == o.customer_id)).first()
    ):
        raise ApiError(ErrorCode.NOT_FOUND)
    return o


def events(o: SalesOrder) -> Any:
    return (
        select(OrderEvent)
        .where(OrderEvent.company_id == o.company_id, OrderEvent.sales_order_id == o.id)
        .order_by(OrderEvent.version_no.desc())
    )


def source_check(
    db: Session, o: SalesOrder, lines: list[OrderLine], p: Current, approval: bool
) -> None:
    pair = db.execute(
        joined(p, "view").where(CustomerProfile.id == o.customer_id).with_for_update()
    ).one_or_none()
    rev = db.get(Revision, o.quotation_version_id)
    rel = db.scalar(
        select(DocumentRelation).where(
            DocumentRelation.company_id == o.company_id,
            DocumentRelation.quotation_id == o.quotation_id,
            DocumentRelation.source_id == o.quotation_version_id,
            DocumentRelation.target_id == o.id,
            DocumentRelation.relation_type == "generated_from",
            DocumentRelation.target_type == "sales_order",
            DocumentRelation.source_type == "quotation_version",
        )
    )
    if (
        not pair
        or not enabled(pair[0], pair[1])
        or not rel
        or not rev
        or rev.company_id != o.company_id
        or rev.quotation_id != o.quotation_id
        or not lines
    ):
        raise Denied(o.id, "INVALID_SOURCE")
    original = list(
        db.scalars(
            select(Line)
            .where(Line.company_id == o.company_id, Line.quotation_version_id == rev.id)
            .order_by(Line.line_no)
        )
    )
    if len(lines) != len(original):
        raise Denied(o.id, "INCOMPLETE_LINES")
    amounts = ("amount_incl_tax", "amount_excl_tax", "tax_amount")
    for a, b in zip(lines, original, strict=True):
        if a.quotation_line_id != b.id or any(
            getattr(a, k) != getattr(b, k)
            for k in (
                *amounts,
                "sku_id",
                "quantity",
                "unit_price",
                "unit_price_incl_tax",
                "tax_rate",
                "tax_version_id",
                "adjustment",
                "description_snapshot_id",
                "price_snapshot_id",
                "facts",
            )
        ):
            raise Denied(o.id, "SOURCE_CHANGED")
    if any(
        getattr(o, k) != getattr(rev, k)
        for k in (
            *amounts,
            "header",
            "bank_snapshot_id",
            "tax_inclusive",
            "currency_code",
            "contact_id",
        )
    ):
        raise Denied(o.id, "SOURCE_CHANGED")
    if approval:
        rule = active(db, o.company_id)
        event = db.scalar(history(o.company_id, rev.id).limit(1))
        if (
            not rule
            or not event
            or event.status not in ("CLEARED", "APPROVED")
            or event.rule_id != rule.id
            or str(event.id) != rel.evidence.get("margin_event_id")
        ):
            raise Denied(o.id, "MARGIN_STALE")


@router.get("/{id}")
def read_order(id: UUID, db: DB, principal: Current, response: Response) -> dict[str, Any]:
    o = access(db, principal, id)
    response.headers["Cache-Control"] = "private, no-store"
    rows = list(db.scalars(events(o)))
    f = locked_facts(db, o, "view")
    known = f if f and matches(o, f) else None
    return dict(
        order_no=o.order_no,
        status=o.status,
        version_no=o.version_no,
        approval=rows[0].approval if rows else "not_submitted",
        amount_incl_tax=str(o.amount_incl_tax),
        quotation_version_id=o.quotation_version_id,
        dimensions={
            k: known.dimensions.get(k, "UNKNOWN") if known else "UNKNOWN" for k in DIMENSIONS
        },
        source=known.reference if known else None,
        observed_at=known.observed_at if known else None,
        history=[
            dict(
                action=x.action,
                previous=x.previous,
                current=x.current,
                approval=x.approval,
                actor=x.created_by,
                at=x.created_at,
                version_no=x.version_no,
            )
            for x in rows
        ],
    )


@router.post(
    "/{id}/{action}", responses={409: {"description": "Illegal transition or unverified evidence"}}
)
def transition(
    id: UUID,
    action: Action,
    data: Command,
    db: DB,
    principal: Current,
    request: Request,
    key: Idempotency,
) -> Response:
    principal.require("sales_order.view")
    lock_company(db, principal.user.company_id)
    principal = current_principal(request, db)
    from . import credit

    current = access(db, principal, id, action)
    profile = (
        credit.customer_lock(db, principal, current) if action in ("approve", "unapprove") else None
    )

    def work(tx: Session, actor: Actor) -> Success:
        o = access(tx, principal, id, action, True)
        last: OrderEvent | None = tx.scalar(events(o).limit(1))
        if o.version_no != data.version_no:
            raise FinalFailure(ErrorCode.VERSION_CONFLICT)
        origins, target, approval = TRANSITIONS[action]
        if (
            o.status not in origins
            or (last and (last.current != o.status or last.version_no != o.version_no))
            or (not last and o.status != "draft")
        ):
            raise Denied(id, "ILLEGAL_" + action.upper())
        uid = actor.user_id
        if action == "withdraw" and (not last or last.created_by != uid):
            raise ApiError(ErrorCode.FORBIDDEN)
        if action in ("approve", "reject", "unapprove") and (
            uid == o.created_by
            or not last
            or uid == last.created_by
            or str(uid) == last.evidence.get("applicant")
        ):
            raise ApiError(ErrorCode.FORBIDDEN)
        lines = list(
            tx.scalars(
                select(OrderLine)
                .where(
                    OrderLine.company_id == o.company_id,
                    OrderLine.sales_order_id == id,
                    ~OrderLine.is_deleted,
                )
                .order_by(OrderLine.line_no)
                .with_for_update()
            )
        )
        if action in ("close", "unapprove", "void", "sync"):
            from .reservation import active

            held = active(tx, o.company_id, [line.id for line in lines])
            if action != "sync" and (held or any(line.reserved_qty for line in lines)):
                raise Denied(id, "ACTIVE_RESERVATION")
        if action in ("submit", "approve"):
            source_check(tx, o, lines, principal, action == "approve")
        steps = [target]
        evidence: dict[str, Any] = {}
        event_id = None
        if action in GATES or action == "sync":
            f = verify(o, action, locked_facts(tx, o, action))
            evidence = dict(
                reference=str(f.reference), observed_at=f.observed_at.isoformat(), gates=f.gates
            )
            if action == "approve" and last:
                if profile is None:
                    raise Denied(id, "CREDIT_UNKNOWN")
                result = credit.check(
                    tx, request, actor, o, lines, profile, f, data.reason, last.created_by
                )
                evidence["credit"] = result
                evidence["gates"] = {
                    **f.gates,
                    "credit": "exception_approved" if result["approval"] else "passed",
                }
                evidence["applicant"] = str(last.created_by)
            if action == "unapprove":
                credit.release(tx, request, actor, o, data.reason)
            if action == "sync" and last:
                event_id = f.reference
                if tx.scalar(events(o).where(OrderEvent.event_id == event_id)):
                    raise Denied(id, "DUPLICATE_EVENT")
                steps = progress(o, lines, f, last)
                if any(f.delivered[line.id] + line.reserved_qty > line.quantity for line in lines):
                    raise Denied(id, "UNCONSUMED_RESERVATION")
                evidence.update(
                    sequence=f.sequence, delivered={str(k): str(v) for k, v in f.delivered.items()}
                )
        for index, state in enumerate(steps):
            old = o.status
            o.status = state
            o.updated_by = uid
            o.version_no += 1
            entry = OrderEvent(
                company_id=o.company_id,
                created_by=uid,
                updated_by=uid,
                sales_order_id=id,
                version_no=o.version_no,
                event_id=event_id if index == 0 else None,
                action=action,
                previous=old,
                current=state,
                approval=approval,
                reason=data.reason,
                evidence=evidence,
            )
            tx.add(entry)
            tx.flush()
            audit_change(
                tx,
                request=request,
                actor=actor,
                company_id=o.company_id,
                category=Category.BUSINESS,
                action="sales_order." + action,
                entity_type="sales_order",
                entity_id=id,
                metadata={"related_id": entry.id},
            )
        return Success("sales_order", id, status_code=200)

    return execute(
        db,
        request,
        action,
        "sales_order",
        "/api/v1/sales-orders/{id}/" + action,
        data.model_dump(mode="json"),
        work,
        id,
    )
