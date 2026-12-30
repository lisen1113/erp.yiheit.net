from decimal import InvalidOperation

import pytest
from yihe_api.quotations.stationery import frame, sample_layout


@pytest.fixture
def note():
    return dict(
        company_name="甲<乙",
        company_name_en="Synthetic",
        language="zh",
        address="A",
        telephone="B",
        website="C",
        edition=1,
        version=2,
        time="UTC",
        no="TEST",
        code="CODE",
        status="COPY",
        customer_name="合成客户",
        supplier_name="合成供应商",
        inclusive=True,
        lines=[
            dict(
                line_no=1,
                sku_no="T-1",
                name="设备",
                description="TEST",
                quantity="1.0000",
                unit="台",
                unit_price="0.00",
                amount_incl_tax="0.00",
            )
        ],
        totals=["0.00"] * 3,
        cost="NEVER",
        bank="NEVER",
    )


@pytest.mark.parametrize("status", ["DRAFT", "VOID", "REVERSED", "TERMINATED", "INVALID / COPY"])
def test_watermark(note, status):
    note["status"] = status
    header, footer = frame(note, "dispatch")
    assert all(x in header for x in status.split(" / "))
    assert "甲&lt;乙" in header and "TEST" in header and "CODE" in footer


def test_voucher(note):
    with pytest.raises(PermissionError):
        sample_layout(note, "dispatch")
    html, _ = sample_layout(note, "dispatch", price_access=True)
    assert all(x in html for x in ("合成客户", "设备", "含税单价", "0.00", "签收"))
    assert "NEVER" not in html
    assert "0.00" not in sample_layout(note, "delivery")[0]
    overlay, _ = sample_layout(note, "dispatch", price_access=True, overlay=True)
    assert "甲&lt;乙" not in overlay and "合成客户" in overlay


@pytest.mark.parametrize("field", ["customer_name", "name", "unit_price", "quantity"])
def test_required(note, field):
    target = note if field == "customer_name" else note["lines"][0]
    target[field] = ""
    with pytest.raises((ValueError, InvalidOperation)):
        sample_layout(note, "dispatch", price_access=True)


@pytest.mark.parametrize("status", ["UNKNOWN", "ORIGINAL"])
def test_no_live_source(note, status):
    note["status"] = status
    with pytest.raises(ValueError):
        sample_layout(note, "order", price_access=True)


def test_total_mismatch(note):
    note["totals"][2] = "1.00"
    with pytest.raises(ValueError):
        sample_layout(note, "dispatch", price_access=True)


@pytest.mark.parametrize("kind", ["receipt", "dispatch"])
def test_triplicate_ticket(note, kind):
    with pytest.raises(PermissionError):
        sample_layout(note, kind)
    note["lines"][0]["remark"] = "<test>"
    note["settled"] = "0.00"
    html, foot = sample_layout(note, kind, price_access=True)
    assert html.count("<table>") == 1 and html.count("<th>") == 7
    assert "241mm 139.7mm" in html and "打印时间" in foot
    assert "NEVER" not in html and "&lt;test&gt;" in html
    assert "优惠金额　</span>" in html
    if kind == "receipt":
        assert "实付金额　0.00" in html and "入库仓库" in html and "合成供应商" in html
        assert "合成客户" not in html and "运单号" not in html
    else:
        assert "实收金额　0.00" in html and "出库仓库" in html and "运单号" in html
        assert "合成供应商" not in html


@pytest.mark.parametrize(
    "field", ["sku_no", "unit", "quantity", "name", "unit_price", "amount_incl_tax"]
)
def test_inbound_incomplete(note, field):
    note["lines"][0][field] = ""
    with pytest.raises((ValueError, InvalidOperation)):
        sample_layout(note, "receipt", price_access=True)


def test_inbound_supplier_required(note):
    note["supplier_name"] = " "
    with pytest.raises(ValueError):
        sample_layout(note, "receipt", price_access=True)
