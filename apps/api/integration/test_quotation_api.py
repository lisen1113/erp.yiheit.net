from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from test_authorization import auth_env as auth_env
from test_authorization import grant
from test_p1_acceptance import DESCRIPTIONS, setup_sales
from test_products import catalog as catalog
from test_products import create
from test_suppliers import write
from yihe_api.audit.models import AuditLog
from yihe_api.auth.models import User
from yihe_api.auth.router import session_factory
from yihe_api.pricing.models import PriceSnapshot
from yihe_api.products.models import ProductSKU
from yihe_api.quotations.models import Line, Revision

URL = "/api/v1/quotations"


@pytest.fixture
def draft(catalog):  # noqa: F811
    client, maker, reviewer = catalog
    actor, category, line = setup_sales(catalog)
    sku = line["sku_id"]
    customer = line["customer_id"]
    template = create(
        client,
        maker,
        f"{DESCRIPTIONS}/categories/{category}/templates",
        {
            "variants": {
                "short_zh": [{"text": "{model}"}, {"text": "{attr.capacity}"}],
                "short_en": [{"text": "{model_en}"}, {"text": "{attr.capacity}"}],
                "detailed_zh": [{"text": "型号 {model}"}, {"text": "料号 {mpn}"}],
                "detailed_en": [{"text": "Model {model_en}"}, {"text": "MPN {mpn}"}],
            }
        },
    )
    assert (
        write(
            client,
            reviewer,
            "POST",
            f"{DESCRIPTIONS}/templates/{template}/publish",
            {"version_no": 1},
        ).status_code
        == 200
    )
    with session_factory().begin() as db:
        user = db.get_one(User, actor.user_id)
        for permission in ("quotation.create", "customer.view"):
            grant(db, user, permission, "company")
    payload = {
        "customer_id": str(customer),
        "lines": [{"sku_id": str(sku), "quantity": "1.0000", "unit_price": "110.000000"}],
    }
    return client, maker, reviewer, payload


def test_quote_version_history(draft):
    client, maker, other, payload = draft
    key = str(uuid4())
    result = write(client, maker, "POST", URL, payload, key)
    assert result.status_code == 201, result.text
    path = URL + "/" + result.json()["resource_id"]
    assert write(client, maker, "POST", URL, payload, key).headers["Idempotency-Replayed"] == "true"
    assert (
        write(client, maker, "POST", URL, {**payload, "tax_inclusive": False}, key).status_code
        == 409
    )
    assert client.get(path, headers=other).status_code in (403, 404)
    original = client.get(path, headers=maker).json()
    assert original["amount_excl_tax"] == "100.00" and original["tax_amount"] == "10.00"
    line = original["lines"][0]
    assert line["price_version"] and line["description"] and line["mpn"] == "SYN-P1"
    with session_factory().begin() as db:
        assert db.get_one(PriceSnapshot, UUID(line["price_snapshot_id"])).decision[
            "actual_quoted_unit_price_excl_tax"
        ]
        assert db.scalar(select(AuditLog.id).where(AuditLog.action == "quotation.created"))
    change = {**payload, "version_no": 1, "tax_inclusive": False, "lines": payload["lines"] * 2}

    def revise(_):
        return write(client, maker, "POST", path + "/versions", change).status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(revise, range(2))) == [200, 409]
    assert client.get(path, headers=maker).json()["amount_incl_tax"] == "242.00"
    with session_factory().begin() as db:
        db.get_one(ProductSKU, UUID(line["sku_id"])).approved_name_cn = "新名称"
    assert client.get(path + "?version_no=1", headers=maker).json() == original
    for sql in ("DELETE FROM quotation_line", "UPDATE quotation_version SET tax_amount=tax_amount"):
        with pytest.raises(IntegrityError), session_factory().begin() as db:
            db.execute(text(sql))


def test_quote_rejects_untrusted_and_low(draft):
    client, maker, other, data = draft
    assert write(client, other, "POST", URL, data).status_code == 403
    assert (
        write(client, maker, "POST", URL, {**data, "shipment_owner_id": str(uuid4())}).status_code
        == 422
    )
    for field in ("contact_id", "customer_id"):
        assert write(client, maker, "POST", URL, {**data, field: str(uuid4())}).status_code == 404
    lines = data["lines"]
    response = write(
        client,
        maker,
        "POST",
        URL,
        {**data, "lines": [*lines, {**lines[0], "unit_price": "87.999999"}]},
    )
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "QUOTATION_LOW_PRICE"
    with session_factory().begin() as db:
        assert not db.scalar(select(Revision.id))
        assert not db.scalar(select(Line.id))
        assert not db.scalar(select(PriceSnapshot.id))
