"""Eligibility for ordinary warehouse operations and future disable dependencies."""

from collections.abc import Callable, Iterable
from enum import StrEnum
from typing import Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from yihe_api.errors import ApiError, ErrorCode
from yihe_api.warehouses.models import Warehouse, WarehouseType

Purpose = Literal["receipt", "issue", "adjustment"]
DEFAULT_CAPABILITIES: dict[WarehouseType, tuple[bool, bool, bool]] = {
    "normal": (True, True, True),
    "inspection": (True, False, False),
    "defective": (True, False, False),
    "after_sales": (True, False, False),
    "transit": (False, False, False),
}


class DisableDependency(StrEnum):
    NONZERO_STOCK = "nonzero_stock"
    SERIAL = "serial"
    BATCH = "batch"
    OPEN_TRANSFER = "open_transfer"
    OPEN_RECEIPT = "open_receipt"
    OPEN_ISSUE = "open_issue"


DependencyProvider = Callable[[Session, UUID, UUID], Iterable[DisableDependency]]
DISABLE_PROVIDERS: tuple[DependencyProvider, ...] = ()


def lock_warehouse(db: Session, company_id: UUID, warehouse_id: UUID) -> Warehouse:
    """Inventory writers will acquire the same lock before opening any dependency."""
    warehouse = db.scalar(
        select(Warehouse)
        .where(
            Warehouse.company_id == company_id,
            Warehouse.id == warehouse_id,
            Warehouse.is_deleted.is_(False),
        )
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    if warehouse is None:
        raise ApiError(ErrorCode.NOT_FOUND)
    return warehouse


def eligible(row: Warehouse, purpose: Purpose) -> bool:
    if not row.is_active or row.is_deleted or row.warehouse_type == "transit":
        return False
    if purpose == "issue" and row.warehouse_type != "normal":
        return False
    return bool(getattr(row, f"allow_{purpose}"))


def availability(db: Session, company_id: UUID, id: UUID, purpose: Purpose) -> Warehouse:
    warehouse = lock_warehouse(db, company_id, id)
    if not eligible(warehouse, purpose):
        raise ApiError(ErrorCode.WAREHOUSE_OPERATION_NOT_ALLOWED)
    return warehouse


def assert_warehouse_available_for_receipt(db: Session, company_id: UUID, id: UUID) -> Warehouse:
    return availability(db, company_id, id, "receipt")


def assert_warehouse_available_for_issue(db: Session, company_id: UUID, id: UUID) -> Warehouse:
    return availability(db, company_id, id, "issue")


def assert_warehouse_available_for_adjustment(db: Session, company_id: UUID, id: UUID) -> Warehouse:
    return availability(db, company_id, id, "adjustment")


def assert_warehouse_can_disable(db: Session, company_id: UUID, id: UUID) -> Warehouse:
    warehouse = lock_warehouse(db, company_id, id)
    from yihe_api.quotations.models import Reservation

    if db.scalar(
        select(Reservation.id)
        .where(
            Reservation.company_id == company_id,
            Reservation.warehouse_id == id,
            Reservation.status == "active",
        )
        .limit(1)
    ):
        raise ApiError(ErrorCode.WAREHOUSE_DISABLE_BLOCKED)
    if any(tuple(provider(db, company_id, id)) for provider in DISABLE_PROVIDERS):
        raise ApiError(ErrorCode.WAREHOUSE_DISABLE_BLOCKED)
    return warehouse
