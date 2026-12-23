from decimal import Decimal as D

import pytest
from yihe_api.quotations.margin import Cost, loss_level, measure
from yihe_api.quotations.models import Line, MarginRule


@pytest.mark.parametrize(
    ("net", "cost", "risk"),
    [
        ("100", "80", "NORMAL"),
        ("100", "80.005", "LOW"),
        ("0", "0", "ZERO"),
        ("0", "1", "LOSS"),
        ("100", "101", "LOSS"),
        ("100000", "80000.01", "LOW"),
    ],
)
def test_threshold(net, cost, risk):
    r = MarginRule(minimum_rate=D(".2"), escalation_amount=D("100"))
    line = Line(quantity=D("1"), line_no=1, amount_excl_tax=D(net))
    result = measure([line], {1: D(cost)}, r)
    assert result["total"]["risk"] == risk
    assert ("management" in result["levels"]) == (risk != "NORMAL" and D(net) >= 100)


def test_loss_hidden_by_other_line():
    r = MarginRule(minimum_rate=D(".2"), escalation_amount=D("500"))
    lines = [Line(quantity=D("1"), line_no=i, amount_excl_tax=D("100")) for i in (1, 2)]
    result = measure(lines, {1: D("110"), 2: D("10")}, r)
    assert result["levels"] == ["special"] and result["total"]["risk"] == "NORMAL"


def test_coverage():
    assert [loss_level(D(5), x) for x in (None, D(2), D(5))] == ["special", "management", "manager"]


def test_invalid_cost():
    for cost in (1.5, "0.0000001", "-1"):
        with pytest.raises(ValueError):
            Cost(line_no=1, estimated_cost=cost, basis="fixture")
