"""Company-scoped bank encryption operations and audit history."""

from datetime import datetime
from typing import Annotated
from uuid import UUID, uuid4

from cryptography.exceptions import InvalidTag
from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from yihe_api.audit.models import AuditLog
from yihe_api.audit.service import Category, audit_change
from yihe_api.auth.router import DB
from yihe_api.bank_accounts.models import (
    BankAccountChangeRequest,
    BankAccountSnapshot,
    CompanyBankAccount,
)
from yihe_api.bank_accounts.rotation import reencrypt_bank_accounts
from yihe_api.bank_accounts.security import active_key_version
from yihe_api.bank_accounts.service import lock_company_bank_account
from yihe_api.product_categories.imports import actor_for
from yihe_api.rbac.router import Current

router = APIRouter(prefix="/bank-account-security", tags=["bank-account-security"])
VIEW = "bank_account.key_rotation.view"
EXECUTE = "bank_account.key_rotation.execute"
VersionName = Annotated[str, Field(pattern=r"^v[1-9][0-9]{0,6}$")]


class BankKeyStatus(BaseModel):
    active_version: str
    remaining: dict[str, int]


class BankRotationInput(BaseModel):
    from_version: VersionName
    limit: Annotated[int, Field(ge=1, le=200)] = 100


class BankRotationResult(BaseModel):
    batch_id: UUID
    account_ids: tuple[UUID, ...] = ()
    snapshot_ids: tuple[UUID, ...] = ()
    change_request_ids: tuple[UUID, ...] = ()
    failed: bool = False
    error_code: str | None = None
    remaining: int
    from_version: str
    target_version: str


class BankSecurityHistoryItem(BaseModel):
    action: str
    outcome: str
    actor_user_id: UUID | None
    trace_id: str
    created_at: datetime


class BankAccountSecurityStatus(BaseModel):
    version: str
    active: bool
    last_rotation_at: datetime | None
    history: list[BankSecurityHistoryItem]


def pending(db: Session, company_id: UUID, active: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for model in (CompanyBankAccount, BankAccountSnapshot, BankAccountChangeRequest):
        for version, count in db.execute(
            select(model.encryption_key_version, func.count())
            .where(model.company_id == company_id, model.encryption_key_version != active)
            .group_by(model.encryption_key_version)
        ):
            if version is not None:
                counts[version] = counts.get(version, 0) + count
    return counts


@router.get("/rotation", operation_id="bankKeyRotationStatus")
def status(db: DB, principal: Current) -> BankKeyStatus:
    principal.require(VIEW, company=True)
    active = active_key_version()
    return BankKeyStatus(
        active_version=active, remaining=pending(db, principal.user.company_id, active)
    )


@router.post("/rotation", operation_id="rotateBankAccountKeyBatch")
def rotate(
    payload: BankRotationInput, request: Request, db: DB, principal: Current
) -> BankRotationResult:
    principal.require(EXECUTE, company=True)
    actor = actor_for(request)
    target = active_key_version()
    batch_id = uuid4()

    def log(
        action: str,
        count: int = 0,
        *,
        account_id: UUID | None = None,
        error_code: str | None = None,
    ) -> None:
        audit_change(
            db,
            request=request,
            actor=actor,
            company_id=actor.company_id,
            category=Category.MASTER_DATA,
            entity_id=account_id or batch_id,
            entity_type="company_bank_account" if account_id else "bank_key_rotation",
            action=action,
            metadata={
                "related_id": batch_id,
                "item_count": count,
                "bank_rotation_error_code": error_code,
                "bank_key_source_version": payload.from_version,
                "bank_key_target_version": target,
            },
        )

    log("bank_key_rotation.started")
    try:
        result = reencrypt_bank_accounts(
            db, actor.company_id, payload.from_version, target, limit=payload.limit
        )
    except (ValueError, RuntimeError, InvalidTag):
        error_code = "BANK_KEY_ROTATION_BATCH_FAILED"
        log("bank_key_rotation.failed", error_code=error_code)
        remaining = pending(db, actor.company_id, target).get(payload.from_version, 0)
        db.commit()
        return BankRotationResult(
            batch_id=batch_id,
            failed=True,
            error_code=error_code,
            from_version=payload.from_version,
            target_version=target,
            remaining=remaining,
        )
    remaining = pending(db, actor.company_id, target).get(payload.from_version, 0)
    log(
        "bank_key_rotation.batch_completed",
        len(result.accounts) + len(result.snapshots) + len(result.change_requests),
    )
    for account in result.accounts:
        log("company_bank_account.reencrypted", account_id=account)
    if not remaining:
        log("bank_key_rotation.completed")
    db.commit()
    return BankRotationResult(
        batch_id=batch_id,
        account_ids=result.accounts,
        snapshot_ids=result.snapshots,
        change_request_ids=result.change_requests,
        remaining=remaining,
        from_version=payload.from_version,
        target_version=target,
    )


@router.get("/accounts/{account_id}/history", operation_id="bankAccountSecurityHistory")
def history(
    account_id: UUID, db: DB, principal: Current, limit: Annotated[int, Query(ge=1, le=100)] = 50
) -> BankAccountSecurityStatus:
    principal.require(VIEW, company=True)
    company = principal.user.company_id
    account = lock_company_bank_account(db, company, account_id)
    rows = db.scalars(
        select(AuditLog)
        .where(
            AuditLog.company_id == company,
            AuditLog.entity_id == account_id,
            AuditLog.entity_type == "company_bank_account",
        )
        .order_by(AuditLog.created_at.desc(), AuditLog.id)
        .limit(limit)
    )
    events = [
        BankSecurityHistoryItem(
            action=row.action,
            outcome=row.result,
            actor_user_id=row.actor_user_id,
            trace_id=row.trace_id,
            created_at=row.created_at,
        )
        for row in rows
    ]

    last_rotation_at = db.scalar(
        select(func.max(AuditLog.occurred_at)).where(
            AuditLog.company_id == company,
            AuditLog.entity_id == account_id,
            AuditLog.entity_type == "company_bank_account",
            AuditLog.action == "company_bank_account.reencrypted",
        )
    )
    return BankAccountSecurityStatus(
        version=account.encryption_key_version,
        active=account.encryption_key_version == active_key_version(),
        last_rotation_at=last_rotation_at,
        history=events,
    )
