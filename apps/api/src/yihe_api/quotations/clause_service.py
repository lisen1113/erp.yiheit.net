"""Compute the plan on the server. An absent policy never becomes consent."""

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from yihe_api.products.models import ProductSKU, ProductSPU

from .approval_log import digest
from .clause_rules import Facts, Standard, analyze
from .models import ClauseInstance, ClauseTemplate, Contract, ContractVersion
from .template_engine import Content, Edit, Pin


def policy_facts(db: Session, c: Contract, v: ContractVersion) -> Facts:
    return Facts()


def standards(db: Session, company: UUID, content: Content) -> list[tuple[Pin, Standard, int]]:
    result = []
    codes = {m.key for m in content.clauses}
    for pin in content.pack:
        t = db.scalar(
            select(ClauseTemplate).where(
                ClauseTemplate.id == pin.id,
                ClauseTemplate.company_id == company,
                ClauseTemplate.language == content.language,
                ClauseTemplate.contract_type == content.contract_type,
            )
        )
        if (
            not t
            or t.sha256 != pin.sha256
            or digest(t.content) != t.sha256
            or (
                t.state != "active"
                and not (content.synthetic and t.synthetic and t.state == "draft")
            )
        ):
            raise ValueError("STANDARD_UNAVAILABLE")
        s = Standard.model_validate(t.content)
        if s.code in codes or (not pin.optional and not pin.default_selected):
            raise ValueError("INVALID_PACK")
        codes.add(s.code)
        result.append((pin, s, t.edition))
    return result


def projection(
    db: Session, c: Contract, v: ContractVersion, result: dict[str, Any], edits: dict[str, Edit]
) -> None:
    content = Content.model_validate(result["content"])
    prior = v.snapshot_json.get("binding", {}).get("governance", {})
    blocks = list(result["missing"]) + list(result["differences"])
    pairs = standards(db, c.company_id, content)
    if not pairs:
        blocks.append("LEGACY_NO_STANDARD")
    tags: set[str] = set()
    mapped = {}
    for row in result["lines"]:
        category = db.scalar(
            select(ProductSPU.category_id)
            .join(ProductSKU, ProductSKU.spu_id == ProductSPU.id)
            .where(
                ProductSPU.company_id == c.company_id,
                ProductSKU.company_id == c.company_id,
                ProductSKU.id == UUID(row["sku_id"]),
            )
        )
        label = content.category_tags.get(str(category)) if category else None
        mapped[row["line_no"]] = dict(category=str(category) if category else None, tag=label)
        if label:
            tags.add(label)
        else:
            blocks.append("UNMAPPED:" + row["line_no"])
    facts = policy_facts(db, c, v)
    plan = analyze(pairs, tags, facts, edits, blocks)
    plan["mapping"] = mapped
    plan["prior_changes"] = [
        dict(code=x["code"], actual=x["actual"], reason=x["reason"])
        for x in prior.get("instances", [])
        if x["modified"]
    ]
    plan["basis"] = dict(
        company=str(c.company_id),
        contract=str(c.id),
        version=v.version_no + 1,
        template=result["sha256"],
        source=result["preview_hash"],
    )
    plan["sha256"] = digest(plan)
    result["governance"] = plan
    result["preview_hash"] = digest(result)


def freeze(db: Session, version: ContractVersion, common: dict[str, Any]) -> None:
    for i, item in enumerate(
        version.snapshot_json.get("binding", {}).get("governance", {}).get("instances", []), 1
    ):
        db.add(
            ClauseInstance(
                **common,
                contract_version_id=version.id,
                source_template_id=UUID(item["id"]),
                clause_code=item["code"],
                sequence_no=i,
                is_modified=item["modified"],
                modification_reason=item["reason"],
                snapshot=item,
            )
        )
