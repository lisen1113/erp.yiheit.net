"""Build and read frozen bank data inside a document's database transaction."""

from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from yihe_api.audit.service import Category, Source, audit_change
from yihe_api.bank_accounts.models import BankAccountSnapshot, CompanyBankAccount
from yihe_api.bank_accounts.security import active_key_version, encrypt_number, reveal_number
from yihe_api.bank_accounts.service import ReceiptBusinessDisplay, lock_company_bank_account
from yihe_api.errors import ApiError, ErrorCode


def assert_bank_account_available_for_new_document(
    db: Session,
    company_id: UUID,
    account_id: UUID,
    *,
    currency_code: str,
    purpose: Literal["receipt"],
) -> CompanyBankAccount:
    account = lock_company_bank_account(db, company_id, account_id)
    if not account.is_active:
        raise ApiError(ErrorCode.BANK_ACCOUNT_INACTIVE)
    if purpose != "receipt" or currency_code != "CNY" or account.currency_code != currency_code:
        raise ApiError(ErrorCode.VALIDATION_ERROR)
    return account


def capture_bank_account_snapshot(
    db: Session,
    company_id: UUID,
    account_id: UUID,
    *,
    currency_code: str = "CNY",
    purpose: Literal["receipt"] = "receipt",
) -> BankAccountSnapshot:
    account = assert_bank_account_available_for_new_document(
        db,
        company_id,
        account_id,
        currency_code=currency_code,
        purpose=purpose,
    )
    id = uuid4()
    version = active_key_version()
    number = reveal_number(
        account.account_no_encrypted, company_id, account.id, account.encryption_key_version
    )
    snapshot = BankAccountSnapshot(
        id=id,
        company_id=company_id,
        source_bank_account_id=account.id,
        account_name=account.account_name,
        bank_name=account.bank_name,
        bank_branch=account.bank_branch,
        account_no_encrypted=encrypt_number(number, company_id, id, version),
        account_no_last4=account.account_no_last4,
        encryption_key_version=version,
        currency_code=currency_code,
        source_version_no=account.version_no,
    )
    db.add(snapshot)
    db.flush()
    return snapshot


def render_bank_account_snapshot(
    db: Session, company_id: UUID, snapshot_id: UUID
) -> ReceiptBusinessDisplay:
    snapshot = db.scalar(
        select(BankAccountSnapshot).where(
            BankAccountSnapshot.company_id == company_id,
            BankAccountSnapshot.id == snapshot_id,
        )
    )
    if snapshot is None:
        raise ApiError(ErrorCode.NOT_FOUND)
    number = reveal_number(
        snapshot.account_no_encrypted, company_id, snapshot.id, snapshot.encryption_key_version
    )
    audit_change(
        db,
        company_id=company_id,
        category=Category.MASTER_DATA,
        source=Source.SYSTEM,
        entity_id=snapshot.source_bank_account_id,
        entity_type="company_bank_account",
        action="document.bank_snapshot_render",
        metadata={"related_id": snapshot.id},
    )
    return ReceiptBusinessDisplay(
        account_name=snapshot.account_name,
        bank_name=snapshot.bank_name,
        bank_branch=snapshot.bank_branch,
        account_no=number,
    )
