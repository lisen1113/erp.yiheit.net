"""Resolve descriptions from the current product master and capture immutable text."""

from typing import Any
from uuid import UUID

from fastapi import Request
from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from yihe_api.audit.service import Actor, Category, audit_change
from yihe_api.errors import ApiError, ErrorCode
from yihe_api.idempotency.service import FinalFailure
from yihe_api.product_categories.models import ProductCategory as Row
from yihe_api.product_categories.router import lineage, load, one, rules
from yihe_api.product_categories.schema import validate_attributes
from yihe_api.product_descriptions.engine import Segment, Variant, render, validate_templates
from yihe_api.product_descriptions.models import DescriptionSnapshot, DescriptionTemplate
from yihe_api.products.models import ProductBrand, ProductSKU, ProductSPU
from yihe_api.products.service import get


def templates(company: UUID, category: UUID) -> Select[DescriptionTemplate]:
    return (
        select(DescriptionTemplate)
        .where(
            DescriptionTemplate.company_id == company, DescriptionTemplate.category_id == category
        )
        .order_by(DescriptionTemplate.revision.desc())
    )


def template_by_id(db: Session, company: UUID, id: UUID) -> DescriptionTemplate:
    row = db.scalar(
        select(DescriptionTemplate).where(
            DescriptionTemplate.company_id == company, DescriptionTemplate.id == id
        )
    )
    if row is None:
        raise ApiError(ErrorCode.NOT_FOUND)
    return row


def validate_definition(
    rows: dict[UUID, Row],
    category: UUID,
    variants: dict[Variant, list[Segment]],
    cpu_attribute: str | None,
) -> None:
    properties = rules(lineage(rows, one(rows, category)))["properties"]
    if cpu_attribute is None and {"cpu", "cpu_model"}.intersection(properties):
        raise ValueError("Select the category's structured CPU attribute")
    if cpu_attribute is not None and properties.get(cpu_attribute, {}).get("type") != "string":
        raise ValueError("CPU must be a defined string attribute")
    validate_templates(variants, set(properties), cpu_attribute)


def resolve(
    db: Session,
    company: UUID,
    sku_id: UUID,
    template_id: UUID | None = None,
    *,
    lock: bool = False,
) -> tuple[
    ProductSKU, DescriptionTemplate, dict[str, list[Segment]], dict[str, Any], dict[str, str]
]:
    rows = load(db, company, lock=lock)
    sku = get(db, ProductSKU, company, sku_id, lock=lock)
    spu = get(db, ProductSPU, company, sku.spu_id)
    brand = get(db, ProductBrand, company, sku.brand_id)
    category = one(rows, spu.category_id)
    if template_id is None:
        template = db.scalar(
            templates(company, category.id)
            .where(DescriptionTemplate.published_at.is_not(None))
            .limit(1)
        )
    else:
        template = template_by_id(db, company, template_id)
    if template is None or template.category_id != category.id:
        raise ApiError(ErrorCode.NOT_FOUND)
    schema = rules(lineage(rows, category))
    errors = validate_attributes(schema, sku.attributes)
    variants = {
        "short_zh": [Segment.model_validate(s) for s in template.variants["short_zh"]],
        "short_en": [Segment.model_validate(s) for s in template.variants["short_en"]],
        "detailed_zh": [Segment.model_validate(s) for s in template.variants["detailed_zh"]],
        "detailed_en": [Segment.model_validate(s) for s in template.variants["detailed_en"]],
    }
    values = {
        "brand": brand.name,
        "series": spu.name,
        "series_en": spu.name_en,
        "model": sku.approved_name_cn,
        "model_en": sku.approved_name_en,
        "sku_code": sku.sku_no,
        "mpn": sku.manufacturer_part_no,
        **{
            f"attr.{key}": value
            for key, value in sku.attributes.items()
            if key in schema["properties"] and key not in errors
        },
    }
    return sku, template, variants, values, errors


def capture_description_snapshot(
    db: Session,
    actor: Actor,
    sku_id: UUID,
    variant: Variant,
    version_no: int,
    *,
    request: Request | None = None,
) -> DescriptionSnapshot:
    """Capture inside the caller's business transaction and return the snapshot reference."""
    company = actor.company_id
    sku, template, variants, values, errors = resolve(db, company, sku_id, lock=True)
    if sku.status == "MERGED" or sku.import_draft:
        raise FinalFailure(ErrorCode.CONFLICT)
    if sku.version_no != version_no:
        raise FinalFailure(ErrorCode.VERSION_CONFLICT)
    result = render(variant, variants[variant], values)
    if errors or result.missing_fields or not result.text:
        raise FinalFailure(ErrorCode.PRODUCT_ATTRIBUTES_INVALID)
    kind, language = variant.split("_")
    snapshot = DescriptionSnapshot(
        company_id=company,
        sku_id=sku.id,
        template_id=template.id,
        template_revision=template.revision,
        manufacturer_part_no=sku.manufacturer_part_no,
        language=language,
        kind=kind,
        description=result.text,
        input_sha256=result.input_sha256,
    )
    db.add(snapshot)
    db.flush()
    audit_change(
        db,
        request=request,
        actor=actor,
        company_id=company,
        category=Category.MASTER_DATA,
        action="product_description_snapshot.captured",
        entity_type=DescriptionSnapshot.__tablename__,
        entity_id=snapshot.id,
        metadata={"related_id": sku.id},
    )
    return snapshot
