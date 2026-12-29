import hashlib
import json
from typing import Any
from uuid import UUID

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from yihe_api.audit.service import Actor, Category, audit_change
from yihe_api.errors import ErrorCode
from yihe_api.idempotency.service import FinalFailure
from yihe_api.tracing import current_trace_id

from .models import ApprovalEvent as Event


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def last(db: Session, c: UUID, key: UUID, kind: str) -> Event | None:
    return db.scalar(
        select(Event)
        .where(Event.company_id == c, Event.stream_id == key, Event.kind == kind)
        .order_by(Event.version_no.desc())
        .limit(1)
    )


def record(
    db: Session,
    request: Request,
    a: Actor,
    key: UUID,
    kind: str,
    n: int,
    action: str,
    reason: str,
    data: dict[str, Any],
) -> Event:
    if not reason.strip():
        raise FinalFailure(ErrorCode.VALIDATION_ERROR)
    e = Event(
        company_id=a.company_id,
        created_by=a.user_id,
        updated_by=a.user_id,
        stream_id=key,
        kind=kind,
        version_no=n + 1,
        action=action,
        reason=reason,
        trace_id=current_trace_id(),
        snapshot=data,
    )
    db.add(e)
    db.flush()
    audit_change(
        db,
        actor=a,
        request=request,
        company_id=a.company_id,
        category=Category.BUSINESS,
        action="quotation." + action,
        entity_type="quotation_approval",
        entity_id=e.id,
        metadata={"related_id": key},
    )
    return e
