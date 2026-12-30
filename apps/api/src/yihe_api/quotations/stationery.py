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
    "receipt": ("采购入库单", "Purchase receipt"),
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
    dot = kind in ("dispatch", "receipt")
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

    head = f"""{mark}<header>
<div>{left}</div><div><strong>{title}</strong> · {label}
<br>{val("no")} / V{val("version")}</div></header>"""
    if dot:
        party = (
            "往来单位　" + val("supplier_name")
            if kind == "receipt"
            else "收货单位　" + val("customer_name")
        )
        head = f"""<header style="display:block;margin:1mm 21mm;font-size:12px;line-height:18px">
<div style="display:grid;grid-template-columns:1fr 1fr 1fr;align-items:center">
<span>{"" if overlay else val("company_name")}</span>
<strong style="text-align:center;font-size:19px">{title}</strong>
<span style="text-align:right">{label}</span></div>
<div style="display:flex;justify-content:space-between;margin-top:2mm">
<span>{party}</span><span>单据编号　{val("no")} / V{val("version")}</span></div></header>"""
    address = "" if overlay else " · ".join(val(k) for k in ("address", "telephone", "website"))
    stamp = ("打印时间 " if dot else "") + val("time")
    revision = "L2" if dot else "L1"
    footer = f"""<div style="font:9px 'Noto Sans CJK SC';width:100%;text-align:center;color:black">
{address}<br>{stamp} · T{val("edition")} / V{val("version")} · {revision}
 · {val("code")} · {"Page" if en else "页"}
<span class="pageNumber"></span>/<span class="totalPages"></span></div>"""
    if kind == "quote":
        footer = footer.replace("font:9px", "font:8pt", 1)
    return head, footer


def _ticket(
    d: dict[str, Any], inbound: bool, head: str, footer: str, overlay: bool
) -> tuple[str, str]:
    """LQ-630KII: one impression on three-part stock. Trial dimensions only."""

    def field(key: str) -> str:
        return escape(str(d.get(key) or ""))

    def money(value: str) -> str:
        number = Decimal(value)
        if not number.is_finite() or number < 0 or number != number.quantize(Decimal("0.01")):
            raise ValueError("Invalid voucher amount")
        return format(number, ",.2f")

    def optional(key: str) -> str:
        return "" if d.get(key) is None else money(d[key])

    action = "付" if inbound else "收"
    location = "入库仓库" if inbound else "出库仓库"
    logistics = (
        ""
        if inbound
        else f"""
    <div><span>承运单位及电话　{field("carrier")}</span><span>运单号　{field("waybill")}</span>
    <span>物件数量　{field("packages")}　包装方式　{field("packing")}</span></div>"""
    )
    due = "" if inbound else "收款期限　" + field("collection_due")
    labels = [
        "商品编号",
        "商品名称" if inbound else "商品全名",
        "单位",
        "数量",
        "含税单价" if d["inclusive"] else "未税单价",
        "含税金额",
        "备注",
    ]
    headings = "".join(f"<th>{k}</th>" for k in labels)
    rows = []
    qty = Decimal(0)
    total = Decimal(0)
    for item in d["lines"]:
        if any(not str(item.get(k) or "").strip() for k in ("sku_no", "name", "unit")):
            raise ValueError("Missing voucher detail")
        count = Decimal(item["quantity"])
        if not count.is_finite() or count <= 0 or count != count.quantize(Decimal("0.0001")):
            raise ValueError("Invalid quantity")
        qty += count
        amount = money(item["amount_incl_tax"])
        total += Decimal(item["amount_incl_tax"])
        price = Decimal(item["unit_price"])
        if not price.is_finite() or price < 0:
            raise ValueError("Invalid price")
        values = [
            item["sku_no"],
            item["name"] + " " + item["description"],
            item["unit"],
            format(count, "f"),
            format(price, ",f"),
            amount,
            item.get("remark") or "",
        ]
        rows.append("<tr>" + "".join(f"<td>{escape(v)}</td>" for v in values) + "</tr>")
    if total != Decimal(d["totals"][2]):
        raise ValueError("Frozen amount mismatch")
    border = "transparent" if overlay else "black"
    visibility = "hidden" if overlay else "visible"
    signature = "验收" if inbound else "签收"
    html = f"""<!doctype html><meta charset=utf-8><style>
@page{{size:241mm 139.7mm}}
body{{margin:0 10mm;font:10pt/5.4mm 'Noto Sans CJK SC';overflow-wrap:anywhere}}
div{{display:grid;grid-template-columns:40% 30% 30%}}
table{{margin-top:2mm;width:100%;table-layout:fixed;border-collapse:collapse}}
th,td{{border:1px solid {border};padding:0 1mm;height:5.6mm;font-weight:normal}}
th{{visibility:{visibility}}}
td:nth-child(n+4):nth-child(-n+6),.sum td{{text-align:right}}
tr,.last{{break-inside:avoid}}
.end td{{border:none;text-align:left;padding:2mm 0}}
section{{padding-top:3mm;word-spacing:3mm}}
</style>{head}
<div><span>制单人　{field("maker")}</span><span>录单日期　{field("date")}</span>
<span>经手人　{field("sales")}</span></div>
<div><span>说明　{field("instructions")}</span><span>{location}　{field("warehouse")}</span>
<span>{due}</span></div><div><span>摘要　{field("summary")}</span></div>{logistics}
<table>
<colgroup>{"".join(f'<col style="width:{w}%">' for w in (15, 38, 6, 9, 11, 12, 9))}</colgroup>
<thead><tr>{headings}</tr></thead><tbody>{"".join(rows[:-1])}</tbody>
<tbody class="last">{rows[-1]}
<tr class="sum"><td colspan=3>总计（人民币元）</td><td>{qty:f}</td>
<td></td><td>{total:,.2f}</td><td></td></tr>
<tr class="end"><td colspan=7><div><span>{action}款账户　{field("account_label")}</span>
<span>实{action}金额　{optional("settled")}</span>
<span>优惠金额　{optional("discount")}</span></div>
<section>仓库签字 __________　　 {signature}签字 __________　　 财务复核 __________</section>
</td></tr></tbody></table>"""
    return html, footer


def sample_layout(
    d: dict[str, Any], kind: str, *, price_access: bool = False, overlay: bool = False
) -> tuple[str, str]:
    """Offline samples only. No route, job, original, bank or inventory side effects."""
    dot = kind in ("dispatch", "receipt")
    if kind == "quote" or (overlay and not dot):
        raise ValueError("Unsupported sample")
    priced = kind != "delivery"
    if priced and not price_access:
        raise PermissionError("Price visibility required")
    party = d["supplier_name" if kind in ("purchase", "receipt") else "customer_name"]
    if not party.strip() or not d["lines"]:
        raise ValueError("Missing party or detail")
    head, footer = frame(d, kind, overlay=overlay)
    if dot:
        return _ticket(d, kind == "receipt", head, footer, overlay)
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
    paper = "A4"
    border = "1px solid transparent" if overlay else "1px solid black"
    hidden = ' style="visibility:hidden"' if overlay else ""
    headings = "".join(f"<th{hidden}>{s}</th>" for s in labels)
    caption = "供应商" if kind in ("purchase", "receipt") else "客户"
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
