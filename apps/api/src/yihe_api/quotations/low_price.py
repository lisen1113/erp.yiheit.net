from datetime import UTC, datetime
from decimal import Decimal, localcontext
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from yihe_api.audit.service import Actor
from yihe_api.auth.models import Employee, User
from yihe_api.auth.router import DB
from yihe_api.errors import ApiError, ErrorCode
from yihe_api.idempotency.service import FinalFailure, Success
from yihe_api.master_data.customer_models import CustomerProfile
from yihe_api.master_data.customer_router import enabled, joined
from yihe_api.master_data.router import Idempotency
from yihe_api.pricing import service as pricing
from yihe_api.pricing.models import ProductOwnerAssignment
from yihe_api.pricing.policy import authorize_low_price, business_date
from yihe_api.products import rates
from yihe_api.products.models import ProductSKU, TaxVersion
from yihe_api.products.router import execute
from yihe_api.rbac.router import Current, current_principal

from .approval_log import digest, last, record
from .models import ApprovalEvent as Event
from .router import PATH, QuoteInput, RevisionInput, authorized

router = APIRouter(prefix="/quotations", tags=["low-price"])


class Prepare(BaseModel):
    model_config = ConfigDict(extra="forbid")
    quotation_id: UUID | None = None
    version_no: int = Field(ge=0)
    quote: QuoteInput
    reason: str = Field(min_length=1, max_length=100)


class Sign(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version_no: int = Field(gt=0)
    action: Literal["assign", "approve", "reject"]
    owner_id: UUID | None = None
    line_no: int | None = Field(default=None, gt=0)
    reason: str = Field(min_length=1, max_length=100)


def customer(db: Session, p: Current, id: UUID) -> CustomerProfile:
    pair = db.execute(joined(p, "view").where(CustomerProfile.id == id)).first()
    if not pair or not enabled(*pair[:2]):
        raise ApiError(ErrorCode.NOT_FOUND)
    return pair[0]


def basis(
    db: Session, c: UUID, profile: CustomerProfile, data: QuoteInput, key: UUID | None, n: int
) -> dict[str, Any]:
    rows = {}
    today = business_date()
    for i, item in enumerate(data.lines, 1):
        sku = db.get(ProductSKU, item.sku_id)
        if not sku or sku.company_id != c or not sku.is_active or sku.status != "ACTIVE":
            raise FinalFailure(ErrorCode.NOT_FOUND)
        origin = db.get_one(TaxVersion, sku.tax_version_id)
        tax = rates.resolve(db, c, None, origin.code)
        prices = pricing.effective_prices(
            db, c, sku.id, channel_customer=profile.is_channel_customer, as_of=today
        )
        floor = prices.floor
        amount = floor.unit_price_excl_tax if floor else None
        factor = 1 + tax.rate if data.tax_inclusive else Decimal(1)
        with localcontext() as ctx:
            ctx.prec = 48
            rows[str(i)] = dict(
                sku=str(sku.id),
                tax=str(tax.id),
                rate=str(tax.rate),
                floor_id=str(floor.id) if floor else None,
                reference=str(prices.reference.id) if prices.reference else None,
                price=str(item.unit_price),
                quantity=str(item.quantity),
                floor=str(amount) if amount is not None else None,
                low=amount is not None and item.unit_price < amount * factor,
                net=str(item.unit_price / factor),
            )
    return dict(
        customer=str(profile.id),
        channel=profile.is_channel_customer,
        quote=str(key) if key else None,
        version=n,
        day=str(today),
        content=digest(data.model_dump(mode="json", exclude={"version_no", "low_request_id"})),
        lines=rows,
    )


def active_user(db: Session, c: UUID, id: UUID) -> bool:
    return (
        db.scalar(
            select(User.id)
            .join(Employee, User.employee_id == Employee.id)
            .where(
                User.id == id,
                User.company_id == c,
                Employee.company_id == c,
                Employee.is_active,
                User.status == "active",
            )
        )
        is not None
    )


def validate(db: Session, c: UUID, s: dict[str, Any], line: str, person: UUID, reason: str) -> None:
    day = business_date()
    applicant = UUID(s["applicant"])
    if not s.get("owner") or not all(
        active_user(db, c, u) for u in (applicant, UUID(s["owner"]), person)
    ):
        raise FinalFailure(ErrorCode.CONFLICT)
    scope = db.scalar(
        select(ProductOwnerAssignment.id)
        .where(
            ProductOwnerAssignment.company_id == c,
            ProductOwnerAssignment.product_owner_user_id == person,
            ProductOwnerAssignment.sku_id == UUID(s["basis"]["lines"][line]["sku"]),
            ProductOwnerAssignment.effective_from <= day,
            or_(
                ProductOwnerAssignment.effective_to.is_(None),
                ProductOwnerAssignment.effective_to >= day,
            ),
            ProductOwnerAssignment.is_active,
        )
        .with_for_update()
    )
    try:
        authorize_low_price(
            applicant=applicant,
            approver=person,
            shipment_owner=UUID(s["owner"]),
            has_effective_product_scope=scope is not None,
            reason=reason,
        )
    except (ValueError, PermissionError) as exc:
        raise ApiError(ErrorCode.FORBIDDEN) from exc


@router.post("/low-requests")
def prepare(
    data: Prepare, db: DB, principal: Current, request: Request, key: Idempotency
) -> Response:
    principal.require("quotation.create")
    customer(db, principal, data.quote.customer_id)
    if data.quotation_id:
        authorized(db, principal, data.quotation_id)

    def work(tx: Session, a: Actor) -> Success:
        rates.lock_company(tx, a.company_id)
        if data.quote.low_request_id or not data.reason.strip():
            raise FinalFailure(ErrorCode.VALIDATION_ERROR)
        if data.quotation_id:
            q = authorized(tx, principal, data.quotation_id, True)
            if q.version_no != data.version_no or q.customer_id != data.quote.customer_id:
                raise FinalFailure(ErrorCode.VERSION_CONFLICT)
        elif data.version_no:
            raise FinalFailure(ErrorCode.VERSION_CONFLICT)
        b = basis(
            tx,
            a.company_id,
            customer(tx, principal, data.quote.customer_id),
            data.quote,
            data.quotation_id,
            data.version_no,
        )
        ids = {i: str(uuid4()) for i, row in b["lines"].items() if row["low"]}
        if not ids:
            raise FinalFailure(ErrorCode.CONFLICT)
        stream = uuid4()
        record(
            tx,
            request,
            a,
            stream,
            "low",
            0,
            "low_requested",
            data.reason,
            dict(applicant=str(a.user_id), basis=b, ids=ids, signatures={}, revision=str(uuid4())),
        )
        return Success("low_request", stream)

    return execute(
        db,
        request,
        "prepare",
        "low_request",
        PATH + "/low-requests",
        data.model_dump(mode="json"),
        work,
    )


def visible(db: Session, p: Current, id: UUID) -> Event:
    e = last(db, p.user.company_id, id, "low")
    if not e:
        raise ApiError(ErrorCode.NOT_FOUND)
    customer(db, p, UUID(e.snapshot["basis"]["customer"]))
    if str(p.user.id) != e.snapshot["applicant"]:
        p.require("quotation.approve", company=True)
    return e


@router.get("/low-requests/{id}")
def low_status(id: UUID, db: DB, principal: Current, response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    e = visible(db, principal, id)
    s = e.snapshot

    def line(i: str) -> dict[str, Any]:
        row = s["basis"]["lines"][i]
        item = dict(
            line_no=int(i),
            sku=row["sku"],
            net=row["net"],
            quantity=row["quantity"],
            signed=i in s["signatures"],
        )
        if s.get("owner") and "quotation.low_price" in principal.grants:
            try:
                validate(db, e.company_id, s, i, principal.user.id, "read")
            except (ApiError, FinalFailure):
                pass
            else:
                item["floor"] = row["floor"]
        return item

    return dict(
        version_no=e.version_no,
        action=e.action,
        owner=s.get("owner"),
        lines=[line(i) for i in s["ids"]],
    )


@router.post("/low-requests/{id}")
def sign(
    id: UUID, data: Sign, db: DB, principal: Current, request: Request, key: Idempotency
) -> Response:
    rates.lock_company(db, principal.user.company_id)
    principal = current_principal(request, db)
    principal.require("quotation.approve", company=True)
    principal.require(
        "quotation.assign_shipment" if data.action == "assign" else "quotation.low_price",
        company=True,
    )
    visible(db, principal, id)

    def work(tx: Session, a: Actor) -> Success:
        e = visible(tx, principal, id)
        s = dict(e.snapshot)
        if (
            e.version_no != data.version_no
            or e.action in ("low_rejected", "low_bound")
            or s["basis"]["day"] != str(business_date())
        ):
            raise FinalFailure(ErrorCode.VERSION_CONFLICT)
        if data.action == "assign":
            if data.line_no is not None:
                raise FinalFailure(ErrorCode.VALIDATION_ERROR)
            if (
                not data.owner_id
                or str(a.user_id) == s["applicant"]
                or data.owner_id == a.user_id
                or not active_user(tx, a.company_id, data.owner_id)
            ):
                raise ApiError(ErrorCode.FORBIDDEN)
            s.update(owner=str(data.owner_id), signatures={})
            action = "low_assigned"
        else:
            i = str(data.line_no)
            if i not in s["ids"] or i in s["signatures"] or data.owner_id:
                raise FinalFailure(ErrorCode.CONFLICT)
            validate(tx, a.company_id, s, i, a.user_id, data.reason)
            s["decision_line"] = int(i)
            action = "low_rejected" if data.action == "reject" else "low_approved"
            if action == "low_approved":
                s["signatures"] = {
                    **s["signatures"],
                    i: dict(
                        id=str(uuid4()),
                        by=str(a.user_id),
                        reason=data.reason,
                        at=datetime.now(UTC).isoformat(),
                    ),
                }
                if s["applicant"] == str(a.user_id):
                    action = "low_self_approved"
        record(tx, request, a, id, "low", e.version_no, action, data.reason, s)
        return Success("low_request", id)

    return execute(
        db,
        request,
        "decide",
        "low_request",
        PATH + "/low-requests/{id}",
        data.model_dump(mode="json"),
        work,
        id,
    )


def bind(
    tx: Session,
    request: Request,
    a: Actor,
    data: QuoteInput,
    profile: CustomerProfile,
    id: UUID | None,
) -> dict[str, Any]:
    if not data.low_request_id:
        return {}
    e = last(tx, a.company_id, data.low_request_id, "low")
    if not e or e.action not in ("low_approved", "low_self_approved"):
        raise FinalFailure(ErrorCode.QUOTATION_LOW_PRICE)
    s = e.snapshot
    if (
        s["applicant"] != str(a.user_id)
        or s["basis"]
        != basis(
            tx,
            a.company_id,
            profile,
            data,
            id,
            data.version_no if isinstance(data, RevisionInput) else 0,
        )
        or set(s["ids"]) != set(s["signatures"])
    ):
        raise FinalFailure(ErrorCode.VERSION_CONFLICT)
    for i, sig in s["signatures"].items():
        validate(tx, a.company_id, s, i, UUID(sig["by"]), sig["reason"])
    record(tx, request, a, e.stream_id, "low", e.version_no, "low_bound", "quotation", s)
    return s
