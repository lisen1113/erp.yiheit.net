"""Read and update company information with optimistic versions and independent approvals."""

import json
from datetime import UTC, datetime
from hashlib import sha256
from typing import Annotated, Any
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import Select, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from yihe_api.audit.service import Actor, Category, audit_change
from yihe_api.auth.router import DB
from yihe_api.bank_accounts.service import default_receipt_business_display
from yihe_api.company_profile.models import CompanyProfileChange
from yihe_api.db.models import Company
from yihe_api.errors import ApiError, ErrorCode
from yihe_api.idempotency.service import FinalFailure, Operation, Success
from yihe_api.master_data.router import Idempotency, dispatch
from yihe_api.master_data.schemas import normalize_tax_no
from yihe_api.product_categories.imports import actor_for
from yihe_api.rbac.policy import assert_separation_of_duties
from yihe_api.rbac.router import Current

router = APIRouter(prefix="/company-profile", tags=["company-profile"])
PATH = "/api/v1/company-profile"
ENTITY = "company_profile_change"
Tax = Annotated[str | None, Field(max_length=32), BeforeValidator(normalize_tax_no)]
Name = Annotated[str, Field(min_length=1, max_length=200)]
ShortName = Annotated[str, Field(min_length=1, max_length=100)]
Address = Annotated[str, Field(min_length=1, max_length=500)]
Reason = Annotated[str, Field(min_length=1, max_length=500)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Version(Input):
    version_no: Annotated[int, Field(ge=1)]


class OrdinaryFields(Input):
    short_name_en: ShortName | None = None
    office_address_cn: Address | None = None
    office_address_en: Address | None = None
    receipt_address: Address | None = None
    shipping_address: Address | None = None
    postal_code: Annotated[str, Field(max_length=12)] | None = None
    telephone: Annotated[str, Field(max_length=50)] | None = None
    website: Annotated[str, Field(max_length=200)] | None = None

    @field_validator("website")
    @classmethod
    def safe_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if any(char.isspace() or not char.isprintable() or char == chr(92) for char in value):
            raise ValueError("Invalid website")
        parsed = urlsplit(value)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise ValueError("Invalid website")
        _ = parsed.port
        return urlunsplit(
            (parsed.scheme, parsed.netloc.lower(), parsed.path, parsed.query, parsed.fragment)
        )


class ProfilePatch(OrdinaryFields, Version):
    pass


class ControlledFields(Input):
    legal_name_cn: Name | None = None
    legal_name_en: Name | None = None
    short_name_cn: ShortName | None = None
    tax_no: Tax = None
    unified_social_credit_code: Tax = None
    registered_address_cn: Address | None = None
    registered_address_en: Address | None = None


class Submit(Version):
    changes: ControlledFields
    reason: Reason


class Reject(Version):
    reason: Reason


class DefaultReceipt(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    account_name: str
    bank_name: str
    bank_branch: str | None
    account_no: str


class ProfileView(BaseModel):
    id: UUID
    code: str
    name: str
    legal_name_cn: str | None
    legal_name_en: str | None
    short_name_cn: str | None
    short_name_en: str | None
    tax_no: str | None
    unified_social_credit_code: str | None
    registered_address_cn: str | None
    registered_address_en: str | None
    office_address_cn: str | None
    office_address_en: str | None
    receipt_address: str | None
    shipping_address: str | None
    postal_code: str | None
    telephone: str | None
    website: str | None
    is_active: bool
    created_at: datetime
    created_by: UUID
    updated_at: datetime
    updated_by: UUID
    version_no: int
    default_bank_account_id: UUID | None
    default_receipt: DefaultReceipt | None


class CompanyProfileChangeView(BaseModel):
    id: UUID
    company_id: UUID
    status: str
    before_snapshot: dict[str, str | None]
    proposed_snapshot: dict[str, str | None]
    reason: str
    requested_by: UUID
    requested_at: datetime
    approved_by: UUID | None
    approved_at: datetime | None
    rejected_by: UUID | None
    rejected_at: datetime | None
    rejection_reason: str | None
    base_version_no: int
    version_no: int


def load_company(db: Session, id: UUID, *, lock: bool = False) -> Company:
    statement = select(Company).where(Company.id == id, Company.is_deleted.is_(False))
    if lock:
        statement = statement.with_for_update(key_share=True).execution_options(
            populate_existing=True
        )
    company = db.scalar(statement)
    if company is None:
        raise ApiError(ErrorCode.NOT_FOUND)
    return company


def version(row: Company | CompanyProfileChange, expected: int) -> None:
    if row.version_no != expected:
        raise FinalFailure(ErrorCode.VERSION_CONFLICT)


def fields_from(row: Company, keys: Any) -> dict[str, str | None]:
    return {field: getattr(row, field) for field in keys}


def digest(
    before: dict[str, str | None], proposed: dict[str, str | None], base: int, reason: str
) -> str:
    return sha256(
        json.dumps(
            [before, proposed, base, reason],
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode()
    ).hexdigest()


def log(
    db: Session,
    request: Request,
    actor: Actor,
    action: str,
    id: UUID,
    *,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    maker: UUID | None = None,
    reason: str | None = None,
) -> None:
    audit_change(
        db,
        request=request,
        actor=actor,
        company_id=actor.company_id,
        category=Category.MASTER_DATA,
        entity_id=id,
        entity_type=action.split(".")[0],
        action=action,
        before=before,
        after=after,
        reason="company_profile_change",
        metadata={
            "maker_id": maker,
            "approver_id": actor.user_id if maker and maker != actor.user_id else None,
            "profile_reason_sha256": sha256(reason.encode()).hexdigest() if reason else None,
        },
    )


def flush(db: Session) -> None:
    try:
        db.flush()
    except IntegrityError as exc:
        name = getattr(getattr(exc.orig, "diag", None), "constraint_name", "")
        if name in {"uq_company_tax_no", "uq_company_unified_social_credit_code"}:
            raise FinalFailure(ErrorCode.COMPANY_PROFILE_TAX_CONFLICT) from None
        raise


def mark_pending_stale(db: Session, request: Request, actor: Actor, company: Company) -> None:
    entries = db.scalars(
        change_query(company.id)
        .where(
            CompanyProfileChange.status == "SUBMITTED",
            CompanyProfileChange.base_version_no < company.version_no,
        )
        .with_for_update()
    )
    for entry in entries:
        entry.status = "STALE"
        entry.version_no += 1
        entry.updated_by = actor.user_id
        log(db, request, actor, "company_profile_change.stale", entry.id)


def change_view(row: CompanyProfileChange, company: Company) -> CompanyProfileChangeView:
    valid = set(ControlledFields.model_fields)
    before = {key: value for key, value in row.before_snapshot.items() if key in valid}
    proposed = {key: value for key, value in row.proposed_snapshot.items() if key in valid}
    stale = row.status == "SUBMITTED" and (
        row.base_version_no != company.version_no
        or digest(row.before_snapshot, row.proposed_snapshot, row.base_version_no, row.reason)
        != row.payload_hash
    )
    return CompanyProfileChangeView(
        id=row.id,
        company_id=row.company_id,
        status="STALE" if stale else row.status,
        before_snapshot=before,
        proposed_snapshot=proposed,
        reason=row.reason,
        requested_by=row.created_by,
        requested_at=row.created_at,
        approved_by=row.approved_by,
        approved_at=row.approved_at,
        rejected_by=row.rejected_by,
        rejected_at=row.rejected_at,
        rejection_reason=row.rejection_reason,
        base_version_no=row.base_version_no,
        version_no=row.version_no,
    )


@router.get("", operation_id="getCompanyProfile")
def detail(db: DB, principal: Current, response: Response, request: Request) -> ProfileView:
    principal.require("company.profile.view", company=True)
    row = load_company(db, principal.user.company_id)
    default = default_receipt_business_display(db, row.id)
    account_id, display = default if default else (None, None)
    if account_id is not None:
        audit_change(
            db,
            request=request,
            actor=actor_for(request),
            company_id=row.id,
            category=Category.MASTER_DATA,
            entity_id=account_id,
            entity_type="company_bank_account",
            action="company_profile.bank_display",
        )
        db.commit()
    response.headers["Cache-Control"] = "no-store, private"
    receipt = DefaultReceipt.model_validate(display) if display else None
    fields = ProfileView.model_fields.keys() - {"default_receipt", "default_bank_account_id"}
    return ProfileView(
        **{field: getattr(row, field) for field in fields},
        default_receipt=receipt,
        default_bank_account_id=account_id,
    )


@router.patch("", operation_id="updateCompanyProfile")
def patch(
    payload: ProfilePatch, db: DB, principal: Current, request: Request, key: Idempotency
) -> Response:
    principal.require("company.profile.edit", company=True)
    id = principal.user.company_id
    values = payload.model_dump(exclude_unset=True, exclude={"version_no"})
    if not values:
        raise ApiError(ErrorCode.VALIDATION_ERROR)

    def work(tx: Session, actor: Actor) -> Success:
        row = load_company(tx, id, lock=True)
        version(row, payload.version_no)
        before = fields_from(row, values)
        for field, value in values.items():
            setattr(row, field, value)
        row.updated_by = actor.user_id
        row.version_no += 1
        flush(tx)
        mark_pending_stale(tx, request, actor, row)
        log(tx, request, actor, "company_profile.updated", id, before=before, after=values)
        return Success("company_profile", id)

    return dispatch(
        db,
        request,
        Operation("company_profile.edit", "company_profile", id, PATH),
        payload.model_dump(mode="json", exclude_unset=True),
        work,
    )


@router.put("/change-requests", status_code=201, operation_id="submitCompanyProfileChange")
def submit(
    payload: Submit, db: DB, principal: Current, request: Request, key: Idempotency
) -> Response:
    principal.require("company.profile.edit", company=True)
    id = principal.user.company_id
    proposed = payload.changes.model_dump(exclude_unset=True)
    if not proposed or any(
        field in proposed and proposed[field] is None
        for field in ("legal_name_cn", "short_name_cn", "tax_no", "registered_address_cn")
    ):
        raise ApiError(ErrorCode.VALIDATION_ERROR)

    def work(tx: Session, actor: Actor) -> Success:
        row = load_company(tx, id, lock=True)
        version(row, payload.version_no)
        before = fields_from(row, proposed)
        values = {field: value for field, value in proposed.items() if before[field] != value}
        if not values:
            raise FinalFailure(ErrorCode.VALIDATION_ERROR)
        before = {field: before[field] for field in values}
        entry = CompanyProfileChange(
            company_id=id,
            before_snapshot=before,
            proposed_snapshot=values,
            base_version_no=row.version_no,
            reason=payload.reason,
            payload_hash=digest(before, values, row.version_no, payload.reason),
            created_by=actor.user_id,
            updated_by=actor.user_id,
        )
        tx.add(entry)
        tx.flush()
        log(
            tx,
            request,
            actor,
            "company_profile_change.submitted",
            entry.id,
            before=before,
            after=values,
            maker=actor.user_id,
            reason=entry.reason,
        )
        return Success(ENTITY, entry.id, status_code=201)

    return dispatch(
        db,
        request,
        Operation(f"{ENTITY}.submit", ENTITY, id, f"{PATH}/change-requests"),
        payload.model_dump(mode="json", exclude_unset=True),
        work,
    )


def change_query(company_id: UUID, id: UUID | None = None) -> Select[CompanyProfileChange]:
    statement = select(CompanyProfileChange).where(CompanyProfileChange.company_id == company_id)
    return statement.where(CompanyProfileChange.id == id) if id else statement


@router.get("/change-requests", operation_id="listCompanyProfileChanges")
def list_changes(
    db: DB,
    principal: Current,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[CompanyProfileChangeView]:
    principal.require("company.profile.view", company=True)
    company = load_company(db, principal.user.company_id)
    entries = db.scalars(
        change_query(company.id)
        .order_by(CompanyProfileChange.created_at.desc(), CompanyProfileChange.id)
        .offset(offset)
        .limit(limit)
    )
    return [change_view(entry, company) for entry in entries]


@router.get("/change-requests/{id}", operation_id="getCompanyProfileChange")
def get_change(id: UUID, db: DB, principal: Current) -> CompanyProfileChangeView:
    principal.require("company.profile.view", company=True)
    company = load_company(db, principal.user.company_id)
    entry = db.scalar(change_query(company.id, id))
    if entry is None:
        raise ApiError(ErrorCode.NOT_FOUND)
    return change_view(entry, company)


@router.post("/change-requests/{id}/approve", operation_id="approveCompanyProfileChange")
@router.post("/change-requests/{id}/reject", operation_id="rejectCompanyProfileChange")
def decide(
    id: UUID,
    payload: Version | Reject,
    db: DB,
    principal: Current,
    request: Request,
    key: Idempotency,
) -> Response:
    principal.require("company.profile.approve", company=True)
    approve = request.url.path.endswith("/approve")
    if not approve and not isinstance(payload, Reject):
        raise ApiError(ErrorCode.VALIDATION_ERROR)
    action = "approve" if approve else "reject"

    def work(tx: Session, actor: Actor) -> Success:
        company = load_company(tx, actor.company_id, lock=True)
        entry = tx.scalar(change_query(company.id, id).with_for_update())
        if entry is None:
            raise FinalFailure(ErrorCode.NOT_FOUND)
        if approve and entry.status == "STALE":
            raise FinalFailure(ErrorCode.COMPANY_PROFILE_CHANGE_STALE)
        version(entry, payload.version_no)
        if entry.status != "SUBMITTED":
            raise FinalFailure(ErrorCode.VERSION_CONFLICT)
        assert_separation_of_duties(entry.created_by, actor.user_id, "company.profile.approve")
        if approve:
            if change_view(entry, company).status == "STALE":
                raise FinalFailure(ErrorCode.COMPANY_PROFILE_CHANGE_STALE)
            try:
                proposed = ControlledFields.model_validate(entry.proposed_snapshot).model_dump(
                    exclude_unset=True
                )
            except ValidationError:
                raise FinalFailure(ErrorCode.COMPANY_PROFILE_CHANGE_STALE) from None
            if (
                proposed != entry.proposed_snapshot
                or fields_from(company, proposed) != entry.before_snapshot
            ):
                raise FinalFailure(ErrorCode.COMPANY_PROFILE_CHANGE_STALE)
            for field, value in proposed.items():
                setattr(company, field, value)
            company.updated_by = actor.user_id
            company.version_no += 1
            entry.approved_by = actor.user_id
            entry.approved_at = datetime.now(UTC)
            entry.status = "APPLIED"
            mark_pending_stale(tx, request, actor, company)
            flush(tx)
            log(
                tx,
                request,
                actor,
                "company_profile_change.approved",
                id,
                maker=entry.created_by,
                reason=entry.reason,
            )
            log(
                tx,
                request,
                actor,
                "company_profile_change.applied",
                id,
                maker=entry.created_by,
                before=entry.before_snapshot,
                after=proposed,
                reason=entry.reason,
            )
        else:
            assert isinstance(payload, Reject)
            entry.rejected_by = actor.user_id
            entry.rejected_at = datetime.now(UTC)
            entry.rejection_reason = payload.reason
            entry.status = "REJECTED"
            log(
                tx,
                request,
                actor,
                "company_profile_change.rejected",
                id,
                maker=entry.created_by,
                reason=payload.reason,
            )
        entry.updated_by = actor.user_id
        entry.version_no += 1
        return Success(ENTITY, id)

    return dispatch(
        db,
        request,
        Operation(f"{ENTITY}.{action}", ENTITY, id, f"{PATH}/change-requests/{{id}}/{action}"),
        payload.model_dump(mode="json"),
        work,
    )
