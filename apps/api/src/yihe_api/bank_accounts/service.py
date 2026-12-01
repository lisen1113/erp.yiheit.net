"""Transaction locks and eligibility checks for future cash posting integrations."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from yihe_api.bank_accounts.models import CompanyBankAccount
from yihe_api.bank_accounts.security import reveal_number
from yihe_api.errors import ApiError, ErrorCode


class CashDependency(StrEnum):
    RECEIPT = "receipt"
    PAYMENT = "payment"
    BANK_TRANSACTION = "bank_transaction"
    OPENING_POSTING = "opening_posting"
    ADJUSTMENT = "adjustment"
    RECONCILIATION = "reconciliation"
    OPEN_ALLOCATION = "open_allocation"
    OPEN_BANK_IMPORT = "open_bank_import"


PERSISTED_FACTS = frozenset(CashDependency) - {
    CashDependency.OPEN_ALLOCATION,
    CashDependency.OPEN_BANK_IMPORT,
}
CashFactProvider = Callable[[Session, UUID, UUID], frozenset[CashDependency]]
CASH_FACT_PROVIDERS: tuple[CashFactProvider, ...] = ()


def lock_company_bank_account(
    db: Session, company_id: UUID, account_id: UUID
) -> CompanyBankAccount:
    row = db.scalar(
        select(CompanyBankAccount)
        .where(
            CompanyBankAccount.company_id == company_id,
            CompanyBankAccount.id == account_id,
            CompanyBankAccount.is_deleted.is_(False),
        )
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise ApiError(ErrorCode.NOT_FOUND)
    return row


def has_persisted_cash_transactions(db: Session, company_id: UUID, account_id: UUID) -> bool:
    return any(
        provider(db, company_id, account_id) & PERSISTED_FACTS for provider in CASH_FACT_PROVIDERS
    )


def assert_bank_account_can_disable(db: Session, company_id: UUID, account_id: UUID) -> None:
    account = lock_company_bank_account(db, company_id, account_id)
    if (
        account.is_default_receipt
        or account.is_default_payment
        or any(provider(db, company_id, account_id) for provider in CASH_FACT_PROVIDERS)
    ):
        raise ApiError(ErrorCode.BANK_ACCOUNT_DISABLE_BLOCKED)


@dataclass(frozen=True)
class ReceiptBusinessDisplay:
    account_name: str
    bank_name: str
    bank_branch: str | None
    account_no: str


def default_receipt_business_display(
    db: Session, company_id: UUID
) -> tuple[UUID, ReceiptBusinessDisplay] | None:
    """Project only the current active default receipt account for company profile readers."""
    row = db.scalar(
        select(CompanyBankAccount).where(
            CompanyBankAccount.company_id == company_id,
            CompanyBankAccount.is_default_receipt.is_(True),
            CompanyBankAccount.is_active.is_(True),
            CompanyBankAccount.is_deleted.is_(False),
        )
    )
    if row is None:
        return None
    return row.id, ReceiptBusinessDisplay(
        account_name=row.account_name,
        bank_name=row.bank_name,
        bank_branch=row.bank_branch,
        account_no=reveal_number(
            row.account_no_encrypted, company_id, row.id, row.encryption_key_version
        ),
    )
