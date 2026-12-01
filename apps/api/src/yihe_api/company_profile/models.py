"""Company profile change history, separate from the company identity."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from yihe_api.db.models import AuditMixin, Base, CompanyScopeMixin, IdentityMixin


class CompanyProfileChange(IdentityMixin, CompanyScopeMixin, AuditMixin, Base):
    __tablename__ = "company_profile_change"
    __table_args__ = (
        CheckConstraint(
            "status IN ('SUBMITTED', 'APPROVED', 'REJECTED', 'APPLIED', 'STALE')",
            name="status",
        ),
        CheckConstraint("base_version_no > 0 AND version_no > 0", name="positive_versions"),
    )

    before_snapshot: Mapped[dict[str, str | None]] = mapped_column(JSONB)
    proposed_snapshot: Mapped[dict[str, str | None]] = mapped_column(JSONB)
    payload_hash: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(12), server_default="SUBMITTED")
    base_version_no: Mapped[int]
    approved_by: Mapped[UUID | None]
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rejected_by: Mapped[UUID | None]
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rejection_reason: Mapped[str | None] = mapped_column(String(500))
