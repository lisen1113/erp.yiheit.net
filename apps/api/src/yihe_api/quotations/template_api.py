"""Contract content is independent of T040A print registrations."""

from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from yihe_api.audit.service import Actor, Category, audit_change
from yihe_api.auth.router import DB
from yihe_api.errors import ApiError, ErrorCode
from yihe_api.idempotency.service import FinalFailure, Success
from yihe_api.master_data.router import Idempotency
from yihe_api.products import rates
from yihe_api.products.router import execute
from yihe_api.rbac.router import Current, current_principal

from .approval_log import digest
from .clause_service import standards
from .models import ContentTemplate as T
from .template_engine import Content, Strict, fingerprint

router = APIRouter(tags=["contract-content"])
ROOT = "/api/v1/contract-templates"
MANAGE = "contract.template_manage"
LEGAL = "contract.template_legal"
PUBLISH = "contract.template_publish"


class Proposal(Strict):
    version_no: int = Field(ge=0, strict=True)
    content: Content


class Decision(Strict):
    version_no: int = Field(ge=1, strict=True)
    sha256: str = Field(pattern="^[0-9a-f]{64}$")
    action: Literal["submit", "review", "activate", "disable"]
    reason: str = Field(min_length=1, max_length=100)


class Denied(FinalFailure):
    def __init__(self, id: UUID, reason: str):
        super().__init__(ErrorCode.CONFLICT)
        self.id = id
        self.reason = reason

    def audit_rejection(self, db: Session, request: Request, actor: Actor) -> None:
        audit_change(
            db,
            actor=actor,
            company_id=actor.company_id,
            request=request,
            category=Category.BUSINESS,
            action="contract.template_blocked",
            entity_type="contract_content_template",
            entity_id=self.id,
            reason=self.reason,
        )


def record(tx: Session, request: Request, actor: Actor, t: T, action: str, reason: str) -> None:
    tx.flush()
    audit_change(
        tx,
        actor=actor,
        company_id=actor.company_id,
        request=request,
        category=Category.BUSINESS,
        action="contract.template_" + action,
        entity_type="contract_content_template",
        entity_id=t.id,
        reason=digest(reason),
        after={"preview_hash": t.sha256},
    )


def group(company: UUID, c: Content) -> Any:
    return (
        T.company_id == company,
        T.code == c.code,
        T.language == c.language,
        T.contract_type == c.contract_type,
    )


@router.get("/contract-templates")
def listing(
    db: DB,
    principal: Current,
    response: Response,
    mode: Literal["view", "manage", "legal", "publish"] = "view",
) -> list[dict[str, Any]]:
    principal.require(
        {"view": "contract.view", "manage": MANAGE, "legal": LEGAL, "publish": PUBLISH}[mode],
        company=mode != "view",
    )
    response.headers["Cache-Control"] = "private, no-store"
    query = select(T).where(T.company_id == principal.user.company_id)
    if mode == "view":
        query = query.where(T.state == "active")
    return [
        dict(
            id=t.id,
            state=t.state,
            edition=t.edition,
            version_no=t.version_no,
            sha256=t.sha256,
            content=t.content,
            created_by=t.created_by,
            reviewer=t.reviewer,
            publisher=t.publisher,
            review_evidence=t.review_evidence if mode != "view" else None,
        )
        for t in db.scalars(query.order_by(T.created_at.desc(), T.edition.desc()))
    ]


@router.post("/contract-templates", status_code=201)
def propose(
    data: Proposal, db: DB, principal: Current, request: Request, key: Idempotency
) -> Response:
    principal.require(MANAGE, company=True)
    rates.lock_company(db, principal.user.company_id)
    current_principal(request, db).require(MANAGE, company=True)

    def work(tx: Session, actor: Actor) -> Success:
        c = data.content
        try:
            standards(tx, actor.company_id, c)
        except ValueError as exc:
            raise Denied(actor.company_id, "INVALID_PACK") from exc
        latest = tx.scalar(select(func.max(T.edition)).where(*group(actor.company_id, c))) or 0
        if latest != data.version_no:
            raise Denied(actor.company_id, "STALE_EDITION")
        t = T(
            company_id=actor.company_id,
            code=c.code,
            language=c.language,
            contract_type=c.contract_type,
            state="draft",
            synthetic=c.synthetic,
            edition=latest + 1,
            content=c.model_dump(mode="json"),
            sha256=fingerprint(c),
            created_by=actor.user_id,
            updated_by=actor.user_id,
        )
        tx.add(t)
        record(tx, request, actor, t, "created", t.sha256)
        return Success("contract_content_template", t.id, status_code=201)

    return execute(
        db,
        request,
        "propose",
        "contract_content_template",
        ROOT,
        data.model_dump(mode="json"),
        work,
    )


@router.post("/contract-templates/{id}/actions")
def decision(
    id: UUID, data: Decision, db: DB, principal: Current, request: Request, key: Idempotency
) -> Response:
    before, after, permission = {
        "submit": ("draft", "pending", MANAGE),
        "review": ("pending", "approved", LEGAL),
        "activate": ("approved", "active", PUBLISH),
        "disable": ("active", "disabled", PUBLISH),
    }[data.action]
    principal.require(permission, company=True)
    rates.lock_company(db, principal.user.company_id)
    current_principal(request, db).require(permission, company=True)

    def work(tx: Session, actor: Actor) -> Success:
        t = tx.scalar(
            select(T).where(T.company_id == actor.company_id, T.id == id).with_for_update()
        )
        if not t:
            raise ApiError(ErrorCode.NOT_FOUND)
        content = Content.model_validate(t.content)
        if (
            t.version_no != data.version_no
            or t.state != before
            or t.sha256 != data.sha256
            or t.sha256 != fingerprint(content)
        ):
            raise Denied(id, "STALE_TEMPLATE")
        user = actor.user_id
        if t.synthetic:
            raise Denied(id, "SAMPLE_ONLY")
        if data.action == "submit" and user != t.created_by:
            raise Denied(id, "NOT_AUTHOR")
        if data.action == "review":
            if user == t.created_by:
                raise Denied(id, "SELF_REVIEW")
            t.reviewer = user
            t.review_evidence = data.reason
        if data.action == "activate":
            try:
                standards(tx, actor.company_id, content)
            except ValueError as exc:
                raise Denied(id, "INVALID_PACK") from exc
            if user in (t.created_by, t.reviewer):
                raise Denied(id, "PUBLISHER_CONFLICT")
            if tx.scalar(
                select(T.id).where(*group(actor.company_id, content), T.state == "active")
            ):
                raise Denied(id, "DISABLE_PREVIOUS_FIRST")
            t.publisher = user
        t.state = after
        t.version_no += 1
        t.updated_by = user
        record(tx, request, actor, t, after, data.reason)
        return Success("contract_content_template", id)

    return execute(
        db,
        request,
        data.action,
        "contract_content_template",
        ROOT + "/{id}/actions",
        data.model_dump(mode="json"),
        work,
        id,
    )
