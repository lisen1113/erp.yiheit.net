"""Company-scoped SKU merge evidence and searchable historical aliases."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKeyConstraint, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from yihe_api.db.models import AuditMixin, Base, CompanyScopeMixin, IdentityMixin
from yihe_api.products.models import reference


class ProductAlias(IdentityMixin, CompanyScopeMixin, Base):
    __tablename__ = "product_alias"
    __table_args__ = (
        reference("sku_id", "product_sku"),
        UniqueConstraint("company_id", "sku_id", "alias_type", "normalized_text"),
    )

    sku_id: Mapped[UUID]
    alias_type: Mapped[str] = mapped_column(String(16))
    alias_text: Mapped[str] = mapped_column(String(255))
    normalized_text: Mapped[str] = mapped_column(String(255), index=True)
    source: Mapped[str] = mapped_column(String(32))


class ProductMergeRecord(IdentityMixin, CompanyScopeMixin, AuditMixin, Base):
    __tablename__ = "product_merge_record"
    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "source_sku_id"],
            ["product_sku.company_id", "product_sku.id"],
            name="fk_product_merge_record_source_sku",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["company_id", "target_sku_id"],
            ["product_sku.company_id", "product_sku.id"],
            name="fk_product_merge_record_target_sku",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("company_id", "preview_id"),
        CheckConstraint("source_sku_id <> target_sku_id", name="distinct_skus"),
        CheckConstraint("status IN ('SUBMITTED','APPROVED','REJECTED','COMMITTED')", name="status"),
        CheckConstraint("approved_by IS DISTINCT FROM created_by", name="separate_approver"),
        CheckConstraint("(status = 'COMMITTED') = (merged_at IS NOT NULL)", name="commit_pair"),
        CheckConstraint(
            "(status IN ('APPROVED','COMMITTED')) = (approved_by IS NOT NULL)",
            name="approval_pair",
        ),
    )

    source_sku_id: Mapped[UUID] = mapped_column(index=True)
    target_sku_id: Mapped[UUID] = mapped_column(index=True)
    preview_id: Mapped[UUID]
    reason: Mapped[str] = mapped_column(String(500))
    rejection_reason: Mapped[str | None] = mapped_column(String(500))
    impact_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    impact_sha256: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))
    approved_by: Mapped[UUID | None]
    merged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
