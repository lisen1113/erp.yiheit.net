"""Warehouse master data, eligibility and lifecycle on PostgreSQL."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from secrets import token_urlsafe
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_authorization import ORIGIN, create_company, create_user, grant
from test_authorization import auth_env as auth_env
from test_suppliers import write
from yihe_api.audit.models import AuditLog
from yihe_api.auth.router import session_factory
from yihe_api.errors import ApiError, ErrorCode
from yihe_api.main import app
from yihe_api.warehouses import service
from yihe_api.warehouses.seed import WAREHOUSES

PATH = "/api/v1/warehouses"


@pytest.fixture
def warehouse_env(monkeypatch, auth_env):  # noqa: F811
    monkeypatch.setenv("ERP_AUDIT_IDENTIFIER_KEY", token_urlsafe(48))
    with session_factory().begin() as db:
        company = create_company(db)
        admin, _, admin_headers = create_user(db, company, verified=True)
        other, _, other_headers = create_user(db, create_company(db), verified=True)
        for action in ("create", "edit", "view", "disable"):
            grant(db, admin, f"warehouse.{action}", "company")
        grant(db, other, "warehouse.view", "company")
    with TestClient(app, base_url=ORIGIN) as client:
        yield client, company, admin_headers, other_headers


def create(client, headers, kind="normal", no="WH-001", **attributes):
    return write(
        client,
        headers,
        "POST",
        PATH,
        {
            "warehouse_no": no,
            "name": "合成仓库",
            "warehouse_type": kind,
            **attributes,
        },
    )


@pytest.mark.parametrize(
    ("kind", "receipt", "issue", "adjustment"),
    [
        ("normal", True, True, True),
        ("inspection", True, False, False),
        ("defective", True, False, False),
        ("after_sales", True, False, False),
        ("transit", False, False, False),
    ],
)
def test_type_matrix_and_options(warehouse_env, kind, receipt, issue, adjustment):
    client, company, admin, other = warehouse_env
    response = create(client, admin, kind, " ｗｈ－００１ ")
    assert response.status_code == 201, response.text
    id = response.json()["resource_id"]
    row = client.get(f"{PATH}/{id}", headers=admin).json()
    assert row["warehouse_no"] == "WH-001"
    assert row["is_virtual"] == (kind == "transit")
    assert row["allow_receipt"] == receipt and row["allow_issue"] == issue
    assert row["allow_adjustment"] == adjustment
    assert client.get(f"{PATH}/{id}", headers=other).status_code == 404
    assert client.get(PATH, headers=other).json()["total"] == 0
    assert (
        client.get(PATH, headers=admin, params={"warehouse_type": kind, "search": "WH"}).json()[
            "total"
        ]
        == 1
    )

    for purpose, allowed in (("receipt", receipt), ("issue", issue), ("adjustment", adjustment)):
        choices = client.get(f"{PATH}/options", headers=admin, params={"purpose": purpose}).json()
        assert bool(choices) is allowed
        with session_factory().begin() as db:
            check = getattr(service, f"assert_warehouse_available_for_{purpose}")
            if allowed:
                assert check(db, company, UUID(id)).id == UUID(id)
            else:
                with pytest.raises(ApiError) as error:
                    check(db, company, UUID(id))
                assert error.value.code == ErrorCode.WAREHOUSE_OPERATION_NOT_ALLOWED


@pytest.mark.parametrize(
    "field,value",
    [
        ("allow_issue", True),
        ("allow_receipt", True),
        ("allow_adjustment", True),
        ("is_virtual", False),
    ],
)
def test_transit_capability_validation(warehouse_env, field, value):
    client, _, admin, _ = warehouse_env
    assert create(client, admin, "transit", **{field: value}).status_code == 422
    id = create(client, admin, "transit").json()["resource_id"]
    assert (
        write(client, admin, "PATCH", f"{PATH}/{id}", {"version_no": 1, field: value}).status_code
        == 422
    )


def test_concurrent_code_and_versions(warehouse_env):
    client, _, admin, _ = warehouse_env
    barrier = Barrier(2)

    def race(handler):
        def run(index):
            barrier.wait(timeout=10)
            return handler(index)

        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(run, range(2)))

    results = race(lambda _: create(client, admin))
    assert sorted(result.status_code for result in results) == [201, 409]
    assert (
        next(result for result in results if result.status_code == 409).json()["code"]
        == "WAREHOUSE_CODE_CONFLICT"
    )
    id = next(result for result in results if result.status_code == 201).json()["resource_id"]
    changes = race(
        lambda index: write(
            client, admin, "PATCH", f"{PATH}/{id}", {"version_no": 1, "name": f"合成仓库{index}"}
        )
    )
    assert sorted(result.status_code for result in changes) == [200, 409]


def test_lifecycle_guard_audit_and_replay(warehouse_env, monkeypatch):
    client, company, admin, _ = warehouse_env
    payload = {"warehouse_no": "WH-A", "name": "合成仓库"}
    key = str(uuid4())
    first = write(client, admin, "POST", PATH, payload, key)
    again = write(client, admin, "POST", PATH, payload, key)
    assert first.status_code == 201 and again.json() == first.json()
    assert again.headers["Idempotency-Replayed"] == "true"
    assert write(client, admin, "POST", PATH, {**payload, "name": "另一个"}, key).status_code == 409
    id = first.json()["resource_id"]
    url = f"{PATH}/{id}"
    assert (
        write(client, admin, "PATCH", url, {"version_no": 1, "allow_adjustment": False}).status_code
        == 200
    )
    for dependency in service.DisableDependency:
        monkeypatch.setattr(service, "DISABLE_PROVIDERS", (lambda *_, item=dependency: [item],))
        result = write(client, admin, "POST", url + "/disable", {"version_no": 2})
        assert result.status_code == 409 and result.json()["code"] == "WAREHOUSE_DISABLE_BLOCKED"
    monkeypatch.setattr(service, "DISABLE_PROVIDERS", ())
    assert write(client, admin, "POST", url + "/disable", {"version_no": 2}).status_code == 200
    with session_factory().begin() as db:
        with pytest.raises(ApiError):
            service.assert_warehouse_available_for_receipt(db, company, UUID(id))
    assert write(client, admin, "POST", url + "/enable", {"version_no": 3}).status_code == 200
    with session_factory()() as db:
        actions = {
            record.action: record
            for record in db.scalars(
                select(AuditLog).where(
                    AuditLog.entity_id == UUID(id), AuditLog.entity_type == "warehouse"
                )
            )
        }
        assert set(actions) >= {
            "warehouse.created",
            "warehouse.updated",
            "warehouse.capabilities_changed",
            "warehouse.disabled",
            "warehouse.enabled",
        }
        assert actions["warehouse.capabilities_changed"].details["warehouse_type"] == "normal"


def test_synthetic_warehouse_fixture_matches_seed():
    root = Path(__file__).resolve().parents[3]
    records = json.loads(
        (root / "scripts/seed/fixtures/t017_warehouses.json").read_text(encoding="utf-8")
    )
    assert (
        tuple((row["warehouse_no"], row["name"], row["warehouse_type"]) for row in records)
        == WAREHOUSES
    )
