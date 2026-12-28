from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from types import SimpleNamespace
from uuid import uuid4

import pytest
from yihe_api.quotations.credit import Denied, Ledger, exposure, portion


@pytest.fixture
def inputs():
    now = datetime.now(UTC)
    o = SimpleNamespace(
        id=uuid4(),
        version_no=2,
        company_id=uuid4(),
        customer_id=uuid4(),
        amount_incl_tax=D("20.00"),
        payment_term_days=30,
    )
    line = uuid4()
    h = SimpleNamespace(
        sales_order_id=uuid4(),
        evidence={"lines": [{"id": str(line), "amount": "100.00", "qty": "10"}]},
    )
    ledger = Ledger(
        o.company_id,
        o.customer_id,
        o.id,
        2,
        o.amount_incl_tax,
        30,
        uuid4(),
        now,
        now + timedelta(minutes=1),
        True,
        {uuid4(): (D("30"), now.date())},
        {line: D(4)},
    )
    return o, ledger, [h], D("110"), now.date(), now


def test_reconciled(inputs):
    result = exposure(*inputs)
    assert result["total"] == "110.00" and result["used"] == "60.00"
    assert result["excess"] == result["overdue"] == "0.00"
    o, f, h, _, day, now = inputs
    assert exposure(o, f, h, D("109.99"), day, now)["excess"] == "0.01"
    assert exposure(o, f, h, D(0), day + timedelta(days=1), now)["overdue"] == "30.00"
    assert exposure(o, f, h, D(0), day, now)["excess"] == "110.00"


@pytest.mark.parametrize(
    "change",
    [
        dict(complete=False),
        dict(version=3),
        dict(customer=uuid4()),
        dict(company=uuid4()),
        dict(amount=D(0)),
        dict(days=0),
        dict(converted={}),
        dict(valid_until=datetime(2000, 1, 1, tzinfo=UTC)),
    ],
)
def test_unknown(inputs, change):
    o, f, *rest = inputs
    with pytest.raises(Denied):
        exposure(o, replace(f, **change), *rest)


def test_cumulative_rounding():
    assert [portion(D("100.00"), D(3), D(n)) for n in range(4)] == [
        D(0),
        D("33.33"),
        D("66.67"),
        D(100),
    ]
    with pytest.raises(ValueError):
        portion(D(100), D(3), D(4))
