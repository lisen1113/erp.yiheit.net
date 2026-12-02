"""Category hierarchy, validation, and two-stage import against PostgreSQL."""

import base64
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from openpyxl import load_workbook
from sqlalchemy import select
from test_authorization import auth_env as auth_env
from test_suppliers import users as users
from test_suppliers import write
from yihe_api.audit.models import AuditLog
from yihe_api.auth.router import session_factory
from yihe_api.product_categories.schema import (
    compatibility,
    effective_schema,
    validate_attributes,
    validate_schema,
)

PATH = "/api/v1/product-categories"


@pytest.mark.parametrize(
    ("version", "active_child", "reason"),
    [
        (2, False, "VERSION_CONFLICT"),
        (1, False, "PREVIEW_STALE"),
        (1, True, "ACTIVE_CHILDREN"),
    ],
)
def test_disable_rejection_audit(users, version, active_child, reason):  # noqa: F811
    client, identities, company = users
    headers = identities["admin"][1]
    root = write(client, headers, "POST", PATH, {"code": "AUDIT-PARENT", "name": "合成分类"})
    assert root.status_code == 201
    id = root.json()["resource_id"]
    if active_child:
        child = write(
            client,
            headers,
            "POST",
            PATH,
            {
                "code": "AUDIT-CHILD",
                "name": "合成子分类",
                "parent_id": id,
            },
        )
        assert child.status_code == 201
    rejected = write(client, headers, "POST", f"{PATH}/{id}/disable", {"version_no": version})
    assert rejected.status_code == 409
    assert client.get(f"{PATH}/{id}", headers=headers).json()["is_active"] is True
    with session_factory()() as db:
        event = db.scalars(
            select(AuditLog).where(
                AuditLog.company_id == company,
                AuditLog.entity_id == UUID(id),
                AuditLog.action == "product_category.change_rejected",
            )
        ).one()
        assert event.reason == reason
        assert event.trace_id == rejected.headers["X-Request-ID"]
        assert event.details["category_error_code"] == rejected.json()["code"]


def test_rejection_audit_failure_is_observable(users, monkeypatch):  # noqa: F811
    from yihe_api.errors import ApiError, ErrorCode
    from yihe_api.product_categories import router as categories

    client, identities, _ = users
    headers = identities["admin"][1]
    created = write(client, headers, "POST", PATH, {"code": "AUDIT-FAIL", "name": "合成分类"})
    url = f"{PATH}/{created.json()['resource_id']}"
    key = str(uuid4())

    def fail(*args, **kwargs):
        raise ApiError(ErrorCode.AUDIT_WRITE_FAILED)

    with monkeypatch.context() as patch:
        patch.setattr(categories.CategoryRejection, "audit_rejection", fail)
        response = write(client, headers, "POST", f"{url}/disable", {"version_no": 2}, key)
        assert response.status_code == 500
        assert response.json()["code"] == "AUDIT_WRITE_FAILED"
    response = write(client, headers, "POST", f"{url}/disable", {"version_no": 2}, key)
    assert response.status_code == 409
    assert "Idempotency-Replayed" not in response.headers
    assert client.get(url, headers=headers).json()["is_active"] is True


def schema(key, rule):
    return {"type": "object", "properties": {key: rule}, "required": [key]}


@pytest.mark.parametrize(
    ("code", "key", "rule", "good", "bad"),
    [
        ("NOTEBOOK", "memory_gb", {"type": "integer", "minimum": 8}, 16, 4),
        ("RACK", "rack_units", {"type": "integer", "maximum": 8}, 2, 20),
        (
            "SUBSCRIPTION",
            "billing_cycle",
            {"type": "string", "enum": ["annual", "monthly"]},
            "annual",
            "week",
        ),
    ],
)
def test_non_surface_category_and_attributes(users, code, key, rule, good, bad):  # noqa: F811
    client, identities, _ = users
    admin = identities["admin"][1]
    spec = schema(key, rule)
    result = write(
        client, admin, "POST", PATH, {"code": code, "name": code, "attribute_schema": spec}
    )
    assert result.status_code == 201, result.text
    url = f"{PATH}/{result.json()['resource_id']}"
    assert (
        client.get(f"{url}/effective-schema", headers=admin).json()["properties"]
        == spec["properties"]
    )
    assert client.post(f"{url}/validate-attributes", headers=admin, json={key: good}).json() == {}
    assert key in client.post(f"{url}/validate-attributes", headers=admin, json={key: bad}).json()
    assert key in client.post(f"{url}/validate-attributes", headers=admin, json={}).json()


def test_tree_cycle_version_and_import(users):  # noqa: F811
    client, identities, _ = users
    admin = identities["admin"][1]
    key = str(uuid4())
    parent = {"code": " ｒｏｏｔ ", "name": "根分类"}
    result = write(client, admin, "POST", PATH, parent, key)
    assert result.status_code == 201, result.text
    root = result.json()["resource_id"]
    assert write(client, admin, "POST", PATH, parent, key).headers["Idempotency-Replayed"] == "true"
    assert (
        write(client, admin, "POST", PATH, {**parent, "code": "DIFFERENT"}, key).status_code == 409
    )
    assert (
        write(client, admin, "POST", PATH, {**parent, "name": "另一个名称"}).json()["code"]
        == "PRODUCT_CATEGORY_CODE_CONFLICT"
    )
    child = write(
        client, admin, "POST", PATH, {"code": "CHILD", "name": "子分类", "parent_id": root}
    )
    assert child.status_code == 201
    assert (
        write(
            client, admin, "POST", PATH, {"code": "OTHER", "name": "子分类", "parent_id": root}
        ).status_code
        == 409
    )
    for id in (root, child.json()["resource_id"]):
        assert (
            write(
                client, admin, "POST", f"{PATH}/{root}/move", {"parent_id": id, "version_no": 1}
            ).json()["code"]
            == "PRODUCT_CATEGORY_CYCLE"
        )
    assert (
        write(client, admin, "POST", f"{PATH}/{root}/disable", {"version_no": 1}).status_code == 409
    )
    assert (
        write(
            client, admin, "PATCH", f"{PATH}/{root}", {"version_no": 2, "name": "冲突"}
        ).status_code
        == 409
    )
    for format in ("csv", "xlsx"):
        assert client.get(f"{PATH}/imports/template/{format}", headers=admin).status_code == 200
    data = (
        b"code,name,parent_code,sort_order,schema_version,attribute_schema\nNEW,New,ROOT,0,1,{}\n"
    )
    payload = {"format": "csv", "content_b64": base64.b64encode(data).decode()}
    preview = client.post(f"{PATH}/imports/preview", headers=admin, json=payload)
    assert preview.status_code == 200, preview.text
    assert preview.json()["creates"] == 1 and not preview.json()["errors"]
    assert client.get(PATH, headers=admin).json()["total"] == 2
    token = preview.json()["preview_token"]
    commit_data = {**payload, "preview_token": token}
    key = str(uuid4())
    success = write(client, admin, "POST", f"{PATH}/imports/commit", commit_data, key)
    assert success.status_code == 200, success.text
    assert (
        write(client, admin, "POST", f"{PATH}/imports/commit", commit_data, key).headers[
            "Idempotency-Replayed"
        ]
        == "true"
    )
    assert client.get(PATH, headers=admin).json()["total"] == 3
    assert client.get(f"{PATH}/{root}", headers=identities["foreign"][1]).status_code == 404


def test_safe_subset_and_inheritance():
    parent = schema("model", {"type": "string", "minLength": 3, "pattern": "^[A-Z]{3}$"})
    local = schema("ports", {"type": "array", "items": {"type": "integer", "minimum": 1}})
    merged = effective_schema(parent, local)
    assert set(merged["required"]) == {"model", "ports"}
    assert not validate_attributes(merged, {"model": "ABC", "ports": [2]})
    assert validate_attributes(merged, {"model": "AA", "ports": [0]})
    assert compatibility(parent, {}) == "BREAKING"
    assert compatibility(parent, merged) == "REQUIRES_DATA_REVALIDATION"
    assert compatibility(parent, {**parent, "title": "Renamed"}) == "BACKWARD_COMPATIBLE"
    for value in (
        {"type": "object", "$ref": "https://example.invalid/schema"},
        schema("model", {"type": "string", "pattern": "(a+)+$"}),
        schema("model", {"type": "array", "items": {"type": "array"}}),
        {"type": "object", "properties": {f"key{i}": {"type": "string"} for i in range(65)}},
    ):
        with pytest.raises(ValueError):
            validate_schema(value)


def test_concurrent_create_move_and_schema_update(users):  # noqa: F811
    client, identities, _ = users
    headers = identities["admin"][1]

    def race(method, path, inputs):
        barrier = Barrier(2)

        def send(payload):
            barrier.wait(timeout=10)
            return write(client, headers, method, path, payload)

        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(send, inputs))

    roots = race("POST", PATH, [{"code": "ＲＡＣＥ", "name": "一"}, {"code": "race", "name": "二"}])
    assert sorted(response.status_code for response in roots) == [201, 409]
    assert (
        next(response for response in roots if response.status_code == 409).json()["code"]
        == "PRODUCT_CATEGORY_CODE_CONFLICT"
    )
    root = next(response for response in roots if response.status_code == 201).json()["resource_id"]
    child = write(client, headers, "POST", PATH, {"code": "CHILD", "name": "子类"}).json()[
        "resource_id"
    ]
    moves = []
    for parent in (root, None):
        payload = {"version_no": 1, "parent_id": parent}
        url = f"{PATH}/{child}"
        preview = client.post(
            f"{url}/impact-preview", headers=headers, json=payload | {"action": "move"}
        )
        assert preview.status_code == 200, preview.text
        review = write(
            client,
            headers,
            "POST",
            f"{url}/move-review",
            payload
            | {
                "fingerprint": preview.json()["fingerprint"],
                "reason": "category_move_review",
            },
        )
        assert review.status_code == 201, review.text
        moves.append(payload | {"review_id": review.json()["resource_id"]})
    moved = race("POST", f"{PATH}/{child}/move", moves)
    assert sorted(response.status_code for response in moved) == [200, 409]
    edits = []
    for proposed in (schema("term", {"type": "integer"}), schema("range", {"type": "string"})):
        payload = {"version_no": 1, "attribute_schema": proposed}
        preview = client.post(
            f"{PATH}/{root}/impact-preview",
            headers=headers,
            json=payload | {"action": "schema"},
        )
        assert preview.status_code == 200, preview.text
        edits.append(payload | {"impact_fingerprint": preview.json()["fingerprint"]})
    response = race("PATCH", f"{PATH}/{root}", edits)
    assert sorted(item.status_code for item in response) == [200, 409]
    assert client.get(f"{PATH}/{root}", headers=headers).json()["schema_version"] == 2
    with session_factory()() as db:
        event = db.scalars(
            select(AuditLog).where(
                AuditLog.entity_id == UUID(root),
                AuditLog.action == "product_category.schema_updated",
            )
        ).one()
        assert event.details["schema_version_before"] == 1
        assert event.details["schema_version_after"] == 2
        assert event.details["schema_added"] in (["term"], ["range"])
        assert event.details["schema_compatibility"] == "REQUIRES_DATA_REVALIDATION"


def test_xlsx_preview_errors_and_commit(users):  # noqa: F811
    client, identities, _ = users
    headers = identities["admin"][1]
    template = client.get(f"{PATH}/imports/template/xlsx", headers=headers)
    book = load_workbook(BytesIO(template.content))
    sheet = book.active
    assert sheet is not None
    sheet.append(
        [
            "SERVICE",
            "服务",
            None,
            0,
            1,
            '{"type":"object","properties":{"region":{"type":"string"}}}',
        ]
    )

    def verify_preview():
        buffer = BytesIO()
        book.save(buffer)
        data = {"format": "xlsx", "content_b64": base64.b64encode(buffer.getvalue()).decode()}
        preview = client.post(f"{PATH}/imports/preview", headers=headers, json=data)
        assert preview.status_code == 200, preview.text
        return data, preview.json()

    sheet.append(["CHILD", "无效子类", "MISSING", 0, 1, "{}"])
    _, rejected = verify_preview()
    assert not rejected["preview_token"]
    assert rejected["errors"][0]["row"] == 3 and rejected["errors"][0]["field"] == "parent_code"
    sheet.delete_rows(3)
    data, report = verify_preview()
    book.close()
    result = write(
        client,
        headers,
        "POST",
        f"{PATH}/imports/commit",
        {
            **data,
            "preview_token": report["preview_token"],
        },
    )
    assert result.status_code == 200, result.text
    assert client.get(PATH, headers=headers).json()["items"][0]["code"] == "SERVICE"


def test_category_impact_preview_preserves_tree_and_unknown_facts(users):  # noqa: F811
    client, identities, _ = users
    admin = identities["admin"][1]
    created = write(client, admin, "POST", PATH, {"code": "T021-ROOT", "name": "T021合成分类"})
    assert created.status_code == 201, created.text
    url = f"{PATH}/{created.json()['resource_id']}"
    baseline = client.get(url, headers=admin).json()
    result = client.post(
        f"{url}/impact-preview",
        headers=admin,
        json={
            "action": "move",
            "parent_id": None,
            "version_no": baseline["version_no"],
        },
    )
    assert result.status_code == 200, result.text
    data = result.json()
    assert data["affected_category_count"] == 1
    assert data["affected_sku_count"] == 0
    assert data["historical_facts"] == "UNKNOWN"
    assert data["inventory_quantity"] == "UNKNOWN"
    assert data["sales_history"] == "UNKNOWN" and data["purchase_history"] == "UNKNOWN"
    assert client.get(url, headers=admin).json() == baseline


def test_root_category_cannot_exactly_match_brand(users):  # noqa: F811
    from yihe_api.products.models import ProductBrand

    client, identities, company = users
    headers = identities["admin"][1]
    actor = uuid4()
    with session_factory().begin() as db:
        db.add(
            ProductBrand(
                company_id=company,
                code="T021-BRAND",
                name="Synthetic Brand",
                created_by=actor,
                updated_by=actor,
            )
        )
    blocked = write(
        client,
        headers,
        "POST",
        PATH,
        {
            "code": "T021-BLOCKED",
            "name": "  Ｓｙｎｔｈｅｔｉｃ Ｂｒａｎｄ ",
        },
    )
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "PRODUCT_CATEGORY_BRAND_NAME"
    combined = write(
        client,
        headers,
        "POST",
        PATH,
        {
            "code": "T021-COMBINED",
            "name": "Synthetic Brand Compatible Accessories",
        },
    )
    assert combined.status_code == 201, combined.text
    child = write(
        client,
        headers,
        "POST",
        PATH,
        {
            "code": "T021-CHILD",
            "name": "Synthetic Brand",
            "parent_id": combined.json()["resource_id"],
        },
    )
    assert child.status_code == 201, child.text
