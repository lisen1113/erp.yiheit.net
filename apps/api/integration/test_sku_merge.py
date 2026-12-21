"""Exercise SKU duplicate decisions and the independently reviewed merge."""

from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from test_products import ROOT, create, model
from test_products import auth_env as auth_env
from test_products import catalog as catalog
from test_suppliers import write
from yihe_api.audit.models import AuditLog
from yihe_api.auth.router import session_factory
from yihe_api.product_dedup import router, service
from yihe_api.product_descriptions.models import DescriptionSnapshot, DescriptionTemplate
from yihe_api.products.models import LegacyProductMap, ProductSKU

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
    with session_factory().begin() as db:
        source = db.get(ProductSKU, UUID(pair["source_sku_id"]))
        model = service.get(db, service.ProductSPU, source.company_id, source.spu_id)
        template = DescriptionTemplate(
            company_id=source.company_id,
            category_id=model.category_id,
            revision=1,
            variants={},
            created_by=source.created_by,
            updated_by=source.created_by,
        )
        db.add(template)
        db.flush()
        original_snapshot = DescriptionSnapshot(
            company_id=source.company_id,
            sku_id=source.id,
            template_id=template.id,
            template_revision=1,
            language="zh",
            kind="short",
            description="合成历史描述",
            input_sha256="a" * 64,
            manufacturer_part_no=None,
        )
        original_mapping = LegacyProductMap(
            company_id=source.company_id,
            legacy_system="SYNTHETIC",
            legacy_product_id="OLD-CODE",
            legacy_name="Synthetic original",
            target_sku_id=source.id,
            created_by=source.created_by,
            updated_by=source.created_by,
        )
        db.add_all([original_snapshot, original_mapping])
        db.flush()
        snapshot_id, mapping_id = original_snapshot.id, original_mapping.id
    result = preview(client, maker, pair)
    assert result["impact"]["source_mappings"] == 1
    assert result["impact"]["source_snapshots"] == 1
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
    stale_key = str(uuid4())
    with monkeypatch.context() as override:
        override.setitem(service.FACT_PROVIDERS, "inventory", lambda db, sku: "PRESENT")
        stale = write(client, maker, "POST", item + "/commit", {"version_no": 2}, stale_key)
        assert stale.status_code == 409
    identifier = UUID(submit.json()["resource_id"])
    with session_factory().begin() as db:
        blocked = db.scalar(
            select(AuditLog).where(
                AuditLog.entity_id == identifier,
                AuditLog.action == "merge.blocked",
                AuditLog.reason == "PREVIEW_STALE",
            )
        )
        assert blocked is not None
        audit_ids = set(db.scalars(select(AuditLog.id).where(AuditLog.entity_id == identifier)))
    stale_replay = write(client, maker, "POST", item + "/commit", {"version_no": 2}, stale_key)
    assert stale_replay.json() == stale.json()
    assert stale_replay.headers["Idempotency-Replayed"] == "true"
    with session_factory().begin() as db:
        assert (
            set(db.scalars(select(AuditLog.id).where(AuditLog.entity_id == identifier)))
            == audit_ids
        )
    original_event = router.event

    def failed_commit(db, request, actor, action, id, **kwargs):
        result = original_event(db, request, actor, action, id, **kwargs)
        if action == "merge.committed":
            db.execute(text("SELECT 1 / 0"))
        return result

    failed_key = str(uuid4())
    with monkeypatch.context() as override:
        override.setattr(router, "event", failed_commit)
        failure = write(client, maker, "POST", item + "/commit", {"version_no": 2}, failed_key)
        assert failure.status_code == 500
    with session_factory().begin() as db:
        audit = db.scalar(
            select(AuditLog).where(
                AuditLog.entity_id == identifier,
                AuditLog.action == "merge.failed",
            )
        )
        assert audit is not None
        assert audit.result == "FAILURE"
        assert audit.reason == "DATABASE_ERROR_22012"
        assert audit.details["idempotency_action"] == "product_merge_record.commit"
        audit_ids = set(db.scalars(select(AuditLog.id).where(AuditLog.entity_id == identifier)))
    replay = write(client, maker, "POST", item + "/commit", {"version_no": 2}, failed_key)
    assert replay.status_code == 500
    assert replay.json() == failure.json()
    assert replay.headers["Idempotency-Replayed"] == "true"
    with session_factory().begin() as db:
        assert (
            set(db.scalars(select(AuditLog.id).where(AuditLog.entity_id == identifier)))
            == audit_ids
        )
    source_url = ROOT + "/skus/" + pair["source_sku_id"]
    assert client.get(source_url, headers=maker).json()["status"] == "ACTIVE"
    assert client.get(MERGES, headers=maker).json()[0]["status"] == "APPROVED"

    def fail_outer_commit(db):
        db.execute(text("SELECT 1 / 0"))

    outer_key = str(uuid4())
    with monkeypatch.context() as override:
        override.setattr(Session, "commit", fail_outer_commit)
        failed_outer = write(client, maker, "POST", item + "/commit", {"version_no": 2}, outer_key)
        assert failed_outer.status_code == 500, failed_outer.text
    assert client.get(source_url, headers=maker).json()["status"] == "ACTIVE"
    assert client.get(MERGES, headers=maker).json()[0]["status"] == "APPROVED"
    with session_factory().begin() as db:
        audit_ids = set(db.scalars(select(AuditLog.id).where(AuditLog.entity_id == identifier)))
        assert (
            len(
                list(
                    db.scalars(
                        select(AuditLog).where(
                            AuditLog.entity_id == identifier,
                            AuditLog.action == "merge.failed",
                        )
                    )
                )
            )
            == 2
        )
    outer_replay = write(client, maker, "POST", item + "/commit", {"version_no": 2}, outer_key)
    assert outer_replay.json() == failed_outer.json()
    assert outer_replay.headers["Idempotency-Replayed"] == "true"
    with session_factory().begin() as db:
        assert (
            set(db.scalars(select(AuditLog.id).where(AuditLog.entity_id == identifier)))
            == audit_ids
        )
    commit_key = str(uuid4())
    result = write(client, maker, "POST", item + "/commit", {"version_no": 2}, commit_key)
    assert result.status_code == 200, result.text
    with session_factory().begin() as db:
        audit_ids = set(db.scalars(select(AuditLog.id).where(AuditLog.entity_id == identifier)))
    assert (
        write(client, maker, "POST", item + "/commit", {"version_no": 2}, commit_key).json()
        == result.json()
    )
    with session_factory().begin() as db:
        assert (
            set(db.scalars(select(AuditLog.id).where(AuditLog.entity_id == identifier)))
            == audit_ids
        )
    old = client.get(ROOT + "/skus/" + pair["source_sku_id"], headers=maker).json()
    new = client.get(ROOT + "/skus/" + pair["target_sku_id"], headers=maker).json()
    with session_factory().begin() as db:
        snapshot = db.get(DescriptionSnapshot, snapshot_id)
        mapping = db.get(LegacyProductMap, mapping_id)
        assert snapshot.sku_id == mapping.target_sku_id == UUID(pair["source_sku_id"])
        assert snapshot.description == "合成历史描述"
        assert mapping.legacy_product_id == "OLD-CODE"
    assert old["status"] == "MERGED"
    assert not old["allow_purchase"] and not old["allow_sale"]
    assert new["attributes"] == base["attributes"]
    assert {row["id"] for row in client.get(ROOT + "/skus", headers=maker).json()} == {
        pair["target_sku_id"]
    }
    redirect = client.get(ROOT + "/sku-redirect", headers=maker, params={"code": "old-sku"}).json()
    assert redirect["canonical_id"] == pair["target_sku_id"]
    assert redirect["original_id"] == pair["source_sku_id"]
    assert (
        client.get(ROOT + "/sku-redirect", headers=maker, params={"alias": "old-sku"}).json()
        == redirect
    )
    assert (
        write(
            client, maker, "POST", source_url + "/enable", {"version_no": old["version_no"]}
        ).status_code
        == 409
    )
    result = preview(
        client,
        maker,
        {"source_sku_id": pair["target_sku_id"], "target_sku_id": pair["source_sku_id"]},
    )
    assert "TARGET_NOT_ACTIVE" in result["impact"]["blockers"]
    with pytest.raises(IntegrityError, match="Redirect must point to an active SKU"):
        with session_factory().begin() as db:
            db.execute(
                text("""
                UPDATE product_sku SET status = 'MERGED', redirect_sku_id = :source,
                    is_active = false, allow_purchase = false, allow_sale = false
                WHERE id = :target
            """),
                {"source": UUID(pair["source_sku_id"]), "target": UUID(pair["target_sku_id"])},
            )


def test_normalized_mpn_candidate_and_different_mpn_block(governance):
    client, maker, _, pair, base = governance
    for sku_no, mpn in (("MPN-1", "PART-ALFA"), ("MPN-2", "part-alfa"), ("MPN-3", "OTHER")):
        id = create(
            client,
            maker,
            ROOT + "/skus",
            {**base, "sku_no": sku_no, "manufacturer_part_no": mpn},
        )
        pair[sku_no] = id
    result = write(client, maker, "POST", ROOT + "/duplicate-check", {"sku_id": pair["MPN-1"]})
    by_id = {row["sku"]["id"]: row["reason"] for row in result.json()}
    assert by_id[pair["MPN-2"]] == "EXACT_MPN"
    assert by_id[pair["MPN-3"]] == "SUSPECTED_DUPLICATE"
    result = preview(
        client,
        maker,
        {
            "source_sku_id": pair["MPN-1"],
            "target_sku_id": pair["MPN-3"],
        },
    )
    assert "MPN_DIFFERENT" in result["impact"]["blockers"]


def test_same_sku_and_company_isolation(governance):
    from test_authorization import create_company, create_user, grant

    client, maker, _, pair, _ = governance
    with session_factory().begin() as db:
        outsider, _, headers = create_user(db, create_company(db), verified=True)
        for permission in ["product.dedup.view", "product.merge.submit"]:
            grant(db, outsider, permission, "company")
    response = write(
        client,
        maker,
        "POST",
        MERGES + "/preview",
        {
            **pair,
            "target_sku_id": pair["source_sku_id"],
        },
    )
    assert response.status_code == 409
    response = write(client, headers, "POST", MERGES + "/preview", pair)
    assert response.status_code == 404
    response = write(
        client,
        headers,
        "POST",
        ROOT + "/duplicate-check",
        {
            "sku_id": pair["source_sku_id"],
        },
    )
    assert response.status_code == 404


def test_brand_and_tracking_block(governance):
    from test_products import create
    from yihe_api.products.models import ProductSPU

    client, maker, _, pair, base = governance
    incoming = create(
        client, maker, ROOT + "/brands", {"code": "ALT", "name": "Other synthetic brand"}
    )
    with session_factory().begin() as db:
        source = db.get(ProductSKU, UUID(pair["source_sku_id"]))
        target = db.get(ProductSKU, UUID(pair["target_sku_id"]))
        source.manufacturer_part_no = "SHARED-PART"
        source_model = db.get(ProductSPU, source.spu_id)
        model = ProductSPU(
            company_id=source.company_id,
            spu_no="ALT",
            name=source_model.name,
            brand_id=UUID(incoming),
            category_id=source_model.category_id,
            created_by=source.created_by,
            updated_by=source.created_by,
        )
        db.add(model)
        db.flush()
        target.spu_id, target.brand_id = model.id, UUID(incoming)
        target.manufacturer_part_no = "SHARED-PART"
        target.tracking_mode = "serial"
    result = write(
        client, maker, "POST", ROOT + "/duplicate-check", {"sku_id": pair["source_sku_id"]}
    )
    assert result.status_code == 200, result.text
    assert result.json() == []
    blockers = preview(client, maker, pair)["impact"]["blockers"]
    assert {"BRAND_DIFFERENT", "TRACKING_MODE_DIFFERENT"} <= set(blockers)
    assert base["attributes"] == {"capacity": 2}


def test_missing_historical_tax_blocks_even_with_clear_facts(governance, monkeypatch):
    client, maker, _, pair, _ = governance
    monkeypatch.setattr(
        service, "facts", lambda db, sku: dict.fromkeys(service.DOMAINS, "VERIFIED_NONE")
    )
    with session_factory().begin() as db:
        source = db.get(ProductSKU, UUID(str(pair["source_sku_id"])))
        source.tax_version_id = None
    result = preview(client, maker, pair)
    assert "TAX_SOURCE_UNVERIFIED" in result["impact"]["blockers"]
    payload = {**pair, "preview_id": result["preview_id"], "reason": "synthetic test"}
    assert write(client, maker, "POST", MERGES, payload).status_code == 409
