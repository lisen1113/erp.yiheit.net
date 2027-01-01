import pytest
from pydantic import ValidationError
from yihe_api.quotations.template_engine import LANGS, Content, compose, fingerprint


def sample(lang):
    def clause(key, zh, en):
        return dict(key=key, zh=zh if lang != "en" else "", en=en if lang != "zh" else "")

    parts = [
        clause(
            "DOC",
            "仅供测试 {contract_no} {date} 买方 {buyer} 卖方 {seller}",
            "Test only {contract_no} {date} Buyer {buyer} Seller {seller}",
        ),
        clause(
            "ITEMS",
            "商品 {items} {currency} {net} {tax} {total}",
            "Items {items} {currency} {net} {tax} {total}",
        ),
        clause("PAY", "付款 {payment} 交付 {delivery}", "Payment {payment} Delivery {delivery}"),
    ]
    if lang == "bilingual":
        parts.append(clause("PRIORITY", "{priority}", "{priority}"))
    return dict(
        code="SAMPLE", language=lang, priority="zh" if lang == "bilingual" else None, clauses=parts
    )


@pytest.mark.parametrize("lang", LANGS)
def test_synthetic_contract(lang):
    c = Content.model_validate(sample(lang))
    assert c.synthetic
    shared = dict(
        contract_no="SC-TEST",
        date="2026-01-01",
        items="设备 / Device · 订阅 / Subscription · 服务 / Service",
        currency="CNY",
        net="100.01",
        tax="13.00",
        total="113.01",
    )
    local = {
        key: dict(
            buyer="买方" * 100 if key == "zh" else "Buyer " * 100,
            seller="卖方" if key == "zh" else "Seller",
            payment="测试" if key == "zh" else "Test",
            delivery="测试" if key == "zh" else "Test",
        )
        for key in LANGS[lang]
    }
    missing = []
    sections = compose(c, shared, local, missing)
    assert not missing and sections == compose(c, shared, local, [])
    for key in LANGS[lang]:
        assert local[key]["buyer"] in sections[0][key]
        assert "100.01 13.00 113.01" in sections[1][key]
    if lang == "bilingual":
        assert "Chinese" in sections[-1]["en"]
        assert fingerprint(c) != fingerprint(c.model_copy(update={"priority": "en"}))
        del local["en"]["buyer"]
        result = compose(c, shared, local, missing)
        assert "DOC.en.buyer" in missing and "[MISSING]" in result[0]["en"]


@pytest.mark.parametrize(
    "bad",
    [
        "<script>",
        "{cost}",
        "{buyer.name}",
        "{total}",
        "100",
        "http://test.invalid",
        "{tax*price}",
        "{profit}",
        "{rebate}",
        "$secret",
    ],
)
def test_block_invalid_clause(bad):
    source = sample("bilingual")
    source["clauses"][0]["zh"] += bad
    with pytest.raises(ValidationError):
        Content.model_validate(source)


def test_priority_required():
    with pytest.raises(ValidationError):
        Content.model_validate({**sample("bilingual"), "priority": None})


@pytest.mark.parametrize("lang", LANGS)
def test_mixed_snapshot_projection(lang, monkeypatch):
    from decimal import Decimal
    from types import SimpleNamespace as Obj
    from unittest.mock import Mock
    from uuid import uuid4

    from yihe_api.quotations import template_binding as b

    c = Obj(
        company_id=uuid4(),
        language=lang,
        amount_excl_tax=Decimal("100.01"),
        tax_amount=Decimal("13.00"),
        amount_incl_tax=Decimal("113.01"),
        contract_no="SC-SAMPLE",
    )
    v = Obj(
        id=uuid4(),
        version_no=1,
        template_version=0,
        snapshot_json={
            "language": "zh",
            "payment_terms": "30天",
            "delivery_terms": "测试",
            "signing_date": "2027-01-01",
        },
    )
    content = Content.model_validate(sample(lang))
    t = Obj(id=uuid4(), content=content.model_dump(), edition=1, sha256=fingerprint(content))
    parties = [
        Obj(
            party_role="buyer",
            facts=dict(name="样本" * 100, address="测试", contact={"name": "测试"}),
        ),
        Obj(
            party_role="seller",
            facts=dict(company_name="合成", company_name_en="Sample", address="测试"),
            bank_snapshot_id=uuid4(),
        ),
    ]
    tr = Obj(
        id=uuid4(),
        sha256="a" * 64,
        fields=dict(
            buyer_en="Buyer",
            buyer_address_en="Sample",
            seller_address_en="Sample",
            contact_en="Test",
            payment_en="30 days",
            delivery_en="Test",
        ),
    )
    rows = []
    descriptions = []
    for i, (cn, en) in enumerate(
        [("设备", "Device"), ("订阅", "Subscription"), ("服务", "Service")], 1
    ):
        d = Obj(
            id=uuid4(),
            sku_id=uuid4(),
            template_id=uuid4(),
            template_revision=1,
            input_sha256="b" * 64,
            kind="detailed",
            language="zh",
            description=cn,
            manufacturer_part_no=None,
            english=en,
        )
        descriptions.append(d)
        rows.append(
            Obj(
                line_no=i,
                sku_id=d.sku_id,
                quantity="1.0000",
                unit_price="33.336667",
                unit_price_incl_tax="37.670000",
                tax_rate="0.13",
                adjustment="0.01" if i == 3 else "0.00",
                amount_excl_tax="33.33" if i == 3 else "33.34",
                tax_amount="4.34" if i == 3 else "4.33",
                amount_incl_tax="37.67",
                facts=dict(
                    description_snapshot_id=str(d.id), name=cn, description=cn, sku_no=f"LAB{i}"
                ),
            )
        )
    monkeypatch.setattr(
        b, "counterpart", lambda db, d, lang: dict(name=d.english, description=d.english)
    )
    db = Mock()
    db.scalars.side_effect = [parties, rows]
    db.scalar.side_effect = [Obj(account_no_last4="0001"), tr, *descriptions]
    result = b.project(db, c, v, t)
    assert result["shared"]["bank"] == "****0001"
    assert not result["missing"] and not result["differences"]
    assert result["lines"][-1]["adjustment"] == "0.01"
    assert sum(Decimal(x["amount_incl_tax"]) for x in result["lines"]) == c.amount_incl_tax
    assert result["lines"][0]["unit_price"] == "33.336667"
    assert all(k in x for x in result["lines"] for k in LANGS[lang])


def test_nested_number_and_no_translation_fallback():
    from yihe_api.quotations.template_engine import Translation

    body = sample("bilingual")
    body["clauses"][1]["level"] = 2
    assert compose(Content.model_validate(body), {}, {"zh": {}, "en": {}}, [])[1]["number"] == "1.1"
    for field in ("中文名称", "1234 5678 9101 1213"):
        with pytest.raises(ValidationError):
            Translation(version_no=1, evidence="sample", fields={"buyer_en": field})
