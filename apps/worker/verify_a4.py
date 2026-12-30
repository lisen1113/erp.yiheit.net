"""CI-only A4 evidence. No production data, no uploads of bank-bearing PDFs."""

import base64
import hashlib
import json
import subprocess
from decimal import Decimal
from pathlib import Path

from print_worker import chromium
from yihe_api.quotations.print_layout import layout, uppercase


def brand():
    asset = b"""<svg xmlns="http://www.w3.org/2000/svg" width="440" height="90">
    <rect width="80" height="80" fill="#194c50"/>
    <rect x="55" width="25" height="25" fill="#b94820"/>
    <text x="105" y="68" font-size="74" fill="#194c50">DEMO</text></svg>"""
    return "data:image/svg+xml;base64," + base64.b64encode(asset).decode()


def fixture(lang, inclusive, case):
    zh = lang == "zh"
    lines = []
    for n in range(1, {"single": 4, "long": 15, "100": 100}[case] + 1):
        i = (n - 1) % 4
        product = (
            ("商用笔记本", "商用扩展坞", "办公软件订阅", "技术服务")
            if zh
            else (
                "Business notebook",
                "Docking station",
                "Office subscription",
                "Technical service",
            )
        )[i]
        spec = (
            (
                "测试处理器 / 16GB / 512GB / 银色",
                "双显示输出 / USB-C",
                "按年订阅 / 每用户",
                "远程技术支持 / 12 个月",
            )
            if zh
            else (
                "Demo CPU / 16GB / 512GB / Silver",
                "Dual display / USB-C",
                "Annual term / Per user",
                "Remote support / 12 months",
            )
        )[i]
        if case == "long" and n == 2:
            spec = (
                spec
                + "\n"
                + (
                    "长规格验证，接口和兼容性以本行冻结说明为准。"
                    if zh
                    else "Extended specification with confirmed interface compatibility. "
                )
                * 100
                + " END040"
            )
        net, tax, gross, rate = [
            ("1000.00", "130.00", "1130.00", "0.13"),
            ("100.00", "13.00", "113.00", "0.13"),
            ("250.00", "15.00", "265.00", "0.06"),
            ("50.00", "0.00", "50.00", "0"),
        ][i]
        lines.append(
            dict(
                line_no=n,
                sku_no=f"PRIVATE-{n}",
                name=f"{product} QX{n:03}",
                description=spec,
                mpn=f"DEMO-{n:03}" if i < 2 else None,
                quantity="1.0000",
                unit=(("台", "件", "份", "次") if zh else ("EA", "EA", "User", "Visit"))[i],
                unit_price=gross if inclusive else net,
                tax_rate=rate,
                amount_excl_tax=net,
                tax_amount=tax,
                amount_incl_tax=gross,
            )
        )
    totals = [
        str(sum(Decimal(row[k]) for row in lines))
        for k in ("amount_excl_tax", "tax_amount", "amount_incl_tax")
    ]
    return dict(
        language=lang,
        company_name="上海以和 · 合成样张",
        company_name_en="YIHE / SAMPLE ONLY",
        tax_no="TEST040",
        telephone="TEST",
        address="上海 · 测试地址" if zh else "Shanghai / Sample",
        website="example.invalid",
        no="QT-TEST-040",
        code=f"T040-{lang}-{int(inclusive)}-{case}",
        edition=1,
        version=1,
        time="2026-12-30 10:00 CST",
        date="2026-12-30",
        until="2027-01-15",
        customer_name="合成客户甲" if zh else "Sample Enterprise Technology Solutions Limited",
        contact="测试联系人" if zh else "Demo Contact",
        sales="销售甲" if zh else "Sample Sales",
        project="办公设备更新" if zh else "Workplace renewal",
        status="DRAFT / 草稿",
        inclusive=inclusive,
        show_sku=False,
        lines=lines,
        totals=totals,
        payment_terms="按双方确认条件执行" if zh else "As agreed",
        delivery_terms="模拟交期 10 个工作日" if zh else "10 business days (sample)",
    )


def run(tool, *args, pdf):
    return subprocess.check_output([tool, *args, "-", "-"], input=pdf)


def visuals(pdf, key, count, *, save=True):
    hashes = []
    for n in range(1, count + 1):
        args = ["pdftoppm", "-f", str(n), "-singlefile", "-gray"]
        raw = subprocess.check_output([*args, "-r", "150", "-"], input=pdf)
        magic, size, depth, pixels = raw.split(b"\n", 3)
        w, h = map(int, size.split())
        assert magic == b"P5" and depth == b"255" and len(pixels) == w * h
        assert 1230 <= w <= 1250 and 1740 <= h <= 1760, (w, h)
        assert min(pixels) < 100
        for y in range(h):
            row = pixels[y * w : (y + 1) * w]
            edge = row if y < 15 or y >= h - 15 else row[:15] + row[-15:]
            assert min(edge) > 220, (key, n, y)
        hashes.append(hashlib.sha256(raw).hexdigest())
        if save and n in (1, count):
            subprocess.run(
                [*args, "-scale-to", "877", "-png", "-", f"{key}-{n}-gray"], input=pdf, check=True
            )
    return hashes


def verify():
    logo = brand()
    evidence = {}
    for lang in ("zh", "en"):
        for inclusive in (True, False):
            for case in ("single", "long", "100"):
                data = fixture(lang, inclusive, case)
                key = f"sample-a4-{lang}-{'gross' if inclusive else 'net'}-{case}"
                pdf = chromium(*layout(data, logo))
                pages = run("pdftotext", "-layout", pdf=pdf).decode().strip().split("\f")
                assert (len(pages) == 1) == (case == "single"), (key, len(pages))
                compact = ["".join(p.split()) for p in pages]
                text = "".join(compact)
                assert "PRIVATE" not in text and "TEST040" in text
                for i, p in enumerate(compact, 1):
                    assert f"{i}/{len(pages)}" in p and data["code"] in p and "DRAFT" in p, (key, i)
                    assert "QT-TEST-040" in p and ("报价单" if lang == "zh" else "Quotation") in p
                    if "QX" in p:
                        assert ("产品" if lang == "zh" else "Product") in p
                    assert (
                        ("人民币大写" if lang == "zh" else "RMBinwords") in p
                        if i == len(pages)
                        else ("人民币大写" not in p and "RMBinwords" not in p)
                    )
                for row in data["lines"]:
                    assert text.count(f"QX{row['line_no']:03}") == 1, (key, row["line_no"])
                    if row["mpn"]:
                        assert text.count(row["mpn"]) == 1
                if case == "long":
                    assert "QX002" in compact[0], "Unused first-page space"
                    assert "END040" in text and ("续" if lang == "zh" else "cont.") in text
                for amount in data["totals"]:
                    assert format(Decimal(amount), ",.2f") in compact[-1], (key, amount)
                assert uppercase(Decimal(data["totals"][2])) in compact[-1]
                assert ("客户确认" if lang == "zh" else "Customersignature") in compact[-1]
                assert (
                    ("含税" if inclusive else "未税") in text
                    if lang == "zh"
                    else (("incl.tax" if inclusive else "excl.tax") in text)
                )
                Path(key + ".pdf").write_bytes(pdf)
                evidence[key] = dict(
                    pages=len(pages),
                    sha256=hashlib.sha256(pdf).hexdigest(),
                    totals=data["totals"],
                    raster150=visuals(pdf, key, len(pages)),
                )
                repeat = chromium(*layout(data, logo))
                assert visuals(repeat, key, len(pages), save=False) == evidence[key]["raster150"]
                print(key, len(pages), evidence[key]["sha256"], flush=True)
    tail = fixture("zh", True, "single")
    tail.update(lines=tail["lines"][:2], totals=["0.09", "0.01", "0.10"], code="ROUND-040")
    for i, row in enumerate(tail["lines"]):
        row.update(
            unit_price="0.05",
            amount_excl_tax=("0.04", "0.05")[i],
            tax_amount=("0.01", "0.00")[i],
            amount_incl_tax="0.05",
        )
    pdf = chromium(*layout(tail, logo))
    text = "".join(run("pdftotext", "-layout", pdf=pdf).decode().split())
    assert "0.040.010.05" in text and "0.050.000.05" in text and "零元壹角" in text
    Path("sample-a4-rounding.pdf").write_bytes(pdf)
    print("rounding", hashlib.sha256(pdf).hexdigest())
    # Never persist a complete account in CI artifacts.
    bank = fixture("zh", True, "single")
    private = chromium(*layout(bank, logo, "合成账户 · 测试银行 · TEST-BANK-040"))
    assert b"TEST-BANK-040" in run("pdftotext", "-layout", pdf=private)
    Path("sample-a4-evidence.json").write_text(json.dumps(evidence, indent=2), encoding="utf8")


if __name__ == "__main__":
    verify()
