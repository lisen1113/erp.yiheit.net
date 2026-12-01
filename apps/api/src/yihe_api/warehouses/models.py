"""Warehouse identity and capabilities, independent of inventory facts."""

from typing import Literal
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKeyConstraint,
    String,
    UniqueConstraint,
    false,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from yihe_api.db.models import AuditMixin, Base, CompanyScopeMixin, IdentityMixin, SoftDeleteMixin

WarehouseType = Literal["normal", "inspection", "defective", "after_sales", "transit"]
TYPE_CHECK = "warehouse_type IN ('normal', 'inspection', 'defective', 'after_sales', 'transit')"
TRANSIT_CHECK = (
    "warehouse_type <> 'transit' OR "
    "(is_virtual AND NOT allow_receipt AND NOT allow_issue AND NOT allow_adjustment)"
)


class Warehouse(IdentityMixin, CompanyScopeMixin, AuditMixin, SoftDeleteMixin, Base):
    __tablename__ = "warehouse"
    __table_args__ = (
        UniqueConstraint("company_id", "id"),
        UniqueConstraint("company_id", "warehouse_no"),
        ForeignKeyConstraint(
            ["company_id", "manager_id"],
            ["employee.company_id", "employee.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint(TYPE_CHECK, name="warehouse_type"),
        CheckConstraint(TRANSIT_CHECK, name="transit_capabilities"),
        CheckConstraint(
            "warehouse_type NOT IN ('inspection', 'defective', 'after_sales') OR NOT allow_issue",
            name="non_saleable_issue",
        ),
    )

    warehouse_no: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(100))
    warehouse_type: Mapped[str] = mapped_column(String(20), server_default="normal", index=True)
    manager_id: Mapped[UUID | None]
    address: Mapped[str | None] = mapped_column(String(500))
    contact_name: Mapped[str | None] = mapped_column(String(100))
    contact_phone: Mapped[str | None] = mapped_column(String(64))
    description: Mapped[str | None] = mapped_column(String(500))
    allow_negative: Mapped[bool] = mapped_column(Boolean, server_default=false())
    allow_receipt: Mapped[bool] = mapped_column(Boolean, server_default=true())
    allow_issue: Mapped[bool] = mapped_column(Boolean, server_default=true())
    allow_adjustment: Mapped[bool] = mapped_column(Boolean, server_default=true())
    is_virtual: Mapped[bool] = mapped_column(Boolean, server_default=false())
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=true())
    is_synthetic: Mapped[bool] = mapped_column(Boolean, server_default=false())
