"""CI-only synthetic fixture, no production data."""

import hashlib
import re
import subprocess
from pathlib import Path

from print_worker import chromium
from yihe_api.quotations.print_layout import layout
from yihe_api.quotations.stationery import sample_layout

for lang in ("zh", "en"):
    zh = lang == "zh"
    d = dict(
        company_name="合成样张",
        company_name_en="Synthetic",
        language=lang,
        address="Shanghai",
        tax_no="TEST037",
        telephone="TEST",
        website="example.invalid",
        project="TEST",
        contact="SAMPLE",
        customer_name="TEST",
        sales="Test",
        status="DRAFT / 草稿",
        edition=1,
        show_sku=False,
        version=1,
        no="TEST",
        date="2026-12-01",
        until="",
        time="2026-12-01 UTC",
        code="sample-verification",
        inclusive=zh,
        totals=["10000.00", "650.00", "10650.00"],
        payment_terms="TEST",
        delivery_terms="TEST",
        lines=[
            dict(
                line_no=i,
                name="测试设备" if zh else "Test Device",
                mpn=f"PN{i:03}",
                description=("测试规格" if zh else "Specifications ") * (70 if i == 1 else 2),
                unit="EA",
                quantity="1.0000",
                unit_price="113" if zh and i % 2 else "100",
                tax_rate="0.13" if i % 2 else "0",
                amount_excl_tax="100",
                tax_amount="13" if i % 2 else "0",
                amount_incl_tax="113" if i % 2 else "100",
            )
            for i in range(1, 101)
        ],
    )
    pdf = chromium(*layout(d))
    file = Path(f"sample-{lang}.pdf")
    file.write_bytes(pdf)
    pages = (
        subprocess.check_output(["pdftotext", "-layout", str(file), "-"])
        .decode()
        .strip()
        .split("\f")
    )
    assert len(pages) > 1
    body = "".join("".join(pages).split())
    assert all(body.count(f"PN{i:03}") == 1 for i in range(1, 101))
    for i, page in enumerate(pages, 1):
        compact = "".join(page.split())
        assert "sample-verification" in compact and f"{i}/{len(pages)}" in compact, compact[-100:]
        assert ("报价单" if zh else "Quotation") in compact and "DRAFT" in compact
        if "PN" in compact:
            assert ("产品" if zh else "Product") in compact
        assert ("10,650.00" in compact) == (i == len(pages))
    assert "TEST037" in body and ("税号" if zh else "TaxID") in body
    assert "10,000.00" in body and "650.00" in body.replace("10,650.00", "")
    assert "壹万零陆佰伍拾元整" in body
    print(lang, len(pages), hashlib.sha256(pdf).hexdigest())

# T039 fixtures use synthetic data only. No document can be posted here.
sample = dict(
    d,
    language="zh",
    customer_name="合成客户",
    supplier_name="合成供应商",
    inclusive=True,
    status="COPY",
    no="TEST039",
    maker="测试员甲",
    sales="测试员乙",
    warehouse="合成总仓",
    instructions="票据版式核对",
    summary="合成业务",
    time="2026-12-29 14:30",
    company_name="上海以和 · 合成样张",
)
for item in sample["lines"]:
    item.update(
        sku_no=f"T-{item['line_no']:04}",
        name=f"设备{item['line_no']:03}",
        unit_price=item["amount_incl_tax"] + ".00",
        description="长规格" * 12 if item["line_no"] == 1 else "测试",
        reference=f"REF{item['line_no']:03}",
        due="2026-12-31",
    )
for kind in (
    "order",
    "delivery",
    "purchase",
    "statement",
    "notice",
    "dispatch",
    "overlay",
    "receipt",
    "receipt-overlay",
):
    base = {"overlay": "dispatch", "receipt-overlay": "receipt"}.get(kind, kind)
    form = (
        dict(sample, no=("CR-" if base == "receipt" else "XC-") + "TEST039")
        if base in ("receipt", "dispatch")
        else sample
    )
    output = sample_layout(
        form,
        base,
        price_access=True,
        overlay=kind.endswith("overlay"),
    )
    pdf = chromium(*output)
    file = Path(f"sample-{kind}.pdf")
    file.write_bytes(pdf)
    pages = (
        subprocess.check_output(["pdftotext", "-layout", str(file), "-"])
        .decode()
        .strip()
        .split("\f")
    )
    assert len(pages) > 1
    for i, page in enumerate(pages, 1):
        compact = "".join(page.split())
        if base in ("dispatch", "receipt"):
            assert ("合成客户" if base == "dispatch" else "合成供应商") in compact
        assert "TEST039" in compact and "测试样张" in compact, (kind, i, compact[:120])
        assert "sample-verification" in compact and f"{i}/{len(pages)}" in compact
        assert ("10,650.00" in compact) == (kind != "delivery" and i == len(pages))
    body = "".join("".join(pages).split())
    prefix = "REF" if kind in ("statement", "notice") else "设备"
    assert all(body.count(f"{prefix}{i:03}") == 1 for i in range(1, 101))
    if base in ("dispatch", "receipt"):
        assert "113.00" in body and ("签收" if base == "dispatch" else "验收") in body
        assert body.count("财务复核") == 1 and "财务复核" in pages[-1]
        assert all(body.count(f"T-{i:04}") == 1 for i in range(1, 101))
        per_page = [re.findall(r"设备[0-9]{3}", "".join(p.split())) for p in pages]
        if kind == base:
            full_rows = per_page
        else:
            assert per_page == full_rows, "Preprinted forms must retain row positions"
    print(kind, len(pages), hashlib.sha256(pdf).hexdigest())


# Short sample for finance to check the complete voucher on one sheet.
for kind in ("dispatch", "receipt"):
    inbound = kind == "receipt"
    short = dict(
        sample,
        no=("CR" if inbound else "XC") + "-TEST-001",
        lines=[
            dict(
                sku_no="TEST-001",
                name="商用笔记本",
                description="/ 测试CPU / 16GB / 512GB / 银",
                quantity="2",
                unit="台",
                unit_price="3100.00" if inbound else "3600.00",
                amount_incl_tax="6200.00" if inbound else "7200.00",
            ),
            dict(
                sku_no="TEST-002",
                name="便携式扩展坞",
                description="/ USB-C / 灰色",
                quantity="3",
                unit="件",
                unit_price="90.00" if inbound else "120.00",
                amount_incl_tax="270.00" if inbound else "360.00",
            ),
        ],
        totals=["", "", "6470.00" if inbound else "7560.00"],
    )
    file = Path(f"sample-{kind}-single.pdf")
    pdf = chromium(*sample_layout(short, kind, price_access=True))
    file.write_bytes(pdf)
    text = subprocess.check_output(["pdftotext", "-layout", str(file), "-"]).decode()
    compact = "".join(text.split())
    assert text.count("\f") == 1 and ("6,470.00" if inbound else "7,560.00") in compact
    for key in [
        "商品编号",
        "含税单价",
        "含税金额",
        "备注",
        "财务复核",
        "打印时间",
        "采购入库单" if inbound else "销售出库单",
        "实付金额" if inbound else "实收金额",
    ]:
        assert key in compact, (key, compact)
    print(kind + "-single", 1, hashlib.sha256(pdf).hexdigest())
