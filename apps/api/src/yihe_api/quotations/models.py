from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, Numeric, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from yihe_api.db.models import (
    AMOUNT,
    QUANTITY,
    TAX_RATE,
    AuditMixin,
    Base,
    CompanyScopeMixin,
    IdentityMixin,
    SoftDeleteMixin,
)
from yihe_api.products.models import reference


class Record(IdentityMixin, CompanyScopeMixin, AuditMixin, SoftDeleteMixin):
    pass


class Quotation(Record, Base):
    __tablename__ = "quotation"
    __table_args__ = (
        UniqueConstraint("company_id", "id"),
        UniqueConstraint("company_id", "quote_no"),
        reference("customer_id", "customer_profile"),
        reference("salesperson_id", "employee"),
    )
    quote_no: Mapped[str] = mapped_column(String(40))
    customer_id: Mapped[UUID]
    salesperson_id: Mapped[UUID]


class Totals:
    amount_excl_tax: Mapped[Decimal] = mapped_column(AMOUNT)
    tax_amount: Mapped[Decimal] = mapped_column(AMOUNT)
    amount_incl_tax: Mapped[Decimal] = mapped_column(AMOUNT)


def balance() -> CheckConstraint:
    return CheckConstraint(
        "amount_excl_tax>=0 AND tax_amount>=0 AND amount_excl_tax+tax_amount=amount_incl_tax",
        name="balanced",
    )


class Revision(Record, Totals, Base):
    __tablename__ = "quotation_version"
    __table_args__ = (
        UniqueConstraint("company_id", "id"),
        UniqueConstraint("company_id", "quotation_id", "version_no"),
        reference("quotation_id", "quotation"),
        CheckConstraint("currency_code='CNY'", name="cny"),
        balance(),
    )
    quotation_id: Mapped[UUID]
    quote_date: Mapped[date]
    valid_until: Mapped[date | None]
    tax_inclusive: Mapped[bool]
    currency_code: Mapped[str] = mapped_column(String(3), server_default="CNY")
    contact_id: Mapped[UUID | None] = mapped_column(ForeignKey("customer_contact.id"))
    bank_snapshot_id: Mapped[UUID | None] = mapped_column(ForeignKey("bank_account_snapshot.id"))
    header: Mapped[dict[str, Any]] = mapped_column(JSONB)


class Line(Record, Totals, Base):
    __tablename__ = "quotation_line"
    __table_args__ = (
        reference("quotation_version_id", "quotation_version"),
        reference("sku_id", "product_sku"),
        reference("tax_version_id", "tax_rate_version"),
        UniqueConstraint("company_id", "quotation_version_id", "line_no"),
        CheckConstraint(
            "quantity>0 AND unit_price>=0 AND line_no>0 AND tax_rate BETWEEN 0 AND 1", name="valid"
        ),
        balance(),
    )
    quotation_version_id: Mapped[UUID]
    line_no: Mapped[int]
    sku_id: Mapped[UUID]
    quantity: Mapped[Decimal] = mapped_column(QUANTITY)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(18, 6))
    unit_price_incl_tax: Mapped[Decimal] = mapped_column(Numeric(18, 6))
    tax_version_id: Mapped[UUID]
    tax_rate: Mapped[Decimal] = mapped_column(TAX_RATE)
    adjustment: Mapped[Decimal] = mapped_column(AMOUNT)
    price_snapshot_id: Mapped[UUID] = mapped_column(ForeignKey("price_snapshot.id"))
    description_snapshot_id: Mapped[UUID] = mapped_column(
        ForeignKey("product_description_snapshot.id")
    )
    facts: Mapped[dict[str, Any]] = mapped_column(JSONB)
