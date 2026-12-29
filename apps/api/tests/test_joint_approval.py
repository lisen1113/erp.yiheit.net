"""Synthetic inputs only. No trusted provider is installed by these tests."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal as D
from uuid import uuid4

import pytest
from yihe_api.quotations.joint import Facts, required, states
from yihe_api.quotations.models import Revision


def sample():
    t = datetime.now(UTC)
    v = Revision(
        id=uuid4(),
        company_id=uuid4(),
        amount_incl_tax=D("70.01"),
        header={
            "baseline_days": 30,
            "payment_origin": "standard",
            "payment_days": 30,
            "payment_terms": "net",
        },
    )
    f = Facts(
        v.company_id,
        uuid4(),
        v.id,
        t,
        t + timedelta(hours=1),
        uuid4(),
        D("10"),
        D("20"),
        D("0"),
        uuid4(),
        "net",
        True,
        D("0.3"),
        D("0.3"),
        False,
        False,
        False,
    )
    return v, f


@pytest.mark.parametrize(
    ("limit", "expected"), [("100.01", []), ("100", ["excess"]), ("0", ["excess"])]
)
def test_quote_exposure(limit, expected):
    v, f = sample()
    assert required(f, v, D(limit), 30)["credit"] == expected
    assert required(replace(f, overdue=D("1")), v, D(limit), 30)["credit"] == [*expected, "overdue"]


@pytest.mark.parametrize("field", ["ar", "holds", "overdue"])
def test_no_unverified_zero(field):
    v, f = sample()
    assert required(replace(f, **{field: None}), v, D(999), 30)["credit"] is None
    assert required(None, v, D(999), 30)["special"] is None


@pytest.mark.parametrize(("days", "expected"), [(0, []), (30, []), (31, ["finance", "business"])])
def test_terms_and_authority_change(days, expected):
    v, f = sample()
    v.header["payment_days"] = days
    assert required(f, v, D(0), 30)["terms"] == expected
    assert required(f, v, D(0), 31)["terms"] is None


def test_special_separate_from_credit():
    v, f = sample()
    assert required(f, v, D(0), 30)["special"] == []
    v.header["payment_terms"] = "modified"
    assert required(f, v, D(0), 30)["special"] == ["finance"]
    assert required(replace(f, prepayment=D("0.29")), v, D(0), 30)["special"] == [
        "finance",
        "business",
    ]
    assert required(replace(f, major=None), v, D(0), 30)["special"] is None


def test_votes_never_cover_another_gate():
    b = {
        "needs": {
            "margin": None,
            "floor": [],
            "credit": ["overdue"],
            "special": ["finance"],
            "terms": ["finance", "business"],
        }
    }
    assert states(b, {"terms.finance": "a", "terms.business": "b"}) == dict(
        terms="approved",
        special="pending",
        credit="pending",
        floor="not_required",
        margin="unknown",
    )
