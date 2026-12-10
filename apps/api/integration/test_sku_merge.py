"""Exercise SKU duplicate decisions and the independently reviewed merge."""

from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from test_products import ROOT, create, model
from test_products import auth_env as auth_env
from test_products import catalog as catalog
from test_suppliers import write
from yihe_api.audit.models import AuditLog
from yihe_api.auth.router import session_factory
from yihe_api.product_dedup import router, service

MERGES = ROOT + "/sku-merges"


def allow(db, headers, permissions):
    import jwt
    from test_authorization import grant
    from yihe_api.auth.models import User

    # Grant privileges using the same test helper as catalog fixtures.
    token = headers["Authorization"].split(" ", 1)[1]
    user = db.get(User, UUID(jwt.decode(token, options={"verify_signature": False})["sub"]))
    for permission in permissions:
        grant(db, user, permission, "company")


@pytest.fixture
def governance(catalog):  # noqa: F811
    client, maker, reviewer = catalog
    with session_factory().begin() as db:
        allow(
            db,
            maker,
            [
                "product.dedup.view",
                "product.merge.submit",
                "product.merge.approve",
                "product.merge.execute",
            ],
        )
        allow(db, reviewer, ["product.dedup.view", "product.merge.approve"])
    base, _, _ = model(catalog, "quantity")
    source = create(client, maker, ROOT + "/skus", {**base, "sku_no": "OLD-SKU"})
    target = create(client, maker, ROOT + "/skus", {**base, "sku_no": "NEW-SKU"})
    return client, maker, reviewer, {"source_sku_id": source, "target_sku_id": target}, base


def preview(client, maker, pair):
    response = write(client, maker, "POST", MERGES + "/preview", pair)
    assert response.status_code == 200, response.text
    return response.json()


def test_unknown_and_stale_audit(governance, monkeypatch):
    client, maker, _, pair, _ = governance
    result = preview(client, maker, pair)
    assert set(result["impact"]["source_facts"].values()) == {"UNKNOWN"}
    assert client.get(MERGES, headers=maker).json() == []
    payload = {**pair, "preview_id": result["preview_id"], "reason": "synthetic test"}
    key = str(uuid4())
    assert write(client, maker, "POST", MERGES, payload, key).status_code == 409
    assert write(client, maker, "POST", MERGES, payload, key).status_code == 409
    monkeypatch.setattr(router, "TTL", timedelta(0))
    assert write(client, maker, "POST", MERGES, payload).status_code == 409
    with session_factory().begin() as db:
        records = db.scalars(
            select(AuditLog).where(
                AuditLog.action == "merge.blocked",
                AuditLog.entity_id == UUID(pair["source_sku_id"]),
            )
        ).all()
        assert sorted(row.reason for row in records) == [
            "INVENTORY_UNKNOWN",
            "INVENTORY_UNKNOWN",
            "PREVIEW_STALE",
        ]


def test_candidate_reasons_and_controlled_commit(governance, monkeypatch):
    client, maker, reviewer, pair, base = governance
    matches = write(
        client, maker, "POST", ROOT + "/duplicate-check", {"sku_id": pair["source_sku_id"]}
    )
    assert matches.status_code == 200, matches.text
    assert [(row["sku"]["id"], row["reason"]) for row in matches.json()] == [
        (pair["target_sku_id"], "SPEC_FINGERPRINT")
    ]
    monkeypatch.setattr(
        service,
        "FACT_PROVIDERS",
        {domain: lambda db, sku: "VERIFIED_NONE" for domain in service.DOMAINS},
    )
    result = preview(client, maker, pair)
    assert not result["impact"]["blockers"]
    payload = {**pair, "preview_id": result["preview_id"], "reason": "synthetic test"}
    key = str(uuid4())
    submit = write(client, maker, "POST", MERGES, payload, key)
    assert submit.status_code == 201, submit.text
    assert write(client, maker, "POST", MERGES, payload, key).json() == submit.json()
    assert (
        write(client, maker, "POST", MERGES, {**payload, "reason": "different"}, key).status_code
        == 409
    )
    item = MERGES + "/" + submit.json()["resource_id"]
    assert write(client, maker, "POST", item + "/approve", {"version_no": 1}).status_code == 409
    approved = write(client, reviewer, "POST", item + "/approve", {"version_no": 1})
    assert approved.status_code == 200, approved.text
    assert write(client, reviewer, "POST", item + "/commit", {"version_no": 2}).status_code == 403
    commit_key = str(uuid4())
    result = write(client, maker, "POST", item + "/commit", {"version_no": 2}, commit_key)
    assert result.status_code == 200, result.text
    assert (
        write(client, maker, "POST", item + "/commit", {"version_no": 2}, commit_key).json()
        == result.json()
    )
    old = client.get(ROOT + "/skus/" + pair["source_sku_id"], headers=maker).json()
    new = client.get(ROOT + "/skus/" + pair["target_sku_id"], headers=maker).json()
    assert old["status"] == "MERGED"
    assert not old["allow_purchase"] and not old["allow_sale"]
    assert new["attributes"] == base["attributes"]
    assert {row["id"] for row in client.get(ROOT + "/skus", headers=maker).json()} == {
        pair["target_sku_id"]
    }
    redirect = client.get(ROOT + "/sku-redirect", headers=maker, params={"code": "old-sku"}).json()
    assert redirect["canonical_id"] == pair["target_sku_id"]
    assert redirect["original_id"] == pair["source_sku_id"]
    result = preview(
        client,
        maker,
        {"source_sku_id": pair["target_sku_id"], "target_sku_id": pair["source_sku_id"]},
    )
    assert "TARGET_NOT_ACTIVE" in result["impact"]["blockers"]
