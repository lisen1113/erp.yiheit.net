from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from yihe_api.quotations import lifecycle as lc


@pytest.mark.parametrize("action", lc.GATES)
def test_order_missing_facts(action):
    o = SimpleNamespace(
        company_id=uuid4(),
        customer_id=uuid4(),
        id=uuid4(),
        version_no=2,
        amount_incl_tax=Decimal("99"),
        payment_term_days=3,
    )
    gates = {g: "passed" for g in lc.GATES[action]}
    f = lc.Facts(
        o.company_id,
        o.customer_id,
        o.id,
        2,
        o.amount_incl_tax,
        3,
        uuid4(),
        datetime.now(UTC),
        gates,
    )
    assert lc.verify(o, action, f) == f
    for name in gates:
        gates[name] = "unknown"
        with pytest.raises(lc.Denied):
            lc.verify(o, action, f)
        gates[name] = "passed"
    if action == "approve":
        gates["credit"] = "exception_approved"
        assert lc.verify(o, action, f) == f
    o.version_no += 1
    with pytest.raises(lc.Denied):
        lc.verify(o, action, f)


def test_delivery_evidence():
    line = SimpleNamespace(id=uuid4(), quantity=Decimal(2))
    event = SimpleNamespace(evidence={"delivered": {str(line.id): "1"}})
    order = SimpleNamespace(id=uuid4(), status="partial")
    for qty in (Decimal(0), Decimal(3), Decimal("NaN"), 1):
        with pytest.raises(lc.Denied):
            lc.progress(
                order,
                [line],
                SimpleNamespace(sequence=2, started=True, delivered={line.id: qty}),
                event,
            )
