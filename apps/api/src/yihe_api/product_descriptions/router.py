"""Company-scoped template management, preview and snapshot endpoints."""

from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from yihe_api.audit.service import Actor
from yihe_api.auth.router import DB
from yihe_api.errors import ApiError, ErrorCode
from yihe_api.idempotency.service import FinalFailure, Success
from yihe_api.master_data.router import Idempotency
from yihe_api.product_categories.models import ProductCategory as Row
from yihe_api.product_categories.router import load
from yihe_api.product_descriptions import service
from yihe_api.product_descriptions.engine import Segment, Variant, render
from yihe_api.product_descriptions.models import DescriptionSnapshot, DescriptionTemplate
from yihe_api.products.router import audit, execute, require
from yihe_api.rbac.policy import Principal, Scope
from yihe_api.rbac.router import Current

router = APIRouter(prefix="/product-descriptions", tags=["product-descriptions"])
PATH = "/api/v1/product-descriptions"
TEMPLATE = DescriptionTemplate.__tablename__
SNAPSHOT = DescriptionSnapshot.__tablename__


class Definition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    variants: dict[Variant, list[Segment]] = Field(max_length=4)
    cpu_attribute: str | None = Field(default=None, max_length=64)


class Version(BaseModel):
    version_no: int = Field(ge=1)


class TemplateUpdate(Definition, Version):
    pass


class TemplateView(Definition, Version):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    category_id: UUID
    revision: int
    published_at: datetime | None


class Capture(Version):
    variant: Variant


class SnapshotView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    sku_id: UUID
    template_id: UUID
    template_revision: int
    manufacturer_part_no: str | None
    language: str
    kind: str
    description: str
    input_sha256: str
    captured_at: datetime


class DescriptionPreview(BaseModel):
    template_id: UUID
    template_revision: int
    manufacturer_part_no: str | None
    sku_version_no: int
    description: str
    missing_fields: tuple[str, ...]
    attribute_errors: dict[str, str]
    input_sha256: str
    complete: bool


def can_review_drafts(principal: Principal) -> bool:
    return any(
        Scope.COMPANY in principal.grants.get(permission, set())
        for permission in ("product.edit", "product.catalog.approve")
    )


@router.get("/categories/{category_id}/templates", operation_id="listDescriptionTemplates")
def list_templates(category_id: UUID, db: DB, principal: Current) -> list[TemplateView]:
    require(principal, "view")
    query = service.templates(principal.user.company_id, category_id)
    if not can_review_drafts(principal):
        query = query.where(DescriptionTemplate.published_at.is_not(None))
    return [TemplateView.model_validate(row) for row in db.scalars(query)]


@router.post(
    "/categories/{category_id}/templates", status_code=201, operation_id="createDescriptionTemplate"
)
def create_template(
    category_id: UUID,
    payload: Definition,
    request: Request,
    db: DB,
    principal: Current,
    key: Idempotency,
) -> Response:
    require(principal, "edit")

    def work(tx: Session, actor: Actor) -> Success:
        rows = load(tx, actor.company_id, lock=True)
        validate(rows, category_id, payload)
        latest = tx.scalar(service.templates(actor.company_id, category_id).limit(1))
        row = DescriptionTemplate(
            company_id=actor.company_id,
            category_id=category_id,
            revision=latest.revision + 1 if latest else 1,
            variants=payload.model_dump()["variants"],
            cpu_attribute=payload.cpu_attribute,
            created_by=actor.user_id,
            updated_by=actor.user_id,
        )
        tx.add(row)
        tx.flush()
        audit(tx, request, actor, TEMPLATE, row.id, "created")
        return Success(TEMPLATE, row.id, status_code=201)

    return execute(
        db,
        request,
        "create",
        TEMPLATE,
        f"{PATH}/categories/{category_id}/templates",
        payload.model_dump(),
        work,
    )


def validate(rows: dict[UUID, Row], category_id: UUID, payload: Definition) -> None:
    try:
        service.validate_definition(rows, category_id, payload.variants, payload.cpu_attribute)
    except ValueError:
        raise FinalFailure(ErrorCode.PRODUCT_ATTRIBUTES_INVALID) from None


@router.patch("/templates/{id}", operation_id="updateDescriptionTemplate")
def update_template(
    id: UUID,
    payload: TemplateUpdate,
    request: Request,
    db: DB,
    principal: Current,
    key: Idempotency,
) -> Response:
    require(principal, "edit")

    def work(tx: Session, actor: Actor) -> Success:
        rows = load(tx, actor.company_id, lock=True)
        row = service.template_by_id(tx, actor.company_id, id)
        check_draft(row, payload)
        validate(rows, row.category_id, payload)
        row.variants = payload.model_dump()["variants"]
        row.cpu_attribute = payload.cpu_attribute
        row.version_no += 1
        row.updated_by = actor.user_id
        audit(tx, request, actor, TEMPLATE, row.id, "updated")
        return Success(TEMPLATE, row.id)

    return execute(
        db, request, "update", TEMPLATE, f"{PATH}/templates/{id}", payload.model_dump(), work, id
    )


def check_draft(row: DescriptionTemplate, payload: Version) -> None:
    if row.version_no != payload.version_no:
        raise FinalFailure(ErrorCode.VERSION_CONFLICT)
    if row.published_at is not None:
        raise FinalFailure(ErrorCode.CONFLICT)


@router.post("/templates/{id}/publish", operation_id="publishDescriptionTemplate")
def publish_template(
    id: UUID,
    payload: Version,
    request: Request,
    db: DB,
    principal: Current,
    key: Idempotency,
) -> Response:
    require(principal, "catalog.approve")

    def work(tx: Session, actor: Actor) -> Success:
        rows = load(tx, actor.company_id, lock=True)
        row = service.template_by_id(tx, actor.company_id, id)
        check_draft(row, payload)
        validate(
            rows,
            row.category_id,
            Definition.model_validate(
                {"variants": row.variants, "cpu_attribute": row.cpu_attribute}
            ),
        )
        newer = tx.scalar(
            service.templates(actor.company_id, row.category_id)
            .where(
                DescriptionTemplate.revision > row.revision,
                DescriptionTemplate.published_at.is_not(None),
            )
            .limit(1)
        )
        if newer is not None:
            raise FinalFailure(ErrorCode.CONFLICT)
        row.published_at = datetime.now(UTC)
        row.published_by = actor.user_id
        row.updated_by = actor.user_id
        row.version_no += 1
        audit(tx, request, actor, TEMPLATE, row.id, "published")
        return Success(TEMPLATE, row.id)

    return execute(
        db,
        request,
        "publish",
        TEMPLATE,
        f"{PATH}/templates/{id}/publish",
        payload.model_dump(),
        work,
        id,
    )


@router.get("/skus/{sku_id}/preview", operation_id="previewSkuDescription")
def preview(
    sku_id: UUID,
    db: DB,
    principal: Current,
    variant: Variant = "short_zh",
    template_id: UUID | None = None,
) -> DescriptionPreview:
    require(principal, "view")
    if template_id is not None and not can_review_drafts(principal):
        require(principal, "edit")
    sku, template, variants, values, errors = service.resolve(
        db, principal.user.company_id, sku_id, template_id
    )
    result = render(variant, variants[variant], values)
    return DescriptionPreview(
        template_id=template.id,
        template_revision=template.revision,
        manufacturer_part_no=sku.manufacturer_part_no,
        sku_version_no=sku.version_no,
        description=result.text,
        missing_fields=result.missing_fields,
        attribute_errors=errors,
        input_sha256=result.input_sha256,
        complete=bool(result.text and not result.missing_fields and not errors),
    )


@router.post("/skus/{sku_id}/snapshots", status_code=201, operation_id="captureSkuDescription")
def capture(
    sku_id: UUID,
    payload: Capture,
    request: Request,
    db: DB,
    principal: Current,
    key: Idempotency,
) -> Response:
    require(principal, "edit")

    def work(tx: Session, actor: Actor) -> Success:
        row = service.capture_description_snapshot(
            tx, actor.company_id, sku_id, payload.variant, payload.version_no
        )
        audit(tx, request, actor, SNAPSHOT, row.id, "captured", metadata={"related_id": sku_id})
        return Success(SNAPSHOT, row.id, status_code=201, location=f"{PATH}/snapshots/{row.id}")

    return execute(
        db,
        request,
        "capture",
        SNAPSHOT,
        f"{PATH}/skus/{sku_id}/snapshots",
        payload.model_dump(),
        work,
    )


@router.get("/snapshots/{id}", operation_id="getSkuDescriptionSnapshot")
def snapshot(id: UUID, db: DB, principal: Current) -> SnapshotView:
    require(principal, "view")
    row = db.scalar(
        select(DescriptionSnapshot).where(
            DescriptionSnapshot.company_id == principal.user.company_id,
            DescriptionSnapshot.id == id,
        )
    )
    if row is None:
        raise ApiError(ErrorCode.NOT_FOUND)
    return SnapshotView.model_validate(row)
