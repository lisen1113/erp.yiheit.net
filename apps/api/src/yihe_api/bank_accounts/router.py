"""Company bank account API. Clear account numbers are returned only by explicit reveal."""

from datetime import UTC, date, datetime
from decimal import Decimal
from hashlib import sha256
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import Select, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from yihe_api.audit.service import Actor, Category, audit_change
from yihe_api.auth.router import DB
from yihe_api.bank_accounts.detection import detect_bulk_full_view
from yihe_api.bank_accounts.models import BankAccountChangeRequest, CompanyBankAccount
from yihe_api.bank_accounts.security import protect_number, reveal_number
from yihe_api.bank_accounts.service import (
    assert_bank_account_can_disable,
    has_persisted_cash_transactions,
    lock_company_bank_account,
)
from yihe_api.db.models import Company
from yihe_api.errors import ApiError, ErrorCode
from yihe_api.idempotency.service import FinalFailure, Operation, Success
from yihe_api.master_data.router import Idempotency, dispatch
from yihe_api.product_categories.imports import actor_for
from yihe_api.rbac.policy import BANK_FULL, BANK_MASKED, assert_separation_of_duties
from yihe_api.rbac.router import Current

PATH = "/api/v1/company-bank-accounts"
ENTITY = "company_bank_account"
router = APIRouter(prefix="/company-bank-accounts", tags=["company-bank-accounts"])
Name = Annotated[str, Field(min_length=1, max_length=200, pattern=r"\S")]
Reason = Annotated[str, Field(min_length=1, max_length=500, pattern=r"\S")]
Kind = Literal["BASIC", "GENERAL", "OTHER"]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class AccountCreate(Input):
    account_code: Annotated[str, Field(min_length=1, max_length=32, pattern=r"\S")]
    account_name: Name
    bank_name: Name
    bank_branch: Name | None = None
    bank_account_no: SecretStr
    description: Annotated[str, Field(max_length=500)] | None = None
    currency_code: Literal["CNY"] = "CNY"
    account_type: Kind


class Version(Input):
    version_no: Annotated[int, Field(ge=1)]


class AccountPatch(Version):
    account_name: Name | None = None
    bank_name: Name | None = None
    bank_branch: Name | None = None
    description: Annotated[str, Field(max_length=500)] | None = None


class Enable(Version):
    confirm_zero_as_of: date | None = None


class NumberRequest(Version):
    bank_account_no: SecretStr
    reason: Reason


class OpeningRequest(Version):
    amount: Annotated[str, Field(pattern=r"^-?[0-9]{1,16}(\.[0-9]{1,2})?$")]
    as_of_date: date
    reason: Reason


class Reject(Version):
    reason: Reason


class AccountOption(BaseModel):
    id: UUID
    display_name: str
    bank_name: str
    masked_account_no: str
    currency_code: str


class AccountView(AccountOption):
    account_code: str
    account_name: str
    account_type: str
    bank_branch: str | None
    description: str | None
    opening_balance: Decimal
    opening_balance_date: date | None
    is_default_receipt: bool
    is_default_payment: bool
    is_active: bool
    version_no: int


class ChangeView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    request_type: str
    status: str
    account_version: int
    created_by: UUID
    created_at: datetime
    approved_by: UUID | None
    approved_at: datetime | None
    rejected_by: UUID | None
    rejected_at: datetime | None
    amount: Decimal | None
    as_of_date: date | None
    version_no: int


class FullNumber(BaseModel):
    bank_account_no: str


def option(row: CompanyBankAccount) -> AccountOption:
    return AccountOption(
        id=row.id,
        display_name=row.account_name,
        bank_name=row.bank_name,
        masked_account_no="****" + row.account_no_last4,
        currency_code=row.currency_code,
    )


def view(row: CompanyBankAccount) -> AccountView:
    fields = AccountView.model_fields.keys() - AccountOption.model_fields.keys()
    return AccountView(**option(row).model_dump(), **{key: getattr(row, key) for key in fields})


def scoped(company: UUID) -> Select[CompanyBankAccount]:
    return select(CompanyBankAccount).where(
        CompanyBankAccount.company_id == company, CompanyBankAccount.is_deleted.is_(False)
    )


def version(row: CompanyBankAccount | BankAccountChangeRequest, expected: int) -> None:
    if row.version_no != expected:
        raise FinalFailure(ErrorCode.VERSION_CONFLICT)


def bump(row: CompanyBankAccount | BankAccountChangeRequest, actor: Actor) -> None:
    row.version_no += 1
    row.updated_by = actor.user_id


def audit(
    db: Session,
    request: Request,
    actor: Actor,
    row: CompanyBankAccount,
    action: str,
    *,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
) -> None:
    audit_change(
        db,
        request=request,
        actor=actor,
        company_id=actor.company_id,
        category=Category.MASTER_DATA,
        entity_type=ENTITY,
        entity_id=row.id,
        action=f"{ENTITY}.{action}",
        before=before,
        after=after,
        reason="administrative",
    )


def flush_account(db: Session) -> None:
    try:
        db.flush()
    except IntegrityError as exc:
        constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", "")
        if constraint in {
            "uq_company_bank_account_company_id_account_code",
            "uq_company_bank_account_company_id_account_no_fingerprint",
            "uq_company_bank_account_default_receipt",
            "uq_company_bank_account_default_payment",
        }:
            raise FinalFailure(ErrorCode.COMPANY_BANK_ACCOUNT_CONFLICT) from None
        raise


@router.get("", operation_id="listCompanyBankAccounts")
def list_accounts(
    db: DB,
    principal: Current,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[AccountView]:
    principal.require(BANK_MASKED)
    rows = db.scalars(
        scoped(principal.user.company_id)
        .order_by(CompanyBankAccount.account_code)
        .offset(offset)
        .limit(limit)
    )
    return [view(row) for row in rows]


@router.get("/options", operation_id="companyBankAccountOptions")
def options(
    db: DB, principal: Current, purpose: Literal["receipt", "payment"]
) -> list[AccountOption]:
    principal.require(BANK_MASKED)
    default = (
        CompanyBankAccount.is_default_receipt
        if purpose == "receipt"
        else CompanyBankAccount.is_default_payment
    )
    rows = db.scalars(
        scoped(principal.user.company_id)
        .where(CompanyBankAccount.is_active)
        .order_by(default.desc(), CompanyBankAccount.account_code)
    )
    return [option(row) for row in rows]


def find(db: Session, principal: Current, id: UUID) -> CompanyBankAccount:
    row = db.scalar(scoped(principal.user.company_id).where(CompanyBankAccount.id == id))
    if row is None:
        raise ApiError(ErrorCode.NOT_FOUND)
    return row


@router.get("/{id}", operation_id="getCompanyBankAccount")
def detail(id: UUID, db: DB, principal: Current) -> AccountView:
    principal.require(BANK_MASKED)
    return view(find(db, principal, id))


@router.get("/{id}/full-account-number", operation_id="revealCompanyBankAccount")
def reveal(
    id: UUID, db: DB, principal: Current, request: Request, response: Response
) -> FullNumber:
    principal.require(BANK_FULL)
    row = find(db, principal, id)
    number = reveal_number(row.account_no_encrypted, row.company_id, id, row.encryption_key_version)
    actor = actor_for(request)
    audit(db, request, actor, row, "full_account_number_viewed")
    detect_bulk_full_view(db, actor)
    db.commit()
    response.headers["Cache-Control"] = "no-store, private"
    return FullNumber(bank_account_no=number)


@router.post("", status_code=201, operation_id="createCompanyBankAccount")
def create(
    payload: AccountCreate, db: DB, principal: Current, request: Request, key: Idempotency
) -> Response:
    principal.require("bank_account.create", company=True)
    account_id = uuid4()
    try:
        protected = protect_number(
            payload.bank_account_no.get_secret_value(), principal.user.company_id, account_id
        )
    except ValueError:
        raise ApiError(ErrorCode.VALIDATION_ERROR) from None
    fields = payload.model_dump(exclude={"bank_account_no"})

    def work(tx: Session, actor: Actor) -> Success:
        row = CompanyBankAccount(
            id=account_id,
            company_id=actor.company_id,
            created_by=actor.user_id,
            updated_by=actor.user_id,
            account_no_encrypted=protected.encrypted,
            account_no_last4=protected.last4,
            account_no_fingerprint=protected.fingerprint,
            encryption_key_version=protected.key_version,
            **fields,
        )
        tx.add(row)
        flush_account(tx)
        audit(tx, request, actor, row, "created", after={"last4": protected.last4})
        return Success(ENTITY, row.id, status_code=201)

    return dispatch(
        db,
        request,
        Operation(f"{ENTITY}.create", ENTITY, None, PATH),
        fields | {"number_fingerprint": protected.fingerprint},
        work,
    )


@router.patch("/{id}", operation_id="updateCompanyBankAccount")
def patch(
    id: UUID, payload: AccountPatch, db: DB, principal: Current, request: Request, key: Idempotency
) -> Response:
    principal.require("bank_account.edit", company=True)

    def work(tx: Session, actor: Actor) -> Success:
        row = lock_company_bank_account(tx, actor.company_id, id)
        version(row, payload.version_no)
        values = payload.model_dump(exclude_unset=True, exclude={"version_no"})
        if any(values.get(field, "") is None for field in ("account_name", "bank_name")):
            raise FinalFailure(ErrorCode.VALIDATION_ERROR)

        for field, value in values.items():
            setattr(row, field, value)
        bump(row, actor)
        audit(tx, request, actor, row, "updated", after={"bank_account_changed": bool(values)})
        return Success(ENTITY, id)

    return dispatch(
        db,
        request,
        Operation(f"{ENTITY}.edit", ENTITY, id, f"{PATH}/{{id}}"),
        payload.model_dump(mode="json", exclude_unset=True),
        work,
    )


@router.post("/{id}/enable", operation_id="enableCompanyBankAccount")
@router.post("/{id}/disable", operation_id="disableCompanyBankAccount")
def lifecycle(
    id: UUID, payload: Enable, db: DB, principal: Current, request: Request, key: Idempotency
) -> Response:
    action = request.url.path.rsplit("/", 1)[-1]
    principal.require(f"bank_account.{action}", company=True)

    def work(tx: Session, actor: Actor) -> Success:
        row = lock_company_bank_account(tx, actor.company_id, id)
        version(row, payload.version_no)
        before = row.is_active
        if action == "disable":
            assert_bank_account_can_disable(tx, actor.company_id, id)
        elif row.opening_balance_date is None:
            pending_opening = tx.scalar(
                select(BankAccountChangeRequest.id)
                .where(
                    BankAccountChangeRequest.company_id == actor.company_id,
                    BankAccountChangeRequest.bank_account_id == id,
                    BankAccountChangeRequest.request_type == "OPENING",
                    BankAccountChangeRequest.status == "PENDING",
                )
                .limit(1)
            )
            if pending_opening:
                raise FinalFailure(ErrorCode.BANK_ACCOUNT_OPENING_LOCKED)
            if (
                row.opening_balance != 0
                or payload.confirm_zero_as_of is None
                or payload.confirm_zero_as_of > date.today()
                or has_persisted_cash_transactions(tx, actor.company_id, id)
            ):
                raise FinalFailure(ErrorCode.BANK_ACCOUNT_OPENING_LOCKED)
            row.opening_balance_date = payload.confirm_zero_as_of
        row.is_active = action == "enable"
        bump(row, actor)
        audit(
            tx,
            request,
            actor,
            row,
            "enabled" if row.is_active else "disabled",
            before={"is_active": before},
            after={
                "is_active": row.is_active,
                "opening_balance_date": str(row.opening_balance_date)
                if row.opening_balance_date
                else "",
            },
        )
        return Success(ENTITY, id)

    return dispatch(
        db,
        request,
        Operation(f"{ENTITY}.{action}", ENTITY, id, f"{PATH}/{{id}}/{action}"),
        payload.model_dump(mode="json"),
        work,
    )


@router.post("/{id}/set-default-receipt", operation_id="setDefaultReceiptBankAccount")
@router.post("/{id}/set-default-payment", operation_id="setDefaultPaymentBankAccount")
def set_default(
    id: UUID, payload: Version, db: DB, principal: Current, request: Request, key: Idempotency
) -> Response:
    principal.require("bank_account.default.set", company=True)
    purpose = request.url.path.rsplit("-", 1)[-1]
    field = (
        CompanyBankAccount.is_default_receipt
        if purpose == "receipt"
        else CompanyBankAccount.is_default_payment
    )

    def work(tx: Session, actor: Actor) -> Success:
        tx.scalar(
            select(Company.id).where(Company.id == actor.company_id).with_for_update(key_share=True)
        )
        row = lock_company_bank_account(tx, actor.company_id, id)
        version(row, payload.version_no)
        if not row.is_active:
            raise FinalFailure(ErrorCode.BANK_ACCOUNT_INACTIVE)
        previous = tx.scalar(
            select(CompanyBankAccount.id).where(
                CompanyBankAccount.company_id == actor.company_id, field
            )
        )
        tx.execute(
            update(CompanyBankAccount)
            .where(
                CompanyBankAccount.company_id == actor.company_id,
                CompanyBankAccount.id != id,
                field,
            )
            .values(
                {
                    field.key: False,
                    "version_no": CompanyBankAccount.version_no + 1,
                    "updated_by": actor.user_id,
                }
            )
        )
        setattr(row, field.key, True)
        bump(row, actor)
        flush_account(tx)
        audit(
            tx,
            request,
            actor,
            row,
            f"default_{purpose}_changed",
            before={"account_id": previous} if previous else None,
            after={"account_id": id},
        )
        return Success(ENTITY, id)

    return dispatch(
        db,
        request,
        Operation(
            f"{ENTITY}.default_{purpose}", ENTITY, id, f"{PATH}/{{id}}/set-default-{purpose}"
        ),
        payload.model_dump(mode="json"),
        work,
    )


@router.get("/{id}/change-requests", operation_id="listCompanyBankAccountChanges")
def list_changes(id: UUID, db: DB, principal: Current) -> list[ChangeView]:
    principal.require(BANK_MASKED)
    row = find(db, principal, id)
    records = db.scalars(
        select(BankAccountChangeRequest)
        .where(
            BankAccountChangeRequest.company_id == row.company_id,
            BankAccountChangeRequest.bank_account_id == id,
        )
        .order_by(BankAccountChangeRequest.created_at.desc())
        .limit(100)
    )
    return [ChangeView.model_validate(record) for record in records]


def guard_change(db: Session, row: CompanyBankAccount, kind: str) -> None:
    persisted = has_persisted_cash_transactions(db, row.company_id, row.id)
    if kind == "NUMBER" and persisted:
        raise FinalFailure(ErrorCode.BANK_ACCOUNT_NUMBER_LOCKED)
    if kind == "OPENING" and (persisted or row.is_active or row.opening_balance_date is not None):
        raise FinalFailure(ErrorCode.BANK_ACCOUNT_OPENING_LOCKED)


@router.post(
    "/{id}/request-number-change", status_code=201, operation_id="requestBankAccountNumberChange"
)
@router.post(
    "/{id}/request-opening-balance", status_code=201, operation_id="requestBankAccountOpening"
)
def request_change(
    id: UUID,
    payload: NumberRequest | OpeningRequest,
    db: DB,
    principal: Current,
    request: Request,
    key: Idempotency,
) -> Response:
    number_action = request.url.path.endswith("/request-number-change")
    if number_action != isinstance(payload, NumberRequest):
        raise ApiError(ErrorCode.VALIDATION_ERROR)
    kind = "NUMBER" if number_action else "OPENING"
    principal.require(
        "bank_account.change.request" if number_action else "bank_account.opening_balance.set",
        company=True,
    )
    summary = payload.model_dump(mode="json", exclude={"bank_account_no"})
    fields: dict[str, Any] = {}
    if isinstance(payload, NumberRequest):
        try:
            protected = protect_number(
                payload.bank_account_no.get_secret_value(), principal.user.company_id, id
            )
        except ValueError:
            raise ApiError(ErrorCode.VALIDATION_ERROR) from None
        fields.update(
            account_no_encrypted=protected.encrypted,
            account_no_last4=protected.last4,
            account_no_fingerprint=protected.fingerprint,
            encryption_key_version=protected.key_version,
        )
        summary["number_fingerprint"] = protected.fingerprint
        payload_hash = protected.fingerprint
    else:
        amount = Decimal(payload.amount)
        if not amount or payload.as_of_date > date.today():
            raise ApiError(ErrorCode.VALIDATION_ERROR)
        fields.update(amount=amount, as_of_date=payload.as_of_date)
        payload_hash = sha256(f"{amount:.2f}|{payload.as_of_date.isoformat()}".encode()).hexdigest()

    def work(tx: Session, actor: Actor) -> Success:
        row = lock_company_bank_account(tx, actor.company_id, id)
        version(row, payload.version_no)
        guard_change(tx, row, kind)
        change = BankAccountChangeRequest(
            company_id=actor.company_id,
            bank_account_id=id,
            request_type=kind,
            account_version=row.version_no,
            reason=payload.reason,
            payload_hash=payload_hash,
            created_by=actor.user_id,
            updated_by=actor.user_id,
            **fields,
        )
        tx.add(change)
        tx.flush()
        audit(
            tx,
            request,
            actor,
            row,
            f"{kind.lower()}_requested",
            after={"related_id": change.id},
        )
        return Success("bank_account_change_request", change.id, status_code=201)

    return dispatch(
        db,
        request,
        Operation(
            f"{ENTITY}.request_{kind.lower()}",
            ENTITY,
            id,
            f"{PATH}/{{id}}/{request.url.path.rsplit('/', 1)[-1]}",
        ),
        summary,
        work,
    )


@router.post("/{id}/change-requests/{change_id}/approve", operation_id="approveBankAccountChange")
@router.post("/{id}/change-requests/{change_id}/reject", operation_id="rejectBankAccountChange")
def decide(
    id: UUID,
    change_id: UUID,
    payload: Version | Reject,
    db: DB,
    principal: Current,
    request: Request,
    key: Idempotency,
) -> Response:
    principal.require("bank_account.change.approve", company=True)
    approve = request.url.path.endswith("/approve")
    if not approve and not isinstance(payload, Reject):
        raise ApiError(ErrorCode.VALIDATION_ERROR)
    action = "approve" if approve else "reject"

    def work(tx: Session, actor: Actor) -> Success:
        row = lock_company_bank_account(tx, actor.company_id, id)
        change = tx.scalar(
            select(BankAccountChangeRequest)
            .where(
                BankAccountChangeRequest.id == change_id,
                BankAccountChangeRequest.company_id == actor.company_id,
                BankAccountChangeRequest.bank_account_id == id,
            )
            .with_for_update()
        )
        if change is None:
            raise FinalFailure(ErrorCode.NOT_FOUND)
        version(change, payload.version_no)
        if change.status != "PENDING":
            raise FinalFailure(ErrorCode.VERSION_CONFLICT)
        assert_separation_of_duties(change.created_by, actor.user_id, "bank_account.change.approve")
        now = datetime.now(UTC)
        before: dict[str, Any] = {}
        after: dict[str, Any] = {"related_id": change.id}
        if approve:
            version(row, change.account_version)
            guard_change(tx, row, change.request_type)
            if change.request_type == "NUMBER":
                assert change.account_no_encrypted is not None
                assert change.account_no_last4 is not None
                assert change.account_no_fingerprint is not None
                assert change.encryption_key_version is not None
                before.update(last4=row.account_no_last4, maker_id=change.created_by)
                after["approver_id"] = actor.user_id
                row.account_no_encrypted = change.account_no_encrypted
                row.account_no_last4 = change.account_no_last4
                row.account_no_fingerprint = change.account_no_fingerprint
                row.encryption_key_version = change.encryption_key_version
                after.update(
                    last4=row.account_no_last4, fingerprint_prefix=row.account_no_fingerprint[:12]
                )
                event = "number_changed"
            else:
                assert change.amount is not None
                assert change.as_of_date is not None
                if row.currency_code != "CNY" or change.as_of_date > date.today():
                    raise FinalFailure(ErrorCode.VALIDATION_ERROR)
                before.update(
                    opening_balance=f"{row.opening_balance:.2f}", maker_id=change.created_by
                )
                after["approver_id"] = actor.user_id
                row.opening_balance = change.amount
                row.opening_balance_date = change.as_of_date
                after.update(
                    opening_balance=f"{change.amount:.2f}", as_of_date=str(change.as_of_date)
                )
                event = "opening_balance_set"
            bump(row, actor)
            change.status = "APPROVED"
            change.approved_by = actor.user_id
            change.approved_at = now
        else:
            assert isinstance(payload, Reject)
            change.status = "REJECTED"
            change.rejected_by = actor.user_id
            change.rejected_at = now
            change.rejection_reason = payload.reason
            event = "change_rejected"
        bump(change, actor)
        flush_account(tx)
        audit(tx, request, actor, row, event, before=before, after=after)
        return Success("bank_account_change_request", change_id)

    return dispatch(
        db,
        request,
        Operation(
            f"{ENTITY}.{action}",
            "bank_account_change_request",
            change_id,
            f"{PATH}/{{id}}/change-requests/{{change_id}}/{action}",
        ),
        payload.model_dump(mode="json") | {"bank_account_id": str(id)},
        work,
    )
