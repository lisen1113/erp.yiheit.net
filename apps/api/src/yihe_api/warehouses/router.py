"""Warehouse API, company isolation, idempotency and optimistic updates."""

from typing import Annotated, Any, Literal
from unicodedata import normalize
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from yihe_api.audit.service import Actor, Category, audit_change
from yihe_api.auth.models import Employee
from yihe_api.auth.router import DB
from yihe_api.errors import ErrorCode
from yihe_api.idempotency.service import FinalFailure, Success
from yihe_api.master_data.router import Idempotency
from yihe_api.products.router import execute
from yihe_api.rbac.router import Current
from yihe_api.warehouses.models import Warehouse, WarehouseType
from yihe_api.warehouses.service import (
    DEFAULT_CAPABILITIES,
    Purpose,
    assert_warehouse_can_disable,
    eligible,
    lock_warehouse,
)

PATH = "/api/v1/warehouses"
router = APIRouter(prefix="/warehouses", tags=["warehouses"])
CAPABILITIES = ("allow_receipt", "allow_issue", "allow_adjustment", "is_virtual")


def normalize_code(value: object) -> object:
    return normalize("NFKC", value).strip().upper() if isinstance(value, str) else value


class WarehouseInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    address: Annotated[str, Field(max_length=500)] | None = None
    contact_name: Annotated[str, Field(max_length=100)] | None = None
    contact_phone: Annotated[str, Field(max_length=64)] | None = None
    description: Annotated[str, Field(max_length=500)] | None = None
    manager_id: UUID | None = None
    allow_receipt: bool | None = None
    allow_issue: bool | None = None
    allow_adjustment: bool | None = None
    is_virtual: bool | None = None


class WarehouseCreate(WarehouseInput):
    warehouse_no: Annotated[
        str, Field(min_length=1, max_length=32), BeforeValidator(normalize_code)
    ]
    name: Annotated[str, Field(min_length=1, max_length=100)]
    warehouse_type: WarehouseType = "normal"


class WarehouseUpdate(WarehouseInput):
    version_no: int = Field(ge=1)
    name: Annotated[str, Field(min_length=1, max_length=100)] | None = None
    warehouse_type: WarehouseType | None = None


class Lifecycle(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version_no: int = Field(ge=1)
    reason: Literal["administrative", "site_closed", "duplicate"] = "administrative"


class WarehouseOption(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    warehouse_no: str
    name: str
    warehouse_type: WarehouseType


class WarehouseView(WarehouseOption):
    company_id: UUID
    address: str | None
    contact_name: str | None
    contact_phone: str | None
    description: str | None
    manager_id: UUID | None
    allow_negative: bool
    allow_receipt: bool
    allow_issue: bool
    allow_adjustment: bool
    is_virtual: bool
    is_active: bool
    is_synthetic: bool
    version_no: int


class WarehousePage(BaseModel):
    items: list[WarehouseView]
    total: int


def constrain(kind: WarehouseType, values: dict[str, Any]) -> None:
    if kind == "transit" and (
        not values["is_virtual"] or any(values[key] for key in CAPABILITIES[:3])
    ):
        raise FinalFailure(ErrorCode.WAREHOUSE_CAPABILITY_INVALID)
    if kind != "normal" and values["allow_issue"]:
        raise FinalFailure(ErrorCode.WAREHOUSE_CAPABILITY_INVALID)


def validate_manager(db: Session, company: UUID, manager: UUID | None) -> None:
    if (
        manager
        and db.scalar(
            select(Employee.id).where(
                Employee.company_id == company, Employee.id == manager, Employee.is_active.is_(True)
            )
        )
        is None
    ):
        raise FinalFailure(ErrorCode.VALIDATION_ERROR)


def log(
    db: Session,
    request: Request,
    actor: Actor,
    row: Warehouse,
    action: str,
    *,
    before: dict[str, object] | None = None,
    reason: str = "administrative",
) -> None:
    snapshot = {key: getattr(row, key) for key in (*CAPABILITIES, "is_active")}
    audit_change(
        db,
        request=request,
        actor=actor,
        company_id=actor.company_id,
        category=Category.MASTER_DATA,
        entity_id=row.id,
        entity_type="warehouse",
        action=f"warehouse.{action}",
        before=before,
        after=snapshot,
        reason=reason,
        metadata={"warehouse_code": row.warehouse_no, "warehouse_type": row.warehouse_type},
    )


@router.get("", operation_id="listWarehouses")
def list_warehouses(
    db: DB,
    principal: Current,
    warehouse_no: str | None = None,
    name: str | None = None,
    warehouse_type: WarehouseType | None = None,
    active: bool | None = None,
    virtual: bool | None = None,
    search: str | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=200)] = 25,
) -> WarehousePage:
    principal.require("warehouse.view")
    statement = select(Warehouse).where(
        Warehouse.company_id == principal.user.company_id,
        Warehouse.is_deleted.is_(False),
    )
    for param, field in ((warehouse_no, Warehouse.warehouse_no), (name, Warehouse.name)):
        if param:
            statement = statement.where(field.icontains(param, autoescape=True))
    if search:
        statement = statement.where(
            Warehouse.warehouse_no.icontains(search, autoescape=True)
            | Warehouse.name.icontains(search, autoescape=True)
        )
    if warehouse_type:
        statement = statement.where(Warehouse.warehouse_type == warehouse_type)
    if active is not None:
        statement = statement.where(Warehouse.is_active == active)
    if virtual is not None:
        statement = statement.where(Warehouse.is_virtual == virtual)
    total = db.scalar(select(func.count()).select_from(statement.subquery())) or 0
    rows = db.scalars(
        statement.order_by(Warehouse.warehouse_no).offset((page - 1) * page_size).limit(page_size)
    )
    return WarehousePage(items=[WarehouseView.model_validate(row) for row in rows], total=total)


@router.get("/options", operation_id="warehouseOptions")
def options(db: DB, principal: Current, purpose: Purpose) -> list[WarehouseOption]:
    principal.require("warehouse.view")
    rows = db.scalars(
        select(Warehouse)
        .where(
            Warehouse.company_id == principal.user.company_id,
            Warehouse.is_active.is_(True),
            Warehouse.is_deleted.is_(False),
        )
        .order_by(Warehouse.warehouse_no)
    )
    return [WarehouseOption.model_validate(row) for row in rows if eligible(row, purpose)]


@router.get("/{id}", operation_id="getWarehouse")
def detail(id: UUID, db: DB, principal: Current) -> WarehouseView:
    principal.require("warehouse.view")
    row = db.scalar(
        select(Warehouse).where(
            Warehouse.id == id,
            Warehouse.company_id == principal.user.company_id,
            Warehouse.is_deleted.is_(False),
        )
    )
    if row is None:
        from yihe_api.errors import ApiError

        raise ApiError(ErrorCode.NOT_FOUND)
    return WarehouseView.model_validate(row)


@router.post("", status_code=201, operation_id="createWarehouse")
def create(
    payload: WarehouseCreate, request: Request, db: DB, principal: Current, key: Idempotency
) -> Response:
    principal.require("warehouse.create", company=True)

    def work(tx: Session, actor: Actor) -> Success:
        kind = payload.warehouse_type
        values = payload.model_dump(exclude_unset=True)
        defaults = dict(zip(CAPABILITIES[:3], DEFAULT_CAPABILITIES[kind], strict=True))
        defaults["is_virtual"] = kind == "transit"
        for field, default in defaults.items():
            if values.get(field) is None:
                values[field] = default
        constrain(kind, values)
        validate_manager(tx, actor.company_id, payload.manager_id)
        row = Warehouse(
            company_id=actor.company_id,
            created_by=actor.user_id,
            updated_by=actor.user_id,
            **values,
        )
        tx.add(row)
        try:
            tx.flush()
        except IntegrityError as exc:
            if (
                getattr(getattr(exc.orig, "diag", None), "constraint_name", "")
                == "uq_warehouse_company_id_warehouse_no"
            ):
                raise FinalFailure(ErrorCode.WAREHOUSE_CODE_CONFLICT) from None
            raise
        log(tx, request, actor, row, "created")
        return Success("warehouse", row.id, status_code=201)

    return execute(db, request, "create", "warehouse", PATH, payload.model_dump(mode="json"), work)


@router.patch("/{id}", operation_id="updateWarehouse")
def update(
    id: UUID,
    payload: WarehouseUpdate,
    request: Request,
    db: DB,
    principal: Current,
    key: Idempotency,
) -> Response:
    principal.require("warehouse.edit", company=True)

    def work(tx: Session, actor: Actor) -> Success:
        row = lock_warehouse(tx, actor.company_id, id)
        if row.version_no != payload.version_no:
            raise FinalFailure(ErrorCode.VERSION_CONFLICT)
        values = payload.model_dump(exclude_unset=True, exclude={"version_no"})
        if any(
            values.get(field, True) is None for field in (*CAPABILITIES, "name", "warehouse_type")
        ):
            raise FinalFailure(ErrorCode.VALIDATION_ERROR)
        before = {field: getattr(row, field) for field in CAPABILITIES}
        constrain(values.get("warehouse_type", row.warehouse_type), before | values)
        if "manager_id" in values:
            validate_manager(tx, actor.company_id, payload.manager_id)
        for field, value in values.items():
            setattr(row, field, value)
        row.updated_by = actor.user_id
        row.version_no += 1
        log(tx, request, actor, row, "updated")
        if any(before[field] != getattr(row, field) for field in CAPABILITIES):
            log(tx, request, actor, row, "capabilities_changed", before=before)
        return Success("warehouse", id)

    return execute(
        db,
        request,
        "edit",
        "warehouse",
        f"{PATH}/{{id}}",
        payload.model_dump(mode="json", exclude_unset=True),
        work,
        id,
    )


@router.post("/{id}/enable", operation_id="enableWarehouse")
@router.post("/{id}/disable", operation_id="disableWarehouse")
def lifecycle(
    id: UUID, payload: Lifecycle, request: Request, db: DB, principal: Current, key: Idempotency
) -> Response:
    principal.require("warehouse.disable", company=True)
    action = request.url.path.rsplit("/", 1)[-1]

    def work(tx: Session, actor: Actor) -> Success:
        row = lock_warehouse(tx, actor.company_id, id)
        if row.version_no != payload.version_no:
            raise FinalFailure(ErrorCode.VERSION_CONFLICT)
        if action == "disable":
            assert_warehouse_can_disable(tx, actor.company_id, id)
        before = row.is_active
        row.is_active = action == "enable"
        row.version_no += 1
        row.updated_by = actor.user_id
        log(
            tx,
            request,
            actor,
            row,
            "enabled" if row.is_active else "disabled",
            before={"is_active": before},
            reason=payload.reason,
        )
        return Success("warehouse", id)

    return execute(
        db,
        request,
        action,
        "warehouse",
        f"{PATH}/{{id}}/{action}",
        payload.model_dump(mode="json"),
        work,
        id,
    )
