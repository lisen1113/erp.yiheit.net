from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from yihe_api.pricing.policy import (
    PriceType,
    assess_price,
    authorize_low_price,
    business_date,
    reference_priority,
)


def test_channel_priority_and_shanghai_date():
    assert reference_priority(channel_customer=True) == (PriceType.CHANNEL, PriceType.GUIDE_RETAIL)
    assert reference_priority(channel_customer=False) == (PriceType.GUIDE_RETAIL,)
    assert business_date(datetime(2027, 1, 31, 16, tzinfo=UTC)) == date(2027, 2, 1)


@pytest.mark.parametrize(
    ("floor", "blocked"), [(None, False), (Decimal("0.00"), False), (Decimal("10.01"), True)]
)
def test_optional_floor_and_independent_margin_warning(floor, blocked):
    result = assess_price(Decimal("10.00"), floor, negative_margin=True)
    assert result.below_floor is blocked
    assert result.negative_margin_warning
    assert result.floor_difference == (Decimal("0.01") if blocked else None)
    assert assess_price(Decimal("-0.01"), floor).below_floor is (floor is not None)


def test_self_approval_requires_scope_ownership_and_reason():
    user = uuid4()
    context = dict(
        applicant=user,
        approver=user,
        shipment_owner=user,
        has_effective_product_scope=True,
        reason="项目特价",
    )
    assert authorize_low_price(**context).audit_reason == "SELF_APPROVED_BY_PRODUCT_OWNER"
    for change in ({"shipment_owner": uuid4()}, {"has_effective_product_scope": False}):
        with pytest.raises(PermissionError):
            authorize_low_price(**(context | change))
    with pytest.raises(ValueError):
        authorize_low_price(**(context | {"reason": "  "}))
