"""Company funding account master data and protected change requests."""

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    String,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from yihe_api.db.models import (
    AMOUNT,
    AuditMixin,
    Base,
    CompanyScopeMixin,
    IdentityMixin,
    SoftDeleteMixin,
)


class CompanyBankAccount(IdentityMixin, CompanyScopeMixin, AuditMixin, SoftDeleteMixin, Base):
    __tablename__ = "company_bank_account"
    __table_args__ = (
        UniqueConstraint("company_id", "id"),
        UniqueConstraint("company_id", "account_code"),
        UniqueConstraint("company_id", "account_no_fingerprint"),
        CheckConstraint("currency_code = 'CNY'", name="currency_cny"),
        CheckConstraint("account_type IN ('BASIC', 'GENERAL', 'OTHER')", name="account_type"),
        CheckConstraint("NOT is_active OR opening_balance_date IS NOT NULL", name="active_opening"),
        CheckConstraint(
            "NOT (is_default_receipt OR is_default_payment) OR (is_active AND NOT is_deleted)",
            name="active_default",
        ),
        Index(
            "uq_company_bank_account_default_receipt",
            "company_id",
            unique=True,
            postgresql_where=text("is_default_receipt"),
        ),
        Index(
            "uq_company_bank_account_default_payment",
            "company_id",
            unique=True,
            postgresql_where=text("is_default_payment"),
        ),
    )

    account_code: Mapped[str] = mapped_column(String(32))
    account_name: Mapped[str] = mapped_column(String(200))
    bank_name: Mapped[str] = mapped_column(String(200))
    bank_branch: Mapped[str | None] = mapped_column(String(200))
    account_no_encrypted: Mapped[bytes] = mapped_column(LargeBinary)
    account_no_last4: Mapped[str] = mapped_column(String(4))
    account_no_fingerprint: Mapped[str] = mapped_column(String(64))
    encryption_key_version: Mapped[str] = mapped_column(String(16))
    currency_code: Mapped[str] = mapped_column(String(3), server_default="CNY")
    account_type: Mapped[str] = mapped_column(String(10))
    opening_balance: Mapped[Decimal] = mapped_column(AMOUNT, server_default=text("0"))
    opening_balance_date: Mapped[date | None]
    is_default_receipt: Mapped[bool] = mapped_column(Boolean, server_default=false())
    is_default_payment: Mapped[bool] = mapped_column(Boolean, server_default=false())
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=false())
    is_synthetic: Mapped[bool] = mapped_column(Boolean, server_default=false())
    description: Mapped[str | None] = mapped_column(String(500))


class BankAccountChangeRequest(IdentityMixin, CompanyScopeMixin, AuditMixin, Base):
    __tablename__ = "bank_account_change_request"
    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "bank_account_id"],
            ["company_bank_account.company_id", "company_bank_account.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint("request_type IN ('NUMBER', 'OPENING')", name="request_type"),
        CheckConstraint("status IN ('PENDING', 'APPROVED', 'REJECTED')", name="status"),
        CheckConstraint(
            "(request_type = 'NUMBER' AND account_no_encrypted IS NOT NULL "
            "AND account_no_last4 IS NOT NULL "
            "AND account_no_fingerprint IS NOT NULL AND encryption_key_version IS NOT NULL "
            "AND amount IS NULL AND as_of_date IS NULL) "
            "OR (request_type = 'OPENING' AND account_no_encrypted IS NULL "
            "AND account_no_last4 IS NULL AND account_no_fingerprint IS NULL "
            "AND encryption_key_version IS NULL AND amount IS NOT NULL "
            "AND amount <> 0 AND as_of_date IS NOT NULL)",
            name="request_payload",
        ),
    )

    bank_account_id: Mapped[UUID] = mapped_column(index=True)
    request_type: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(10), server_default="PENDING")
    account_version: Mapped[int]
    account_no_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary)
    account_no_last4: Mapped[str | None] = mapped_column(String(4))
    account_no_fingerprint: Mapped[str | None] = mapped_column(String(64))
    encryption_key_version: Mapped[str | None] = mapped_column(String(16))
    amount: Mapped[Decimal | None] = mapped_column(AMOUNT)
    as_of_date: Mapped[date | None]
    payload_hash: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str] = mapped_column(String(500))
    approved_by: Mapped[UUID | None]
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rejected_by: Mapped[UUID | None]
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rejection_reason: Mapped[str | None] = mapped_column(String(500))


class BankAccountSnapshot(IdentityMixin, CompanyScopeMixin, Base):
    """Encrypted immutable business values for future document integrations."""

    __tablename__ = "bank_account_snapshot"
    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "source_bank_account_id"],
            ["company_bank_account.company_id", "company_bank_account.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint("currency_code = 'CNY'", name="currency_cny"),
        CheckConstraint("source_version_no > 0", name="positive_source_version"),
    )

    source_bank_account_id: Mapped[UUID] = mapped_column(index=True)
    account_name: Mapped[str] = mapped_column(String(200))
    bank_name: Mapped[str] = mapped_column(String(200))
    bank_branch: Mapped[str | None] = mapped_column(String(200))
    account_no_encrypted: Mapped[bytes] = mapped_column(LargeBinary)
    account_no_last4: Mapped[str] = mapped_column(String(4))
    encryption_key_version: Mapped[str] = mapped_column(String(16), index=True)
    currency_code: Mapped[str] = mapped_column(String(3))
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()")
    )
    source_version_no: Mapped[int]
