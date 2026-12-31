from yihe_api.quotations.catalog import CATALOG, DOMAINS, QUOTE
from yihe_api.quotations.stationery import TITLES


def test_coverage():
    entries = list(CATALOG.values())
    assert len(DOMAINS) == 8
    assert len(entries) == 69 and len({e.document_type for e in entries}) == 67
    assert CATALOG[QUOTE].permissions["logs"] == "quotation.render"
    assert CATALOG[QUOTE].permissions["bank_full"] == "quotation.include_bank"
    assert CATALOG[QUOTE].permissions["customer_scope"] == "customer.view"
    assert len({(e.document_type, e.paper_size, e.orientation) for e in entries}) == 69
    assert {e.resource for e in entries if e.resource} == set(TITLES)
    assert [e.template_code for e in entries if e.state == "LIVE"] == [QUOTE]
    assert len([e for e in entries if e.name.endswith("对账报告")]) == 6
    assert [e.domains for e in entries if e.name == "付款单"] == [["财务往来", "采购"]]
    for e in entries:
        assert e.required and e.paper_size and e.device and e.languages
        if e.state != "LIVE":
            assert e.permissions["generate"].startswith("reserved:")
        if "销售" in e.domains:
            assert {"毛利", "返利", "成本"} <= set(e.forbidden)


def test_financial_tickets():
    tickets = [e for e in CATALOG.values() if e.paper_size == "CONTINUOUS"]
    assert {e.name for e in tickets} == {"销售出库单", "采购入库单"}
    for e in tickets:
        assert "630K" in e.device and "三联" in e.device
        assert {"单价", "金额", "数量", "合计", "商品明细"} <= set(e.required)
        if "采购" in e.domains:
            assert "price" in e.permissions
