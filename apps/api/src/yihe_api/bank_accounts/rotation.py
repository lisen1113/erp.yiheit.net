"""Rotate encrypted bank records one company and one transaction at a time."""

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from yihe_api.bank_accounts.models import (
    BankAccountChangeRequest,
    BankAccountSnapshot,
    CompanyBankAccount,
)
from yihe_api.bank_accounts.security import (
    active_key_version,
    encrypt_number,
    encryption_key,
    reveal_number,
)


@dataclass(frozen=True)
class RotationBatch:
    accounts: tuple[UUID, ...]
    snapshots: tuple[UUID, ...]
    change_requests: tuple[UUID, ...]


def assert_key_version_can_retire(db: Session, version: str) -> None:
    """Run globally after old-version writers have been drained."""
    if version == active_key_version():
        raise ValueError("The active key cannot be retired")
    for model in (CompanyBankAccount, BankAccountSnapshot, BankAccountChangeRequest):
        if db.scalar(select(model.id).where(model.encryption_key_version == version).limit(1)):
            raise ValueError("Encrypted bank records still reference this key version")


def reencrypt_bank_accounts(
    db: Session, company_id: UUID, from_version: str, to_version: str, *, limit: int = 100
) -> RotationBatch:
    """Rewrap at most limit records. The caller owns transaction and audit."""
    if from_version == to_version or to_version != active_key_version() or not 1 <= limit <= 200:
        raise ValueError("Invalid key rotation request")
    encryption_key(from_version)

    def rotate(model: Any, remaining: int) -> tuple[UUID, ...]:
        if not remaining:
            return ()
        rows: Any = db.scalars(
            select(model)
            .where(
                model.company_id == company_id,
                model.encryption_key_version == from_version,
            )
            .order_by(model.id)
            .limit(remaining)
            .with_for_update()
            .execution_options(
                populate_existing=True,
            )
        ).all()
        for row in rows:
            record_id = row.bank_account_id if isinstance(row, BankAccountChangeRequest) else row.id
            number = reveal_number(row.account_no_encrypted, company_id, record_id, from_version)
            row.account_no_encrypted = encrypt_number(number, company_id, record_id, to_version)
            row.encryption_key_version = to_version
        return tuple(row.id for row in rows)

    with db.begin_nested():
        accounts = rotate(CompanyBankAccount, limit)
        snapshots = rotate(BankAccountSnapshot, limit - len(accounts))
        requests = rotate(BankAccountChangeRequest, limit - len(accounts) - len(snapshots))
    return RotationBatch(accounts, snapshots, requests)
