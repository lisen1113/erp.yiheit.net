"""Two-stage import of standard product definitions, without stock data."""

import csv
import hashlib
import json
from datetime import UTC, datetime
from io import BytesIO, StringIO
from typing import Any, Literal, cast
from uuid import UUID, uuid5
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from fastapi import APIRouter, Query, Request, Response
from openpyxl import Workbook  # type: ignore[import-untyped]
from openpyxl.utils.exceptions import InvalidFileException  # type: ignore[import-untyped]
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, defer

from yihe_api.audit.models import AuditLog
from yihe_api.audit.service import Actor, Category, audit_change
from yihe_api.auth.router import DB
from yihe_api.errors import ApiError, ErrorCode, error_response
from yihe_api.idempotency.service import FinalFailure, Success
from yihe_api.master_data.customer_spreadsheet import (
    Format,
    ImportFile,
    ImportIssue,
    SpreadsheetError,
    values_from_csv,
    values_from_xlsx,
)
from yihe_api.master_data.router import Idempotency
from yihe_api.product_categories.imports import Preview, actor_for, decode
from yihe_api.product_categories.models import ProductCategory
from yihe_api.product_categories.router import lineage, load, rules
from yihe_api.product_dedup.models import ProductAlias
from yihe_api.product_dedup.service import candidates, normalized
from yihe_api.products import rates, service
from yihe_api.products.models import (
    LegacyProductMap,
    ProductBrand,
    ProductImportBatch,
    ProductSKU,
    ProductSPU,
    ProductUnit,
)
from yihe_api.products.router import audit, execute, require
from yihe_api.products.schemas import DirectoryCreate, SKUCreate, SKUUpdate, SPUCreate, code
from yihe_api.rbac.policy import Principal, assert_separation_of_duties
from yihe_api.rbac.router import Current

router = APIRouter(prefix="/product-import", tags=["product-import"])
PATH = "/api/v1/product-import"
MAX_IMPORT_ROWS = 10_000
MAX_IMPORT_FILE = 4 * 1024 * 1024
MAX_CELL_LENGTH = 16_384
COLUMNS = (
    "category_code",
    "brand_code",
    "spu_no",
    "spu_name",
    "product_type",
    "sku_no",
    "manufacturer_part_no",
    "approved_name_cn",
    "approved_name_en",
    "spec_name",
    "unit_code",
    "default_tax_rate",
    "tracking_mode",
    "barcode",
    "allow_purchase",
    "allow_sale",
    "attributes",
)


TEMPLATE_VERSION = "3"
V1_COLUMNS = (*COLUMNS, "template_version")
V2_COLUMNS = (*COLUMNS, "tax_code", "template_version")
VERSIONED_COLUMNS = (
    *COLUMNS,
    "tax_code",
    "operation",
    "version_no",
    "historical_aliases",
    "new_brand_name",
    "template_version",
)


@router.get("/templates/{category_id}", operation_id="downloadProductTemplate")
def template(category_id: UUID, db: DB, principal: Current, format: Format = "xlsx") -> Response:
    require(principal, "import")
    category = service.availability(db, principal.user.company_id, category_id)
    if format == "csv":
        output = StringIO(newline="")
        csv.writer(output).writerow(VERSIONED_COLUMNS)
        data = output.getvalue().encode("utf-8-sig")
        media = "text/csv; charset=utf-8"
    else:
        book = Workbook()
        sheet = book.active
        assert sheet is not None
        sheet.title = "Products"
        sheet.append(VERSIONED_COLUMNS)
        for cell in sheet[1]:
            sheet.column_dimensions[cell.column_letter].number_format = "@"
            sheet.column_dimensions[cell.column_letter].width = 25
        output_bytes = BytesIO()
        book.save(output_bytes)
        book.close()
        data = output_bytes.getvalue()
        media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    return Response(
        data,
        media_type=media,
        headers={
            "Content-Disposition": f'attachment; filename="products-{category.id}.{format}"',
            "X-Template-Version": TEMPLATE_VERSION,
        },
    )


def digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
    ).hexdigest()


def flag(value: str) -> bool:
    if not value or value.casefold() in {"true", "1", "yes"}:
        return True
    if value.casefold() in {"false", "0", "no"}:
        return False
    raise ValueError("Expected a boolean flag")


class ProductPreview(Preview):
    total_errors: int = 0
    new_spus: int = 0
    existing_spu_skus: int = 0
    batch_id: UUID | None = None
    normalized_payload_hash: str | None = None


def warnings_for(
    cn: str, en: str | None, attributes: dict[str, Any], schema: dict[str, Any]
) -> list[str]:
    warnings = [] if en and en.strip() else ["英文名称缺失"]
    for label, name in (("中文", cn), ("英文", en)):
        if name and len(name) >= 180:
            warnings.append(label + "名称已达到上限的90%")
    for key in sorted(schema.get("recommended", [])):
        if attributes.get(key) in (None, "", []):
            warnings.append("缺少建议属性：" + key)
    return warnings


def aliases_for(raw: str) -> list[str]:
    aliases: dict[str, str] = {}
    for item in raw.replace("；", ";").replace("|", ";").split(";"):
        item = item.strip()
        if item:
            key = normalized(item)
            if not key or max(len(key), len(item)) > 255:
                raise ValueError("Invalid alias")
            aliases.setdefault(key, item)
    return list(aliases.values())


def add_brand(db: Session, company: UUID, user: UUID, document: dict[str, Any]) -> ProductBrand:
    data = DirectoryCreate.model_validate(document)
    brand = ProductBrand(
        id=uuid5(company, "import-brand:" + data.code),
        company_id=company,
        created_by=user,
        updated_by=user,
        **data.model_dump(),
    )
    db.add(brand)
    service.flush(db)
    return brand


def update_plan(
    db: Session, company: UUID, values: dict[str, str], number: int, aliases: list[str]
) -> dict[str, Any]:
    allowed = {
        "operation",
        "version_no",
        "sku_no",
        "approved_name_cn",
        "approved_name_en",
        "spec_name",
        "attributes",
        "historical_aliases",
        "template_version",
    }
    if any(v and k not in allowed for k, v in values.items()):
        raise ValueError("Non-editable field")
    sku = db.scalar(
        select(ProductSKU).where(
            ProductSKU.company_id == company,
            ProductSKU.sku_no == code(values.get("sku_no")),
            ProductSKU.is_deleted.is_(False),
        )
    )
    if not sku or sku.status != "ACTIVE" or not (sku.is_active or sku.import_draft):
        raise FinalFailure(ErrorCode.CONFLICT)
    if str(sku.version_no) != values.get("version_no"):
        raise FinalFailure(ErrorCode.VERSION_CONFLICT)
    spu = service.get(db, ProductSPU, company, sku.spu_id)
    brand = service.get(db, ProductBrand, company, sku.brand_id)
    if not spu.is_active or not spu.approved_at or not brand.is_active:
        raise FinalFailure(ErrorCode.CONFLICT)
    category = service.availability(db, company, spu.category_id)
    chain = lineage(load(db, company), category)
    schema = rules(chain)
    patch = SKUUpdate.model_validate(
        dict(
            version_no=sku.version_no,
            approved_name_cn=values.get("approved_name_cn") or sku.approved_name_cn,
            approved_name_en=values.get("approved_name_en") or sku.approved_name_en,
            spec_name=values.get("spec_name") or sku.spec_name,
            attributes=json.loads(values["attributes"])
            if values.get("attributes")
            else sku.attributes,
        )
    )
    if len(json.dumps(patch.attributes, allow_nan=False).encode()) > 16384:
        raise ValueError("Attributes too large")
    service.ensure_sku_attributes(db, company, category, patch.attributes)
    warnings = warnings_for(
        patch.approved_name_cn, patch.approved_name_en, patch.attributes, schema
    )
    if warnings and sku.is_active:
        raise FinalFailure(ErrorCode.CONFLICT)
    return {
        "operation": "UPDATE",
        "sku_id": str(sku.id),
        "source_row": number,
        "aliases": aliases,
        "warnings": warnings,
        "input": {
            "sku_no": sku.sku_no,
            **patch.model_dump(
                mode="json",
                include={
                    "version_no",
                    "approved_name_cn",
                    "approved_name_en",
                    "spec_name",
                    "attributes",
                },
            ),
        },
        "brand": [str(brand.id), brand.version_no],
        "unit": [str(sku.unit_id)],
        "spu_id": str(spu.id),
        "spu_version": spu.version_no,
        "schema": digest(schema),
    }


def apply_update(tx: Session, actor: Actor, row: dict[str, Any]) -> ProductSKU:
    sku = service.get(tx, ProductSKU, actor.company_id, UUID(row["sku_id"]), lock=True)
    data = row["input"]
    if sku.version_no != data["version_no"] or sku.status != "ACTIVE":
        raise FinalFailure(ErrorCode.VERSION_CONFLICT)
    for key in ("approved_name_cn", "approved_name_en", "spec_name", "attributes"):
        setattr(sku, key, data[key])
    if sku.import_draft and not row["warnings"]:
        rates.ensure_unit(tx, actor.company_id, sku.unit_id)
        sku.import_draft = False
        sku.is_active = True
    sku.updated_by = actor.user_id
    sku.version_no += 1
    return sku


def process(
    db: Session, actor: Actor, format: Format, data: bytes
) -> tuple[ProductPreview, dict[str, Any]]:
    report = ProductPreview(creates=0, updates=0, conflicts=0, errors=[])
    plan: dict[str, Any] = {"spus": {}, "skus": [], "capture_version": 1}

    try:
        rows = (
            values_from_csv(data, max_rows=MAX_IMPORT_ROWS)
            if format == "csv"
            else values_from_xlsx(
                data,
                max_rows=MAX_IMPORT_ROWS,
                max_expanded_bytes=24 * 1024 * 1024,
                max_columns=len(VERSIONED_COLUMNS) + 1,
                reject_external_parts=True,
            )
        )
    except SpreadsheetError as exc:
        report.errors.append(exc.issue)
        return report, plan
    except (ValueError, KeyError, BadZipFile, InvalidFileException, ParseError):
        report.errors.append(
            ImportIssue(row=1, field="file", code="INVALID_FILE", message="无法读取商品导入文件")
        )
        return report, plan
    columns = tuple(rows[0][1]) if rows else ()
    if columns not in (COLUMNS, V1_COLUMNS, V2_COLUMNS, VERSIONED_COLUMNS) or (rows and rows[0][2]):
        report.errors.append(
            ImportIssue(
                row=1, field="file", code="INVALID_HEADER", message="请使用标准商品主数据模板"
            )
        )
        return report, plan

    selection = rates.Selection(db, actor.company_id)
    existing_sku_ids = set(
        db.scalars(
            select(ProductSKU.id).where(
                ProductSKU.company_id == actor.company_id,
                ProductSKU.is_active.is_(True),
                ProductSKU.is_deleted.is_(False),
                ProductSKU.status == "ACTIVE",
            )
        )
    )
    legacy_candidates: dict[str, set[UUID]] = {}
    for legacy_id, legacy_name, sku_id in db.execute(
        select(
            LegacyProductMap.legacy_product_id,
            LegacyProductMap.legacy_name,
            LegacyProductMap.target_sku_id,
        )
        .where(LegacyProductMap.company_id == actor.company_id)
        .execution_options(yield_per=1000)
    ):
        if sku_id in existing_sku_ids and sku_id is not None:
            for identifier in (legacy_id, legacy_name):
                legacy_candidates.setdefault(normalized(identifier), set()).add(sku_id)
    known_mpns = {
        (brand_id, normalized(mpn))
        for brand_id, mpn in db.execute(
            select(ProductSKU.brand_id, ProductSKU.manufacturer_part_no)
            .where(
                ProductSKU.company_id == actor.company_id,
                ProductSKU.manufacturer_part_no.is_not(None),
            )
            .execution_options(yield_per=1000)
        )
        if mpn
    }
    serial = 0
    seen: set[str] = set()
    if columns == VERSIONED_COLUMNS:
        serial = max(
            (
                int(no[4:])
                for no in db.scalars(
                    select(ProductSKU.sku_no).where(
                        ProductSKU.company_id == actor.company_id,
                        ProductSKU.sku_no.op("~")("^SKU-[0-9]{8}$"),
                    )
                )
            ),
            default=0,
        )
    for number, cells, formulas in rows[1:]:
        oversized = next(
            (
                i
                for i, cell in enumerate(cells)
                if isinstance(cell, str) and len(cell) > MAX_CELL_LENGTH
            ),
            None,
        )
        if oversized is not None:
            report.errors.append(
                ImportIssue(
                    row=number,
                    field=str(columns[oversized]) if oversized < len(columns) else "file",
                    code="CELL_TOO_LONG",
                    message="单元格内容超出长度限制。",
                )
            )
            continue
        if not any(v not in (None, "") for v in cells) and not formulas:
            continue
        field = "file"
        try:
            if formulas or len(cells) > len(columns):
                raise ValueError("Invalid shape")
            values = {
                k: str(v).strip() if v is not None else ""
                for k, v in zip(columns, cells, strict=False)
            }
            if columns != COLUMNS and values.get("template_version") != (
                "1" if columns == V1_COLUMNS else "2" if columns == V2_COLUMNS else TEMPLATE_VERSION
            ):
                report.errors.append(
                    ImportIssue(
                        row=number,
                        field="template_version",
                        code="TEMPLATE_VERSION_UNSUPPORTED",
                        message="请按表头填写版本 1、2 或 3，含 operation 的模板填写 3。",
                    )
                )
                continue
            with db.begin_nested():
                field = "historical_aliases"
                aliases = aliases_for(values.get(field, ""))
                field = "operation"
                operation = values.get(field, "CREATE")
                if operation not in {"CREATE", "UPDATE"}:
                    raise ValueError("Unknown operation")
                if columns == VERSIONED_COLUMNS:
                    if operation == "CREATE" and not values.get("sku_no"):
                        serial += 1
                        if serial > 99999999:
                            raise ValueError("Number exhausted")
                        values["sku_no"] = f"SKU-{serial:08d}"
                    field = "sku_no"
                    key = str(code(values.get(field)))
                    if key in seen:
                        raise FinalFailure(ErrorCode.PRODUCT_CODE_CONFLICT)
                    seen.add(key)
                    if operation == "UPDATE":
                        field = "version_no"
                        update = update_plan(db, actor.company_id, values, number, aliases)
                        plan["skus"].append(update)
                        report.updates += 1
                        continue
                    if values.get("version_no"):
                        raise ValueError("Unexpected version")
                field = "category_code"
                category = db.scalar(
                    select(ProductCategory).where(
                        ProductCategory.company_id == actor.company_id,
                        ProductCategory.code == code(values.get(field)),
                        ProductCategory.is_deleted.is_(False),
                    )
                )
                if category is None:
                    raise ValueError("Unknown category")
                field = "brand_code"
                brand = db.scalar(
                    select(ProductBrand).where(
                        ProductBrand.company_id == actor.company_id,
                        ProductBrand.code == code(values.get(field)),
                        ProductBrand.is_active.is_(True),
                        ProductBrand.is_deleted.is_(False),
                    )
                )
                proposal = values.get("new_brand_name")
                if brand is None:
                    if not proposal:
                        raise ValueError("Unknown brand")
                    document = DirectoryCreate(
                        code=str(code(values.get(field))), name=proposal
                    ).model_dump()
                    brand = add_brand(db, actor.company_id, actor.user_id, document)
                elif proposal and (
                    str(brand.id) not in plan.get("brands", {}) or brand.name != proposal
                ):
                    raise FinalFailure(ErrorCode.CONFLICT)
                field = "spu_no"
                spu_data = SPUCreate(
                    spu_no=values.get("spu_no", ""),
                    name=values.get("spu_name", ""),
                    category_id=category.id,
                    brand_id=brand.id,
                    product_type=values.get("product_type") or "physical",
                )
                spu = db.scalar(
                    select(ProductSPU).where(
                        ProductSPU.company_id == actor.company_id,
                        ProductSPU.spu_no == spu_data.spu_no,
                    )
                )
                new = spu is None
                if spu is None:
                    spu = service.create_spu(
                        db,
                        actor.company_id,
                        actor.user_id,
                        spu_data,
                        id=uuid5(actor.company_id, f"import-spu:{spu_data.spu_no}"),
                    )
                    # This record is visible only inside the Preview savepoint.
                    spu.approved_at = datetime.now(UTC)
                    spu.approved_by = actor.user_id
                elif (
                    spu.is_deleted
                    or not spu.approved_at
                    or spu.category_id != category.id
                    or spu.brand_id != brand.id
                    or spu.name != spu_data.name
                    or spu.product_type != spu_data.product_type
                ):
                    raise FinalFailure(ErrorCode.CONFLICT)
                field = "unit_code"
                unit = None
                if values.get(field):
                    unit = db.scalar(
                        select(ProductUnit).where(
                            ProductUnit.company_id == actor.company_id,
                            ProductUnit.code == code(values[field]),
                            ProductUnit.is_active.is_(True),
                            ProductUnit.is_deleted.is_(False),
                        )
                    )
                    if unit is None:
                        raise ValueError("Unknown unit")
                field = "attributes"
                payload: dict[str, Any] = {
                    k: values[k]
                    for k in (
                        "sku_no",
                        "manufacturer_part_no",
                        "approved_name_cn",
                        "approved_name_en",
                        "spec_name",
                        "default_tax_rate",
                        "tax_code",
                        "tracking_mode",
                        "barcode",
                    )
                    if values.get(k)
                }
                payload.update(
                    spu_id=spu.id,
                    unit_id=unit.id if unit else None,
                    attributes=json.loads(values.get("attributes") or "{}"),
                )
                for field in ("allow_purchase", "allow_sale"):
                    payload[field] = flag(values.get(field, ""))
                field = "sku_no"
                sku_input = SKUCreate.model_validate(payload)
                mpn_key = (
                    (brand.id, normalized(sku_input.manufacturer_part_no))
                    if sku_input.manufacturer_part_no
                    else None
                )
                if mpn_key is not None and mpn_key in known_mpns:
                    field = "manufacturer_part_no"
                    raise FinalFailure(ErrorCode.PRODUCT_CODE_CONFLICT)
                field = "attributes"
                encoded_attributes = json.dumps(sku_input.attributes, allow_nan=False).encode()
                if len(encoded_attributes) > 16384:
                    field = "attributes"
                    raise ValueError("Attribute values exceed maximum size")
                for column, value, conditions in (
                    (ProductSKU.sku_no, sku_input.sku_no, ()),
                    (
                        ProductSKU.manufacturer_part_no,
                        sku_input.manufacturer_part_no,
                        (ProductSKU.brand_id == brand.id,),
                    ),
                    (ProductSKU.barcode, sku_input.barcode, ()),
                ):
                    if value is not None and db.scalar(
                        select(ProductSKU.id).where(
                            ProductSKU.company_id == actor.company_id,
                            column == value,
                            *conditions,
                        )
                    ):
                        field = column.key
                        raise FinalFailure(ErrorCode.PRODUCT_CODE_CONFLICT)
                field = "sku_no"
                sku = service.create_sku(
                    db, actor.company_id, actor.user_id, sku_input, selection=selection
                )
                catalog = load(db, actor.company_id)
                chain = lineage(catalog, catalog[category.id])
                actual_unit = selection.units[sku.unit_id]
                assert sku.tax_version_id is not None
                tax = selection.versions[sku.tax_version_id]
                normalized_sku = sku_input.model_copy(
                    update={
                        "unit_id": sku.unit_id,
                        "default_tax_rate": sku.default_tax_rate,
                        "tax_code": tax.code,
                        "tracking_mode": sku.tracking_mode,
                    }
                ).model_dump(mode="json")
                matches = candidates(db, actor.company_id, sku.id, eligible=existing_sku_ids)
                evidence = [
                    {
                        "sku_id": str(match.sku.id),
                        "sku_no": match.sku.sku_no,
                        "reason": match.reason,
                    }
                    for match in matches
                ]
                legacy_ids = legacy_candidates.get(
                    normalized(sku.sku_no), set()
                ) | legacy_candidates.get(normalized(sku.approved_name_cn), set())
                for legacy_sku_id in sorted(legacy_ids - {match.sku.id for match in matches}):
                    legacy_sku = service.get(db, ProductSKU, actor.company_id, legacy_sku_id)
                    evidence.append(
                        {
                            "sku_id": str(legacy_sku_id),
                            "sku_no": legacy_sku.sku_no,
                            "reason": "LEGACY_MAPPING",
                        }
                    )
                record = {
                    **(
                        {
                            "source_row": number,
                            "candidates": evidence,
                        }
                        if evidence
                        else {}
                    ),
                    "input": normalized_sku,
                    "warnings": warnings_for(
                        sku.approved_name_cn, sku.approved_name_en, sku.attributes, rules(chain)
                    ),
                    "aliases": aliases,
                    "new_brand_name": proposal
                    or plan.get("brands", {}).get(str(brand.id), {}).get("name"),
                    "source_row": number,
                    **(
                        {"template_version": values["template_version"]}
                        if columns != COLUMNS
                        else {}
                    ),
                    "spu_id": str(spu.id),
                    "spu_version": spu.version_no,
                    "category_id": str(category.id),
                    "schema": digest(rules(chain)),
                    "chain": [
                        [str(item.id), item.version_no, item.schema_version] for item in chain
                    ],
                    "brand": [str(brand.id), brand.version_no],
                    "unit": [str(actual_unit.id), actual_unit.version_no],
                    "tax": [str(tax.id), tax.version_no],
                }
            if proposal:
                plan.setdefault("brands", {})[str(brand.id)] = {
                    "code": brand.code,
                    "name": brand.name,
                }
            if mpn_key is not None:
                known_mpns.add(mpn_key)
            if new:
                plan["spus"][str(spu.id)] = spu_data.model_dump(mode="json")
                report.new_spus += 1
            if str(spu.id) not in plan["spus"]:
                report.existing_spu_skus += 1
            plan["skus"].append(record)
            report.creates += 1
        except ValidationError as exc:
            for item in exc.errors(include_input=False, include_context=False):
                report.errors.append(
                    ImportIssue(
                        row=number,
                        field=str(item["loc"][0]),
                        code="VALIDATION_ERROR",
                        message="字段值无效",
                    )
                )
        except (ValueError, ApiError, FinalFailure) as exc:
            if (
                isinstance(exc, (ApiError, FinalFailure))
                and exc.code == ErrorCode.PRODUCT_ATTRIBUTES_INVALID
            ):
                field = "attributes"
            if isinstance(exc, FinalFailure) and exc.code == ErrorCode.TAX_RATE_UNAVAILABLE:
                field = "default_tax_rate"
            if isinstance(exc, FinalFailure) and exc.code in {
                ErrorCode.CONFLICT,
                ErrorCode.PRODUCT_CODE_CONFLICT,
            }:
                report.conflicts += 1
            error = exc.code.value if isinstance(exc, (ApiError, FinalFailure)) else "INVALID_ROW"
            report.errors.append(
                ImportIssue(
                    row=number,
                    field=field,
                    code=error,
                    message="数据无效、引用不存在或与现有记录冲突",
                )
            )
    if not report.creates and not report.updates and not report.errors:
        report.errors.append(
            ImportIssue(row=2, field="file", code="EMPTY_FILE", message="没有商品数据行")
        )
    if report.errors:
        identifiers = {}
        for number, cells, formulas in rows[1:]:
            identifiers[number] = {
                name: str(cells[index])[:128]
                for name in ("sku_no", "manufacturer_part_no")
                if (index := columns.index(name)) < len(cells)
                and index not in formulas
                and cells[index] is not None
            }
        plan["issues"] = [
            {**issue.model_dump(), **identifiers.get(issue.row, {})} for issue in report.errors
        ]
    return report, plan


class ProductImportUpload(ImportFile):
    content_b64: str = Field(min_length=1, max_length=4 * ((MAX_IMPORT_FILE + 2) // 3))
    source_filename: str = Field(min_length=1, max_length=180)


class BatchAction(BaseModel):
    version_no: int = Field(ge=1)
    preview_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_file_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class DuplicateDecision(BaseModel):
    row: int = Field(ge=2, le=MAX_IMPORT_ROWS + 1)
    decision: Literal["NEW", "SKIP", "REFER"]
    reason: str = Field(min_length=1, max_length=500, pattern=r"\S")


class Approve(BatchAction):
    duplicate_decisions: list[DuplicateDecision] = Field(
        default_factory=list, max_length=MAX_IMPORT_ROWS
    )


class Reject(BatchAction):
    reason: str = Field(min_length=1, max_length=500)


def inspect_upload(
    db: Session, actor: Actor, format: Format, data: bytes
) -> tuple[ProductPreview, dict[str, Any]]:
    savepoint = db.begin_nested()
    try:
        return process(db, actor, format, data)
    finally:
        savepoint.rollback()


def batch_for(db: Session, company: UUID, id: UUID, *, lock: bool = False) -> ProductImportBatch:
    stmt = (
        select(ProductImportBatch)
        .where(
            ProductImportBatch.id == id,
            ProductImportBatch.company_id == company,
        )
        .options(defer(ProductImportBatch.source_file))
    )
    if lock:
        stmt = stmt.with_for_update(key_share=True).execution_options(populate_existing=True)
    batch = db.scalar(stmt)
    if batch is None:
        raise ApiError(ErrorCode.NOT_FOUND)
    return batch


def event(
    db: Session, request: Request, actor: Actor, batch: ProductImportBatch, action: str
) -> None:
    audit(
        db,
        request,
        actor,
        "product.import",
        batch.id,
        action,
        metadata={
            "file_sha256": batch.source_file_sha256,
            "preview_hash": batch.preview_hash,
            "spu_count": batch.spu_count,
            "sku_count": batch.sku_count,
            "maker_id": batch.submitted_by,
            "approver_id": batch.approved_by,
            "import_result": batch.status,
        },
    )


@router.post("/preview", operation_id="previewProductImport")
def preview(
    payload: ProductImportUpload, request: Request, db: DB, principal: Current
) -> ProductPreview:
    require(principal, "import")
    require(principal, "create")
    actor = actor_for(request)
    data = decode(payload, max_file=MAX_IMPORT_FILE)
    result, plan = inspect_upload(db, actor, payload.format, data)
    if result.updates:
        require(principal, "edit")
    if result.errors and "issues" not in plan:
        plan["issues"] = [issue.model_dump() for issue in result.errors]
    source_hash = hashlib.sha256(data).hexdigest()
    normalized_hash = digest(plan)
    preview_hash = digest([source_hash, payload.format, normalized_hash])
    batch = ProductImportBatch(
        company_id=actor.company_id,
        source_filename=payload.source_filename,
        source_format=payload.format,
        source_file=data,
        source_file_sha256=source_hash,
        preview_hash=preview_hash,
        normalized_payload_hash=normalized_hash,
        normalized_payload=plan,
        created_by=actor.user_id,
        updated_by=actor.user_id,
        row_count=result.creates + result.updates + len({issue.row for issue in result.errors}),
        status="FAILED" if result.errors else "PREVIEWED",
        failure_code="VALIDATION_ERROR" if result.errors else None,
        spu_count=result.new_spus,
        sku_count=result.creates + result.updates,
        existing_spu_sku_count=result.existing_spu_skus,
    )
    db.add(batch)
    db.flush()
    event(db, request, actor, batch, "uploaded")
    event(db, request, actor, batch, "previewed")
    if result.conflicts or any(row.get("candidates") for row in plan["skus"]):
        event(db, request, actor, batch, "duplicate_detected")
    if result.errors:
        event(db, request, actor, batch, "failed")
    result.batch_id, result.preview_token = batch.id, preview_hash
    result.normalized_payload_hash = normalized_hash
    result.total_errors = len(result.errors)
    result.errors = result.errors[:50]
    return result


def read_access(principal: Principal) -> None:
    if "product.import.approve" in principal.grants:
        require(principal, "import.approve")
    else:
        require(principal, "import")


def summary(batch: ProductImportBatch) -> dict[str, Any]:
    return {
        key: getattr(batch, key)
        for key in (
            "id",
            "status",
            "source_filename",
            "source_file_sha256",
            "preview_hash",
            "normalized_payload_hash",
            "row_count",
            "spu_count",
            "sku_count",
            "existing_spu_sku_count",
            "submitted_by",
            "submitted_at",
            "approved_by",
            "approved_at",
            "committed_at",
            "version_no",
            "rejection_reason",
            "failure_code",
        )
    }


@router.get("/batches", operation_id="listProductImportBatches")
def batches(db: DB, principal: Current) -> list[dict[str, Any]]:
    read_access(principal)
    stmt = (
        select(ProductImportBatch)
        .options(
            defer(ProductImportBatch.source_file),
            defer(ProductImportBatch.normalized_payload),
        )
        .where(ProductImportBatch.company_id == principal.user.company_id)
    )
    return [
        summary(batch)
        for batch in db.scalars(stmt.order_by(ProductImportBatch.created_at.desc()).limit(100))
    ]


@router.get("/batches/{id}", operation_id="getProductImportBatch")
def detail(id: UUID, db: DB, principal: Current) -> dict[str, Any]:
    read_access(principal)
    batch = batch_for(db, principal.user.company_id, id)
    plan = batch.normalized_payload
    pending = sum(bool(row.get("candidates")) for row in plan["skus"])
    return {
        **summary(batch),
        "passed_count": sum(
            not row.get("warnings") and not row.get("candidates") for row in plan["skus"]
        ),
        "warning_count": sum(bool(row.get("warnings")) for row in plan["skus"]),
        "failed_count": len({issue["row"] for issue in plan.get("issues", [])}),
        "review_count": pending,
    }


@router.get("/batches/{id}/rows", operation_id="listProductImportRows")
def batch_rows(
    id: UUID,
    db: DB,
    principal: Current,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    result: Literal["passed", "errors", "conflicts", "suspected"] = "passed",
) -> dict[str, Any]:
    read_access(principal)
    batch = batch_for(db, principal.user.company_id, id)
    rows = (
        batch.normalized_payload["skus"]
        if result in {"passed", "suspected"}
        else batch.normalized_payload.get("issues", [])
    )
    if result == "suspected":
        rows = [row for row in rows if row.get("candidates")]
    if result == "conflicts":
        rows = [row for row in rows if row["code"] in {"CONFLICT", "PRODUCT_CODE_CONFLICT"}]
    return {"total": len(rows), "items": rows[offset : offset + limit]}


def csv_text(value: object) -> str:
    text = str(value)
    if text.lstrip().startswith(("=", "+", "-", "@")) or (text and ord(text[0]) < 32):
        return "'" + text
    return text


@router.get("/batches/{id}/errors", operation_id="downloadProductImportErrors")
def batch_errors(id: UUID, db: DB, principal: Current) -> Response:
    read_access(principal)
    batch = batch_for(db, principal.user.company_id, id)
    if batch.created_by != principal.user.id:
        raise ApiError(ErrorCode.FORBIDDEN)
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(
        ("原始行号", "SKU Code", "Part Number", "错误字段", "错误码", "中文原因", "建议处理方式")
    )
    for issue in batch.normalized_payload.get("issues", []):
        writer.writerow(
            [
                csv_text(issue.get(key, ""))
                for key in ("row", "sku_no", "manufacturer_part_no", "field", "code", "message")
            ]
            + ["修正对应字段并重新上传。"]
        )
    return Response(
        output.getvalue().encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="sku-errors-{id}.csv"',
            "Cache-Control": "private, no-store",
        },
    )


@router.get("/batches/{id}/source", operation_id="downloadProductImportSource")
def source(id: UUID, db: DB, principal: Current) -> Response:
    read_access(principal)
    batch = batch_for(db, principal.user.company_id, id)
    download_name = f"product-import-{batch.id}.{batch.source_format}"
    return Response(
        batch.source_file,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="{download_name}"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


def verify(batch: ProductImportBatch, payload: BatchAction) -> None:
    if batch.version_no != payload.version_no:
        raise FinalFailure(ErrorCode.VERSION_CONFLICT)
    if (
        batch.preview_hash != payload.preview_hash
        or batch.source_file_sha256 != payload.source_file_sha256
        or hashlib.sha256(batch.source_file).hexdigest() != batch.source_file_sha256
        or digest(batch.normalized_payload) != batch.normalized_payload_hash
        or digest([batch.source_file_sha256, batch.source_format, batch.normalized_payload_hash])
        != batch.preview_hash
    ):
        raise FinalFailure(ErrorCode.PRODUCT_IMPORT_SNAPSHOT_STALE)


def review_duplicates(
    db: Session, request: Request, actor: Actor, batch: ProductImportBatch, payload: Approve
) -> None:
    required = {
        row["source_row"] for row in batch.normalized_payload["skus"] if row.get("candidates")
    }
    by_row = {decision.row: decision for decision in payload.duplicate_decisions}
    if set(by_row) != required or len(by_row) != len(payload.duplicate_decisions):
        raise FinalFailure(ErrorCode.VALIDATION_ERROR)
    for decision in by_row.values():
        audit_change(
            db,
            request=request,
            actor=actor,
            company_id=actor.company_id,
            category=Category.MASTER_DATA,
            entity_type="product_import_batch",
            entity_id=batch.id,
            action="product.import.duplicate_reviewed",
            entity_ref=f"{decision.row}:{decision.decision}",
            metadata={
                "import_review_reason": decision.reason.strip(),
                "preview_hash": batch.preview_hash,
            },
        )


def transition(
    id: UUID, payload: BatchAction, request: Request, db: DB, principal: Current, action: str
) -> Response:
    require(principal, "import" if action == "submit" else "import.approve")

    def work(tx: Session, actor: Actor) -> Success:
        batch = batch_for(tx, actor.company_id, id, lock=True)
        verify(batch, payload)
        now = datetime.now(UTC)
        if action == "submit":
            if any(item.get("operation") == "UPDATE" for item in batch.normalized_payload["skus"]):
                require(principal, "edit")
            if batch.status != "PREVIEWED" or batch.created_by != actor.user_id:
                raise FinalFailure(ErrorCode.CONFLICT)
            batch.status, batch.submitted_by, batch.submitted_at = "SUBMITTED", actor.user_id, now
            label = "submitted"
        else:
            if batch.status != "SUBMITTED" or batch.submitted_by is None:
                raise FinalFailure(ErrorCode.CONFLICT)
            assert_separation_of_duties(batch.submitted_by, actor.user_id, "product.import.approve")
            if isinstance(payload, Reject):
                batch.status = "REJECTED"
                batch.rejection_reason = payload.reason.strip()
                if not batch.rejection_reason:
                    raise FinalFailure(ErrorCode.VALIDATION_ERROR)
                label = "rejected"
            else:
                if not isinstance(payload, Approve):
                    raise FinalFailure(ErrorCode.VALIDATION_ERROR)
                review_duplicates(tx, request, actor, batch, payload)
                batch.status, batch.approved_by, batch.approved_at = "APPROVED", actor.user_id, now
                label = "approved"
        batch.version_no += 1
        batch.updated_by = actor.user_id
        event(tx, request, actor, batch, label)
        return Success("product_import_batch", id)

    projection = payload.model_dump(mode="json")
    if isinstance(payload, Approve):
        projection["duplicate_decisions_hash"] = digest(projection.pop("duplicate_decisions"))
    return execute(
        db,
        request,
        action,
        "product_import_batch",
        f"{PATH}/batches/{{id}}/{action}",
        projection,
        work,
        id,
    )


@router.post("/batches/{id}/submit", operation_id="submitProductImport")
def submit(
    id: UUID, payload: BatchAction, request: Request, db: DB, principal: Current, key: Idempotency
) -> Response:
    return transition(id, payload, request, db, principal, "submit")


@router.post("/batches/{id}/approve", operation_id="approveProductImport")
def approve(
    id: UUID, payload: Approve, request: Request, db: DB, principal: Current, key: Idempotency
) -> Response:
    return transition(id, payload, request, db, principal, "approve")


@router.post("/batches/{id}/reject", operation_id="rejectProductImport")
def reject(
    id: UUID, payload: Reject, request: Request, db: DB, principal: Current, key: Idempotency
) -> Response:
    return transition(id, payload, request, db, principal, "reject")


def publish(tx: Session, request: Request, actor: Actor, batch: ProductImportBatch) -> None:
    assert batch.approved_at is not None and batch.approved_by is not None
    assert batch.submitted_by is not None
    # Freeze the catalog hierarchy and lock referenced directory/SPU records before revalidation.
    load(tx, actor.company_id, lock=True)
    plan = batch.normalized_payload
    rates.lock_company(tx, actor.company_id)
    for sku_id in sorted(
        UUID(row["sku_id"]) for row in plan["skus"] if row.get("operation") == "UPDATE"
    ):
        service.get(tx, ProductSKU, actor.company_id, sku_id, lock=True)
    for model, ids in (
        (
            ProductBrand,
            {
                UUID(row["brand"][0])
                for row in plan["skus"]
                if row["brand"][0] not in plan.get("brands", {})
            },
        ),
        (ProductUnit, {UUID(row["unit"][0]) for row in plan["skus"]}),
        (
            ProductSPU,
            {UUID(row["spu_id"]) for row in plan["skus"] if row["spu_id"] not in plan["spus"]},
        ),
    ):
        for id in sorted(ids):
            service.get(tx, model, actor.company_id, id, lock=True)

    report, current = inspect_upload(
        tx, actor, cast(Format, batch.source_format), batch.source_file
    )
    if "capture_version" not in plan:
        current.pop("capture_version", None)
        for row in current["skus"]:
            row.pop("source_row", None)
    if report.errors or digest(current) != batch.normalized_payload_hash:
        raise FinalFailure(ErrorCode.PRODUCT_IMPORT_SNAPSHOT_STALE)

    reviews = {
        ref.split(":", 1)[0]: ref.split(":", 1)[1]
        for ref in tx.scalars(
            select(AuditLog.entity_ref).where(
                AuditLog.company_id == actor.company_id,
                AuditLog.entity_id == batch.id,
                AuditLog.action == "product.import.duplicate_reviewed",
                AuditLog.actor_user_id == batch.approved_by,
            )
        )
        if ref
    }
    eligible_rows = []
    for row in plan["skus"]:
        if row.get("candidates"):
            decision = reviews.get(str(row["source_row"]))
            if decision not in {"NEW", "SKIP", "REFER"}:
                raise FinalFailure(ErrorCode.PRODUCT_IMPORT_SNAPSHOT_STALE)
            if decision != "NEW":
                continue
        eligible_rows.append(row)
    selected_spus = {row["spu_id"] for row in eligible_rows}
    for brand_id, proposal in plan.get("brands", {}).items():
        if any(row["brand"][0] == brand_id for row in eligible_rows):
            brand = add_brand(tx, actor.company_id, batch.submitted_by, proposal)
            audit(
                tx,
                request,
                actor,
                "product_brand",
                brand.id,
                "created",
                metadata={"related_id": batch.id},
            )
    for raw_id, document in plan["spus"].items():
        if raw_id not in selected_spus:
            continue
        spu = service.create_spu(
            tx,
            actor.company_id,
            batch.submitted_by,
            SPUCreate.model_validate(document),
            id=UUID(raw_id),
        )
        spu.approved_at, spu.approved_by = batch.approved_at, batch.approved_by
        audit(
            tx, request, actor, "product_spu", spu.id, "created", metadata={"related_id": batch.id}
        )
    tx.flush()
    for id in sorted({UUID(id) for id in selected_spus}):
        spu = service.get(tx, ProductSPU, actor.company_id, id)
        if not spu.approved_at or not spu.approved_by or not spu.is_active:
            raise FinalFailure(ErrorCode.PRODUCT_IMPORT_SNAPSHOT_STALE)
    selection = rates.Selection(tx, actor.company_id)
    for row in eligible_rows:
        updating = row.get("operation") == "UPDATE"
        if updating:
            sku = apply_update(tx, actor, row)
        else:
            sku = service.create_sku(
                tx,
                actor.company_id,
                batch.submitted_by,
                SKUCreate.model_validate(row["input"]),
                selection=selection,
            )
            if str(sku.tax_version_id) != row["tax"][0]:
                raise FinalFailure(ErrorCode.PRODUCT_IMPORT_SNAPSHOT_STALE)
            if row.get("warnings"):
                sku.import_draft = True
                sku.is_active = False
        for alias in row.get("aliases", []):
            if not tx.scalar(
                select(ProductAlias.id).where(
                    ProductAlias.company_id == actor.company_id,
                    ProductAlias.sku_id == sku.id,
                    ProductAlias.alias_type == "HISTORICAL",
                    ProductAlias.normalized_text == normalized(alias),
                )
            ):
                tx.add(
                    ProductAlias(
                        company_id=actor.company_id,
                        sku_id=sku.id,
                        alias_type="HISTORICAL",
                        alias_text=alias,
                        normalized_text=normalized(alias),
                        source="IMPORT",
                    )
                )
        service.flush(tx)
        audit(
            tx,
            request,
            actor,
            "product_sku",
            sku.id,
            "updated" if updating else "created",
            metadata={"related_id": batch.id},
        )


@router.post("/batches/{id}/commit", operation_id="commitProductImport")
def commit(
    id: UUID, payload: BatchAction, request: Request, db: DB, principal: Current, key: Idempotency
) -> Response:
    require(principal, "import")
    require(principal, "create")

    def work(tx: Session, actor: Actor) -> Success:
        batch = batch_for(tx, actor.company_id, id, lock=True)
        if any(item.get("operation") == "UPDATE" for item in batch.normalized_payload["skus"]):
            require(principal, "edit")
        if batch.status != "APPROVED":
            raise FinalFailure(ErrorCode.CONFLICT)
        verify(batch, payload)
        try:
            with tx.begin_nested():
                publish(tx, request, actor, batch)
        except (ApiError, FinalFailure, IntegrityError):
            batch.status = "FAILED"
            batch.failure_code = ErrorCode.PRODUCT_IMPORT_SNAPSHOT_STALE.value
            event(tx, request, actor, batch, "failed")
        else:
            batch.status = "COMMITTED"
            batch.committed_at = datetime.now(UTC)
            event(tx, request, actor, batch, "committed")
        batch.version_no += 1
        batch.updated_by = actor.user_id
        return Success("product_import_batch", id)

    result = execute(
        db,
        request,
        "commit",
        "product_import_batch",
        f"{PATH}/batches/{{id}}/commit",
        payload.model_dump(mode="json"),
        work,
        id,
    )
    if result.status_code == 200:
        batch = batch_for(db, principal.user.company_id, id)
        if batch.status == "FAILED":
            return error_response(
                ErrorCode.PRODUCT_IMPORT_SNAPSHOT_STALE,
                headers={k: v for k, v in result.headers.items() if k == "idempotency-replayed"},
            )
    return result
