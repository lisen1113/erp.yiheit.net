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
        inclusive=True,
        lines=[
            dict(
                line_no=1,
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
