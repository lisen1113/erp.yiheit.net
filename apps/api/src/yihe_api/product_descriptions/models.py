"""Published category description templates and historical SKU descriptions."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from yihe_api.db.models import AuditMixin, Base, CompanyScopeMixin, IdentityMixin
from yihe_api.products.models import reference


class DescriptionTemplate(IdentityMixin, CompanyScopeMixin, AuditMixin, Base):
    __tablename__ = "product_description_template"
    __table_args__ = (
        UniqueConstraint("company_id", "id"),
        UniqueConstraint("company_id", "category_id", "revision"),
        reference("category_id", "product_category"),
        CheckConstraint("revision > 0 AND version_no > 0", name="positive_versions"),
    )

    category_id: Mapped[UUID] = mapped_column(index=True)
    revision: Mapped[int]
    variants: Mapped[dict[str, list[dict[str, str | bool]]]] = mapped_column(JSONB)
    cpu_attribute: Mapped[str | None] = mapped_column(String(64))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    published_by: Mapped[UUID | None]


class DescriptionSnapshot(IdentityMixin, CompanyScopeMixin, Base):
    __tablename__ = "product_description_snapshot"
    __table_args__ = (
        reference("sku_id", "product_sku"),
        reference("template_id", "product_description_template"),
        CheckConstraint("language IN ('zh', 'en')", name="language"),
        CheckConstraint("kind IN ('short', 'detailed')", name="kind"),
        CheckConstraint("template_revision > 0", name="template_revision"),
    )

    sku_id: Mapped[UUID] = mapped_column(index=True)
    template_id: Mapped[UUID]
    template_revision: Mapped[int]
    manufacturer_part_no: Mapped[str | None] = mapped_column(String(128))
    language: Mapped[str] = mapped_column(String(2))
    kind: Mapped[str] = mapped_column(String(8))
    description: Mapped[str] = mapped_column(Text)
    input_sha256: Mapped[str] = mapped_column(String(64))
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
