from decimal import Decimal
from uuid import uuid4

from yihe_api.product_dedup.service import tax_blocker
from yihe_api.products.models import TaxVersion


def test_tax_semantics_across_versions() -> None:
    first = TaxVersion(id=uuid4(), code="A", rate=Decimal("0"))
    second = TaxVersion(id=uuid4(), code="A", rate=Decimal("0.00"))
    assert tax_blocker(first, second) is None
    second.code = "B"
    assert tax_blocker(first, second) == "TAX_CODE_DIFFERENT"
    second.code = "A"
    second.rate = Decimal("0.13")
    assert tax_blocker(first, second) == "TAX_RATE_DIFFERENT"
    assert tax_blocker(None, second) == tax_blocker(first, None) == "TAX_SOURCE_UNVERIFIED"
