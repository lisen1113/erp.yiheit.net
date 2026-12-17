"""Customer-specific profile, keyed to the existing partner identity."""

from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    false,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from yihe_api.db.models import AuditMixin, Base, CompanyScopeMixin, IdentityMixin, SoftDeleteMixin


class CustomerProfile(IdentityMixin, CompanyScopeMixin, AuditMixin, SoftDeleteMixin, Base):
    __tablename__ = "customer_profile"
    __table_args__ = (
        UniqueConstraint("company_id", "id"),
        UniqueConstraint("company_id", "customer_no"),
        UniqueConstraint("company_id", "business_partner_id"),
        ForeignKeyConstraint(
            ["company_id", "business_partner_id"],
            ["business_partner.company_id", "business_partner.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["company_id", "salesperson_id"],
            ["employee.company_id", "employee.id"],
            ondelete="RESTRICT",
        ),
    )

    is_channel_customer: Mapped[bool] = mapped_column(Boolean, server_default=false())
    business_partner_id: Mapped[UUID]
    customer_no: Mapped[str] = mapped_column(String(32))
    customer_type: Mapped[str] = mapped_column(String(32), server_default="enterprise")
    salesperson_id: Mapped[UUID] = mapped_column(index=True)
    delivery_address: Mapped[str | None] = mapped_column(String(500))
    is_synthetic: Mapped[bool] = mapped_column(Boolean, server_default=false())
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=true())


class CustomerContact(IdentityMixin, CompanyScopeMixin, AuditMixin, Base):
    __tablename__ = "customer_contact"
    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "customer_id"],
            ["customer_profile.company_id", "customer_profile.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint("NOT is_primary OR is_active", name="primary_active"),
        Index(
            "uq_contact_primary",
            "company_id",
            "customer_id",
            unique=True,
            postgresql_where=text("is_primary AND is_active"),
        ),
        UniqueConstraint(
            "company_id", "customer_id", "name_key", "email_key", name="uq_contact_email"
        ),
        UniqueConstraint(
            "company_id", "customer_id", "name_key", "mobile_key", name="uq_contact_mobile"
        ),
    )
    customer_id: Mapped[UUID] = mapped_column(index=True)
    name: Mapped[str] = mapped_column(String(100))
    mobile: Mapped[str | None] = mapped_column(String(32))
    email: Mapped[str | None] = mapped_column(String(200))
    name_key: Mapped[str]
    mobile_key: Mapped[str | None]
    email_key: Mapped[str | None]
    is_primary: Mapped[bool] = mapped_column(Boolean, server_default=false())
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=true())
