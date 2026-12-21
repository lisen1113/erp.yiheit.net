"""Explain duplicate candidates and evaluate both sides under SKU locks."""

import hashlib
import json
from collections.abc import Callable
from difflib import SequenceMatcher
from typing import Any, Literal
from unicodedata import normalize
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from yihe_api.errors import ApiError, ErrorCode
from yihe_api.product_categories.router import lineage, load, one, rules
from yihe_api.product_categories.schema import validate_attributes
from yihe_api.product_dedup.models import ProductAlias
from yihe_api.product_descriptions.models import DescriptionSnapshot
from yihe_api.products.models import (
    LegacyProductMap,
    ProductBrand,
    ProductSKU,
    ProductSPU,
    TaxVersion,
)
from yihe_api.products.service import get
from yihe_api.products.tracking import has_persisted_product_transactions, lock_product_sku

Fact = Literal["PRESENT", "VERIFIED_NONE", "UNKNOWN"]
Domain = Literal["inventory", "serial", "batch", "open_orders", "historical"]
DOMAINS: tuple[Domain, ...] = ("inventory", "serial", "batch", "open_orders", "historical")

# Register a provider only after it can verify its entire domain under the shared SKU lock.
FACT_PROVIDERS: dict[Domain, Callable[[Session, ProductSKU], Fact]] = {}


def normalized(value: str) -> str:
    return " ".join(normalize("NFKC", value).casefold().split())


def attributes(value: Any) -> Any:
    if isinstance(value, str):
        return normalized(value)
    if isinstance(value, list):
        return [attributes(item) for item in value]
    if isinstance(value, dict):
        return {key: attributes(item) for key, item in value.items()}
    return value


def digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def fingerprint(sku: ProductSKU, spu: ProductSPU, required: list[str]) -> str | None:
    if not required or any(key not in sku.attributes for key in required):
        return None
    data = [
        str(sku.brand_id),
        normalized(spu.name),
        [(key, attributes(sku.attributes[key])) for key in sorted(required)],
    ]
    return digest(data)


class SkuIdentity(BaseModel):
    id: UUID
    sku_no: str
    name: str
    manufacturer_part_no: str | None
    brand_id: UUID
    brand: str
    spu_id: UUID
    model: str
    tracking_mode: str
    version_no: int
    status: str
    active: bool


class Candidate(BaseModel):
    sku: SkuIdentity
    reason: Literal["EXACT_MPN", "SPEC_FINGERPRINT", "SUSPECTED_DUPLICATE"]
    differing_fields: list[str]


class Impact(BaseModel):
    source: SkuIdentity
    target: SkuIdentity
    differing_fields: list[str]
    source_mappings: int
    target_mappings: int
    source_snapshots: int
    target_snapshots: int
    source_facts: dict[Domain, Fact]
    target_facts: dict[Domain, Fact]
    blockers: list[str]
    fingerprint: str


def identity(sku: ProductSKU, spu: ProductSPU, brand: ProductBrand) -> SkuIdentity:
    return SkuIdentity(
        id=sku.id,
        sku_no=sku.sku_no,
        name=sku.approved_name_cn,
        manufacturer_part_no=sku.manufacturer_part_no,
        brand_id=sku.brand_id,
        brand=brand.name,
        spu_id=spu.id,
        model=spu.name,
        tracking_mode=sku.tracking_mode,
        version_no=sku.version_no,
        status=sku.status,
        active=sku.is_active,
    )


def differences(source: ProductSKU, target: ProductSKU, a: ProductSPU, b: ProductSPU) -> list[str]:
    fields = {
        "brand": (source.brand_id, target.brand_id),
        "mpn": (
            normalized(source.manufacturer_part_no or ""),
            normalized(target.manufacturer_part_no or ""),
        ),
        "model": (normalized(a.name), normalized(b.name)),
        "category": (a.category_id, b.category_id),
        "product_type": (a.product_type, b.product_type),
        "tracking_mode": (source.tracking_mode, target.tracking_mode),
        "unit": (source.unit_id, target.unit_id),
        "tax_rate": (source.default_tax_rate, target.default_tax_rate),
    }
    result = [key for key, (left, right) in fields.items() if left != right]
    left_attrs, right_attrs = attributes(source.attributes), attributes(target.attributes)
    result.extend(
        f"attr.{key}"
        for key in sorted(left_attrs.keys() | right_attrs.keys())
        if key not in left_attrs
        or key not in right_attrs
        or digest(left_attrs[key]) != digest(right_attrs[key])
    )
    return result


def candidates(
    db: Session, company: UUID, sku_id: UUID, *, eligible: set[UUID] | None = None
) -> list[Candidate]:
    if eligible is not None and not eligible:
        return []
    source = get(db, ProductSKU, company, sku_id)
    spu = get(db, ProductSPU, company, source.spu_id)
    brand = get(db, ProductBrand, company, source.brand_id)
    rows = load(db, company)
    category_rules = rules(lineage(rows, one(rows, spu.category_id)))
    required = category_rules["required"]
    source_fp = fingerprint(source, spu, required)
    mpn = normalized(source.manufacturer_part_no or "")
    name = normalized(source.approved_name_cn)
    alias_query = select(ProductAlias.sku_id).where(
        ProductAlias.company_id == company,
        ProductAlias.normalized_text.in_([name, normalized(source.sku_no)]),
    )
    alias_ids = {
        canonical_sku(db, company, get(db, ProductSKU, company, alias_id))[0].id
        for alias_id in set(db.scalars(alias_query))
    }
    matches: list[Candidate] = []
    query = (
        select(ProductSKU, ProductSPU)
        .join(ProductSPU, (ProductSPU.id == ProductSKU.spu_id) & (ProductSPU.company_id == company))
        .where(
            ProductSKU.company_id == company,
            ProductSKU.brand_id == source.brand_id,
            ProductSKU.id != sku_id,
            ProductSKU.status == "ACTIVE",
            ProductSKU.is_active.is_(True),
            ProductSKU.is_deleted.is_(False),
        )
        .order_by(ProductSKU.sku_no)
        .execution_options(yield_per=200)
    )
    if eligible is not None:
        query = query.where(ProductSKU.id.in_(eligible))
    for sku, model in db.execute(query):
        other_mpn = normalized(sku.manufacturer_part_no or "")
        other_name = normalized(sku.approved_name_cn)
        reason: Literal["EXACT_MPN", "SPEC_FINGERPRINT", "SUSPECTED_DUPLICATE"]
        if mpn and mpn == other_mpn:
            reason = "EXACT_MPN"
        elif (
            not (mpn and other_mpn)
            and source_fp
            and model.category_id == spu.category_id
            and source_fp == fingerprint(sku, model, required)
        ):
            reason = "SPEC_FINGERPRINT"
        elif (
            sku.id in alias_ids
            or SequenceMatcher(None, name, other_name, autojunk=False).ratio() >= 0.85
        ):
            reason = "SUSPECTED_DUPLICATE"
        else:
            continue
        matches.append(
            Candidate(
                sku=identity(sku, model, brand),
                reason=reason,
                differing_fields=differences(source, sku, spu, model),
            )
        )
    ranking = {"EXACT_MPN": 0, "SPEC_FINGERPRINT": 1, "SUSPECTED_DUPLICATE": 2}
    return sorted(matches, key=lambda match: (ranking[match.reason], match.sku.sku_no))[:100]


def facts(db: Session, sku: ProductSKU) -> dict[Domain, Fact]:
    result: dict[Domain, Fact] = {}
    for domain in DOMAINS:
        provider = FACT_PROVIDERS.get(domain)
        result[domain] = provider(db, sku) if provider else "UNKNOWN"
    if has_persisted_product_transactions(db, sku):
        result["historical"] = "PRESENT"
    return result


def tax_blocker(source: TaxVersion | None, target: TaxVersion | None) -> str | None:
    if source is None or target is None:
        return "TAX_SOURCE_UNVERIFIED"
    if source.code != target.code:
        return "TAX_CODE_DIFFERENT"
    if source.rate != target.rate:
        return "TAX_RATE_DIFFERENT"
    return None


def analyze(
    db: Session, company: UUID, source_id: UUID, target_id: UUID
) -> tuple[Impact, ProductSKU, ProductSKU]:
    if source_id == target_id:
        raise ApiError(ErrorCode.CONFLICT)
    rows = load(db, company, lock=True)
    skus = {id: lock_product_sku(db, company, id) for id in sorted([source_id, target_id])}
    source, target = skus[source_id], skus[target_id]
    a = get(db, ProductSPU, company, source.spu_id)
    b = get(db, ProductSPU, company, target.spu_id)
    source_brand = get(db, ProductBrand, company, source.brand_id)
    target_brand = get(db, ProductBrand, company, target.brand_id)
    diff = differences(source, target, a, b)
    blockers = []
    if source.status == "MERGED":
        blockers.append("SOURCE_MERGED")
    if target.status == "MERGED" or not target.is_active:
        blockers.append("TARGET_NOT_ACTIVE")
    if (
        not b.is_active
        or not target_brand.is_active
        or not all(row.is_active for row in lineage(rows, one(rows, b.category_id)))
    ):
        blockers.append("TARGET_CATALOG_INACTIVE")
    for key in ("brand", "tracking_mode", "unit", "tax_rate", "product_type"):
        if key in diff:
            blockers.append(f"{key.upper()}_DIFFERENT")
    versions = {
        v.id: v
        for v in db.scalars(
            select(TaxVersion).where(
                TaxVersion.company_id == company,
                TaxVersion.id.in_([source.tax_version_id, target.tax_version_id]),
            )
        )
    }
    left = versions.get(source.tax_version_id) if source.tax_version_id else None
    right = versions.get(target.tax_version_id) if target.tax_version_id else None
    issue = tax_blocker(left, right)
    if issue and issue not in blockers:
        blockers.append(issue)
    if issue == "TAX_CODE_DIFFERENT":
        diff.append("tax_code")
    if "mpn" in diff and source.manufacturer_part_no and target.manufacturer_part_no:
        blockers.append("MPN_DIFFERENT")
    if any(key in diff for key in ("model", "category")) or any(
        key.startswith("attr.") for key in diff
    ):
        blockers.append("SPECIFICATIONS_DIFFERENT")
    if not (source.manufacturer_part_no and target.manufacturer_part_no):
        required = rules(lineage(rows, one(rows, a.category_id)))["required"]
        source_fingerprint = fingerprint(source, a, required)
        if not source_fingerprint or source_fingerprint != fingerprint(target, b, required):
            blockers.append("SPECIFICATIONS_UNVERIFIED")
    for sku, model in ((source, a), (target, b)):
        schema = rules(lineage(rows, one(rows, model.category_id)))
        if validate_attributes(schema, sku.attributes):
            blockers.append("INVALID_SPECIFICATIONS")
            break
    source_facts, target_facts = facts(db, source), facts(db, target)
    for domain in DOMAINS:
        status = {source_facts[domain], target_facts[domain]}
        if "PRESENT" in status:
            blockers.append(f"{domain.upper()}_PRESENT")
        if "UNKNOWN" in status:
            blockers.append(f"{domain.upper()}_UNKNOWN")

    def mapping_count(sku: ProductSKU) -> int:
        return (
            db.scalar(
                select(func.count())
                .select_from(LegacyProductMap)
                .where(
                    LegacyProductMap.company_id == company, LegacyProductMap.target_sku_id == sku.id
                )
            )
            or 0
        )

    def snapshot_count(sku: ProductSKU) -> int:
        return (
            db.scalar(
                select(func.count())
                .select_from(DescriptionSnapshot)
                .where(
                    DescriptionSnapshot.company_id == company, DescriptionSnapshot.sku_id == sku.id
                )
            )
            or 0
        )

    impact = Impact(
        source=identity(source, a, source_brand),
        target=identity(target, b, target_brand),
        differing_fields=diff,
        source_mappings=mapping_count(source),
        target_mappings=mapping_count(target),
        source_snapshots=snapshot_count(source),
        target_snapshots=snapshot_count(target),
        source_facts=source_facts,
        target_facts=target_facts,
        blockers=blockers,
        fingerprint="",
    )
    impact.fingerprint = digest(
        {
            **impact.model_dump(mode="json", exclude={"fingerprint"}),
            "tax_versions": [str(source.tax_version_id), str(target.tax_version_id)],
            "source_attributes": source.attributes,
            "target_attributes": target.attributes,
            "models": [a.version_no, b.version_no],
            "brands": [source_brand.version_no, target_brand.version_no],
            "schema": [rules(lineage(rows, one(rows, model.category_id))) for model in (a, b)],
        }
    )
    return impact, source, target


def canonical_sku(db: Session, company: UUID, sku: ProductSKU) -> tuple[ProductSKU, list[UUID]]:
    visited: list[UUID] = []
    while sku.redirect_sku_id is not None:
        if sku.id in visited:
            raise ApiError(ErrorCode.CONFLICT)
        visited.append(sku.id)
        sku = get(db, ProductSKU, company, sku.redirect_sku_id)
    return sku, visited
