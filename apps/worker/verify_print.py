"""CI-only synthetic fixture, no production data."""

import hashlib
import subprocess
from pathlib import Path

from print_worker import chromium
from yihe_api.quotations.print_layout import layout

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
        if "PN" in compact:
            assert ("产品" if zh else "Product") in compact
        assert ("10,650.00" in compact) == (i == len(pages))
    assert "TEST037" in body and ("税号" if zh else "TaxID") in body
    assert "10,000.00" in body and "650.00" in body.replace("10,650.00", "")
    assert "壹万零陆佰伍拾元整" in body
    print(lang, len(pages), hashlib.sha256(pdf).hexdigest())
