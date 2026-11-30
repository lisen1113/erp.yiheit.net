"""Development and test warehouse fixtures."""

from collections.abc import Callable
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from yihe_api.warehouses.models import Warehouse, WarehouseType
from yihe_api.warehouses.service import DEFAULT_CAPABILITIES

WAREHOUSES: tuple[tuple[str, str, WarehouseType], ...] = (
    ("WH-SH-NORMAL", "上海主仓", "normal"),
    ("WH-SH-INSPECTION", "上海待检仓", "inspection"),
    ("WH-SH-DEFECTIVE", "上海不良仓", "defective"),
    ("WH-SH-AFTERSALES", "上海售后仓", "after_sales"),
    ("WH-TRANSIT", "在途虚拟仓", "transit"),
)


def seed_warehouses(
    db: Session, company: UUID, actor: UUID, seed_id: Callable[[str, str], UUID]
) -> None:
    for code, name, kind in WAREHOUSES:
        id = seed_id("warehouse", code)
        row = db.get(Warehouse, id)
        if row is not None:
            if row.company_id != company or not row.is_synthetic or row.created_by != actor:
                raise ValueError("Warehouse seed conflicts with existing master data")
            continue
        receipt, issue, adjustment = DEFAULT_CAPABILITIES[kind]
        db.add(
            Warehouse(
                id=id,
                warehouse_no=code,
                name=name,
                company_id=company,
                warehouse_type=kind,
                allow_receipt=receipt,
                allow_issue=issue,
                allow_adjustment=adjustment,
                is_virtual=kind == "transit",
                is_synthetic=True,
                created_by=actor,
                updated_by=actor,
            )
        )
    db.flush()


def reset_warehouses(
    db: Session, company: UUID, actor: UUID, seed_id: Callable[[str, str], UUID]
) -> None:
    ids = {seed_id("warehouse", code) for code, _, _ in WAREHOUSES}
    for row in db.scalars(select(Warehouse).where(Warehouse.company_id == company)):
        if (
            row.id not in ids
            or not row.is_synthetic
            or row.created_by != actor
            or row.version_no != 1
        ):
            raise ValueError("Reset cannot remove non-seed or edited warehouses")
        db.delete(row)
    db.flush()
