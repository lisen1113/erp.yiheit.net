"""Resolve a SKU price without using cost or customer naming conventions."""

from dataclasses import dataclass
from datetime import date
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from yihe_api.pricing.models import PriceVersion
from yihe_api.pricing.policy import PriceType, business_date, reference_priority


@dataclass(frozen=True)
class EffectivePrices:
    reference: PriceVersion | None
    floor: PriceVersion | None

    @property
    def status(self) -> str:
        return "ACTIVE_PRICE" if self.reference is not None else "NO_ACTIVE_PRICE"


def effective_prices(
    db: Session,
    company_id: UUID,
    sku_id: UUID,
    *,
    channel_customer: bool,
    as_of: date | None = None,
) -> EffectivePrices:
    day = as_of or business_date()
    rows = db.scalars(
        select(PriceVersion).where(
            PriceVersion.company_id == company_id,
            PriceVersion.sku_id == sku_id,
            PriceVersion.approval_status == "PUBLISHED",
            PriceVersion.historical.is_(False),
            PriceVersion.effective_date <= day,
            or_(PriceVersion.expiry_date.is_(None), PriceVersion.expiry_date >= day),
        )
    )
    by_type = {row.price_type: row for row in rows}
    reference = next(
        (
            by_type[kind]
            for kind in reference_priority(channel_customer=channel_customer)
            if kind in by_type
        ),
        None,
    )
    return EffectivePrices(reference, by_type.get(PriceType.MIN_FLOOR))
