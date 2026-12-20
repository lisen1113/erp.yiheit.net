"""Controlled unit lifecycle and company tax catalog."""

import hashlib
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from fastapi import Request, Response
from pydantic import Field, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from yihe_api.audit.service import Actor
from yihe_api.auth.router import DB
from yihe_api.errors import ApiError, ErrorCode
from yihe_api.idempotency.service import FinalFailure, Success
from yihe_api.master_data.customer_spreadsheet import ImportFile, SpreadsheetError, values_from_csv
from yihe_api.master_data.router import Idempotency
from yihe_api.product_categories.imports import decode
from yihe_api.product_categories.models import ProductCategory
from yihe_api.products import rates, service
from yihe_api.products.models import ProductSKU, ProductUnit, TaxVersion
from yihe_api.products.router import (
    PATH,
    audit,
    check_version,
    execute,
    require,
    stamp,
)
from yihe_api.products.router import (
    router as router,
)
from yihe_api.products.schemas import DirectoryCreate, Input, ProductVersion, TaxRate, code
from yihe_api.rbac.router import Current


class TaxDraft(DirectoryCreate):
    rate: TaxRate
    starts: date
    ends: date | None = None
    reason: str = Field(min_length=1, max_length=200, pattern=r"^[^\p{C}]+$")


class Decision(ProductVersion):
    reason: str = Field(min_length=1, max_length=200, pattern=r"^[^\p{C}]+$")
    action: Literal["approve", "reject", "request_close", "request_disable"]
    ends: date | None = None


class UnitChange(ProductVersion):
    active: bool
    reason: str = Field(min_length=1, max_length=200, pattern=r"^[^\p{C}]+$")


def units(db: Session, company: UUID) -> list[ProductUnit]:
    return list(
        db.scalars(
            select(ProductUnit)
            .where(ProductUnit.company_id == company, ~ProductUnit.is_deleted)
            .order_by(ProductUnit.code)
        )
    )


def references(db: Session, company: UUID, unit: UUID) -> dict[str, list[str]]:
    return {
        "categories": list(
            db.scalars(
                select(ProductCategory.code).where(
                    ProductCategory.company_id == company,
                    ProductCategory.default_unit_id == unit,
                    ProductCategory.is_active,
                    ~ProductCategory.is_deleted,
                )
            )
        ),
        "skus": list(
            db.scalars(
                select(ProductSKU.sku_no).where(
                    ProductSKU.company_id == company,
                    ProductSKU.unit_id == unit,
                    ProductSKU.is_active,
                    ~ProductSKU.is_deleted,
                )
            )
        ),
    }


@router.get("/unit-impact")
def unit_impact(db: DB, principal: Current) -> list[dict[str, Any]]:
    require(principal, "view")
    company = principal.user.company_id
    all_units = units(db, company)
    return [
        dict(
            id=u.id,
            code=u.code,
            name=u.name,
            version_no=u.version_no,
            active=u.is_active,
            similar=[v.code for v in all_units if v.id != u.id and code(v.name) == code(u.name)],
            **references(db, company, u.id),
        )
        for u in all_units
    ]


@router.post("/units/{id}/status")
def unit_status(
    id: UUID, payload: UnitChange, db: DB, principal: Current, request: Request, key: Idempotency
) -> Response:
    require(principal, "disable")

    def work(tx: Session, actor: Actor) -> Success:
        rates.lock_company(tx, actor.company_id)
        row = service.get(tx, ProductUnit, actor.company_id, id, lock=True)
        check_version(row, payload)
        if row.is_active == payload.active or (
            not payload.active and any(references(tx, actor.company_id, id).values())
        ):
            raise FinalFailure(ErrorCode.CONFLICT)
        row.is_active = payload.active
        stamp(row, actor)
        audit(
            tx,
            request,
            actor,
            "product_unit",
            id,
            "enabled" if payload.active else "disabled",
            reason="UNIT_STATUS",
            metadata={"directory_reason": payload.reason, "directory_version": row.version_no},
        )
        return Success("product_unit", id)

    return execute(
        db,
        request,
        "status",
        "product_unit",
        PATH + "/units/{id}/status",
        payload.model_dump(mode="json"),
        work,
        id,
    )


def catalog(db: Session, company: UUID) -> list[TaxVersion]:
    return list(
        db.scalars(
            select(TaxVersion)
            .where(TaxVersion.company_id == company)
            .order_by(TaxVersion.code, TaxVersion.starts.desc())
        )
    )


@router.get("/tax-versions")
def versions(db: DB, principal: Current) -> list[dict[str, Any]]:
    require(principal, "view")
    day = rates.today()
    return [
        dict(
            id=v.id,
            version_no=v.version_no,
            code=v.code,
            name=v.name,
            rate=str(v.rate),
            starts=v.starts,
            ends=v.ends,
            status=v.status,
            active=rates.effective(v, day),
            pending_close=v.close_by is not None,
            close_on=v.close_on,
            reason=v.close_reason or v.reason,
            created_by=v.created_by,
            approved_by=v.approved_by,
            approved_at=v.approved_at,
        )
        for v in catalog(db, principal.user.company_id)
    ]


@router.get("/tax-impact")
def tax_impact(db: DB, principal: Current) -> list[dict[str, Any]]:
    require(principal, "view")
    company = principal.user.company_id
    day = rates.today()
    versions = catalog(db, company)
    active = {v.id: v for v in versions if rates.effective(v, day)}
    result = []
    for model in (ProductSKU, ProductCategory):
        for row in db.scalars(select(model).where(model.company_id == company, ~model.is_deleted)):
            assert isinstance(row, (ProductSKU, ProductCategory))
            if row.default_tax_rate is None:
                continue
            match = active.get(row.tax_version_id) if row.tax_version_id else None
            result.append(
                dict(
                    kind=model.__tablename__,
                    code=row.sku_no if isinstance(row, ProductSKU) else row.code,
                    rate=str(row.default_tax_rate),
                    tax_version_id=row.tax_version_id,
                    state="LEGACY"
                    if not row.tax_version_id
                    else "ACTIVE"
                    if match and match.rate == row.default_tax_rate
                    else "EXPIRED",
                )
            )
    return result


def valid(item: TaxDraft) -> bool:
    return item.starts >= rates.today() and (item.ends is None or item.ends >= item.starts)


def draft(tx: Session, request: Request, actor: Actor, item: TaxDraft) -> UUID:
    if not valid(item):
        raise FinalFailure(ErrorCode.VALIDATION_ERROR)
    row = TaxVersion(
        company_id=actor.company_id,
        created_by=actor.user_id,
        updated_by=actor.user_id,
        status="DRAFT",
        **item.model_dump(),
    )
    tx.add(row)
    tx.flush()
    audit(
        tx,
        request,
        actor,
        "tax_rate_version",
        row.id,
        "drafted",
        reason="TAX_DRAFT",
        metadata={"directory_reason": item.reason, "directory_version": row.version_no},
    )
    return row.id


@router.post("/tax-versions", status_code=201)
def new_tax(
    payload: TaxDraft, db: DB, principal: Current, request: Request, key: Idempotency
) -> Response:
    principal.require("tax_rate.manage", company=True)

    def work(tx: Session, actor: Actor) -> Success:
        return Success("tax_rate_version", draft(tx, request, actor, payload), status_code=201)

    return execute(
        db,
        request,
        "draft",
        "tax_rate_version",
        PATH + "/tax-versions",
        payload.model_dump(mode="json"),
        work,
    )


@router.post("/tax-versions/{id}/decision")
def decide(
    id: UUID, payload: Decision, db: DB, principal: Current, request: Request, key: Idempotency
) -> Response:
    proposing = payload.action.startswith("request_")
    principal.require("tax_rate.manage" if proposing else "tax_rate.approve", company=True)

    def work(tx: Session, actor: Actor) -> Success:
        rates.lock_company(tx, actor.company_id)
        row = tx.scalar(
            select(TaxVersion)
            .where(TaxVersion.company_id == actor.company_id, TaxVersion.id == id)
            .with_for_update()
        )
        if not row:
            raise ApiError(ErrorCode.NOT_FOUND)
        if row.version_no != payload.version_no:
            raise FinalFailure(ErrorCode.VERSION_CONFLICT)
        day = rates.today()
        approve = payload.action == "approve"
        event: str = payload.action
        if proposing:
            if row.status != "PUBLISHED" or row.close_by or (row.ends and row.ends < day):
                raise FinalFailure(ErrorCode.CONFLICT)
            if payload.action == "request_close":
                end = payload.ends
                if not end or end < max(day, row.starts) or (row.ends and end >= row.ends):
                    raise FinalFailure(ErrorCode.VALIDATION_ERROR)
                row.close_on = end
            elif payload.ends is not None:
                raise FinalFailure(ErrorCode.VALIDATION_ERROR)
            row.close_by = actor.user_id
            row.close_reason = payload.reason
        else:
            if payload.ends is not None:
                raise FinalFailure(ErrorCode.VALIDATION_ERROR)
            if actor.user_id in (row.created_by, row.close_by):
                raise ApiError(ErrorCode.SEPARATION_OF_DUTIES)
            if row.status == "DRAFT":
                if approve and row.starts < day:
                    raise FinalFailure(ErrorCode.CONFLICT)
                row.status = "PUBLISHED" if approve else "REJECTED"
                if approve:
                    row.approved_by = actor.user_id
                    row.approved_at = datetime.now(UTC)
            elif row.status == "PUBLISHED" and row.close_by:
                event = "close_rejected"
                if approve:
                    if (row.close_on and row.close_on < day) or (row.ends and row.ends < day):
                        raise FinalFailure(ErrorCode.CONFLICT)
                    if row.close_on:
                        row.ends = row.close_on
                        event = "closed"
                    elif row.starts >= day:
                        row.status = "CANCELLED"
                        event = "cancelled"
                    else:
                        row.ends = day - timedelta(days=1)
                        event = "disabled"
                row.close_by = None
                row.close_reason = None
                row.close_on = None
            else:
                raise FinalFailure(ErrorCode.CONFLICT)
        row.updated_by = actor.user_id
        row.version_no += 1
        try:
            tx.flush()
        except IntegrityError as exc:
            if getattr(exc.orig, "sqlstate", None) == "23P01":
                raise FinalFailure(ErrorCode.CONFLICT) from None
            raise
        audit(
            tx,
            request,
            actor,
            "tax_rate_version",
            id,
            event,
            reason="TAX_DECISION",
            metadata={"directory_reason": payload.reason, "directory_version": row.version_no},
        )
        return Success("tax_rate_version", id)

    return execute(
        db,
        request,
        payload.action,
        "tax_rate_version",
        PATH + "/tax-versions/{id}/decision",
        payload.model_dump(mode="json"),
        work,
        id,
    )


Kind = Literal["units", "taxes"]
HEADERS = {"units": ("code", "name"), "taxes": ("code", "name", "rate", "starts", "ends", "reason")}


class Batch(Input):
    file: ImportFile
    preview_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    version_no: Literal[1]


def access(principal: Current, kind: Kind) -> None:
    require(principal, "import")
    if kind == "units":
        require(principal, "create")
    else:
        principal.require("tax_rate.manage", company=True)


@router.get("/directories/{kind}/template")
def template(kind: Kind, principal: Current) -> Response:
    access(principal, kind)
    return Response(
        ("\ufeff" + ",".join(HEADERS[kind]) + "\r\n").encode(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{kind}.csv"'},
    )


def inspect_file(
    db: Session, company: UUID, kind: Kind, file: ImportFile
) -> tuple[list[DirectoryCreate], dict[str, Any]]:
    if file.format != "csv":
        raise ApiError(ErrorCode.VALIDATION_ERROR)
    data = decode(file, max_file=1024 * 1024)
    try:
        lines = values_from_csv(data, max_rows=500)
    except (SpreadsheetError, UnicodeError):
        raise ApiError(ErrorCode.VALIDATION_ERROR) from None
    if len(lines) < 2 or lines[0][1] != HEADERS[kind]:
        raise ApiError(ErrorCode.VALIDATION_ERROR)
    entries: list[DirectoryCreate] = []
    errors = []
    warnings = []
    existing = units(db, company) if kind == "units" else []
    seen = {u.code for u in existing}
    names = {code(u.name) for u in existing}
    for n, fields, _ in lines[1:]:
        if len(fields) != len(HEADERS[kind]) or any(
            str(v).strip().startswith(("=", "+", "-", "@")) for v in fields
        ):
            errors.append({"row": n, "field": "file", "reason": "列数不符或含公式"})
            continue
        values = {k: v for k, v in zip(HEADERS[kind], fields, strict=True) if v != ""}
        try:
            item: DirectoryCreate = (
                TaxDraft if kind == "taxes" else DirectoryCreate
            ).model_validate(values)
        except ValidationError as exc:
            errors.append({"row": n, "field": str(exc.errors()[0]["loc"][0]), "reason": "字段无效"})
            continue
        if isinstance(item, TaxDraft):
            if not valid(item):
                errors.append({"row": n, "field": "starts", "reason": "禁止追溯或结束早于生效"})
                continue
        else:
            if item.code in seen:
                errors.append({"row": n, "field": "code", "reason": "单位编码重复"})
                continue
            if code(item.name) in names:
                warnings.append(n)
            names.add(code(item.name))
            seen.add(item.code)
        entries.append(item)
    digest = hashlib.sha256(f"{company}:{kind}:{warnings}:1".encode() + data).hexdigest()
    return entries, dict(
        valid=len(entries), errors=errors, review_rows=warnings, preview_hash=digest, version_no=1
    )


@router.post("/directories/{kind}/preview")
def preview(kind: Kind, file: ImportFile, principal: Current, db: DB) -> dict[str, Any]:
    access(principal, kind)
    return inspect_file(db, principal.user.company_id, kind, file)[1]


@router.post("/directories/{kind}/commit")
def commit(
    kind: Kind, payload: Batch, principal: Current, db: DB, request: Request, key: Idempotency
) -> Response:
    access(principal, kind)

    def work(tx: Session, actor: Actor) -> Success:
        rates.lock_company(tx, actor.company_id)
        entries, report = inspect_file(tx, actor.company_id, kind, payload.file)
        if not entries or report["errors"] or report["preview_hash"] != payload.preview_hash:
            raise FinalFailure(ErrorCode.PRODUCT_IMPORT_SNAPSHOT_STALE)
        for item in entries:
            if isinstance(item, TaxDraft):
                identifier = draft(tx, request, actor, item)
            else:
                row = ProductUnit(
                    company_id=actor.company_id,
                    created_by=actor.user_id,
                    updated_by=actor.user_id,
                    **item.model_dump(),
                )
                tx.add(row)
                service.flush(tx)
                identifier = row.id
                audit(tx, request, actor, "product_unit", identifier, "imported")
        return Success("tax_rate_version" if kind == "taxes" else "product_unit", identifier)

    return execute(
        db,
        request,
        "import",
        "tax_rate_version" if kind == "taxes" else "product_unit",
        PATH + "/directories/" + kind + "/commit",
        {
            "hash": payload.preview_hash,
            "content_sha256": hashlib.sha256(payload.file.model_dump_json().encode()).hexdigest(),
            "version_no": 1,
        },
        work,
    )
