from decimal import Decimal as D
from uuid import uuid4

import pytest
from pydantic import ValidationError
from yihe_api.quotations.amounts import calculate
from yihe_api.quotations.router import QuoteInput


def test_both_directions():
    for inclusive, price in [(True, "113"), (False, "100")]:
        row = calculate([(D("1.0000"), D(price), D("0.13"))], inclusive)[0]
        assert (row.net, row.tax, row.gross) == (100, 13, 113)
    assert calculate([(D("0.5000"), D("0.010000"), D(0))], False)[0].net == D(".01")


def test_mixed_rates_and_last_cent():
    items = [(D(1), D(".04"), D(".13"))] * 2
    first, last = calculate(items, False)
    assert first.tax == D(".01") and last.tax == 0 and last.adjustment == D("-.01")
    rows = calculate([(D(1), D("1.06"), D(".06")), *items], True)
    assert rows[0].net == 1 and rows[-1].adjustment == D(".01")
    assert all(x.net + x.tax == x.gross for x in rows)
    with pytest.raises(ValueError):
        calculate([*items, (D(1), D(10), D(0))], False)
    with pytest.raises(ValueError):
        calculate(items * 3, False)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("unit_price", "1.1234567"),
        ("quantity", "1.00001"),
        ("quantity", "0"),
        ("unit_price", "-1"),
        ("unit_price", 1.2),
    ],
)
def test_reject_precision(field, value):
    with pytest.raises(ValidationError):
        QuoteInput.model_validate(
            {
                "customer_id": uuid4(),
                "lines": [{"sku_id": uuid4(), "quantity": "1", "unit_price": "1", field: value}],
            }
        )


def test_currency_and_overflow():
    with pytest.raises(ValidationError):
        QuoteInput.model_validate(
            {
                "customer_id": uuid4(),
                "currency_code": "USD",
                "lines": [{"sku_id": uuid4(), "quantity": "1", "unit_price": "1"}],
            }
        )
    with pytest.raises(ValueError):
        calculate([(D("1000000000"), D("100000000"), D(0))], True)
