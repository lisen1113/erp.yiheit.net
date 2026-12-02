"""Detect elevated bank management reads using existing audit and security events."""

import os
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from yihe_api.audit.models import AuditLog, SecurityEvent
from yihe_api.audit.service import Actor, current_trace

FULL_VIEW = "company_bank_account.full_account_number_viewed"
BULK_VIEW = "BANK_ACCOUNT_BULK_FULL_VIEW"


def detect_bulk_full_view(db: Session, actor: Actor) -> None:
    window = int(os.environ.get("ERP_BANK_BULK_VIEW_WINDOW_MINUTES", "10"))
    limit = int(os.environ.get("ERP_BANK_BULK_VIEW_DISTINCT_LIMIT", "5"))
    if not 1 <= window <= 1440 or not 2 <= limit <= 10000:
        raise RuntimeError("Invalid bank full-view detection configuration")
    cutoff = datetime.now(UTC) - timedelta(minutes=window)
    db.flush()
    count = (
        db.scalar(
            select(func.count(func.distinct(AuditLog.entity_id))).where(
                AuditLog.company_id == actor.company_id,
                AuditLog.actor_user_id == actor.user_id,
                AuditLog.action == FULL_VIEW,
                AuditLog.result == "SUCCESS",
                AuditLog.occurred_at >= cutoff,
            )
        )
        or 0
    )
    if count < limit:
        return
    already_reported = db.scalar(
        select(SecurityEvent.id)
        .where(
            SecurityEvent.company_id == actor.company_id,
            SecurityEvent.user_id == actor.user_id,
            SecurityEvent.event_type == BULK_VIEW,
            SecurityEvent.occurred_at >= cutoff,
        )
        .limit(1)
    )
    if not already_reported:
        db.add(
            SecurityEvent(
                company_id=actor.company_id,
                user_id=actor.user_id,
                session_id=actor.session_id,
                company_resolution="AUTHENTICATED_USER",
                trace_id=current_trace(),
                event_type=BULK_VIEW,
                result="FAILURE",
                request_method="GET",
                request_path="/api/v1/company-bank-accounts/{id}/full-account-number",
                details={"item_count": count},
            )
        )
