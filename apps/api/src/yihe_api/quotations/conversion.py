"""T033: one conversion per quotation, regardless of later order status."""

from dataclasses import asdict, dataclass
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from yihe_api.audit.service import Actor, Category, audit_change
from yihe_api.auth.router import DB
from yihe_api.errors import ApiError, ErrorCode
from yihe_api.idempotency.service import FinalFailure, Success
from yihe_api.master_data.customer_models import CustomerProfile
from yihe_api.master_data.customer_router import enabled, joined
from yihe_api.master_data.router import Idempotency
from yihe_api.pricing.policy import business_date
from yihe_api.pricing.service import read_price_snapshot
from yihe_api.products import rates, service
from yihe_api.products.models import ProductBrand, ProductSPU
from yihe_api.products.router import execute
from yihe_api.products.tracking import lock_product_sku
from yihe_api.rbac.router import Current, current_principal

from .amounts import calculate
from .margin import active, check, history, revision
from .models import DocumentRelation, Line, OrderLine, Revision, SalesOrder
from .router import PATH, amounts_dict, authorized

router = APIRouter(prefix="/quotations", tags=["quotations"])
PERM = "quotation.convert"


class ConvertQuotation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version_id: UUID
    version_no: int = Field(ge=1, strict=True)


@dataclass(frozen=True)
class Evidence:
    company_id: UUID
    version_id: UUID
    state: str
    approved_id: UUID
    sent_id: UUID
    acceptance_id: UUID
    credit: str
    terms: str
    special: str
    payment_days: int


def locked_evidence(db: Session, rev: Revision) -> Evidence | None:
    import hashlib

    from .joint import current, states
    from .models import DocumentRender, PrintJob

    joint = current(db, rev)
    if not joint:
        return None
    pair = db.execute(
        select(PrintJob, DocumentRender)
        .join(DocumentRender, DocumentRender.job_id == PrintJob.id)
        .where(
            PrintJob.company_id == rev.company_id,
            PrintJob.revision_id == rev.id,
            PrintJob.kind == "original",
            PrintJob.status == "ready",
            PrintJob.invalid_reason.is_(None),
        )
        .with_for_update()
    ).first()
    if not pair or hashlib.sha256(pair[1].pdf).hexdigest() != pair[1].sha256:
        return None
    sent = locked_delivery(db, rev, joint.id, pair[0].id, pair[1].sha256)
    if not sent:
        return None
    snap = joint.snapshot
    gates = states(snap["basis"], snap["votes"])
    return Evidence(
        rev.company_id,
        rev.id,
        "accepted",
        joint.id,
        sent[0],
        sent[1],
        gates["credit"],
        gates["terms"],
        gates["special"],
        rev.header["payment_days"],
    )


def locked_delivery(
    db: Session, rev: Revision, approval_id: UUID, job_id: UUID, sha256: str
) -> tuple[UUID, UUID] | None:
    """Trusted send and customer acceptance tied to this version, approval and original."""
    return None


class Blocked(FinalFailure):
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
            action="quotation.conversion_rejected",
            entity_type="quotation",
            entity_id=self.id,
            reason=self.reason,
        )


def validate_lines(db: Session, rev: Revision, lines: list[Line]) -> None:
    company = rev.company_id
    if not lines or rev.currency_code != "CNY":
        raise Blocked(rev.quotation_id, "INVALID_SOURCE")
    for sku_id in sorted({x.sku_id for x in lines}):
        sku = lock_product_sku(db, company, sku_id)
        spu = service.get(db, ProductSPU, company, sku.spu_id)
        if (
            not sku.is_active
            or not sku.allow_sale
            or sku.status != "ACTIVE"
            or not spu.is_active
            or not spu.approved_at
            or not service.get(db, ProductBrand, company, sku.brand_id).is_active
        ):
            raise Blocked(rev.quotation_id, "SKU_INACTIVE")
        service.availability(db, company, spu.category_id)
        rates.ensure_unit(db, company, sku.unit_id)
    amounts = calculate([(x.quantity, x.unit_price, x.tax_rate) for x in lines], rev.tax_inclusive)
    for index, (x, a) in enumerate(zip(lines, amounts, strict=True), 1):
        if x.line_no != index or (a.net, a.tax, a.gross, a.adjustment) != (
            x.amount_excl_tax,
            x.tax_amount,
            x.amount_incl_tax,
            x.adjustment,
        ):
            raise Blocked(rev.quotation_id, "LINE_MISMATCH")
        price = read_price_snapshot(db, company, x.price_snapshot_id)
        if (
            not price
            or price.sku_id != x.sku_id
            or price.decision.get("document_line_version_id") != str(x.id)
            or "min_floor_price_excl_tax" not in price.decision
        ):
            raise Blocked(rev.quotation_id, "PRICE_UNKNOWN")
        from .joint import floor_valid

        if not floor_valid(db, rev, x):
            raise Blocked(rev.quotation_id, "LOW_PRICE_UNVERIFIED")
    for name in amounts_dict(rev):
        if sum(getattr(x, name) for x in lines) != getattr(rev, name):
            raise Blocked(rev.quotation_id, "TOTAL_MISMATCH")


@router.post(
    "/{id}/convert-to-order",
    status_code=201,
    responses={409: {"description": "Conversion blocked"}},
)
def convert(
    id: UUID, data: ConvertQuotation, db: DB, principal: Current, request: Request, key: Idempotency
) -> Response:
    principal.require(PERM)
    # Serialize before the idempotency insert takes FK locks. Recheck grants after waiting.
    rates.lock_company(db, principal.user.company_id)
    principal = current_principal(request, db)
    authorized(db, principal, id)
    check(db, principal, id, PERM)

    def work(tx: Session, actor: Actor) -> Success:
        company = actor.company_id
        q = authorized(tx, principal, id, True)
        if tx.scalar(
            select(DocumentRelation.id).where(
                DocumentRelation.company_id == company,
                DocumentRelation.quotation_id == id,
                DocumentRelation.target_type == "sales_order",
            )
        ):
            raise Blocked(id, "ALREADY_CONVERTED")
        rev = revision(tx, q, q.version_no)
        if data.version_no != q.version_no or rev.id != data.version_id:
            raise Blocked(id, "STALE_VERSION")
        today = business_date()
        if not rev.valid_until or rev.valid_until < today:
            raise Blocked(id, "INVALID_VALIDITY")
        pair = tx.execute(
            joined(principal, "view").where(CustomerProfile.id == q.customer_id).with_for_update()
        ).one_or_none()
        if not pair or not enabled(pair[0], pair[1]):
            raise Blocked(id, "CUSTOMER_INACTIVE")
        proof = locked_evidence(tx, rev)
        if (
            not proof
            or proof.company_id != company
            or proof.version_id != rev.id
            or proof.state != "accepted"
            or not all((proof.approved_id, proof.sent_id, proof.acceptance_id))
        ):
            raise Blocked(id, "ACCEPTANCE_UNVERIFIED")
        for gate in ("credit", "terms", "special"):
            if getattr(proof, gate) not in ("approved", "not_required"):
                raise Blocked(id, gate.upper() + "_UNVERIFIED")
        if (
            rev.header.get("baseline_days") != pair[1].payment_terms_days
            or proof.payment_days != rev.header.get("payment_days")
            or (
                (
                    proof.payment_days > pair[1].payment_terms_days
                    or rev.header.get("payment_origin") != "standard"
                )
                and proof.terms != "approved"
            )
        ):
            raise Blocked(id, "TERMS_CHANGED")
        event = tx.scalar(history(company, rev.id).limit(1))
        rule = active(tx, company)
        if (
            not rule
            or not event
            or event.rule_id != rule.id
            or event.status not in ("CLEARED", "APPROVED")
        ):
            raise Blocked(id, "MARGIN_UNVERIFIED")
        lines = list(
            tx.scalars(
                select(Line)
                .where(Line.company_id == company, Line.quotation_version_id == rev.id)
                .order_by(Line.line_no)
            )
        )
        validate_lines(tx, rev, lines)
        common: dict[str, Any] = dict(
            company_id=company, created_by=actor.user_id, updated_by=actor.user_id
        )
        prefix = today.strftime("SO%Y%m")
        # The same company lock serializes numbering across distinct quotations.
        serial = 1 + (
            tx.scalar(
                select(func.count())
                .select_from(SalesOrder)
                .where(SalesOrder.company_id == company, SalesOrder.order_no.startswith(prefix))
            )
            or 0
        )
        order = SalesOrder(
            **common,
            quotation_id=id,
            quotation_version_id=rev.id,
            customer_id=q.customer_id,
            salesperson_id=q.salesperson_id,
            order_date=today,
            order_no=f"{prefix}{serial:06d}",
            payment_term_days=proof.payment_days,
            credit_check_result=proof.credit,
            header=rev.header,
            contact_id=rev.contact_id,
            bank_snapshot_id=rev.bank_snapshot_id,
            tax_inclusive=rev.tax_inclusive,
            amount_excl_tax=rev.amount_excl_tax,
            tax_amount=rev.tax_amount,
            amount_incl_tax=rev.amount_incl_tax,
        )
        tx.add(order)
        tx.flush()
        for x in lines:
            tx.add(
                OrderLine(
                    **common,
                    sales_order_id=order.id,
                    quotation_line_id=x.id,
                    **{
                        k: getattr(x, k)
                        for k in (
                            "line_no",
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
                            "amount_excl_tax",
                            "amount_incl_tax",
                            "tax_amount",
                        )
                    },
                )
            )
        tx.add(
            DocumentRelation(
                **common,
                quotation_id=id,
                source_type="quotation_version",
                source_id=rev.id,
                target_type="sales_order",
                target_id=order.id,
                relation_type="generated_from",
                evidence={
                    **{k: str(v) for k, v in asdict(proof).items()},
                    "margin_event_id": str(event.id),
                },
            )
        )
        tx.flush()
        audit_change(
            tx,
            request=request,
            actor=actor,
            company_id=company,
            category=Category.BUSINESS,
            action="quotation.converted",
            entity_type="sales_order",
            entity_id=order.id,
            metadata={"related_id": rev.id},
        )
        return Success("sales_order", order.id, status_code=201)

    return execute(
        db,
        request,
        "convert",
        "quotation",
        PATH + "/{id}/convert-to-order",
        data.model_dump(mode="json"),
        work,
        id,
    )


@router.get("/orders/{order_id}/source")
def source(order_id: UUID, db: DB, principal: Current, response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "private, no-store"
    order = db.scalar(
        select(SalesOrder).where(
            SalesOrder.company_id == principal.user.company_id, SalesOrder.id == order_id
        )
    )
    if not order:
        raise ApiError(ErrorCode.NOT_FOUND)
    authorized(db, principal, order.quotation_id)
    check(db, principal, order.quotation_id, PERM)
    rev = db.get_one(Revision, order.quotation_version_id)
    return dict(
        order_no=order.order_no,
        quotation_id=order.quotation_id,
        version_id=rev.id,
        version_no=rev.version_no,
        **amounts_dict(order),
    )
