"""Price selection and the scoped low-price approval policy."""

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID
from zoneinfo import ZoneInfo


class PriceType(StrEnum):
    GUIDE_RETAIL = "GUIDE_RETAIL"
    CHANNEL = "CHANNEL"
    MIN_FLOOR = "MIN_FLOOR"


def business_date(now: datetime | None = None) -> date:
    instant = now if now is not None else datetime.now(UTC)
    if instant.utcoffset() is None:
        raise ValueError("An aware timestamp is required")
    return instant.astimezone(ZoneInfo("Asia/Shanghai")).date()


def reference_priority(*, channel_customer: bool) -> tuple[PriceType, ...]:
    if channel_customer:
        return PriceType.CHANNEL, PriceType.GUIDE_RETAIL
    return (PriceType.GUIDE_RETAIL,)


@dataclass(frozen=True)
class PriceAssessment:
    below_floor: bool
    floor_difference: Decimal | None
    negative_margin_warning: bool


def assess_price(
    actual_price: Decimal,
    floor: Decimal | None,
    *,
    negative_margin: bool = False,
) -> PriceAssessment:
    below_floor = floor is not None and actual_price < floor
    return PriceAssessment(
        below_floor=below_floor,
        floor_difference=floor - actual_price if below_floor and floor is not None else None,
        negative_margin_warning=negative_margin,
    )


@dataclass(frozen=True)
class LowPriceApproval:
    reason: str
    self_approved: bool
    audit_reason: str


def authorize_low_price(
    *,
    applicant: UUID,
    approver: UUID,
    shipment_owner: UUID | None,
    has_effective_product_scope: bool,
    reason: str,
) -> LowPriceApproval:
    """Call with scope and shipment ownership resolved by trusted domain services."""
    reason = reason.strip()
    if not reason:
        raise ValueError("PRICE_APPROVAL_REASON_REQUIRED")
    if not has_effective_product_scope:
        raise PermissionError("PRODUCT_OWNER_SCOPE_REQUIRED")
    self_approved = applicant == approver
    if self_approved and shipment_owner != approver:
        raise PermissionError("PRICE_SELF_APPROVAL_FORBIDDEN")
    return LowPriceApproval(
        reason=reason,
        self_approved=self_approved,
        audit_reason=(
            "SELF_APPROVED_BY_PRODUCT_OWNER" if self_approved else "PRODUCT_OWNER_APPROVED"
        ),
    )
