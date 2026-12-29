"""Shared server-side stationery. Only quotations have a live source in T039."""

from decimal import Decimal
from html import escape
from typing import Any

TITLES = {
    "quote": ("报价单", "Quotation"),
    "order": ("销售订单确认书", "Order confirmation"),
    "delivery": ("送货单", "Delivery note"),
    "purchase": ("采购订单", "Purchase order"),
    "statement": ("客户对账单", "Statement"),
    "notice": ("收款通知", "Payment notice"),
    "dispatch": ("销售出库单", "Dispatch note"),
}
STATES = {
    "DRAFT": "草稿",
    "VOID": "作废",
    "REVERSED": "红冲",
    "TERMINATED": "终止",
    "COPY": "副本",
    "INVALID": "文件失效",
}


def frame(
    d: dict[str, Any], kind: str, logo: str = "", *, overlay: bool = False
) -> tuple[str, str]:
    """Use frozen projection only. Synthetic adapters cannot issue originals."""
    en = d["language"] == "en"
    dot = kind == "dispatch"
    status = d["status"]
    sample = kind != "quote"
    if status == "ORIGINAL":
        if sample:
            raise ValueError("No authorized document source")
        label = "ORIGINAL" if en else "正本"
    else:
        tokens = status.split(" / ")
        if tokens[0] not in STATES:
            raise ValueError("Unknown status")
        label = " · ".join(f"{v} {STATES[v]}" for v in tokens if v in STATES)
    if sample:
        label = "测试样张 TEST · " + label

    def val(key: str) -> str:
        return escape(str(d[key] or ""))

    title = TITLES[kind][int(en)]
    image = f'<img src="{escape(logo)}">' if logo else ""
    left = (
        ""
        if overlay
        else (
            f"{image}{val('company_name')}<br>{val('company_name_en')}<br>"
            f"{'Tax ID' if en else '税号'} {escape(str(d.get('tax_no') or ''))}"
        )
    )
    mark = "" if status == "ORIGINAL" or dot else f"<aside>{label}</aside>"
    customer = "<br>客户 " + val("customer_name") if dot else ""
    head = f"""{mark}<header>
<div>{left}</div><div><strong>{title}</strong> · {label}
<br>{val("no")} / V{val("version")}{customer}</div></header>"""
    address = "" if overlay else " · ".join(val(k) for k in ("address", "telephone", "website"))
    footer = f"""<div style="font:9px 'Noto Sans CJK SC';width:100%;text-align:center;color:black">
{address}<br>{val("time")} · T{val("edition")} / V{val("version")} · L1
 · {val("code")} · {"Page" if en else "页"}
<span class="pageNumber"></span>/<span class="totalPages"></span></div>"""
    return head, footer


def sample_layout(
    d: dict[str, Any], kind: str, *, price_access: bool = False, overlay: bool = False
) -> tuple[str, str]:
    """Offline samples only. No route, job, original, bank or inventory side effects."""
    dot = kind == "dispatch"
    if kind == "quote" or (overlay and not dot):
        raise ValueError("Unsupported sample")
    priced = kind != "delivery"
    if priced and not price_access:
        raise PermissionError("Price visibility required")
    party = d["supplier_name" if kind == "purchase" else "customer_name"]
    if not party.strip() or not d["lines"]:
        raise ValueError("Missing party or detail")
    head, footer = frame(d, kind, overlay=overlay)
    labels = ["行", "产品及规格", "数量", "单位"]
    if kind in ("statement", "notice"):
        labels = ["行", "来源单号", "到期日"]
    if priced:
        if len(labels) == 4:
            labels.append("含税单价" if d["inclusive"] else "未税单价")
        labels.append("含税金额")
    rows = []
    amounts = Decimal(0)
    for line in d["lines"]:
        values = [str(line["line_no"])]
        if kind in ("statement", "notice"):
            values.extend([line["reference"], line["due"]])
        else:
            if not line["name"].strip() or not line["quantity"].strip():
                raise ValueError("Missing product detail")
            values.extend(
                [line["name"] + " " + line["description"], line["quantity"], line["unit"]]
            )
            if priced:
                price = Decimal(line["unit_price"])
                if not price.is_finite() or price < 0:
                    raise ValueError("Invalid unit price")
                values.append(format(price, "f"))
        if priced:
            amount = Decimal(line["amount_incl_tax"])
            amounts += amount
            values.append(format(amount, ",.2f"))
        if not all(v.strip() for v in values):
            raise ValueError("Incomplete row")
        rows.append("<tr>" + "".join(f"<td>{escape(v)}</td>" for v in values) + "</tr>")
    total = ""
    if priced:
        if amounts != Decimal(d["totals"][2]):
            raise ValueError("Frozen amount mismatch")
        total = f"合计 CNY {amounts:,.2f}"
    paper = "215.9mm 139.7mm" if dot else "A4"
    border = "1px solid transparent" if overlay else "1px solid black"
    hidden = ' style="visibility:hidden"' if overlay else ""
    headings = "".join(f"<th{hidden}>{s}</th>" for s in labels)
    caption = "供应商" if kind == "purchase" else "客户"
    html = f"""<!doctype html><meta charset=utf-8><style>
@page{{size:{paper}}}body{{margin:0;font:10pt/5mm 'Noto Sans CJK SC';overflow-wrap:anywhere}}
header{{position:fixed;top:-26mm;width:100%;display:flex;justify-content:space-between;
border-bottom:1px solid}}aside{{position:fixed;top:40%;font-size:26pt;opacity:.15}}
table{{width:100%;table-layout:fixed;border-collapse:collapse}}
td,th{{border:{border};padding:0 1mm;text-align:right;height:5mm}}
td:nth-child(2),th:nth-child(2){{width:34%;text-align:left}}
tr,section{{break-inside:avoid}}section{{padding-top:3mm;height:12mm}}
</style>{head}<div>{caption} {escape(party)}</div>
<table><thead><tr>{headings}</tr></thead><tbody>{"".join(rows)}</tbody></table>
<section>{total}　{"签收" if kind in ("delivery", "dispatch") else "确认"} __________</section>"""
    return html, footer
