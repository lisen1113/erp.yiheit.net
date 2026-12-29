"""Customer-safe print projection. No price calculation or template scripting."""

from decimal import Decimal
from html import escape
from typing import Any


def uppercase(value: Decimal) -> str:
    cents = int(value * 100)
    digits = "零壹贰叁肆伍陆柒捌玖"
    integer = str(cents // 100)
    out = ""
    gap = False
    for i, c in enumerate(integer):
        power = len(integer) - 1 - i
        if c != "0":
            if gap and out:
                out += "零"
            out += digits[int(c)] + ("", "拾", "佰", "仟")[power % 4]
            gap = False
        else:
            gap = True
        if power and power % 4 == 0 and int(integer[max(0, i - 3) : i + 1]):
            out += ("", "万", "亿", "兆")[power // 4]
    j, f = divmod(cents % 100, 10)
    return (
        (out or "零")
        + "元"
        + (digits[j] + "角" if j else "零" if f and cents >= 100 else "")
        + (digits[f] + "分" if f else "整")
    )


def fmt(value: Decimal) -> str:
    return (
        format(value, ",f").rstrip("0").rstrip(".")
        if "." in format(value, "f")
        else format(value, ",f")
    )


def layout(d: dict[str, Any], logo: str = "", bank: str = "") -> tuple[str, str]:
    def t(zh: str, en: str) -> str:
        return en if d["language"] == "en" else zh

    def e(x: object) -> str:
        return escape(str(x or ""))

    def money(v: str) -> str:
        return format(Decimal(v), ",.2f")

    status = e(d["status"])
    mark = "" if d["status"] == "ORIGINAL" else f"<aside>{status}</aside>"
    title = t("报价单", "Quotation")
    totals = [t("未税金额", "Net"), t("税额", "Tax"), t("含税金额", "Gross")]
    basis = t("含税", "incl. tax") if d["inclusive"] else t("未税", "excl. tax")
    labels = [
        "#",
        t("产品及规格", "Product / Specifications"),
        t("数量", "Qty"),
        t("单位", "Unit"),
        t("单价", "Price") + " " + basis,
        t("税率", "VAT"),
        *totals,
    ]
    rows = []
    for line in d["lines"]:
        spec = str(line["description"])
        sku = e(line["sku_no"]) if d["show_sku"] else ""
        mpn = "MPN " + e(line["mpn"]) if line["mpn"] else ""
        cells = [
            fmt(Decimal(line["quantity"])),
            e(line["unit"]),
            fmt(Decimal(line["unit_price"])),
            fmt(Decimal(line["tax_rate"]) * 100) + "%",
            *[money(line[k]) for k in ("amount_excl_tax", "tax_amount", "amount_incl_tax")],
        ]
        for start in range(0, max(1, len(spec)), 180):
            text = e(spec[start : start + 180])
            detail = f"<b>{e(line['name'])}</b> {sku}<br>{mpn}<br>" if not start else ""
            values = "".join(f"<td>{v}</td>" for v in cells) if not start else "<td colspan=7></td>"
            rows.append(f"<tr><td>{e(line['line_no'])}</td><td>{detail}{text}</td>{values}</tr>")
    summary = " · ".join(k + " " + money(v) for k, v in zip(totals, d["totals"], strict=True))
    image = f'<img src="{logo}">' if logo else ""
    head = "".join(f"<th>{x}</th>" for x in labels)
    page = f"""<!doctype html><meta charset=utf-8><style>
    @page{{size:A4}} body{{font:10pt 'Noto Sans CJK SC',sans-serif;
color:#303641;
overflow-wrap:anywhere;
margin:0}}
    aside{{position:fixed;
top:44%;
left:12%;
transform:rotate(-35deg);
color:#aa431c30;
font-size:44pt}}
    header{{display:flex;
justify-content:space-between;
border-bottom:3px solid #cf5327;
padding-bottom:10px}}
    img{{max-width:160px;
max-height:48px;
display:block}}strong{{font-size:16pt}}table{{width:100%;
border-collapse:collapse;
table-layout:fixed;
font-size:8pt}}
    td,th{{padding:4px 2px;
text-align:right;
border-bottom:1px solid #bbc4ca;
vertical-align:top}}
    th{{background:#235f60;
color:white}}td:nth-child(2),th:nth-child(2){{text-align:left;
width:27%}}
    th:first-child,th:nth-child(4){{width:5%}}tr,section,article{{break-inside:avoid}}section{{padding-top:10px;
text-align:right}}article{{margin-top:16px;
height:70px;
border-top:1px solid #888}}
    </style>{mark}<header>
<div>{image}{e(d["company_name"])}
<br>{e(d["company_name_en"])}
<br>{t("税号", "Tax ID")} {e(d.get("tax_no"))}</div>

<div>
<strong>{title}</strong>
 · {status}
<br>{e(d["no"])} / V{d["version"]}</div></header>

<p>{t("客户", "Customer")} {e(d["customer_name"])}
 · {e(d["contact"])}
{t("项目", "Project")} {e(d["project"])}
<br>
    {t("销售", "Sales")} {e(d["sales"])}
{t("日期", "Date")} {e(d["date"])}
{t("有效至", "Valid until")} {e(d["until"])}
 · CNY</p>

<table>
<thead>
<tr>{head}</tr></thead>
<tbody>{"".join(rows)}</tbody></table>

<section><b>{summary}</b>
<br>{t("人民币大写", "RMB in words")} {uppercase(Decimal(d["totals"][2]))}

<p>{t("付款", "Payment")} {e(d["payment_terms"])}
<br>{t("交付", "Delivery")} {e(d["delivery_terms"])}</p>
    {e(bank)}
<article>{t("供方签章", "Supplier signature")}
{t("客户确认", "Customer signature")}</article></section>"""
    footer = f"""
<div style="font:9px 'Noto Sans CJK SC';
width:100%;
text-align:center">{e(d["address"])}
 · {e(d["telephone"])}
 · {e(d["website"])}
<br>{e(d["time"])}
 · T{d["edition"]} / V{d["version"]}
 · {e(d["code"])}
 · {t("页", "Page")}
<span class="pageNumber"></span>/
<span class="totalPages"></span></div>"""
    return page, footer
