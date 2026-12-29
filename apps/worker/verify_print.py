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
)
for item in sample["lines"]:
    item.update(
        name=f"设备{item['line_no']:03}",
        unit_price=item["amount_incl_tax"] + ".00",
        description="长规格" * 12 if item["line_no"] == 1 else "测试",
        reference=f"REF{item['line_no']:03}",
        due="2026-12-31",
    )
for kind in ("order", "delivery", "purchase", "statement", "notice", "dispatch", "overlay"):
    output = sample_layout(
        sample,
        "dispatch" if kind == "overlay" else kind,
        price_access=True,
        overlay=kind == "overlay",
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
        if kind in ("dispatch", "overlay"):
            assert "合成客户" in compact
        assert "TEST039" in compact and "测试样张" in compact, (kind, i, compact[:120])
        assert "sample-verification" in compact and f"{i}/{len(pages)}" in compact
        assert ("10,650.00" in compact) == (kind != "delivery" and i == len(pages))
    body = "".join("".join(pages).split())
    prefix = "REF" if kind in ("statement", "notice") else "设备"
    assert all(body.count(f"{prefix}{i:03}") == 1 for i in range(1, 101))
    if kind in ("dispatch", "overlay"):
        assert "合成客户" in body and "113.00" in body and "签收" in body
        per_page = [re.findall(r"设备[0-9]{3}", "".join(p.split())) for p in pages]
        if kind == "dispatch":
            full_rows = per_page
        else:
            assert per_page == full_rows, "Preprinted forms must retain row positions"
    print(kind, len(pages), hashlib.sha256(pdf).hexdigest())


# Short sample for finance to check the complete voucher on one sheet.
short = dict(sample, lines=sample["lines"][1:5], totals=["400.00", "26.00", "426.00"])
file = Path("sample-dispatch-single.pdf")
pdf = chromium(*sample_layout(short, "dispatch", price_access=True))
file.write_bytes(pdf)
text = subprocess.check_output(["pdftotext", "-layout", str(file), "-"]).decode()
assert text.count("\f") == 1 and "426.00" in text and "合成客户" in text
print("dispatch-single", 1, hashlib.sha256(pdf).hexdigest())
