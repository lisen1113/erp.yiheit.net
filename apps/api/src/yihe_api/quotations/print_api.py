"""Quote-only print API. Jobs double as the append-only print register."""

import hashlib
import logging
import secrets
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from yihe_api.audit.service import Actor, Category, audit_change
from yihe_api.auth.router import DB
from yihe_api.errors import ApiError, ErrorCode
from yihe_api.files.models import BrandAsset, FileAsset
from yihe_api.idempotency.service import FinalFailure, Success
from yihe_api.master_data.router import Idempotency
from yihe_api.products.router import execute
from yihe_api.rbac.router import Current
from yihe_api.tracing import current_trace_id

from .catalog import CATALOG, QUOTE, Entry
from .models import DocumentRender, PrintJob, PrintTemplate, Revision
from .print_data import approval, missing
from .router import authorized

router = APIRouter(tags=["quotation-print"])


class Publish(BaseModel):
    model_config = ConfigDict(extra="forbid")
    language: Literal["zh", "en"]
    version_no: int = Field(ge=0)
    show_sku: bool = False
    is_active: bool = True


@router.post("/quotation-templates/publish")
def publish(
    data: Publish, db: DB, principal: Current, request: Request, key: Idempotency
) -> Response:
    principal.require("template.manage", company=True)

    def work(tx: Session, actor: Actor) -> Success:
        now = datetime.now(UTC)
        company = actor.company_id
        tx.execute(select(func.pg_advisory_xact_lock(func.hashtext(str(company) + data.language))))
        latest = (
            tx.scalar(
                select(func.max(PrintTemplate.edition)).where(
                    PrintTemplate.template_code == QUOTE,
                    PrintTemplate.company_id == company,
                    PrintTemplate.language == data.language,
                )
            )
            or 0
        )
        if latest != data.version_no:
            raise FinalFailure(ErrorCode.VERSION_CONFLICT)
        pair = tx.execute(
            select(BrandAsset, FileAsset)
            .join(FileAsset, BrandAsset.file_asset_id == FileAsset.id)
            .where(
                BrandAsset.company_id == company,
                FileAsset.company_id == company,
                BrandAsset.language == ("zh-CN" if data.language == "zh" else "en"),
                BrandAsset.asset_type == "LOGO_HORIZONTAL",
                BrandAsset.is_active,
                BrandAsset.approved_by.is_not(None),
                or_(BrandAsset.valid_from.is_(None), BrandAsset.valid_from <= now),
                or_(BrandAsset.valid_to.is_(None), BrandAsset.valid_to > now),
                FileAsset.status == "AVAILABLE",
            )
        ).first()
        logo = (
            {
                "id": str(pair[1].id),
                "sha": pair[1].sha256,
                "version": pair[0].version,
                "storage": pair[1].storage_version,
            }
            if pair
            else {}
        )
        row = PrintTemplate(
            company_id=company,
            language=data.language,
            edition=latest + 1,
            show_sku=data.show_sku,
            published=True,
            is_active=data.is_active,
            template_code=QUOTE,
            logo=logo,
            created_by=actor.user_id,
            updated_by=actor.user_id,
        )
        tx.add(row)
        tx.flush()
        audit_change(
            tx,
            actor=actor,
            request=request,
            company_id=company,
            category=Category.BUSINESS,
            action="quotation.template_published"
            if data.is_active
            else "quotation.template_disabled",
            entity_type="print_template",
            entity_id=row.id,
        )
        return Success("print_template", row.id)

    return execute(
        db,
        request,
        "publish",
        "print_template",
        "/api/v1/quotation-templates/publish",
        data.model_dump(),
        work,
    )


class Registration(BaseModel):
    template_code: str
    edition: int
    language: str
    is_active: bool
    created_at: datetime
    created_by: UUID
    id: UUID
    resource_version: str
    field_policy: str


class Registry(BaseModel):
    entries: list[Entry]
    history: list[Registration]


@router.get("/print-catalog")
def catalog(db: DB, principal: Current) -> Registry:
    principal.require("template.manage", company=True)
    rows = db.scalars(
        select(PrintTemplate)
        .where(PrintTemplate.company_id == principal.user.company_id, PrintTemplate.published)
        .order_by(PrintTemplate.created_at.desc(), PrintTemplate.edition.desc())
    )
    return Registry(
        entries=list(CATALOG.values()),
        history=[Registration.model_validate(t, from_attributes=True) for t in rows],
    )


@router.get("/quotation-templates")
def templates(db: DB, principal: Current) -> list[dict[str, Any]]:
    principal.require("template.manage", company=True)
    return [
        dict(
            id=t.id,
            is_active=t.is_active,
            language=t.language,
            edition=t.edition,
            show_sku=t.show_sku,
            logo_ready=bool(t.logo),
        )
        for t in db.scalars(
            select(PrintTemplate)
            .where(
                PrintTemplate.company_id == principal.user.company_id,
                PrintTemplate.template_code == QUOTE,
            )
            .order_by(PrintTemplate.edition.desc())
        )
    ]


class PrintInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version_no: int = Field(ge=1)
    revision_id: UUID
    copy_of: UUID | None = None


def access(db: Session, p: Current, id: UUID, revision_id: UUID, lock: bool = False) -> Revision:
    p.require("quotation.render")
    q = authorized(db, p, id, lock)
    v = db.get(Revision, revision_id)
    if not v or v.company_id != q.company_id or v.quotation_id != id:
        raise ApiError(ErrorCode.NOT_FOUND)
    if v.bank_snapshot_id:
        p.require("quotation.include_bank")
    return v


@router.post("/quotations/{id}/render")
@router.post("/documents/quotation/{id}/render")
@router.post("/documents/quotation/{id}/print-preview")
def render(
    id: UUID, data: PrintInput, db: DB, principal: Current, request: Request, key: Idempotency
) -> Response:
    preview = request.url.path.endswith("/print-preview")
    kind = "preview" if preview else "copy" if data.copy_of else "original"
    access(db, principal, id, data.revision_id)

    def work(tx: Session, actor: Actor) -> Success:
        v = access(tx, principal, id, data.revision_id, True)
        if data.version_no != v.version_no:
            raise FinalFailure(ErrorCode.VERSION_CONFLICT)
        if data.copy_of:
            original = tx.get(PrintJob, data.copy_of)
            if (
                preview
                or not original
                or original.revision_id != v.id
                or original.kind != "original"
                or original.status != "ready"
            ):
                raise FinalFailure(ErrorCode.CONFLICT)
        if kind == "original":
            if missing(v) or approval(tx, v) is not True:
                raise FinalFailure(ErrorCode.CONFLICT)
            old = tx.scalar(
                select(PrintJob).where(PrintJob.revision_id == v.id, PrintJob.kind == "original")
            )
            if old:
                if old.invalid_reason or old.status == "failed":
                    raise FinalFailure(ErrorCode.CONFLICT)
                return Success("print_job", old.id)
        job = PrintJob(
            company_id=v.company_id,
            revision_id=v.id,
            kind=kind,
            code=secrets.token_hex(12),
            trace_id=current_trace_id(),
            attempts=0,
            status="queued",
            created_by=actor.user_id,
            updated_by=actor.user_id,
            source_id=data.copy_of,
        )
        tx.add(job)
        tx.flush()
        audit_change(
            tx,
            actor=actor,
            request=request,
            company_id=v.company_id,
            category=Category.BUSINESS,
            action="quotation.print_requested",
            entity_type="print_job",
            entity_id=job.id,
            metadata={"related_id": v.id},
        )
        return Success("print_job", job.id, status_code=202)

    return execute(
        db,
        request,
        kind,
        "print_job",
        "/api/v1/quotations/{id}/" + kind,
        data.model_dump(mode="json"),
        work,
        id,
    )


def checked(db: Session, p: Current, id: UUID) -> PrintJob:
    job = db.get(PrintJob, id)
    if not job or job.company_id != p.user.company_id:
        raise ApiError(ErrorCode.NOT_FOUND)
    v = db.get_one(Revision, job.revision_id)
    access(db, p, v.quotation_id, v.id)
    return job


def info(db: Session, j: PrintJob) -> dict[str, Any]:
    v = db.get_one(Revision, j.revision_id)
    return dict(
        id=j.id,
        kind=j.kind,
        status=j.status,
        version_no=j.version_no,
        revision_id=v.id,
        quotation_version=v.version_no,
        invalidated=bool(j.invalid_reason),
        source_id=j.source_id,
        code=j.code,
        sha256=db.scalar(select(DocumentRender.sha256).where(DocumentRender.job_id == j.id)),
        error=j.error,
        missing=missing(v),
    )


@router.get("/quotations/{id}/prints")
def history(id: UUID, revision_id: UUID, db: DB, principal: Current) -> list[dict[str, Any]]:
    access(db, principal, id, revision_id)
    return [
        info(db, j)
        for j in db.scalars(
            select(PrintJob)
            .where(PrintJob.revision_id == revision_id)
            .order_by(PrintJob.created_at.desc())
        )
    ]


@router.get("/document-renders/{id}")
def details(id: UUID, db: DB, principal: Current) -> dict[str, Any]:
    return info(db, checked(db, principal, id))


@router.get("/document-renders/{id}/pdf")
def download(id: UUID, db: DB, principal: Current, request: Request) -> Response:
    j = checked(db, principal, id)
    db.refresh(j, with_for_update=True)
    if j.invalid_reason:
        principal.require("template.manage", company=True)
    if j.source_id and db.get_one(PrintJob, j.source_id).invalid_reason:
        principal.require("template.manage", company=True)
    if j.status != "ready":
        raise ApiError(ErrorCode.CONFLICT)
    doc = db.scalar(select(DocumentRender).where(DocumentRender.job_id == id))
    if not doc or not secrets.compare_digest(doc.sha256, hashlib.sha256(doc.pdf).hexdigest()):
        logging.getLogger(__name__).error("PDF integrity failure %s", id)
        raise ApiError(ErrorCode.CONFLICT)
    content = doc.pdf
    audit_change(
        db,
        actor=Actor(j.company_id, principal.user.id, principal.user.employee_id),
        request=request,
        company_id=j.company_id,
        category=Category.BUSINESS,
        action="quotation.pdf_download",
        entity_type="print_job",
        entity_id=j.id,
    )
    db.commit()
    return Response(
        content,
        media_type="application/pdf",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": f'attachment; filename="{id}.pdf"',
        },
    )


class Invalid(BaseModel):
    version_no: int
    reason: str = Field(min_length=1, max_length=100)


@router.post("/document-renders/{id}/invalidate")
def invalidate(
    id: UUID, data: Invalid, db: DB, principal: Current, request: Request, key: Idempotency
) -> Response:
    principal.require("template.manage", company=True)
    checked(db, principal, id)

    def work(tx: Session, actor: Actor) -> Success:
        j = checked(tx, principal, id)
        tx.refresh(j, with_for_update=True)
        if (
            not data.reason.strip()
            or j.kind != "original"
            or j.invalid_reason
            or j.status != "ready"
            or j.version_no != data.version_no
        ):
            raise FinalFailure(ErrorCode.CONFLICT)
        j.invalid_reason = data.reason
        j.version_no += 1
        j.updated_by = actor.user_id
        audit_change(
            tx,
            actor=actor,
            request=request,
            company_id=j.company_id,
            category=Category.BUSINESS,
            action="quotation.print_invalidated",
            entity_type="print_job",
            entity_id=j.id,
            reason=data.reason,
        )
        return Success("print_job", j.id)

    return execute(
        db,
        request,
        "invalidate",
        "print_job",
        "/api/v1/document-renders/{id}/invalidate",
        data.model_dump(),
        work,
        id,
    )
