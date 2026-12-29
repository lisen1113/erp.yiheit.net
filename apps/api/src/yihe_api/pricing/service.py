"""Resolve a SKU price without using cost or customer naming conventions."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from yihe_api.audit.service import Actor, Category, audit_change
from yihe_api.master_data.customer_models import CustomerProfile
from yihe_api.pricing.models import PriceSnapshot, PriceVersion, ProductOwnerAssignment
from yihe_api.pricing.policy import (
    PriceType,
    assess_price,
    authorize_low_price,
    business_date,
    reference_priority,
)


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


@dataclass(frozen=True)
class PriceCapture:
    """Trusted context supplied by a future document service for a specific line/version."""

    sku_id: UUID
    document_line_version_id: UUID
    channel_customer: bool
    actual_price: Decimal
    tax_rate: Decimal | None = None


@dataclass(frozen=True)
class DocumentApprovalIdentity:
    applicant_id: UUID | None
    shipment_owner_id: UUID | None


# Registered only by the document module once it can read governed ownership facts.
DOCUMENT_APPROVAL_IDENTITY: (
    Callable[[Session, UUID, UUID, UUID], DocumentApprovalIdentity | None] | None
) = None


@dataclass(frozen=True)
class BoundPriceApproval:
    applicant: UUID
    owner: UUID
    signer: UUID
    id: UUID
    at: str
    reason: str


def capture_price_snapshot(
    db: Session,
    actor: Actor,
    context: PriceCapture,
    *,
    approval_reason: str | None = None,
    bound: BoundPriceApproval | None = None,
    negative_margin: bool = False,
) -> PriceSnapshot:
    now = datetime.now(UTC)
    day = business_date(now)
    prices = effective_prices(
        db,
        actor.company_id,
        context.sku_id,
        channel_customer=context.channel_customer,
        as_of=day,
    )
    reference, floor = prices.reference, prices.floor
    floor_amount = floor.unit_price_excl_tax if floor else None
    assessment = assess_price(context.actual_price, floor_amount, negative_margin=negative_margin)
    approval = None
    approval_id = None
    identity = None
    signer = bound.signer if bound else actor.user_id
    if bound and (not assessment.below_floor or bound.applicant != actor.user_id):
        raise PermissionError("STALE_APPROVAL")
    if assessment.below_floor:
        if bound:
            approval_reason = bound.reason
        if approval_reason is None:
            raise PermissionError("LOW_PRICE_APPROVAL_REQUIRED")
        resolver = DOCUMENT_APPROVAL_IDENTITY
        if bound:
            identity = DocumentApprovalIdentity(bound.applicant, bound.owner)
        if not bound and (
            resolver is None
            or (
                identity := resolver(
                    db, actor.company_id, context.document_line_version_id, context.sku_id
                )
            )
            is None
            or identity.applicant_id is None
            or identity.shipment_owner_id is None
        ):
            raise PermissionError("DOCUMENT_APPROVAL_IDENTITY_REQUIRED")
        if not identity or not identity.applicant_id or not identity.shipment_owner_id:
            raise PermissionError("DOCUMENT_APPROVAL_IDENTITY_REQUIRED")
        scopes = db.scalar(
            select(ProductOwnerAssignment.id)
            .where(
                ProductOwnerAssignment.company_id == actor.company_id,
                ProductOwnerAssignment.product_owner_user_id == signer,
                ProductOwnerAssignment.sku_id == context.sku_id,
                ProductOwnerAssignment.effective_from <= day,
                or_(
                    ProductOwnerAssignment.effective_to.is_(None),
                    ProductOwnerAssignment.effective_to >= day,
                ),
                ProductOwnerAssignment.is_active.is_(True),
            )
            .limit(1)
        )
        approval = authorize_low_price(
            applicant=identity.applicant_id,
            approver=signer,
            shipment_owner=identity.shipment_owner_id,
            has_effective_product_scope=scopes is not None,
            reason=approval_reason,
        )
        approval_id = bound.id if bound else uuid4()
    snapshot = PriceSnapshot(
        company_id=actor.company_id,
        sku_id=context.sku_id,
        captured_at=now,
        decision={
            "document_line_version_id": str(context.document_line_version_id),
            "price_list_id": str(reference.price_list_id) if reference else None,
            "price_type": reference.price_type if reference else None,
            "price_version": reference.price_version if reference else None,
            "applicability_scope": reference.applicability_scope if reference else "COMPANY",
            "effective_date": reference.effective_date.isoformat() if reference else None,
            "expiry_date": reference.expiry_date.isoformat()
            if reference and reference.expiry_date
            else None,
            "currency_code": "CNY",
            "reference_unit_price_excl_tax": str(reference.unit_price_excl_tax)
            if reference
            else None,
            "actual_quoted_unit_price_excl_tax": str(context.actual_price),
            "tax_rate": str(context.tax_rate) if context.tax_rate is not None else None,
            "min_floor_price_excl_tax": str(floor_amount) if floor_amount is not None else None,
            "min_floor_price_version": floor.price_version if floor else None,
            "low_price_approval_status": "APPROVED" if approval else "NOT_REQUIRED",
            "low_price_approval_id": str(approval_id) if approval_id else None,
            "self_approved_by_product_owner": approval.self_approved if approval else False,
            "approval_reason": approval.reason if approval else None,
            "approved_by": str(signer) if approval else None,
            "approved_at": bound.at if bound else now.isoformat() if approval else None,
            "applicant_id": str(identity.applicant_id) if identity else None,
            "floor_difference": str(assessment.floor_difference)
            if assessment.below_floor
            else None,
            "negative_margin_warning": assessment.negative_margin_warning,
        },
    )
    db.add(snapshot)
    db.flush()
    if approval and identity:
        audit_change(
            db,
            actor=actor,
            company_id=actor.company_id,
            category=Category.MASTER_DATA,
            action="price_snapshot.low_price_approved",
            entity_type="price_snapshot",
            entity_id=snapshot.id,
            reason=approval.audit_reason,
            metadata={"related_id": context.sku_id, "maker_id": identity.applicant_id},
        )
    return snapshot


class PricingCustomerNotFound(LookupError):
    """Customer is unavailable within the current company."""


def customer_uses_channel_price(db: Session, company_id: UUID, customer_id: UUID) -> bool:
    customer = db.scalar(
        select(CustomerProfile).where(
            CustomerProfile.id == customer_id,
            CustomerProfile.company_id == company_id,
            CustomerProfile.is_deleted.is_(False),
        )
    )
    if customer is None:
        raise PricingCustomerNotFound
    return customer.is_channel_customer


def capture_customer_price_snapshot(
    db: Session,
    actor: Actor,
    *,
    customer_id: UUID,
    sku_id: UUID,
    document_line_version_id: UUID,
    actual_price: Decimal,
    tax_rate: Decimal | None = None,
    approval_reason: str | None = None,
    bound: BoundPriceApproval | None = None,
    negative_margin: bool = False,
) -> PriceSnapshot:
    """Capture a decision using the governed customer classification."""
    return capture_price_snapshot(
        db,
        actor,
        PriceCapture(
            sku_id=sku_id,
            document_line_version_id=document_line_version_id,
            channel_customer=customer_uses_channel_price(db, actor.company_id, customer_id),
            actual_price=actual_price,
            tax_rate=tax_rate,
        ),
        approval_reason=approval_reason,
        bound=bound,
        negative_margin=negative_margin,
    )


def read_price_snapshot(db: Session, company_id: UUID, snapshot_id: UUID) -> PriceSnapshot | None:
    """Read the original decision without resolving current prices."""
    return db.scalar(
        select(PriceSnapshot).where(
            PriceSnapshot.id == snapshot_id, PriceSnapshot.company_id == company_id
        )
    )
