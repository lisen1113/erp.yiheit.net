"""Fixed development/test company bank accounts."""

import os
from collections.abc import Callable
from datetime import date
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from yihe_api.bank_accounts.models import BankAccountChangeRequest, CompanyBankAccount
from yihe_api.bank_accounts.security import protect_number

ACCOUNTS = (("BANK-TEST-A", "TEST-ACCOUNT-0001"), ("BANK-TEST-B", "TEST-ACCOUNT-0002"))
KEY_NAMES = ("ERP_BANK_ACCOUNT_ENCRYPTION_KEY_V1", "ERP_BANK_ACCOUNT_FINGERPRINT_KEY")


def seed_bank_accounts(
    db: Session, company: UUID, actor: UUID, seed_id: Callable[[str, str], UUID]
) -> int:
    configured = [name in os.environ for name in KEY_NAMES]
    if not any(configured):
        return 0
    for index, (code, number) in enumerate(ACCOUNTS):
        id = seed_id("company_bank_account", code)
        existing = db.get(CompanyBankAccount, id)
        if existing is not None:
            if (
                existing.company_id != company
                or not existing.is_synthetic
                or existing.created_by != actor
            ):
                raise ValueError("Fixed company bank account ID is not owned by seed")
            continue
        value = protect_number(number, company, id)
        db.add(
            CompanyBankAccount(
                id=id,
                company_id=company,
                created_by=actor,
                updated_by=actor,
                account_code=code,
                account_name=f"合成结算测试账户{index + 1}",
                bank_name="合成测试银行",
                account_type="GENERAL",
                account_no_encrypted=value.encrypted,
                account_no_last4=value.last4,
                account_no_fingerprint=value.fingerprint,
                encryption_key_version=value.key_version,
                opening_balance_date=date(2026, 1, 1),
                is_active=True,
                is_synthetic=True,
                is_default_receipt=index == 0,
                is_default_payment=index == 1,
            )
        )
    return len(ACCOUNTS)


def reset_bank_accounts(
    db: Session, company: UUID, actor: UUID, seed_id: Callable[[str, str], UUID]
) -> None:
    ids = {seed_id("company_bank_account", code) for code, _ in ACCOUNTS}
    records = db.scalars(select(CompanyBankAccount).where(CompanyBankAccount.company_id == company))
    for row in records:
        if (
            row.id not in ids
            or not row.is_synthetic
            or row.created_by != actor
            or row.version_no != 1
        ):
            raise ValueError("Reset cannot remove non-seed or edited company bank accounts")
        if db.scalar(
            select(BankAccountChangeRequest.id)
            .where(BankAccountChangeRequest.bank_account_id == row.id)
            .limit(1)
        ):
            raise ValueError("Reset cannot remove company bank accounts with change requests")
        db.delete(row)
    db.flush()
