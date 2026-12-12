"""Price list behavior through the reviewed API on PostgreSQL."""

from datetime import timedelta

from test_products import ROOT, create, model
from test_products import auth_env as auth_env
from test_products import catalog as catalog
from test_suppliers import write
from yihe_api.pricing.policy import business_date


def test_publishing_rejects_overlaps_and_preserves_history(catalog):  # noqa: F811
    client, maker, reviewer = catalog
    base, _, _ = model(catalog, "quantity")
    sku = create(client, maker, ROOT + "/skus", base)
    root = "/api/v1/pricing"
    book = create(client, maker, root + "/lists", {"code": "MAIN", "name": "合成价格"})
    day = business_date()
    data = dict(
        price_list_id=book,
        sku_id=sku,
        price_type="GUIDE_RETAIL",
        unit_price_excl_tax="100.00",
        effective_date=day.isoformat(),
        price_source="MANUAL",
    )

    def publish(identifier, **extra):
        return write(
            client,
            reviewer,
            "POST",
            f"{root}/versions/{identifier}/publish",
            {"version_no": 1, **extra},
        )

    first = create(client, maker, root + "/versions", data)
    assert publish(first).status_code == 200
    second = create(
        client,
        maker,
        root + "/versions",
        {
            **data,
            "unit_price_excl_tax": "120.00",
            "effective_date": (day + timedelta(days=1)).isoformat(),
        },
    )
    assert publish(second).status_code == 409
    assert publish(second, replace_version_id=first).status_code == 200
    history = client.get(f"{root}/skus/{sku}/versions", headers=maker).json()
    assert len(history) == 2 and history[1]["expiry_date"] == day.isoformat()
    current = client.get(f"{root}/skus/{sku}/effective", headers=maker).json()
    assert current["reference"]["unit_price_excl_tax"] == "100.00"
    floor = create(
        client,
        maker,
        root + "/versions",
        {
            **data,
            "price_type": "MIN_FLOOR",
            "unit_price_excl_tax": None,
            "price_source": "INTERNAL_FLOOR",
        },
    )
    assert publish(floor).status_code == 200
    current = client.get(f"{root}/skus/{sku}/effective", headers=maker).json()
    assert current["min_floor_price_excl_tax"] is None and current["floor_version"]["id"] == floor
