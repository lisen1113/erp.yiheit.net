"""Draft and publish versioned prices with company isolation and audit."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from yihe_api.audit.service import Actor
from yihe_api.auth.models import Department, Employee, User
from yihe_api.auth.router import DB
from yihe_api.errors import ApiError, ErrorCode
from yihe_api.idempotency.service import FinalFailure, Success
from yihe_api.master_data.customer_models import CustomerProfile
from yihe_api.master_data.router import Idempotency
from yihe_api.pricing.models import PriceList, PriceVersion, ProductOwnerAssignment
from yihe_api.pricing.policy import PriceType, business_date
from yihe_api.pricing.service import (
    PricingCustomerNotFound,
    customer_uses_channel_price,
    effective_prices,
)
from yihe_api.products.models import ProductSPU
from yihe_api.products.router import audit, execute
from yihe_api.products.tracking import lock_product_sku
from yihe_api.rbac.policy import ROLE_MANAGE
from yihe_api.rbac.router import Current

router = APIRouter(prefix="/pricing", tags=["pricing"])
PATH = "/api/v1/pricing"


class PricingListInput(BaseModel):
    code: str = Field(min_length=1, max_length=32, pattern=r"^[A-Z0-9_-]+$")
    name: str = Field(min_length=1, max_length=200)


class PricingVersionInput(BaseModel):
    price_list_id: UUID
    sku_id: UUID
    price_type: PriceType
    unit_price_excl_tax: Decimal | None = Field(ge=0, max_digits=18, decimal_places=2)
    tax_rate: Decimal | None = Field(default=None, ge=0, le=1, decimal_places=4)
    effective_date: date
    expiry_date: date | None = None
    price_source: Literal["MANUFACTURER_PUBLIC", "INTERNAL_CHANNEL", "INTERNAL_FLOOR", "MANUAL"]
    historical: bool = False
    historical_reason: str | None = Field(default=None, max_length=500)


class PricingPublishInput(BaseModel):
    version_no: int = Field(ge=1)
    replace_version_id: UUID | None = None


def eligible_sku(db: Session, company: UUID, sku_id: UUID) -> None:
    sku = lock_product_sku(db, company, sku_id)
    spu = db.scalar(
        select(ProductSPU).where(
            ProductSPU.id == sku.spu_id,
            ProductSPU.company_id == company,
            ProductSPU.is_deleted.is_(False),
        )
    )
    if not sku.is_active or sku.status == "MERGED" or spu is None or not spu.approved_at:
        raise FinalFailure(ErrorCode.CONFLICT)


def flush_price(db: Session) -> None:
    try:
        db.flush()
    except IntegrityError as exc:
        if getattr(exc.orig, "sqlstate", None) in {"23505", "23P01"}:
            raise FinalFailure(ErrorCode.CONFLICT) from None
        raise


@router.post("/lists", status_code=201, operation_id="createSkuPriceList")
def create_list(
    payload: PricingListInput, request: Request, db: DB, principal: Current, key: Idempotency
) -> Response:
    principal.require("product.edit", company=True)

    def work(tx: Session, actor: Actor) -> Success:
        row = PriceList(
            company_id=actor.company_id,
            **payload.model_dump(),
            created_by=actor.user_id,
            updated_by=actor.user_id,
        )
        tx.add(row)
        flush_price(tx)
        audit(tx, request, actor, "price_list", row.id, "created")
        return Success("price_list", row.id, status_code=201)

    return execute(db, request, "create", "price_list", f"{PATH}/lists", payload.model_dump(), work)


@router.post("/versions", status_code=201, operation_id="createSkuPriceVersion")
def create_version(
    payload: PricingVersionInput, request: Request, db: DB, principal: Current, key: Idempotency
) -> Response:
    principal.require("product.edit", company=True)

    def work(tx: Session, actor: Actor) -> Success:
        eligible_sku(tx, actor.company_id, payload.sku_id)
        book = tx.scalar(
            select(PriceList.id).where(
                PriceList.id == payload.price_list_id,
                PriceList.company_id == actor.company_id,
            )
        )
        if book is None:
            raise ApiError(ErrorCode.NOT_FOUND)
        if (
            (payload.price_type != PriceType.MIN_FLOOR and payload.unit_price_excl_tax is None)
            or (payload.expiry_date is not None and payload.expiry_date < payload.effective_date)
            or (
                payload.historical
                and (
                    payload.expiry_date is None
                    or payload.expiry_date >= business_date()
                    or not (payload.historical_reason or "").strip()
                )
            )
        ):
            raise FinalFailure(ErrorCode.VALIDATION_ERROR)
        latest = (
            tx.scalar(
                select(func.max(PriceVersion.price_version)).where(
                    PriceVersion.company_id == actor.company_id,
                    PriceVersion.sku_id == payload.sku_id,
                    PriceVersion.price_type == payload.price_type,
                )
            )
            or 0
        )
        row = PriceVersion(
            **payload.model_dump(),
            company_id=actor.company_id,
            price_version=latest + 1,
            created_by=actor.user_id,
            updated_by=actor.user_id,
        )
        tx.add(row)
        flush_price(tx)
        audit(tx, request, actor, "price_version", row.id, "created")
        return Success("price_version", row.id, status_code=201)

    return execute(
        db,
        request,
        "create",
        "price_version",
        f"{PATH}/versions",
        payload.model_dump(mode="json"),
        work,
    )


@router.post("/versions/{id}/publish", operation_id="publishSkuPriceVersion")
def publish_version(
    id: UUID,
    payload: PricingPublishInput,
    request: Request,
    db: DB,
    principal: Current,
    key: Idempotency,
) -> Response:
    principal.require("product.catalog.approve", company=True)

    def work(tx: Session, actor: Actor) -> Success:
        row = tx.scalar(
            select(PriceVersion).where(
                PriceVersion.id == id,
                PriceVersion.company_id == actor.company_id,
            )
        )
        if row is None:
            raise ApiError(ErrorCode.NOT_FOUND)
        eligible_sku(tx, actor.company_id, row.sku_id)
        tx.refresh(row)
        if row.version_no != payload.version_no:
            raise FinalFailure(ErrorCode.VERSION_CONFLICT)
        if row.approval_status != "DRAFT" or row.created_by == actor.user_id:
            raise FinalFailure(ErrorCode.CONFLICT)
        if not row.historical and row.effective_date < business_date():
            raise FinalFailure(ErrorCode.VALIDATION_ERROR)
        if payload.replace_version_id is not None:
            previous = tx.scalar(
                select(PriceVersion).where(
                    PriceVersion.company_id == actor.company_id,
                    PriceVersion.id == payload.replace_version_id,
                    PriceVersion.sku_id == row.sku_id,
                    PriceVersion.price_type == row.price_type,
                    PriceVersion.applicability_scope == row.applicability_scope,
                    PriceVersion.approval_status == "PUBLISHED",
                    PriceVersion.historical.is_(False),
                )
            )
            if (
                row.historical
                or previous is None
                or previous.effective_date >= row.effective_date
                or (previous.expiry_date is not None and previous.expiry_date < row.effective_date)
            ):
                raise FinalFailure(ErrorCode.CONFLICT)
            previous.expiry_date = row.effective_date - timedelta(days=1)
            previous.version_no += 1
            previous.updated_by = actor.user_id
            flush_price(tx)
            audit(
                tx,
                request,
                actor,
                "price_version",
                previous.id,
                "period_closed",
                metadata={"related_id": row.id},
            )
        row.approval_status = "PUBLISHED"
        row.approved_by = row.updated_by = actor.user_id
        row.approved_at = datetime.now(UTC)
        row.version_no += 1
        flush_price(tx)
        audit(tx, request, actor, "price_version", row.id, "published")
        return Success("price_version", row.id)

    return execute(
        db,
        request,
        "publish",
        "price_version",
        f"{PATH}/versions/{{id}}/publish",
        payload.model_dump(mode="json"),
        work,
        id,
    )


class PricingChannelAssignment(BaseModel):
    is_channel_customer: bool
    version_no: int = Field(ge=1)


@router.patch("/customers/{id}/channel", operation_id="setPricingCustomerChannel")
def set_channel(
    id: UUID,
    payload: PricingChannelAssignment,
    request: Request,
    db: DB,
    principal: Current,
    key: Idempotency,
) -> Response:
    principal.require("customer.edit", company=True)

    def work(tx: Session, actor: Actor) -> Success:
        row = tx.scalar(
            select(CustomerProfile)
            .where(
                CustomerProfile.id == id,
                CustomerProfile.company_id == actor.company_id,
                CustomerProfile.is_deleted.is_(False),
            )
            .with_for_update()
        )
        if row is None:
            raise ApiError(ErrorCode.NOT_FOUND)
        if row.version_no != payload.version_no:
            raise FinalFailure(ErrorCode.VERSION_CONFLICT)
        row.is_channel_customer = payload.is_channel_customer
        row.version_no += 1
        row.updated_by = actor.user_id
        action = "channel_enabled" if row.is_channel_customer else "channel_disabled"
        audit(tx, request, actor, "customer_profile", id, action)
        return Success("customer_profile", id)

    return execute(
        db,
        request,
        "set_channel",
        "customer_profile",
        f"{PATH}/customers/{{id}}/channel",
        payload.model_dump(),
        work,
        id,
    )


class PriceView(PricingVersionInput):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    price_version: int
    version_no: int
    currency_code: str
    applicability_scope: str
    approval_status: str
    approved_by: UUID | None
    approved_at: datetime | None


class EffectivePriceView(BaseModel):
    status: str
    reference: PriceView | None
    min_floor_price_excl_tax: Decimal | None
    floor_version: PriceView | None


@router.get("/skus/{id}/effective", operation_id="getEffectiveSkuPrice")
def effective(
    id: UUID,
    db: DB,
    principal: Current,
    customer_id: UUID | None = None,
) -> EffectivePriceView:
    principal.require("product.view")
    company = principal.user.company_id
    channel = False
    if customer_id is not None:
        principal.require("customer.view", company=True)
        try:
            channel = customer_uses_channel_price(db, company, customer_id)
        except PricingCustomerNotFound as exc:
            raise ApiError(ErrorCode.NOT_FOUND) from exc
    result = effective_prices(db, company, id, channel_customer=channel)
    return EffectivePriceView(
        status=result.status,
        reference=PriceView.model_validate(result.reference) if result.reference else None,
        min_floor_price_excl_tax=result.floor.unit_price_excl_tax if result.floor else None,
        floor_version=PriceView.model_validate(result.floor) if result.floor else None,
    )


@router.get("/skus/{id}/versions", operation_id="listSkuPriceVersions")
def history(
    id: UUID,
    db: DB,
    principal: Current,
    offset: int = Query(default=0, ge=0),
) -> list[PriceView]:
    principal.require("product.view", company=True)
    rows = db.scalars(
        select(PriceVersion)
        .where(
            PriceVersion.sku_id == id,
            PriceVersion.company_id == principal.user.company_id,
        )
        .order_by(PriceVersion.price_type, PriceVersion.price_version.desc())
        .offset(offset)
        .limit(50)
    )
    return [PriceView.model_validate(row) for row in rows]


class PricingOwnerInput(BaseModel):
    sku_id: UUID
    product_owner_user_id: UUID
    effective_from: date
    effective_to: date | None = None


@router.post("/owner-assignments", status_code=201, operation_id="createPricingOwnerAssignment")
def create_owner_assignment(
    payload: PricingOwnerInput,
    request: Request,
    db: DB,
    principal: Current,
    key: Idempotency,
) -> Response:
    principal.require(ROLE_MANAGE, company=True)

    def work(tx: Session, actor: Actor) -> Success:
        eligible_sku(tx, actor.company_id, payload.sku_id)
        assigned = tx.scalar(
            select(User.id)
            .where(
                User.id == payload.product_owner_user_id,
                User.company_id == actor.company_id,
                User.status == "active",
                User.employee_id.in_(
                    select(Employee.id)
                    .join(Department, Department.id == Employee.department_id)
                    .where(
                        Employee.is_active.is_(True),
                        Employee.company_id == actor.company_id,
                        Department.is_active.is_(True),
                        Department.pending_assignment.is_(False),
                    )
                ),
            )
            .with_for_update()
        )
        if assigned is None:
            raise ApiError(ErrorCode.NOT_FOUND)
        if payload.effective_to is not None and payload.effective_to < payload.effective_from:
            raise FinalFailure(ErrorCode.VALIDATION_ERROR)
        row = ProductOwnerAssignment(
            company_id=actor.company_id,
            **payload.model_dump(),
            created_by=actor.user_id,
            updated_by=actor.user_id,
        )
        tx.add(row)
        flush_price(tx)
        audit(
            tx,
            request,
            actor,
            "product_owner_assignment",
            row.id,
            "created",
            metadata={"related_id": payload.sku_id, "approver_id": assigned},
        )
        return Success("product_owner_assignment", row.id, status_code=201)

    return execute(
        db,
        request,
        "create",
        "product_owner_assignment",
        f"{PATH}/owner-assignments",
        payload.model_dump(mode="json"),
        work,
    )


class PricingListView(PricingListInput):
    model_config = ConfigDict(from_attributes=True)
    id: UUID


@router.get("/lists", operation_id="listSkuPriceLists")
def list_books(
    db: DB, principal: Current, offset: int = Query(default=0, ge=0)
) -> list[PricingListView]:
    principal.require("product.view", company=True)
    rows = db.scalars(
        select(PriceList)
        .where(PriceList.company_id == principal.user.company_id)
        .order_by(PriceList.code)
        .offset(offset)
        .limit(50)
    )
    return [PricingListView.model_validate(row) for row in rows]
