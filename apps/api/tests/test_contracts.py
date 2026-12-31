from uuid import uuid4

import pytest
from pydantic import ValidationError
from yihe_api.quotations.contracts import DraftContract, EditContract
from yihe_api.quotations.models import (
    Contract,
    ContractLine,
    ContractRelation,
    ContractVersion,
    PartySnapshot,
)


def test_contract_constraint_names():
    for model in (Contract, ContractVersion, ContractLine, PartySnapshot, ContractRelation):
        names = [x.name for x in model.__table__.constraints]
        assert len(names) == len(set(names))


@pytest.mark.parametrize(
    "field",
    [
        "unit_price",
        "status",
        "approved_by",
        "bank_snapshot_id",
        "quotation_version_id",
        "tax_rate",
        "customer_id",
        "currency_code",
    ],
)
def test_contract_protected_fields(field):
    with pytest.raises(ValidationError):
        EditContract.model_validate(
            {"reason": "test", "version_no": 1, "delivery_address": "synthetic", field: "1"}
        )


def test_contract_unknown_template():
    with pytest.raises(ValidationError):
        DraftContract.model_validate(
            dict(
                template_code="SALES.QUOTATION.CUSTOMER.A4",
                language="zh",
                version_no=1,
                quotation_version_id=uuid4(),
            )
        )
