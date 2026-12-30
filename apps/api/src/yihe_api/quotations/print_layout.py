"""Customer-safe print projection. No price calculation or template scripting."""

from decimal import Decimal
from html import escape
from typing import Any

from .stationery import frame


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

    if d["language"] not in {"zh", "en"} or not d["lines"]:
        raise ValueError("Missing language or lines")
    banner, footer = frame(d, "quote", logo)
    totals = [t("未税金额", "Net"), t("税额", "Tax"), t("含税金额", "Gross")]
    basis = t("含税", "incl. tax") if d["inclusive"] else t("未税", "excl. tax")
    labels = [
        "#",
        t("产品及规格", "Product / Specifications"),
        t("数量", "Qty"),
        t("单位", "Unit"),
        t("单价", "Price") + "<br>" + basis,
        t("税率", "VAT"),
        *totals,
    ]
    rows = []
    keys = ("amount_excl_tax", "tax_amount", "amount_incl_tax")
    for k, total in zip(keys, d["totals"], strict=True):
        if sum(Decimal(x[k]) for x in d["lines"]) != Decimal(total):
            raise ValueError("Frozen quote totals mismatch")
    for line in d["lines"]:
        sku = e(line["sku_no"]) if d["show_sku"] else ""
        mpn = f"<div>MPN {e(line['mpn'])}</div>" if line["mpn"] else ""
        cells = [
            fmt(Decimal(line["quantity"])),
            e(line["unit"]),
            fmt(Decimal(line["unit_price"])),
            fmt(Decimal(line["tax_rate"]) * 100) + "%",
            *[money(line[k]) for k in keys],
        ]
        prices = "".join(f"<td>{v}</td>" for v in cells)
        rows.append(f"""<tr><td>{e(line["line_no"])}</td>
<td><b>{e(line["name"])}</b> {sku}{mpn}<div class="spec">{e(line["description"])}</div></td>
{prices}</tr>""")

    def fields(pairs: list[tuple[str, str]]) -> str:
        return "".join(
            f"<div><span>{label}</span> {e(d[key])}</div>" for label, key in pairs if d.get(key)
        )

    buyer = fields(
        [
            (t("客户", "Customer"), "customer_name"),
            (t("联系人", "Contact"), "contact"),
            (t("项目", "Project"), "project"),
        ]
    )
    seller = fields(
        [
            (t("销售", "Sales"), "sales"),
            (t("报价日期", "Date"), "date"),
            (t("有效至", "Valid until"), "until"),
        ]
    )
    terms = fields(
        [(t("付款", "Payment"), "payment_terms"), (t("交付", "Delivery"), "delivery_terms")]
    )
    summary = "".join(
        f"<div>{label}<br><b>{money(v)}</b></div>"
        for label, v in zip(totals, d["totals"], strict=True)
    )
    account = f"<section>{t('收款信息', 'Remittance')} · CNY<br>{e(bank)}</section>" if bank else ""
    signatures = "".join(
        f"<div>{v}</div>"
        for v in [
            t("客户确认", "Customer signature"),
            t("销售", "Sales"),
            t("审批", "Approval"),
            t("日期", "Date"),
        ]
    )
    cols = "".join(f'<col style="width:{v}%">' for v in (4, 29, 8, 6, 12, 6, 12, 11, 12))
    header = "".join(f"<th>{v}</th>" for v in labels)
    page = f"""<!doctype html><html lang="{d["language"]}"><meta charset=utf-8><style>
@page{{size:A4 portrait}}
body{{font:10pt/1.42 'Noto Sans CJK SC',sans-serif;margin:0;color:#202d34;
overflow-wrap:anywhere;width:187mm}}
aside{{position:fixed;top:44%;left:15%;transform:rotate(-32deg);color:#aa431c25;font-size:42pt}}
.info,.summary,article{{display:grid;grid-template-columns:54% 46%;gap:0}}
.info{{border-top:2px solid #ba4725;background:#f0f5f5;padding:3mm;margin-bottom:4mm}}
.info>div:first-child{{padding-right:6mm;border-right:1px solid #c5d7d8}}
.info>div:last-child{{padding-left:6mm}}
span{{color:#28585a;font-size:9pt;margin-right:2mm}}
table{{border-collapse:collapse;table-layout:fixed;width:100%;font-size:8.5pt}}
th,td{{padding:1.45mm .55mm;text-align:right;border-bottom:.2mm solid #bbc4ca}}
th{{background:#194c50;color:white;font-size:8pt}}
td{{vertical-align:top}}td:nth-child(2),th:nth-child(2){{text-align:left}}
td:first-child,th:first-child{{text-align:center}}
.spec,section{{white-space:pre-wrap}}
tr,section,article,.summary,.words{{break-inside:avoid}}
.summary{{grid-template-columns:repeat(3,1fr);text-align:right;padding:2mm;
border-top:1px solid #194c50;background:#eef4f4}}
.summary b{{font-size:11pt}}.words{{text-align:right;padding:2mm 0}}
section{{margin-top:3mm;font-size:9pt}}
article{{margin-top:6mm;grid-template-columns:34% 23% 23% 20%;font-size:9pt}}
article div{{border-top:1px solid #687478;margin-right:3mm;height:15mm;padding-top:1mm}}
</style><body>{banner}
<main data-cont="{t("续", "cont.")}" data-summary="{t("报价汇总", "Summary")} {e(d["no"])}
 / V{e(d["version"])}">
<div class="info"><div>{buyer}</div><div>{seller}<div>CNY · {basis}</div></div></div>
<table><colgroup>{cols}</colgroup><thead><tr>{header}</tr></thead>
<tbody>{"".join(rows)}</tbody></table>
<div class="closing"><div class="summary">{summary}</div>
<div class="words">{t("人民币大写", "RMB in words")}　{uppercase(Decimal(d["totals"][2]))}</div>
<section>{terms}</section>{account}<article>{signatures}</article></div></main></body></html>"""
    return page, footer
