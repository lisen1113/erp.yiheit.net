import base64
import hashlib
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from yihe_api.audit.service import Category, Source, audit_change
from yihe_api.auth.models import Employee
from yihe_api.bank_accounts.snapshots import render_bank_account_snapshot
from yihe_api.files.models import FileAsset

from .catalog import QUOTE
from .models import DocumentRender, Line, PrintJob, PrintTemplate, Quotation, Revision
from .print_layout import layout


def approval(db: Session, v: Revision) -> bool:
    from .joint import current

    return current(db, v) is not None


def freeze(db: Session, company: UUID, employee: UUID, language: str) -> dict[str, Any]:
    tpl = db.scalar(
        select(PrintTemplate)
        .where(
            PrintTemplate.template_code == QUOTE,
            PrintTemplate.company_id == company,
            PrintTemplate.language == language,
            PrintTemplate.published,
        )
        .order_by(PrintTemplate.edition.desc())
        .limit(1)
    )
    if tpl and (
        not tpl.is_active
        or tpl.resource_version != "quote.v1"
        or tpl.field_policy != "customer.v1"
        or tpl.paper_size != "A4"
        or tpl.orientation != "portrait"
    ):
        tpl = None
    return {
        "sales": db.get_one(Employee, employee).name,
        "edition": tpl.edition if tpl else 0,
        "template_id": str(tpl.id) if tpl else None,
        "show_sku": bool(tpl and tpl.show_sku),
        "logo": tpl.logo if tpl else {},
    }


def missing(v: Revision) -> list[str]:
    fields = [
        "template_id",
        "logo",
        "company_name",
        "company_name_en",
        "address",
        "tax_no",
        "telephone",
        "sales",
        "customer_name",
        "payment_terms",
        "delivery_terms",
    ]
    return [k for k in fields if not v.header.get(k)] + list(v.header.get("print_missing", []))


def projection(db: Session, j: PrintJob, v: Revision) -> dict[str, Any]:
    h = v.header
    d = {
        k: h.get(k)
        for k in (
            "company_name",
            "company_name_en",
            "language",
            "tax_no",
            "telephone",
            "website",
            "address",
            "project",
            "customer_name",
            "payment_terms",
            "delivery_terms",
            "sales",
            "show_sku",
            "template_id",
            "edition",
            "logo",
        )
    }
    d.update(
        contact=h.get("contact", {}).get("name"),
        code=j.code,
        time=j.created_at.isoformat(timespec="seconds"),
        version=v.version_no,
        no=db.get_one(Quotation, v.quotation_id).quote_no,
        date=str(v.quote_date),
        until=str(v.valid_until or ""),
        inclusive=v.tax_inclusive,
        totals=[str(v.amount_excl_tax), str(v.tax_amount), str(v.amount_incl_tax)],
    )
    lines = []
    for x in db.scalars(
        select(Line).where(Line.quotation_version_id == v.id).order_by(Line.line_no)
    ):
        cells: dict[str, Any] = {
            k: str(getattr(x, k))
            for k in (
                "line_no",
                "quantity",
                "unit_price",
                "tax_rate",
                "amount_excl_tax",
                "tax_amount",
                "amount_incl_tax",
            )
        }
        cells.update({k: x.facts.get(k) for k in ("mpn", "description", "unit", "name")})
        if d["show_sku"]:
            cells["sku_no"] = x.facts["sku_no"]
        lines.append(cells)
    d["lines"] = lines
    return d


def recheck_bank_access(db: Session, job: PrintJob, revision: Revision) -> None:
    """Reapply the same API gate to the requester, never a worker service identity."""
    from yihe_api.audit.models import AuditLog
    from yihe_api.auth.models import AuthSession, User
    from yihe_api.auth.router import available, now_utc
    from yihe_api.rbac.policy import principal_for

    from .print_api import access

    sid = db.execute(
        select(AuditLog.session_id).where(
            AuditLog.company_id == job.company_id,
            AuditLog.entity_type == "print_job",
            AuditLog.entity_id == job.id,
            AuditLog.action == "quotation.print_requested",
            AuditLog.actor_user_id == job.created_by,
            AuditLog.result == "SUCCESS",
        )
    ).scalar_one()
    if not sid:
        raise ValueError("Missing print request session")
    now = now_utc()
    user = db.get_one(User, job.created_by, populate_existing=True)
    session = db.get_one(AuthSession, sid, populate_existing=True)
    if (
        user.company_id != job.company_id
        or session.company_id != job.company_id
        or session.user_id != user.id
        or session.revoked_at
        or session.expires_at <= now
        or (user.mfa_required and not user.mfa_enabled)
        or not available(db, user, now)
    ):
        raise ValueError("Inactive print requester")
    access(db, principal_for(db, user, session, now), revision.quotation_id, revision.id)


def process(db: Session, renderer: Any) -> bool:
    j = db.scalar(
        select(PrintJob)
        .where(PrintJob.status == "queued")
        .order_by(PrintJob.created_at)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if not j:
        return False
    j.attempts += 1
    try:
        with db.begin_nested():
            v = db.get_one(Revision, j.revision_id)
            if j.kind == "original" and (missing(v) or approval(db, v) is not True):
                raise ValueError("approval unavailable")
            d = projection(db, j, v)
            status = {"original": "ORIGINAL", "preview": "DRAFT / 草稿", "copy": "COPY / 副本"}[
                j.kind
            ]
            if j.source_id and db.get_one(PrintJob, j.source_id).invalid_reason:
                status = "INVALID / COPY"
            d["status"] = status
            logo = bank = ""
            if d["logo"]:
                from yihe_api.files.router import read_available

                obj = d["logo"]
                asset = db.get_one(FileAsset, UUID(obj["id"]))
                if asset.company_id != v.company_id or asset.sha256 != obj["sha"]:
                    raise ValueError("asset mismatch")
                content = read_available(asset, obj["storage"])
                if not content.startswith((b"\x89PNG", b"\xff\xd8")):
                    raise ValueError("unsupported logo")
                logo = (
                    "data:image/"
                    + ("png" if content.startswith(b"\x89") else "jpeg")
                    + ";base64,"
                    + base64.b64encode(content).decode()
                )
            if v.bank_snapshot_id:
                recheck_bank_access(db, j, v)
                b = render_bank_account_snapshot(db, v.company_id, v.bank_snapshot_id)
                bank = " · ".join([b.account_name, b.bank_name, b.bank_branch or "", b.account_no])
            pdf = renderer(*layout(d, logo, bank))
            if not pdf.startswith(b"%PDF-") or not pdf.rstrip().endswith(b"%%EOF"):
                raise ValueError("incomplete PDF")
            if j.kind == "original" and approval(db, v) is not True:
                raise ValueError("approval expired")
            if v.bank_snapshot_id:
                recheck_bank_access(db, j, v)
            db.add(
                DocumentRender(
                    company_id=j.company_id,
                    job_id=j.id,
                    sha256=hashlib.sha256(pdf).hexdigest(),
                    pdf=pdf,
                    file_key=f"{j.company_id}/{j.id}.pdf",
                    snapshot=d,
                    created_by=j.created_by,
                    updated_by=j.created_by,
                )
            )
            db.flush()
        j.status = "ready"
        j.error = None
    except Exception:
        j.error = "PDF_RENDER_FAILED"
        if j.attempts >= 2:
            j.status = "failed"
    audit_change(
        db,
        source=Source.SYSTEM,
        company_id=j.company_id,
        category=Category.BUSINESS,
        action="quotation.print_" + j.status,
        entity_type="print_job",
        entity_id=j.id,
    )
    return True
