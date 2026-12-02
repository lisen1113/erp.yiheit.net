"""Company-scoped impact analysis for changes to the current category tree."""

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from yihe_api.product_categories.models import ProductCategory
from yihe_api.product_categories.schema import (
    Schema,
    compatibility,
    effective_schema,
    validate_attributes,
    validate_schema,
)
from yihe_api.products.models import ProductSKU, ProductSPU
from yihe_api.products.tracking import has_persisted_product_transactions

Action = Literal["move", "disable", "schema"]
FactStatus = Literal["PRESENT", "VERIFIED_NONE", "UNKNOWN"]


# Set by application assembly only after every historical fact domain is connected.
FACT_COVERAGE: Callable[[Session, UUID], bool] | None = None


class CategoryImpact(BaseModel):
    affected_category_count: int
    direct_spu_count: int
    affected_spu_count: int
    affected_sku_count: int
    active_tradable_sku_count: int
    incompatible_skus: dict[UUID, dict[str, str]]
    changed_schema_categories: list[UUID]
    schema_compatibility: dict[UUID, str]
    future_defaults: dict[UUID, dict[str, str | None]]
    existing_sku_defaults_preserved: Literal[True] = True
    known_transaction_skus: list[UUID]
    inventory_quantity: Literal["UNKNOWN"] = "UNKNOWN"
    sales_history: Literal["UNKNOWN"] = "UNKNOWN"
    purchase_history: Literal["UNKNOWN"] = "UNKNOWN"
    reporting_scope: Literal["UNKNOWN"] = "UNKNOWN"
    historical_facts: FactStatus
    risk: Literal["LOW", "REVIEW", "BLOCKED"]
    blockers: list[str]
    fingerprint: str


def analyze_category_impact(
    db: Session,
    rows: dict[UUID, ProductCategory],
    category: ProductCategory,
    action: Action,
    *,
    parent_id: UUID | None = None,
    proposed_schema: Schema | None = None,
) -> CategoryImpact:
    subtree = {category.id}
    while expanded := {row.id for row in rows.values() if row.parent_id in subtree} - subtree:
        subtree.update(expanded)

    def schema(id: UUID, projected: bool) -> Schema:
        path = []
        seen = set()
        cursor: UUID | None = id
        while cursor is not None:
            if cursor in seen:
                raise ValueError("category cycle")
            seen.add(cursor)
            row = rows[cursor]
            candidate = proposed_schema if projected and cursor == category.id else None
            path.append(row.attribute_schema if candidate is None else candidate)
            cursor = (
                parent_id
                if projected and action == "move" and cursor == category.id
                else row.parent_id
            )
        result = validate_schema(path[-1])
        for local in reversed(path[:-1]):
            result = effective_schema(result, local)
        return result

    spus = list(
        db.scalars(
            select(ProductSPU)
            .where(
                ProductSPU.company_id == category.company_id,
                ProductSPU.category_id.in_(subtree),
                ProductSPU.is_deleted.is_(False),
            )
            .order_by(ProductSPU.id)
        )
    )
    category_by_spu = {spu.id: spu.category_id for spu in spus}
    skus = list(
        db.scalars(
            select(ProductSKU)
            .where(
                ProductSKU.company_id == category.company_id,
                ProductSKU.spu_id.in_(category_by_spu),
                ProductSKU.is_deleted.is_(False),
            )
            .order_by(ProductSKU.id)
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        )
    )
    blockers: list[str] = []
    changed: dict[UUID, str] = {}
    invalid: dict[UUID, dict[str, str]] = {}
    if action != "disable":
        try:
            projected = {id: schema(id, True) for id in sorted(subtree)}
            for id, after in projected.items():
                before = schema(id, False)
                if before != after:
                    changed[id] = compatibility(before, after)
            for sku in skus:
                errors = validate_attributes(projected[category_by_spu[sku.spu_id]], sku.attributes)
                if errors:
                    invalid[sku.id] = errors
        except (ValueError, KeyError):
            blockers.append("INVALID_DESTINATION_OR_SCHEMA")
    facts = [sku.id for sku in skus if has_persisted_product_transactions(db, sku)]
    coverage = FACT_COVERAGE is not None and FACT_COVERAGE(db, category.company_id)
    historical: FactStatus = "PRESENT" if facts else "VERIFIED_NONE" if coverage else "UNKNOWN"
    if action == "move" and spus and historical == "UNKNOWN":
        blockers.append("HISTORICAL_FACTS_UNKNOWN")
    if action == "move" and facts:
        blockers.append("HISTORICAL_TRANSACTIONS")
    if action == "disable" and (spus or any(rows[id].is_active for id in subtree - {category.id})):
        blockers.append("ACTIVE_CHILD_OR_PRODUCT_REFERENCE")
    if invalid:
        blockers.append("INCOMPATIBLE_SKU_ATTRIBUTES")
    evidence: dict[str, Any] = {
        "operation": action,
        "category": category.id,
        "parent": parent_id,
        "schema": proposed_schema,
        "tree": [(row.id, row.version_no) for row in sorted(rows.values(), key=lambda row: row.id)],
        "spus": [(spu.id, spu.version_no) for spu in spus],
        "skus": [(sku.id, sku.version_no) for sku in skus],
        "facts": facts,
        "blocks": blockers,
    }
    digest = hashlib.sha256(json.dumps(evidence, sort_keys=True, default=str).encode()).hexdigest()
    return CategoryImpact(
        affected_category_count=len(subtree),
        direct_spu_count=sum(spu.category_id == category.id for spu in spus),
        affected_spu_count=len(spus),
        affected_sku_count=len(skus),
        active_tradable_sku_count=sum(
            sku.is_active and (sku.allow_sale or sku.allow_purchase) for sku in skus
        ),
        incompatible_skus=invalid,
        changed_schema_categories=list(changed),
        schema_compatibility=changed,
        future_defaults={
            id: {
                "unit_id": str(rows[id].default_unit_id) if rows[id].default_unit_id else None,
                "tax_rate": str(rows[id].default_tax_rate)
                if rows[id].default_tax_rate is not None
                else "0.13",
                "tracking_mode": rows[id].default_tracking_mode or "quantity",
            }
            for id in sorted(subtree)
        },
        known_transaction_skus=facts,
        historical_facts=historical,
        risk="BLOCKED" if blockers else "REVIEW" if spus else "LOW",
        blockers=blockers,
        fingerprint=digest,
    )


@dataclass(frozen=True)
class HistoricalCategory:
    """Capture into the posting fact under the category lock, in the posting transaction."""

    sku_id: UUID
    category_id: UUID
    category_path: tuple[tuple[UUID, str], ...]
    version_no: int


def capture_historical_category(db: Session, company_id: UUID, sku_id: UUID) -> HistoricalCategory:
    from yihe_api.product_categories.router import lineage, load, one
    from yihe_api.products.tracking import lock_product_sku

    rows = load(db, company_id, lock=True)
    sku = lock_product_sku(db, company_id, sku_id)
    category_id = db.scalars(
        select(ProductSPU.category_id).where(
            ProductSPU.id == sku.spu_id,
            ProductSPU.company_id == company_id,
            ProductSPU.is_deleted.is_(False),
        )
    ).one()
    row = one(rows, category_id)
    return HistoricalCategory(
        sku.id, row.id, tuple((item.id, item.name) for item in lineage(rows, row)), row.version_no
    )
