"""Standard product master data and tracking guard on PostgreSQL."""

import base64
import csv
import hashlib
from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from secrets import token_urlsafe
from threading import Barrier
from time import perf_counter
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select, text
from sqlalchemy.exc import DBAPIError
from test_authorization import ORIGIN, create_company, create_user, grant
from test_authorization import auth_env as auth_env
from test_suppliers import write
from yihe_api.audit.models import AuditLog
from yihe_api.auth.router import session_factory
from yihe_api.main import app
from yihe_api.master_data.customer_spreadsheet import values_from_csv
from yihe_api.product_categories.governance import capture_historical_category
from yihe_api.product_categories.models import ProductCategory
from yihe_api.products import service, tracking
from yihe_api.products.imports import COLUMNS
from yihe_api.products.models import ProductBrand, ProductSPU, ProductUnit
from yihe_api.products.schemas import SKUCreate

ROOT = "/api/v1/products"
CAT = "/api/v1/product-categories"


@pytest.fixture
def catalog(monkeypatch, auth_env):  # noqa: F811
    monkeypatch.setenv("ERP_AUDIT_IDENTIFIER_KEY", token_urlsafe(48))
    with session_factory().begin() as db:
        company = create_company(db)
        maker, _, maker_headers = create_user(db, company, verified=True)
        reviewer, _, reviewer_headers = create_user(db, company, verified=True)
        from datetime import UTC, date, datetime

        from yihe_api.products.models import TaxVersion

        for rate in ("0.10", "0.12", "0.13"):
            db.add(
                TaxVersion(
                    company_id=company,
                    code="TEST" + rate,
                    name="Synthetic",
                    rate=rate,
                    starts=date(2020, 1, 1),
                    created_by=maker.id,
                    updated_by=reviewer.id,
                    approved_by=reviewer.id,
                    approved_at=datetime.now(UTC),
                    status="PUBLISHED",
                    reason="fixture",
                )
            )
        for user, keys in (
            (
                maker,
                [
                    "product.view",
                    "tax_rate.manage",
                    "tax_rate.approve",
                    "product.create",
                    "product.edit",
                    "product.disable",
                    "product.import",
                    "product.import.approve",
                    "product.legacy_mapping.manage",
                    "product.tracking_mode.change",
                    "product.tracking_mode.approve",
                    "product_category.create",
                    "product_category.edit",
                    "product_category.disable",
                    "product_category.move",
                    "product_category.schema.manage",
                ],
            ),
            (
                reviewer,
                [
                    "product.view",
                    "product.tracking_mode.approve",
                    "tax_rate.approve",
                    "product.catalog.approve",
                    "product.import.approve",
                ],
            ),
        ):
            for key in keys:
                grant(db, user, key, "company")
    with TestClient(app, base_url=ORIGIN) as client:
        yield client, maker_headers, reviewer_headers


def create(client, headers, path, payload):
    response = write(client, headers, "POST", path, payload)
    assert response.status_code == 201, response.text
    return response.json()["resource_id"]


def model(catalog, mode):
    client, maker, reviewer = catalog
    schema = {
        "type": "object",
        "properties": {"capacity": {"type": "integer", "minimum": 1}},
        "required": ["capacity"],
    }
    cat = create(
        client, maker, CAT, {"code": "HARDWARE", "name": "合成品类", "attribute_schema": schema}
    )
    unit = create(client, maker, ROOT + "/units", {"code": "EA", "name": "件"})
    brand = create(client, maker, ROOT + "/brands", {"code": "SYN", "name": "合成品牌"})
    defaults = {"version_no": 1, "unit_id": unit, "tax_rate": "0.1000", "tracking_mode": mode}
    result = write(client, maker, "PATCH", ROOT + f"/category-defaults/{cat}", defaults)
    assert result.status_code == 200, result.text
    spu = create(
        client,
        maker,
        ROOT + "/spus",
        {"spu_no": "ＭＯＤＥＬ", "name": "合成型号", "category_id": cat, "brand_id": brand},
    )
    base = {
        "sku_no": "ＳＫＵ",
        "spu_id": spu,
        "spec_name": "合成配置",
        "approved_name_cn": "合成配置",
        "attributes": {"capacity": 2},
    }
    assert write(client, maker, "POST", ROOT + "/skus", base).status_code == 409
    reviewed = write(client, reviewer, "POST", f"{ROOT}/spus/{spu}/approve", {"version_no": 1})
    assert reviewed.status_code == 200, reviewed.text
    return base, cat, defaults


@pytest.mark.parametrize("mode", ["quantity", "serial", "batch", "non_stock"])
def test_defaults_and_dynamic_attributes(catalog, mode):
    client, maker, _ = catalog
    base, cat, defaults = model(catalog, mode)
    sku = create(client, maker, ROOT + "/skus", base)
    for invalid in ({}, {"capacity": "two"}, {"capacity": 0}):
        result = write(
            client,
            maker,
            "POST",
            ROOT + "/skus",
            {**base, "sku_no": "INVALID", "attributes": invalid},
        )
        assert result.status_code == 422
    result = write(
        client,
        maker,
        "PATCH",
        ROOT + f"/category-defaults/{cat}",
        {
            **defaults,
            "version_no": 2,
            "tax_rate": "0.12",
            "tracking_mode": "quantity",
        },
    )
    assert result.status_code == 200, result.text
    data = client.get(f"{ROOT}/skus/{sku}", headers=maker).json()
    assert data["tracking_mode"] == mode and data["sku_no"] == "SKU"
    assert data["default_tax_rate"] == "0.1000" and data["unit_id"] == defaults["unit_id"]


def test_tracking_guard_approval_and_concurrent_code(catalog, monkeypatch):
    client, maker, reviewer = catalog
    base, _, _ = model(catalog, "quantity")
    barrier = Barrier(2)

    def send():
        barrier.wait(timeout=10)
        return write(client, maker, "POST", ROOT + "/skus", base)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(send), pool.submit(send)]
        results = [item.result() for item in results]
    assert sorted(result.status_code for result in results) == [201, 409]
    sku = next(result.json()["resource_id"] for result in results if result.status_code == 201)
    action = ROOT + f"/skus/{sku}/change-tracking-mode"
    request_id = create(
        client, maker, action, {"version_no": 1, "tracking_mode": "serial", "reason": "合成验证"}
    )
    approval = {"version_no": 1, "request_id": request_id}
    assert write(client, maker, "POST", action + "/approve", approval).status_code == 403
    monkeypatch.setattr(
        tracking,
        "TRANSACTION_FACT_PROVIDERS",
        (lambda *_: [tracking.TransactionFact.SALES_SHIPMENT_POSTED],),
    )
    locked = write(client, reviewer, "POST", action + "/approve", approval)
    assert locked.status_code == 409 and locked.json()["code"] == "PRODUCT_TRACKING_MODE_LOCKED"
    monkeypatch.setattr(tracking, "TRANSACTION_FACT_PROVIDERS", ())
    accepted = write(client, reviewer, "POST", action + "/approve", approval)
    assert accepted.status_code == 200, accepted.text
    assert client.get(f"{ROOT}/skus/{sku}", headers=maker).json()["tracking_mode"] == "serial"


def test_legacy_many_to_one_and_manual_confirmation(catalog):
    client, maker, _ = catalog
    base, _, _ = model(catalog, "quantity")
    sku = create(client, maker, ROOT + "/skus", base)
    path = ROOT + "/legacy-mappings"
    for legacy in ("legacy-1", "legacy-2"):
        mapping = create(
            client,
            maker,
            path,
            {
                "legacy_system": "synthetic",
                "legacy_product_id": legacy,
                "legacy_name": "测试旧商品",
                "target_sku_id": sku,
                "confidence": "0.10",
            },
        )
        rows = client.get(path, headers=maker).json()
        assert next(row for row in rows if row["id"] == mapping)["mapping_status"] == "SUGGESTED"
        result = write(
            client,
            maker,
            "POST",
            f"{path}/{mapping}/review",
            {
                "status": "CONFIRMED",
                "target_sku_id": sku,
                "reason": "已人工核对",
                "version_no": 1,
            },
        )
        assert result.status_code == 200, result.text
    assert {row["target_sku_id"] for row in client.get(path, headers=maker).json()} == {sku}
    assert len(client.get(ROOT + "/skus", headers=maker).json()) == 1


def product_file(count=1, *, existing=False):
    output = StringIO()
    writer = csv.DictWriter(output, fieldnames=COLUMNS)
    writer.writeheader()
    for index in range(count):
        code = "MODEL" if existing else f"IMPORT-SPU-{index // 4}"
        writer.writerow(
            {
                "category_code": "HARDWARE",
                "brand_code": "SYN",
                "spu_no": code,
                "spu_name": "合成型号" if existing else code,
                "sku_no": f"IMPORT-{index}",
                "approved_name_cn": "合成导入配置",
                "approved_name_en": "Synthetic",
                "spec_name": "合成规格",
                "attributes": '{"capacity":3}',
            }
        )
    return output.getvalue().encode()


IMPORT = "/api/v1/product-import"


def upload(client, maker, raw):
    result = client.post(
        IMPORT + "/preview",
        headers=maker,
        json={
            "source_filename": "synthetic.csv",
            "format": "csv",
            "content_b64": base64.b64encode(raw).decode(),
        },
    )
    assert result.status_code == 200, result.text
    return result.json()


def batch_action(client, headers, id, action, version, *, key=None, **extra):
    url = f"{IMPORT}/batches/{id}"
    batch = client.get(url, headers=headers).json()
    payload = {
        "version_no": version,
        "preview_hash": batch["preview_hash"],
        "source_file_sha256": batch["source_file_sha256"],
        **extra,
    }
    return write(client, headers, "POST", f"{url}/{action}", payload, key)


@pytest.mark.parametrize("count", [1, 200, 1000, 5000, 10000])
def test_frozen_import_batch(catalog, count, monkeypatch):
    total_started = perf_counter()
    normalize_s = duplicate_sql_s = duplicate_queries = 0
    db_engine = session_factory().kw["bind"]
    validate = SKUCreate.model_validate

    def timed_validate(*args, **kwargs):
        nonlocal normalize_s
        started = perf_counter()
        try:
            return validate(*args, **kwargs)
        finally:
            normalize_s += perf_counter() - started

    def query_started(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith(("SELECT product_sku.id ", "SELECT product_sku.brand_id,")):
            context.t024_duplicate_started = perf_counter()

    def query_finished(conn, cursor, statement, parameters, context, executemany):
        nonlocal duplicate_sql_s, duplicate_queries
        if (started := getattr(context, "t024_duplicate_started", None)) is not None:
            duplicate_sql_s += perf_counter() - started
            duplicate_queries += 1

    def database_resources():
        with session_factory()() as db:
            return tuple(
                db.execute(
                    text("""
                SELECT blks_read, blks_hit, temp_bytes FROM pg_stat_database
                WHERE datname = current_database()
            """)
                ).one()
            )

    client, maker, reviewer = catalog
    _, cat, _ = model(catalog, "serial")
    for format in ("csv", "xlsx"):
        result = client.get(f"{IMPORT}/templates/{cat}", headers=maker, params={"format": format})
        assert result.status_code == 200, result.text
    raw = product_file(count)
    started = perf_counter()
    assert len(values_from_csv(raw, max_rows=count)) == count + 1
    parse_seconds = perf_counter() - started
    database_before = database_resources()
    with monkeypatch.context() as measure:
        measure.setattr(SKUCreate, "model_validate", staticmethod(timed_validate))
        event.listen(db_engine, "before_cursor_execute", query_started)
        event.listen(db_engine, "after_cursor_execute", query_finished)
        try:
            started = perf_counter()
            result = upload(client, maker, raw)
            preview_seconds = perf_counter() - started
        finally:
            event.remove(db_engine, "before_cursor_execute", query_started)
            event.remove(db_engine, "after_cursor_execute", query_finished)
    id = result["batch_id"]
    assert not result["errors"] and result["new_spus"] == (count + 3) // 4, result
    assert client.get(ROOT + "/skus", headers=maker).json() == []
    if count == 1:
        repeat = upload(client, maker, raw)
        assert repeat["normalized_payload_hash"] == result["normalized_payload_hash"]
        assert batch_action(client, maker, id, "commit", 1).status_code == 409
        assert (
            batch_action(client, maker, id, "submit", 1, source_file_sha256="0" * 64).status_code
            == 409
        )
    assert batch_action(client, maker, id, "submit", 1).status_code == 200
    assert batch_action(client, maker, id, "approve", 2).status_code == 403
    assert client.get(f"{IMPORT}/batches/{id}/source", headers=reviewer).content == raw
    started = perf_counter()
    assert batch_action(client, reviewer, id, "approve", 2).status_code == 200
    approval_seconds = perf_counter() - started
    key = str(uuid4())
    started = perf_counter()
    result = batch_action(client, maker, id, "commit", 3, key=key)
    commit_seconds = perf_counter() - started
    if count == 200:
        print(f"50 SPU + 200 SKU: Preview {preview_seconds:.2f}s, Commit {commit_seconds:.2f}s")
    assert result.status_code == 200, result.text
    assert (
        batch_action(client, maker, id, "commit", 3, key=key).headers["Idempotency-Replayed"]
        == "true"
    )
    assert batch_action(client, maker, id, "commit", 4, key=key).status_code == 409
    batch = client.get(f"{IMPORT}/batches/{id}", headers=reviewer).json()
    assert batch["status"] == "COMMITTED" and batch["sku_count"] == count
    assert batch["source_file_sha256"] == hashlib.sha256(raw).hexdigest()
    total = 0
    while total < count:
        page = client.get(f"{ROOT}/skus?limit=200&offset={total}", headers=maker).json()
        assert page
        total += len(page)
    assert total == count
    assert client.get(f"{ROOT}/skus?limit=200&offset={count}", headers=maker).json() == []
    if count >= 1000:
        import resource

        db_delta = tuple(a - b for a, b in zip(database_resources(), database_before, strict=True))

        print(
            f"T024 rows={count} parse_s={parse_seconds:.3f} preview_s={preview_seconds:.3f} "
            f"commit_s={commit_seconds:.3f} "
            f"peak_rss_kib={resource.getrusage(resource.RUSAGE_SELF).ru_maxrss} "
            f"persisted_skus={total} approval_s={approval_seconds:.3f} "
            f"total_s={perf_counter() - total_started:.3f} normalize_s={normalize_s:.3f} "
            f"duplicate_sql_s={duplicate_sql_s:.3f} duplicate_queries={duplicate_queries} "
            f"pg_read_hit_temp_delta={db_delta}"
        )


def test_existing_spu_and_stale_category(catalog):
    client, maker, reviewer = catalog
    _, cat, _ = model(catalog, "serial")
    result = upload(client, maker, product_file(existing=True))
    id = result["batch_id"]
    assert result["existing_spu_skus"] == 1 and result["new_spus"] == 0, result
    assert batch_action(client, maker, id, "submit", 1).status_code == 200
    assert batch_action(client, reviewer, id, "approve", 2).status_code == 200
    change = {
        "version_no": 2,
        "attribute_schema": {
            "type": "object",
            "properties": {"capacity": {"type": "integer", "minimum": 2}},
            "required": ["capacity"],
        },
    }
    preview = client.post(
        f"{CAT}/{cat}/impact-preview",
        headers=maker,
        json=change | {"action": "schema"},
    )
    assert preview.status_code == 200, preview.text
    changed = write(
        client,
        maker,
        "PATCH",
        f"{CAT}/{cat}",
        change | {"impact_fingerprint": preview.json()["fingerprint"]},
    )
    assert changed.status_code == 200
    response = batch_action(client, maker, id, "commit", 3)
    assert (
        response.status_code == 409 and response.json()["code"] == "PRODUCT_IMPORT_SNAPSHOT_STALE"
    )
    assert client.get(f"{IMPORT}/batches/{id}", headers=maker).json()["status"] == "FAILED"
    assert client.get(ROOT + "/skus", headers=maker).json() == []


@pytest.mark.parametrize("count", [5, 1000, 5000, 10000])
def test_last_sku_failure_rolls_back_all_new_products(catalog, monkeypatch, count):
    client, maker, reviewer = catalog
    model(catalog, "serial")
    id = upload(client, maker, product_file(count))["batch_id"]
    assert batch_action(client, maker, id, "submit", 1).status_code == 200
    assert batch_action(client, reviewer, id, "approve", 2).status_code == 200
    original = service.create_sku
    calls = 0

    def fail_last(db, company, actor, payload, **kwargs):
        nonlocal calls
        calls += 1
        if calls > count:
            spu = db.get_one(ProductSPU, payload.spu_id)
            assert spu.approved_by and spu.approved_by != spu.created_by
        if calls == count * 2:
            payload = payload.model_copy(update={"sku_no": "IMPORT-0"})
        return original(db, company, actor, payload, **kwargs)

    monkeypatch.setattr(service, "create_sku", fail_last)
    started = perf_counter()
    key = str(uuid4())
    result = batch_action(client, maker, id, "commit", 3, key=key)
    rollback_seconds = perf_counter() - started
    assert result.status_code == 409 and calls == count * 2
    started = perf_counter()
    replay = batch_action(client, maker, id, "commit", 3, key=key)
    assert replay.status_code == 409 and replay.headers["Idempotency-Replayed"] == "true"
    assert calls == count * 2
    print(
        f"T024 rollback rows={count} rollback_s={rollback_seconds:.3f} "
        f"replay_s={perf_counter() - started:.3f} persisted_skus=0"
    )
    assert len(client.get(ROOT + "/spus", headers=maker).json()) == 1
    assert client.get(ROOT + "/skus", headers=maker).json() == []
    assert client.get(f"{IMPORT}/batches/{id}", headers=maker).json()["status"] == "FAILED"


@pytest.mark.parametrize("directory", ["category", "brand", "unit"])
def test_inactive_dependency_invalidates_snapshot(catalog, directory):
    client, maker, reviewer = catalog
    _, cat, defaults = model(catalog, "serial")
    id = upload(client, maker, product_file())["batch_id"]
    assert batch_action(client, maker, id, "submit", 1).status_code == 200
    assert batch_action(client, reviewer, id, "approve", 2).status_code == 200
    if directory == "category":
        blocked = write(client, maker, "POST", f"{CAT}/{cat}/disable", {"version_no": 2})
        assert blocked.status_code == 409
        assert blocked.json()["code"] == "PRODUCT_CATEGORY_GOVERNANCE_BLOCKED"
        with session_factory().begin() as db:
            # Simulate an externally invalidated legacy dependency for the import guard.
            db.get_one(ProductCategory, UUID(cat)).is_active = False
    else:
        with session_factory().begin() as db:
            if directory == "brand":
                brand_id = client.get(ROOT + "/brands", headers=maker).json()[0]["id"]
                db.get_one(ProductBrand, UUID(brand_id)).is_active = False
            else:
                db.get_one(ProductUnit, UUID(defaults["unit_id"])).is_active = False
    assert (
        batch_action(client, maker, id, "commit", 3).json()["code"]
        == "PRODUCT_IMPORT_SNAPSHOT_STALE"
    )


def test_reject_reason_and_audit(catalog):
    client, maker, reviewer = catalog
    model(catalog, "serial")
    raw = product_file()
    id = upload(client, maker, raw)["batch_id"]
    assert batch_action(client, maker, id, "submit", 1).status_code == 200
    assert batch_action(client, reviewer, id, "reject", 2).status_code == 422
    assert batch_action(client, reviewer, id, "reject", 2, reason="需复核").status_code == 200
    assert batch_action(client, maker, id, "commit", 3).status_code == 409
    with session_factory()() as db:
        entries = list(db.scalars(select(AuditLog).where(AuditLog.entity_id == UUID(id))))
    product_events = {
        entry.action: entry for entry in entries if entry.action.startswith("product.import.")
    }
    assert set(product_events) == {
        "product.import.uploaded",
        "product.import.previewed",
        "product.import.submitted",
        "product.import.rejected",
    }
    for entry in product_events.values():
        assert entry.details["file_sha256"] == hashlib.sha256(raw).hexdigest()
        assert set(entry.details) <= {
            "file_sha256",
            "preview_hash",
            "spu_count",
            "sku_count",
            "maker_id",
            "approver_id",
            "import_result",
        }


def test_existing_product_conflicts_and_snapshot_immutability(catalog):
    client, maker, reviewer = catalog
    base, _, _ = model(catalog, "serial")
    raw = product_file(existing=True)
    result = upload(client, maker, raw.replace("合成型号".encode(), "改名".encode()))
    assert result["conflicts"] == 1
    assert result["errors"][0]["field"] == "spu_no"
    create(client, maker, ROOT + "/skus", {**base, "sku_no": "IMPORT-0"})
    assert upload(client, maker, raw)["errors"][0]["field"] == "sku_no"
    fresh = raw.replace(b"IMPORT-0", b"IMPORT-NEW")
    id = upload(client, maker, fresh)["batch_id"]
    with pytest.raises(DBAPIError), session_factory().begin() as db:
        db.execute(
            text("UPDATE product_import_batch SET normalized_payload = '{}' WHERE id = :id"),
            {"id": id},
        )
    assert batch_action(client, maker, id, "submit", 1).status_code == 200
    assert batch_action(client, reviewer, id, "approve", 2).status_code == 200
    assert batch_action(client, maker, id, "commit", 3).status_code == 200
    with session_factory()() as db:
        events = set(db.scalars(select(AuditLog.action).where(AuditLog.entity_id == UUID(id))))
    assert {
        "product.import.submitted",
        "product.import.approved",
        "product.import.committed",
    } <= events


def test_referenced_category_impact_and_historical_capture(catalog, monkeypatch):
    client, maker, _ = catalog
    base, category, _ = model(catalog, "quantity")
    sku = create(client, maker, ROOT + "/skus", base)
    url = f"{CAT}/{category}"
    proposed = {"action": "move", "parent_id": None, "version_no": 2}
    response = client.post(f"{url}/impact-preview", headers=maker, json=proposed)
    assert response.status_code == 200, response.text
    assert response.json()["affected_sku_count"] == 1
    assert "HISTORICAL_FACTS_UNKNOWN" in response.json()["blockers"]
    move = {"parent_id": None, "version_no": 2}
    key = str(uuid4())
    unknown = write(client, maker, "POST", f"{url}/move", move, key)
    assert unknown.status_code == 409
    replay = write(client, maker, "POST", f"{url}/move", move, key)
    assert replay.status_code == 409 and replay.headers["Idempotency-Replayed"] == "true"
    assert write(client, maker, "POST", f"{url}/disable", {"version_no": 2}).status_code == 409
    monkeypatch.setattr(
        tracking,
        "TRANSACTION_FACT_PROVIDERS",
        (lambda *_: [tracking.TransactionFact.SALES_SHIPMENT_POSTED],),
    )
    response = client.post(f"{url}/impact-preview", headers=maker, json=proposed)
    assert response.json()["historical_facts"] == "PRESENT"
    assert (
        write(
            client, maker, "POST", f"{url}/move", {"parent_id": None, "version_no": 2}
        ).status_code
        == 409
    )
    assert (
        write(
            client,
            maker,
            "POST",
            CAT,
            {
                "code": "T021-CHILD",
                "name": "合成子分类",
                "parent_id": category,
            },
        ).status_code
        == 409
    )
    schema = {
        "type": "object",
        "properties": {"capacity": {"type": "integer", "minimum": 3}},
        "required": ["capacity"],
    }
    result = client.post(
        f"{url}/impact-preview",
        headers=maker,
        json={
            "action": "schema",
            "attribute_schema": schema,
            "version_no": 2,
        },
    )
    assert "capacity" in result.json()["incompatible_skus"][sku]
    assert (
        write(
            client,
            maker,
            "PATCH",
            url,
            {"attribute_schema": schema, "version_no": 2, "description": "rollback-sentinel"},
        ).status_code
        == 422
    )
    with session_factory().begin() as db:
        row = db.get_one(ProductCategory, UUID(category))
        assert row.version_no == 2 and row.parent_id is None
        assert row.description != "rollback-sentinel"
        events = list(
            db.scalars(
                select(AuditLog).where(
                    AuditLog.entity_id == row.id,
                    AuditLog.action == "product_category.change_rejected",
                )
            )
        )
        assert sorted(event.reason for event in events) == [
            "HISTORICAL_FACTS_UNKNOWN",
            "HISTORICAL_TRANSACTIONS",
            "INCOMPATIBLE_SKU_ATTRIBUTES",
            "PRODUCT_REFERENCES",
        ]
        assert all(event.company_id == row.company_id and event.actor_user_id for event in events)
        assert all(event.trace_id and event.details["category_error_code"] for event in events)
        assert all(
            set(event.details) == {"idempotency_action", "category_error_code"} for event in events
        )
        snapshot = capture_historical_category(db, row.company_id, UUID(sku))
        row.name = "更新后的分类名"
        db.flush()
        assert snapshot.category_path[-1][1] != row.name


def test_import_template_version_pagination_and_error_download(catalog):
    client, maker, reviewer = catalog
    _, category, _ = model(catalog, "serial")
    template = client.get(f"{IMPORT}/templates/{category}", headers=maker, params={"format": "csv"})
    assert template.headers["X-Template-Version"] == "3"
    assert (
        next(csv.reader(StringIO(template.content.decode("utf-8-sig"))))[-1] == "template_version"
    )
    rows = list(csv.reader(StringIO(product_file(2).decode())))
    rows[0].append("template_version")
    rows[1].append("1")
    rows[2].append("999")
    data = StringIO()
    csv.writer(data).writerows(rows)
    result = upload(client, maker, data.getvalue().encode())
    assert result["total_errors"] == 1
    batch_id = result["batch_id"]
    endpoint = f"{IMPORT}/batches/{batch_id}"
    failures = client.get(f"{endpoint}/rows?result=errors&limit=1", headers=maker).json()
    assert failures["total"] == 1
    assert failures["items"][0]["row"] == 3
    assert failures["items"][0]["code"] == "TEMPLATE_VERSION_UNSUPPORTED"
    valid = client.get(f"{endpoint}/rows?limit=1", headers=maker).json()
    assert valid["items"][0]["source_row"] == 2
    download = client.get(f"{endpoint}/errors", headers=maker)
    assert download.status_code == 200
    assert list(csv.reader(StringIO(download.content.decode("utf-8-sig"))))[1][:2] == [
        "3",
        "IMPORT-1",
    ]
    assert client.get(f"{endpoint}/errors", headers=reviewer).status_code == 403
    assert batch_action(client, maker, batch_id, "submit", 1).status_code == 409


def test_import_requires_and_records_duplicate_decision(catalog):
    client, maker, reviewer = catalog
    base, _, _ = model(catalog, "serial")
    candidate_id = create(
        client,
        maker,
        ROOT + "/skus",
        {
            **base,
            "sku_no": "ORIGINAL",
            "approved_name_cn": "合成导入配置",
        },
    )
    result = upload(client, maker, product_file(existing=True))
    batch_id = result["batch_id"]
    endpoint = f"{IMPORT}/batches/{batch_id}"
    page = client.get(f"{endpoint}/rows?result=suspected", headers=maker).json()
    assert page["total"] == 1
    assert page["items"][0]["source_row"] == 2
    assert page["items"][0]["candidates"][0]["sku_id"] == candidate_id
    assert batch_action(client, maker, batch_id, "submit", 1).status_code == 200
    assert batch_action(client, reviewer, batch_id, "approve", 2).status_code == 422
    approved = batch_action(
        client,
        reviewer,
        batch_id,
        "approve",
        2,
        duplicate_decisions=[{"row": 2, "decision": "REFER", "reason": "请按 T023 核实"}],
    )
    assert approved.status_code == 200, approved.text
    assert batch_action(client, maker, batch_id, "commit", 3).status_code == 200
    assert [row["id"] for row in client.get(ROOT + "/skus", headers=maker).json()] == [candidate_id]
    with session_factory()() as db:
        audit = db.scalar(
            select(AuditLog).where(
                AuditLog.entity_id == UUID(batch_id),
                AuditLog.action == "product.import.duplicate_reviewed",
            )
        )
    assert audit is not None and audit.entity_ref == "2:REFER"


def test_excel_import_matches_csv_and_commits(catalog):
    from io import BytesIO

    from openpyxl import Workbook

    client, maker, reviewer = catalog
    model(catalog, "serial")
    raw = product_file(24)
    rows = list(csv.reader(StringIO(raw.decode("utf-8"))))

    def upload_excel(values):
        book = Workbook(write_only=True)
        sheet = book.create_sheet("Products")
        for row in values:
            sheet.append(row)
        output = BytesIO()
        book.save(output)
        response = client.post(
            IMPORT + "/preview",
            headers=maker,
            json={
                "source_filename": "synthetic.xlsx",
                "format": "xlsx",
                "content_b64": base64.b64encode(output.getvalue()).decode(),
            },
        )
        assert response.status_code == 200, response.text
        return response.json()

    valid_csv = upload(client, maker, raw)
    valid_excel = upload_excel(rows)
    assert not valid_csv["errors"] and not valid_excel["errors"]
    assert valid_excel["normalized_payload_hash"] == valid_csv["normalized_payload_hash"]
    invalid_rows = [row.copy() for row in rows]
    invalid_rows[3][rows[0].index("sku_no")] = "=1+1"
    invalid = upload_excel(invalid_rows)
    assert invalid["errors"][0]["row"] == 4
    errors = client.get(f"{IMPORT}/batches/{invalid['batch_id']}/errors", headers=maker)
    assert errors.status_code == 200
    assert next(iter(list(csv.reader(StringIO(errors.content.decode("utf-8-sig"))))[1])) == "4"
    batch = valid_excel["batch_id"]
    assert not client.get(ROOT + "/skus", headers=maker).json()
    assert batch_action(client, maker, batch, "submit", 1).status_code == 200
    assert batch_action(client, reviewer, batch, "approve", 2).status_code == 200
    assert batch_action(client, maker, batch, "commit", 3).status_code == 200
    persisted = client.get(ROOT + "/skus", headers=maker).json()
    assert {row["sku_no"] for row in persisted} == {f"IMPORT-{i}" for i in range(24)}


def test_v3_review_draft_update_and_alias(catalog):
    from sqlalchemy import select
    from yihe_api.auth.router import session_factory
    from yihe_api.product_dedup.models import ProductAlias
    from yihe_api.products.imports import VERSIONED_COLUMNS
    from yihe_api.products.models import ProductBrand, ProductSKU

    client, maker, reviewer = catalog
    model(catalog, "serial")

    def inspect_row(**values):
        output = StringIO()
        writer = csv.DictWriter(output, fieldnames=VERSIONED_COLUMNS)
        writer.writeheader()
        writer.writerow({"template_version": "3", **values})
        return upload(client, maker, output.getvalue().encode())

    def commit_row(result):
        assert not result["errors"], result
        batch = result["batch_id"]
        for user, action, version in [
            (maker, "submit", 1),
            (reviewer, "approve", 2),
            (maker, "commit", 3),
        ]:
            response = batch_action(client, user, batch, action, version)
            assert response.status_code == 200, response.text

    data = next(csv.DictReader(StringIO(product_file().decode())))
    data.update(
        operation="CREATE",
        sku_no="",
        approved_name_en="",
        brand_code="SYNNEW",
        new_brand_name="Synthetic New",
    )
    result = inspect_row(**data)
    with session_factory().begin() as db:
        assert not db.scalar(select(ProductBrand).where(ProductBrand.code == "SYNNEW"))
    commit_row(result)
    query = select(ProductSKU).where(ProductSKU.sku_no == "SKU-00000001")
    with session_factory().begin() as db:
        sku = db.scalar(query)
        assert sku.import_draft and not sku.is_active
        version = sku.version_no
        sku_id = sku.id
    assert (
        write(
            client, maker, "POST", f"{ROOT}/skus/{sku_id}/enable", {"version_no": version}
        ).status_code
        == 409
    )
    change = dict(
        operation="UPDATE",
        sku_no="SKU-00000001",
        version_no=str(version),
        approved_name_en="Reviewed",
        historical_aliases="Old A;Old B",
    )
    assert inspect_row(**change, tracking_mode="batch")["errors"]
    commit_row(inspect_row(**change))
    assert inspect_row(**change)["errors"]
    with session_factory().begin() as db:
        sku = db.scalar(query)
        assert sku.id == sku_id and sku.is_active and not sku.import_draft
        next_version = sku.version_no
        assert sku.approved_name_en == "Reviewed"
        assert set(
            db.scalars(select(ProductAlias.alias_text).where(ProductAlias.sku_id == sku.id))
        ) == {"Old A", "Old B"}
    change.update(version_no=str(next_version), approved_name_en="X" * 180)
    assert inspect_row(**change)["errors"]
