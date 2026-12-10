"""Explain SKU candidates and govern stock-free merges with independent review."""

import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from yihe_api.audit.models import AuditLog
from yihe_api.audit.service import Actor, Category, audit_change, security_sessions
from yihe_api.auth.router import DB
from yihe_api.errors import ApiError, ErrorCode
from yihe_api.idempotency.service import FinalFailure, Operation, Success
from yihe_api.master_data.router import Idempotency, dispatch
from yihe_api.product_categories.imports import actor_for
from yihe_api.product_dedup import service
from yihe_api.product_dedup.models import ProductAlias, ProductMergeRecord
from yihe_api.products.models import ProductSKU
from yihe_api.products.router import stamp
from yihe_api.products.schemas import Code64, ProductVersion
from yihe_api.rbac.router import Current

router = APIRouter(prefix="/products", tags=["product-dedup"])
PATH = "/api/v1/products"
ENTITY = "product_merge_record"
TTL = timedelta(minutes=30)


def execute(
    db: Session,
    request: Request,
    action: str,
    path: str,
    payload: dict[str, Any],
    work: Callable[[Session, Actor], Success],
    id: UUID,
) -> Response:
    def audit_failure(request: Request, actor: Actor, exc: SQLAlchemyError) -> None:
        state = getattr(getattr(exc, "orig", None), "sqlstate", None)
        reason = (
            f"DATABASE_ERROR_{state}"
            if isinstance(state, str) and re.fullmatch(r"[A-Z0-9]{5}", state)
            else "DATABASE_ERROR"
        )
        with security_sessions().begin() as audit_db:
            audit_change(
                audit_db,
                request=request,
                actor=actor,
                company_id=actor.company_id,
                category=Category.MASTER_DATA,
                action="merge.failed",
                entity_type=ENTITY,
                entity_id=id,
                result="FAILURE",
                reason=reason,
                metadata={"idempotency_action": f"{ENTITY}.{action}"},
            )

    operation = Operation(
        f"{ENTITY}.{action}",
        ENTITY,
        None if action == "submit" else id,
        path,
        audit_replays=False,
        audit_database_failure=audit_failure,
    )
    try:
        response = dispatch(db, request, operation, payload, work)
        db.commit()
    except SQLAlchemyError as exc:
        database_failure = exc
        db.rollback()

        def failed_work(tx: Session, actor: Actor) -> Success:
            raise database_failure

        # Check for a durable reply if the commit outcome was uncertain. If it
        # rolled back, store a terminal reply without invoking the merge again.
        with security_sessions().begin() as recovery_db:
            return dispatch(recovery_db, request, operation, payload, failed_work)
    return response


class Pair(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_sku_id: UUID
    target_sku_id: UUID


class Submit(Pair):
    preview_id: UUID
    reason: str = Field(min_length=1, max_length=500, pattern=r"\S")


class DraftReview(ProductVersion):
    reason: str = Field(min_length=1, max_length=500, pattern=r"\S")


class Preview(BaseModel):
    preview_id: UUID
    expires_at: datetime
    impact: service.Impact


class MergeView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    source_sku_id: UUID
    target_sku_id: UUID
    version_no: int
    status: str
    reason: str
    rejection_reason: str | None
    impact_snapshot: service.Impact
    created_by: UUID
    approved_by: UUID | None
    merged_at: datetime | None


class Redirect(BaseModel):
    original_id: UUID
    original_code: str
    canonical_id: UUID
    canonical_code: str
    redirects: list[UUID]
    selectable: bool


def event(
    db: Session,
    request: Request,
    actor: Actor,
    action: str,
    id: UUID,
    *,
    metadata: dict[str, object] | None = None,
    reason: str | None = None,
) -> AuditLog:
    return audit_change(
        db,
        request=request,
        actor=actor,
        company_id=actor.company_id,
        category=Category.MASTER_DATA,
        entity_type=ENTITY,
        action=action,
        entity_id=id,
        metadata=metadata,
        reason=reason,
    )


class Blocked(FinalFailure):
    def __init__(self, id: UUID, reason: str, action: str) -> None:
        super().__init__(ErrorCode.CONFLICT)
        self.id, self.reason, self.action = id, reason, action

    def audit_rejection(self, db: Session, request: Request, actor: Actor) -> None:
        event(
            db,
            request,
            actor,
            "merge.blocked",
            self.id,
            reason=self.reason,
            metadata={"idempotency_action": f"{ENTITY}.{self.action}"},
        )


def preview_event(db: Session, actor: Actor, id: UUID) -> AuditLog | None:
    return db.scalar(
        select(AuditLog).where(
            AuditLog.id == id,
            AuditLog.company_id == actor.company_id,
            AuditLog.action == "merge.previewed",
        )
    )


def verify(
    db: Session,
    actor: Actor,
    pair: Pair,
    id: UUID,
    preview_id: UUID,
    action: str,
) -> tuple[service.Impact, ProductSKU, ProductSKU]:
    if pair.source_sku_id == pair.target_sku_id:
        raise Blocked(id, "SAME_SKU", action)
    receipt = preview_event(db, actor, preview_id)
    if receipt is None or receipt.occurred_at + TTL <= datetime.now(UTC):
        raise Blocked(id, "PREVIEW_STALE", action)
    if action == "submit" and receipt.actor_user_id != actor.user_id:
        raise Blocked(id, "PREVIEW_OWNER_MISMATCH", action)
    if receipt.entity_id != pair.source_sku_id or receipt.details.get("related_id") != str(
        pair.target_sku_id
    ):
        raise Blocked(id, "PREVIEW_PAIR_MISMATCH", action)
    impact, source, target = service.analyze(
        db, actor.company_id, pair.source_sku_id, pair.target_sku_id
    )
    if receipt.details.get("preview_hash") != impact.fingerprint:
        raise Blocked(id, "PREVIEW_STALE", action)
    if impact.blockers:
        raise Blocked(id, impact.blockers[0], action)
    return impact, source, target


class DuplicateCheck(BaseModel):
    sku_id: UUID


@router.post("/duplicate-check", operation_id="findSkuDuplicates")
def duplicate_check(
    payload: DuplicateCheck, request: Request, db: DB, principal: Current
) -> list[service.Candidate]:
    principal.require("product.dedup.view", company=True)
    actor = actor_for(request)
    result = service.candidates(db, actor.company_id, payload.sku_id)
    event(
        db,
        request,
        actor,
        "candidate.generated",
        payload.sku_id,
        metadata={"item_count": len(result)},
    )
    db.commit()
    return result


@router.post("/sku-merges/preview", operation_id="previewSkuMerge")
def preview(payload: Pair, request: Request, db: DB, principal: Current) -> Preview:
    principal.require("product.merge.submit", company=True)
    actor = actor_for(request)
    if payload.source_sku_id == payload.target_sku_id:
        event(db, request, actor, "merge.blocked", payload.source_sku_id, reason="SAME_SKU")
        db.commit()
        raise ApiError(ErrorCode.CONFLICT)
    impact, _, _ = service.analyze(
        db, actor.company_id, payload.source_sku_id, payload.target_sku_id
    )
    receipt = event(
        db,
        request,
        actor,
        "merge.previewed",
        payload.source_sku_id,
        metadata={
            "preview_hash": impact.fingerprint,
            "related_id": payload.target_sku_id,
        },
    )
    if impact.blockers:
        event(
            db,
            request,
            actor,
            "merge.blocked",
            payload.source_sku_id,
            reason=impact.blockers[0],
            metadata={"related_id": payload.target_sku_id},
        )
    result = Preview(preview_id=receipt.id, expires_at=receipt.occurred_at + TTL, impact=impact)
    db.commit()
    return result


@router.get("/sku-merges", operation_id="listSkuMerges")
def history(db: DB, principal: Current, offset: int = 0) -> list[MergeView]:
    principal.require("product.dedup.view", company=True)
    rows = db.scalars(
        select(ProductMergeRecord)
        .where(ProductMergeRecord.company_id == principal.user.company_id)
        .order_by(ProductMergeRecord.created_at.desc(), ProductMergeRecord.id)
        .offset(max(offset, 0))
        .limit(50)
    )
    return [MergeView.model_validate(row) for row in rows]


@router.post("/sku-merges", operation_id="submitSkuMerge", status_code=201)
def submit(
    payload: Submit, request: Request, db: DB, principal: Current, key: Idempotency
) -> Response:
    principal.require("product.merge.submit", company=True)

    def work(tx: Session, actor: Actor) -> Success:
        impact, _, _ = verify(
            tx, actor, payload, payload.source_sku_id, payload.preview_id, "submit"
        )
        existing = tx.scalar(
            select(ProductMergeRecord.id).where(
                ProductMergeRecord.company_id == actor.company_id,
                ProductMergeRecord.preview_id == payload.preview_id,
            )
        )
        if existing:
            raise Blocked(payload.source_sku_id, "PREVIEW_ALREADY_USED", "submit")
        row = ProductMergeRecord(
            company_id=actor.company_id,
            source_sku_id=payload.source_sku_id,
            target_sku_id=payload.target_sku_id,
            preview_id=payload.preview_id,
            reason=payload.reason,
            impact_snapshot=impact.model_dump(mode="json"),
            impact_sha256=impact.fingerprint,
            status="SUBMITTED",
            created_by=actor.user_id,
            updated_by=actor.user_id,
        )
        tx.add(row)
        tx.flush()
        event(
            tx,
            request,
            actor,
            "merge.submitted",
            row.id,
            metadata={"preview_hash": impact.fingerprint},
        )
        return Success(ENTITY, row.id, status_code=201)

    return execute(
        db,
        request,
        "submit",
        f"{PATH}/sku-merges",
        payload.model_dump(mode="json"),
        work,
        payload.source_sku_id,
    )


def transition(
    id: UUID,
    action: Literal["approve", "reject", "commit"],
    payload: ProductVersion,
    request: Request,
    db: Session,
) -> Response:
    def work(tx: Session, actor: Actor) -> Success:
        row = tx.scalar(
            select(ProductMergeRecord)
            .where(ProductMergeRecord.id == id, ProductMergeRecord.company_id == actor.company_id)
            .with_for_update(key_share=True)
        )
        if row is None:
            raise ApiError(ErrorCode.NOT_FOUND)
        expected = "APPROVED" if action == "commit" else "SUBMITTED"
        if row.version_no != payload.version_no:
            raise Blocked(id, "VERSION_CONFLICT", action)
        if row.status != expected:
            raise Blocked(id, "INVALID_STATE", action)
        if action != "commit" and row.created_by == actor.user_id:
            raise Blocked(id, "MAKER_CHECKER_REQUIRED", action)
        if action == "reject" and isinstance(payload, DraftReview):
            row.status = "REJECTED"
            row.rejection_reason = payload.reason
        else:
            pair = Pair(source_sku_id=row.source_sku_id, target_sku_id=row.target_sku_id)
            impact, source, target = verify(tx, actor, pair, id, row.preview_id, action)
            if row.impact_sha256 != impact.fingerprint:
                raise Blocked(id, "PREVIEW_STALE", action)
            if action == "approve":
                row.status, row.approved_by = "APPROVED", actor.user_id
            else:
                source.status = "MERGED"
                source.redirect_sku_id = target.id
                source.is_active = source.allow_purchase = source.allow_sale = False
                stamp(source, actor)
                for alias_type, value in (
                    ("SKU_CODE", source.sku_no),
                    ("NAME", source.approved_name_cn),
                    ("NAME_EN", source.approved_name_en),
                ):
                    if value:
                        tx.add(
                            ProductAlias(
                                company_id=actor.company_id,
                                sku_id=source.id,
                                alias_type=alias_type,
                                alias_text=value,
                                normalized_text=service.normalized(value),
                                source="SKU_MERGE",
                            )
                        )
                row.status, row.merged_at = "COMMITTED", datetime.now(UTC)
        row.version_no += 1
        row.updated_by = actor.user_id
        label = {"approve": "approved", "reject": "rejected", "commit": "committed"}[action]
        event(tx, request, actor, f"merge.{label}", id, metadata={"related_id": row.target_sku_id})
        return Success(ENTITY, id)

    return execute(
        db,
        request,
        action,
        f"{PATH}/sku-merges/{{id}}/{action}",
        payload.model_dump(mode="json"),
        work,
        id,
    )


@router.post("/sku-merges/{id}/approve", operation_id="approveSkuMerge")
def approve(
    id: UUID,
    payload: ProductVersion,
    request: Request,
    db: DB,
    principal: Current,
    key: Idempotency,
) -> Response:
    principal.require("product.merge.approve", company=True)
    return transition(id, "approve", payload, request, db)


@router.post("/sku-merges/{id}/reject", operation_id="rejectSkuMerge")
def reject(
    id: UUID, payload: DraftReview, request: Request, db: DB, principal: Current, key: Idempotency
) -> Response:
    principal.require("product.merge.approve", company=True)
    return transition(id, "reject", payload, request, db)


@router.post("/sku-merges/{id}/commit", operation_id="commitSkuMerge")
def commit(
    id: UUID,
    payload: ProductVersion,
    request: Request,
    db: DB,
    principal: Current,
    key: Idempotency,
) -> Response:
    principal.require("product.merge.execute", company=True)
    return transition(id, "commit", payload, request, db)


@router.get("/sku-redirect", operation_id="resolveSkuRedirect")
def redirect(
    db: DB,
    principal: Current,
    code: Code64 | None = None,
    alias: str | None = Query(default=None, min_length=1, max_length=255),
) -> Redirect:
    if (code is None) == (alias is None):
        raise ApiError(ErrorCode.VALIDATION_ERROR)
    principal.require("product.view")
    company = principal.user.company_id
    sku = db.scalar(
        select(ProductSKU).where(
            ProductSKU.company_id == company,
            ProductSKU.sku_no == code,
            ProductSKU.is_deleted.is_(False),
        )
    )
    if alias is not None:
        matching = list(
            db.scalars(
                select(ProductSKU)
                .join(
                    ProductAlias,
                    (ProductAlias.sku_id == ProductSKU.id)
                    & (ProductAlias.company_id == ProductSKU.company_id),
                )
                .where(
                    ProductSKU.company_id == company,
                    ProductSKU.is_deleted.is_(False),
                    ProductAlias.normalized_text == service.normalized(alias),
                )
                .distinct()
                .limit(2)
            )
        )
        if len(matching) > 1:
            raise ApiError(ErrorCode.CONFLICT)
        sku = matching[0] if matching else None
    if sku is None:
        raise ApiError(ErrorCode.NOT_FOUND)
    target, redirects = service.canonical_sku(db, company, sku)
    return Redirect(
        original_id=sku.id,
        original_code=sku.sku_no,
        canonical_id=target.id,
        canonical_code=target.sku_no,
        redirects=redirects,
        selectable=target.is_active and (target.allow_purchase or target.allow_sale),
    )
