"""Synthetic frozen values only. In particular do not rederive line tax."""

from decimal import Decimal

import pytest
from yihe_api.quotations.print_layout import layout, uppercase


@pytest.fixture
def sheet():
    return dict(
        company_name="合成",
        company_name_en="Demo",
        language="zh",
        tax_no="TEST",
        code="verify",
        no="TEST-1",
        version=2,
        edition=1,
        status="DRAFT / 草稿",
        time="UTC",
        address="TEST",
        telephone="TEST",
        website="example.invalid",
        inclusive=True,
        customer_name="Test <script>",
        contact=None,
        project=None,
        sales="A",
        date="2026-12-30",
        until=None,
        payment_terms="保留 & 条款",
        delivery_terms="TEST",
        show_sku=False,
        cost="PRIVATE",
        lines=[
            dict(
                line_no=1,
                name="Model",
                mpn="PN-40",
                unit="台",
                sku_no="PRIVATE-SKU",
                description="A<test>",
                unit_price="0.050000",
                tax_rate="0.13",
                quantity="1.0000",
                amount_excl_tax="0.04",
                tax_amount="0.01",
                amount_incl_tax="0.05",
            ),
            dict(
                line_no=2,
                name="Service",
                unit="次",
                mpn=None,
                description="Support",
                unit_price="0.050000",
                tax_rate="0.13",
                quantity="1",
                amount_excl_tax="0.05",
                tax_amount="0.00",
                amount_incl_tax="0.05",
            ),
        ],
        totals=["0.09", "0.01", "0.10"],
    )


@pytest.mark.parametrize("language", ["zh", "en"])
@pytest.mark.parametrize("inclusive", [True, False])
def test_quote_freeze(sheet, language, inclusive):
    sheet.update(language=language, inclusive=inclusive)
    if not inclusive:
        for line in sheet["lines"]:
            line["unit_price"] = line["amount_excl_tax"]
    html, foot = layout(sheet)
    assert "PRIVATE" not in html and "<script>" not in html and "A&lt;test&gt;" in html
    assert html.count("MPN ") == 1 and html.count("PN-40") == 1
    assert "CNY" in html and "0.09" in html and "0.10" in html
    assert "<td>0.05</td><td>0.00</td><td>0.05</td>" in html
    assert "verify" in foot and "V2" in foot and "None" not in html
    assert "收款信息" not in html and "Remittance" not in html
    assert "TEST-BANK" in layout(sheet, bank="TEST-BANK")[0]


@pytest.mark.parametrize("i", [0, 1, 2])
def test_bad_total(sheet, i):
    sheet["totals"][i] = "1.00"
    with pytest.raises(ValueError, match="totals"):
        layout(sheet)


def test_precision(sheet):
    line = sheet["lines"][0]
    line.update(quantity="1234.5678", unit_price="123456.789123")
    html, _ = layout(sheet)
    assert "1,234.5678" in html and "123,456.789123" in html
    assert uppercase(Decimal("100000001.01")) == "壹亿零壹元零壹分"
