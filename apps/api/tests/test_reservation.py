from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from types import SimpleNamespace
from uuid import uuid4

import pytest
from yihe_api.quotations.reservation import Denied, FinalFailure, Stock, finish, validate


@pytest.mark.parametrize(
    "bad", ["absent", "stale", "wrong", "mismatch", "isolated", "other", "duplicate"]
)
def test_serial_evidence(bad):
    key = uuid4(), uuid4(), uuid4()
    c, w, s = key
    a = uuid4()
    now = datetime.now(UTC)
    stock = Stock(
        c,
        w,
        s,
        1,
        uuid4(),
        now,
        now + timedelta(seconds=30),
        D(2),
        D(0),
        D(0),
        {a: (w, s, "available")},
    )
    assert validate(stock, key, now, D(0), D(1), [a], uuid4()) == stock
    changes = {
        "absent": None,
        "stale": replace(stock, valid_until=now),
        "wrong": replace(stock, company=uuid4()),
        "mismatch": replace(stock, reserved=D(1)),
        "isolated": replace(stock, isolated=D(2)),
        "other": replace(stock, serials={a: (w, s, "reserved")}),
        "duplicate": stock,
    }
    with pytest.raises(Denied):
        validate(changes[bad], key, now, D(0), D(1), [a, a] if bad == "duplicate" else [a], uuid4())


def test_expired_cannot_consume_or_double_release():
    now = datetime.now(UTC)
    r = SimpleNamespace(status="active", version_no=1, expires_at=now)
    with pytest.raises(FinalFailure):
        finish(r, uuid4(), now, True)
    finish(r, uuid4(), now)
    assert r.status == "released"
    with pytest.raises(FinalFailure):
        finish(r, uuid4(), now)
