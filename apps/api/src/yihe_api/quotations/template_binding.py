"""Read a frozen T041 revision. Never recalculate quoted money."""

import re
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from yihe_api.bank_accounts.models import BankAccountSnapshot
from yihe_api.errors import ApiError
from yihe_api.product_descriptions.engine import Variant, render
from yihe_api.product_descriptions.models import DescriptionSnapshot
from yihe_api.product_descriptions.service import resolve

from .approval_log import digest
from .models import (
    ContentTemplate,
    Contract,
    ContractLine,
    ContractTranslation,
    ContractVersion,
    PartySnapshot,
)
from .template_engine import LANGS, Content, compose, fingerprint


def counterpart(db: Session, d: DescriptionSnapshot, lang: str) -> dict[str, str] | None:
    try:
        sku, t, variants, values, errors = resolve(db, d.company_id, d.sku_id, d.template_id)
    except ApiError:
        return None
    key: Variant = "detailed_en" if lang == "en" else "detailed_zh"
    out = render(key, variants[key], values)
    name = values.get("model_en" if lang == "en" else "model")
    if (
        not name
        or errors
        or not t.published_at
        or t.revision != d.template_revision
        or sku.manufacturer_part_no != d.manufacturer_part_no
        or out.input_sha256 != d.input_sha256
        or not out.text
        or out.missing_fields
    ):
        return None
    return {"name": name, "description": out.text}


def project(db: Session, c: Contract, v: ContractVersion, t: ContentTemplate) -> dict[str, Any]:
    content = Content.model_validate(t.content)
    missing: list[str] = []
    mismatch: list[str] = []
    if fingerprint(content) != t.sha256:
        mismatch.append("template.sha256")
    h = v.snapshot_json
    parties = {
        x.party_role: x
        for x in db.scalars(
            select(PartySnapshot).where(
                PartySnapshot.company_id == c.company_id, PartySnapshot.contract_version_id == v.id
            )
        )
    }
    buyer, seller = parties["buyer"].facts, parties["seller"].facts
    bank = parties["seller"].bank_snapshot_id
    shared = dict(
        contract_no=c.contract_no,
        date=h.get("signing_date") or "",
        currency="CNY",
        net=f"{c.amount_excl_tax:.2f}",
        tax=f"{c.tax_amount:.2f}",
        total=f"{c.amount_incl_tax:.2f}",
        items="〔明细 / Items〕",
    )
    if bank:
        b = db.scalar(
            select(BankAccountSnapshot).where(
                BankAccountSnapshot.id == bank, BankAccountSnapshot.company_id == c.company_id
            )
        )
        if b:
            shared["bank"] = "****" + b.account_no_last4
        else:
            mismatch.append("seller.bank_snapshot_id")
    tr = db.scalar(
        select(ContractTranslation).where(
            ContractTranslation.company_id == c.company_id,
            ContractTranslation.contract_version_id == v.id,
            ContractTranslation.reviewer.is_not(None),
        )
    )
    extra = tr.fields if tr else {}
    local: dict[str, dict[str, str]] = {}
    for lang in LANGS[c.language]:
        zh = lang == "zh"
        data = dict(
            buyer=buyer["name"] if zh else extra.get("buyer_en"),
            seller=seller["company_name"]
            if zh
            else seller.get("company_name_en") or extra.get("seller_en"),
            address=buyer.get("address") if zh else extra.get("buyer_address_en"),
            seller_address=seller.get("address") if zh else extra.get("seller_address_en"),
            contact=(buyer.get("contact") or {}).get("name") if zh else extra.get("contact_en"),
        )
        for term in ("payment", "delivery"):
            value = h.get(term + "_terms")
            data[term] = (
                value if lang == h["language"] else extra.get(term + "_" + lang) if value else None
            )
            if (
                value
                and data[term]
                and lang != h["language"]
                and numbers(value) != numbers(str(data[term]))
            ):
                mismatch.append(term + "." + lang)
        for k, val in data.items():
            if not val:
                missing.append(lang + "." + k)
        local[lang] = {k: v for k, v in data.items() if v}
    rows = []
    for x in db.scalars(
        select(ContractLine)
        .where(ContractLine.company_id == c.company_id, ContractLine.contract_version_id == v.id)
        .order_by(ContractLine.line_no)
    ):
        f = x.facts
        row: dict[str, Any] = {
            k: str(getattr(x, k))
            for k in (
                "line_no",
                "sku_id",
                "quantity",
                "unit_price",
                "unit_price_incl_tax",
                "tax_rate",
                "adjustment",
                "amount_excl_tax",
                "tax_amount",
                "amount_incl_tax",
            )
        }
        row.update({k: f.get(k) for k in ("sku_no", "mpn", "unit", "description_snapshot_id")})
        path = f"lines[{x.line_no}]"
        d = db.scalar(
            select(DescriptionSnapshot).where(
                DescriptionSnapshot.id == UUID(f["description_snapshot_id"]),
                DescriptionSnapshot.company_id == c.company_id,
            )
        )
        if (
            not d
            or d.kind != "detailed"
            or d.sku_id != x.sku_id
            or d.description != f["description"]
            or d.manufacturer_part_no != f.get("mpn")
            or d.language != h["language"]
        ):
            mismatch.append(path + ".description_snapshot")
        else:
            row.update(
                source_hash=d.input_sha256,
                description_template=str(d.template_id),
                description_version=d.template_revision,
            )
            for lang in LANGS[c.language]:
                pair = (
                    {"name": f.get("name"), "description": d.description}
                    if lang == d.language
                    else counterpart(db, d, lang)
                )
                if not pair or not pair.get("name"):
                    missing.append(path + "." + lang + ".approved_name_or_description")
                row[lang] = pair
        rows.append(row)
    sections = compose(content, shared, local, missing)
    previous = h.get("binding", {})
    result: dict[str, Any] = dict(
        id=str(t.id),
        sha256=t.sha256,
        content=t.content,
        edition=t.edition,
        source_version_id=str(v.id),
        contract_version=v.version_no + 1,
        bank_snapshot_id=str(bank) if bank else None,
        shared=shared,
        localized=local,
        lines=rows,
        sections=sections,
        missing=sorted(set(missing)),
        differences=mismatch,
        previous_edition=v.template_version,
        previous_hash=previous.get("sha256"),
        changed_sections=[s["key"] for s in sections if s not in previous.get("sections", [])],
        removed_sections=[
            s["key"]
            for s in previous.get("sections", [])
            if s["key"] not in {b["key"] for b in sections}
        ],
        translation_id=str(tr.id) if tr else None,
        translation_sha256=tr.sha256 if tr else None,
        status="DRAFT_ONLY",
    )
    result["preview_hash"] = digest(result)
    return result


def numbers(value: str) -> list[str]:
    return re.findall(r"\d+(?:\.\d+)?%?", value)
