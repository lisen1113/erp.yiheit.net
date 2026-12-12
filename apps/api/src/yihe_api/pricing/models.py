"""Company-scoped price books and versioned SKU prices."""

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import Boolean, CheckConstraint, DateTime, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from yihe_api.db.models import AMOUNT, TAX_RATE, AuditMixin, Base, CompanyScopeMixin, IdentityMixin
from yihe_api.products.models import reference


class PriceList(IdentityMixin, CompanyScopeMixin, AuditMixin, Base):
    __tablename__ = "price_list"
    __table_args__ = (
        UniqueConstraint("company_id", "id"),
        UniqueConstraint("company_id", "code"),
    )

    code: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(200))


class PriceVersion(IdentityMixin, CompanyScopeMixin, AuditMixin, Base):
    __tablename__ = "price_version"
    __table_args__ = (
        reference("price_list_id", "price_list"),
        reference("sku_id", "product_sku"),
        UniqueConstraint(
            "company_id", "sku_id", "price_type", "applicability_scope", "price_version"
        ),
        CheckConstraint("currency_code = 'CNY'", name="cny_only"),
        CheckConstraint("applicability_scope = 'COMPANY'", name="company_scope"),
        CheckConstraint(
            "price_type IN ('GUIDE_RETAIL', 'CHANNEL', 'MIN_FLOOR')", name="price_type"
        ),
        CheckConstraint("price_version > 0", name="positive_price_version"),
        CheckConstraint("expiry_date IS NULL OR expiry_date >= effective_date", name="valid_dates"),
        CheckConstraint(
            "unit_price_excl_tax >= 0 OR "
            "(price_type = 'MIN_FLOOR' AND unit_price_excl_tax IS NULL)",
            name="price_amount",
        ),
        CheckConstraint(
            "price_type = 'MIN_FLOOR' OR unit_price_excl_tax IS NOT NULL", name="required_amount"
        ),
        CheckConstraint("tax_rate BETWEEN 0 AND 1", name="tax_rate"),
        CheckConstraint(
            "(approval_status = 'DRAFT' AND approved_by IS NULL AND approved_at IS NULL) OR "
            "(approval_status = 'PUBLISHED' AND approved_by IS NOT NULL "
            "AND approved_at IS NOT NULL)",
            name="approval_state",
        ),
        CheckConstraint(
            "NOT historical OR (expiry_date IS NOT NULL AND historical_reason IS NOT NULL)",
            name="historical_evidence",
        ),
    )

    price_list_id: Mapped[UUID]
    sku_id: Mapped[UUID] = mapped_column(index=True)
    price_type: Mapped[str] = mapped_column(String(16))
    applicability_scope: Mapped[str] = mapped_column(String(16), server_default="COMPANY")
    price_version: Mapped[int]
    currency_code: Mapped[str] = mapped_column(String(3), server_default="CNY")
    effective_date: Mapped[date]
    expiry_date: Mapped[date | None]
    unit_price_excl_tax: Mapped[Decimal | None] = mapped_column(AMOUNT)
    tax_rate: Mapped[Decimal | None] = mapped_column(TAX_RATE)
    approval_status: Mapped[str] = mapped_column(String(16), server_default="DRAFT")
    approved_by: Mapped[UUID | None]
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    price_source: Mapped[str] = mapped_column(String(32))
    historical: Mapped[bool] = mapped_column(Boolean, server_default="false")
    historical_reason: Mapped[str | None] = mapped_column(String(500))


class ProductOwnerAssignment(IdentityMixin, CompanyScopeMixin, AuditMixin, Base):
    __tablename__ = "product_owner_assignment"
    __table_args__ = (
        reference("sku_id", "product_sku"),
        CheckConstraint("effective_to IS NULL OR effective_to >= effective_from", name="dates"),
    )

    sku_id: Mapped[UUID] = mapped_column(index=True)
    product_owner_user_id: Mapped[UUID]
    effective_from: Mapped[date]
    effective_to: Mapped[date | None]
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="true")


class PriceSnapshot(IdentityMixin, CompanyScopeMixin, Base):
    __tablename__ = "price_snapshot"
    __table_args__ = (reference("sku_id", "product_sku"),)

    sku_id: Mapped[UUID] = mapped_column(index=True)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decision: Mapped[dict[str, object]] = mapped_column(JSONB)
