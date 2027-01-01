"""V2.2 §97. Registration is never a grant or an executable renderer."""

from pydantic import BaseModel

QUOTE = "SALES.QUOTATION.CUSTOMER.A4"
DOMAINS = {
    "SALES": (
        "销售",
        "CUSTOMER",
        "QUOTATION:报价单 CONTRACT:销售合同 ORDER:销售订单确认书 "
        "DISPATCH:销售出库单 DELIVERY:送货单 RETURN:销售退货单 "
        "EXCHANGE:销售换货单 STATEMENT:客户对账单 NOTICE:收款通知"
        " INVOICE_REQUEST:销项发票申请单",
    ),
    "PURCHASE": (
        "采购",
        "INTERNAL",
        "REQUEST:采购申请单 ORDER:采购订单 RECEIPT:采购入库单 "
        "RETURN:采购退货单 EXCHANGE:采购换货单 "
        "PAYMENT_REQUEST:付款申请 "
        "SUPPLIER_STATEMENT:供应商对账单 "
        "INVOICE_RECEIPT:进项收票登记单",
    ),
    "STOCK": (
        "库存",
        "INTERNAL",
        "TRANSFER:调拨单 COUNT:盘点单 DIFFERENCE:盘点差异单 "
        "ADJUST:盘盈盘亏调整单 IN:其他入库单 OUT:其他出库单 LOAN:借出单"
        " RETURN:归还单 SERIAL:SN清单 RMA:RMA流转单",
    ),
    "FINANCE": (
        "财务往来",
        "FINANCE",
        "RECEIPT:收款单 PAYMENT:付款单 ADVANCE_IN:预收单 "
        "ADVANCE_OUT:预付单 REFUND:退款单 EXPENSE:费用单 "
        "OTHER_INCOME:其他收入单 AR:应收明细 AP:应付明细 "
        "OFFSET:核销明细",
    ),
    "INVOICE": (
        "发票",
        "INTERNAL",
        "OUTPUT:销项发票登记 INPUT:进项发票登记 RED:红冲登记 "
        "VOID:作废登记 UNISSUED:未开票清单 UNRECEIVED:未收票清单",
    ),
    "REBATE": (
        "返利",
        "FINANCE",
        "CONFIRM:返利确认单 ADJUST:返利调整单 REVERSE:返利冲销单 "
        "OFFSET:采购返利抵扣结算单 STATEMENT:总代返利对账单",
    ),
    "MASTER": (
        "主数据与迁移",
        "INTERNAL",
        "CUSTOMER:客户资料卡 SUPPLIER:供应商资料卡 "
        "PRODUCT:商品档案卡 SKU:SKU清单 LABEL:SN标签 "
        "MIGRATION:迁移批次报告 STOCK:库存对账报告 AR:应收对账报告 "
        "AP:应付对账报告 CASH:现金银行对账报告 INVOICE:发票对账报告 "
        "ORDER:未结订单对账报告",
    ),
    "AUDIT": (
        "审批与审计",
        "INTERNAL",
        "FLOW:审批流转单 EXCEPTION:异常处理单 CHANGE:变更单 "
        "IMPORT:导入错误报告 EXPORT:导出任务说明 RAW:审计日志原始明细",
    ),
}
SAMPLES = {
    "SALES.QUOTATION": "quote",
    "SALES.ORDER": "order",
    "SALES.DELIVERY": "delivery",
    "SALES.STATEMENT": "statement",
    "SALES.NOTICE": "notice",
    "PURCHASE.ORDER": "purchase",
    "PURCHASE.RECEIPT": "receipt",
    "SALES.DISPATCH": "dispatch",
}
FIELDS = {
    "SALES": "客户 商品明细 数量 单价 金额 合计",
    "PURCHASE": "供应商 商品明细 数量 单价 金额 合计",
    "STOCK": "仓库 SKU 数量",
    "FINANCE": "往来单位 业务金额",
    "INVOICE": "往来单位 发票标识 金额 税额 业务登记非税控发票",
    "REBATE": "总代 来源 金额",
    "MASTER": "对象标识 名称",
    "AUDIT": "对象 操作人 处理结果 时间",
}
SPECIAL = {
    "SALES.NOTICE": "客户 收款金额 期限",
    "SALES.STATEMENT": "客户 期间 往来明细 余额",
    "SALES.DELIVERY": "客户 商品明细 数量 签收",
    "STOCK.TRANSFER": "调出仓库 调入仓库 SKU 数量",
    "STOCK.COUNT": "仓库 SKU 实盘数量",
    "STOCK.DIFFERENCE": "仓库 SKU 账面数量 实盘数量 差异数量",
    "FINANCE.AR": "客户 来源 期间 应收金额 已核销 余额",
    "FINANCE.AP": "供应商 来源 期间 应付金额 已核销 余额",
    "FINANCE.OFFSET": "往来单位 来源 核销对象 核销金额",
    "INVOICE.UNISSUED": "客户 来源 待开票金额",
    "INVOICE.UNRECEIVED": "供应商 来源 待收票金额",
    "MASTER.SKU": "SKU 商品名称 原厂料号 单位",
    "AUDIT.IMPORT": "批次 原始行号 错误字段 错误码 原因",
    "AUDIT.EXPORT": "任务编号 操作人 范围 结果 时间",
    "STOCK.ADJUST": "仓库 SKU 数量 调整方向",
    "STOCK.SERIAL": "仓库 SKU SN文本",
    "MASTER.LABEL": "SKU SN文本",
    "MASTER.MIGRATION": "批次 来源 结果 签字",
    "PURCHASE.SUPPLIER_STATEMENT": "供应商 期间 往来明细 余额",
    "PURCHASE.PAYMENT_REQUEST": "供应商 申请金额 事由",
}


class Entry(BaseModel):
    domains: list[str]
    name: str
    document_type: str
    template_code: str
    paper_size: str
    orientation: str
    device: str
    languages: list[str]
    state: str
    resource: str | None
    required: list[str]
    masked: list[str]
    forbidden: list[str]
    permissions: dict[str, str]


def register(domain: str, audience: str, doc: str, name: str, paper: str) -> Entry:
    label = DOMAINS[domain][0]
    dot = paper == "CONTINUOUS"
    if dot:
        audience = "FINANCE"
    code = f"{doc}.{audience}.{paper}"
    live = code == QUOTE
    sample = SAMPLES.get(doc) if paper != "A5" else None
    fields = SPECIAL.get(doc, FIELDS[domain])
    if name.endswith("对账报告"):
        fields = "批次 来源 目标 差异 签字"
    rights = {
        action: ("quotation.render" if live else f"reserved:{doc}.{action}")
        for action in ["preview", "generate", "download", "print", "reprint"]
    }
    rights.update(
        manage="template.manage", logs="quotation.render" if live else f"reserved:{doc}.logs"
    )
    if live:
        rights.update(
            quotation_scope="quotation.create",
            customer_scope="customer.view",
            invalidated_download="template.manage",
        )
    if domain == "PURCHASE":
        rights["price"] = "reserved:purchase.price"
    if domain == "REBATE":
        rights["scope"] = "仅财务及授权管理层"
    if doc == "AUDIT.RAW":
        rights["raw"] = "reserved:audit.raw.print"
    if live or doc == "SALES.NOTICE":
        rights["bank_full"] = "quotation.include_bank" if live else "reserved:notice.bank_full"
    return Entry(
        domains=[label, "采购"] if doc == "FINANCE.PAYMENT" else [label],
        name=name,
        document_type=doc,
        template_code=code,
        paper_size="A4" if paper == "A4_WIDE" else paper,
        orientation="landscape" if dot or paper == "A4_WIDE" else "portrait",
        device="Epson LQ-630KⅡ 二等分三联连续纸"
        if dot
        else "标签机待确认"
        if paper == "LABEL"
        else "办公打印机",
        languages=["zh", "en", "bilingual"]
        if doc == "SALES.CONTRACT"
        else ["zh", "en"]
        if live
        else ["zh"],
        state="LIVE" if live else "SAMPLE" if sample else "REGISTERED",
        resource=sample,
        required=([] if paper == "LABEL" else ["单号", "版本", "状态"]) + fields.split(),
        masked=["银行账号", "个人联系方式"],
        forbidden=["密钥", "密码"]
        + (["成本", "毛利", "返利", "采购价格"] if domain == "SALES" else []),
        permissions=rights,
    )


def build() -> dict[str, Entry]:
    result = {}
    for domain, (_, audience, items) in DOMAINS.items():
        for item in items.split():
            token, name = item.split(":")
            doc = f"{domain}.{token}"
            papers = {
                "SALES.DELIVERY": ["A4", "A5"],
                "SALES.DISPATCH": ["CONTINUOUS", "A5"],
                "PURCHASE.RECEIPT": ["CONTINUOUS"],
                "MASTER.LABEL": ["LABEL"],
                "MASTER.SKU": ["A4_WIDE"],
            }.get(doc, ["A4"])
            for paper in papers:
                entry = register(domain, audience, doc, name, paper)
                if entry.template_code in result:
                    raise ValueError(entry.template_code)
                result[entry.template_code] = entry
    return result


CATALOG = build()
