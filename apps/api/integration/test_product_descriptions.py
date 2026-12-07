"""Verify template lifecycle, deterministic preview and permanent database snapshots."""

from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from test_authorization import auth_env as auth_env
from test_products import ROOT, create, model
from test_products import catalog as catalog
from test_suppliers import write
from yihe_api.audit.models import AuditLog
from yihe_api.auth.router import session_factory

PATH = "/api/v1/product-descriptions"


def test_description_template_lifecycle(catalog):  # noqa: F811
    client, maker, reviewer = catalog
    base, category, _ = model(catalog, "quantity")
    sku = create(
        client,
        maker,
        ROOT + "/skus",
        {**base, "approved_name_en": "Synthetic model", "manufacturer_part_no": "SYN-PART-22"},
    )
    path = f"{PATH}/categories/{category}/templates"
    payload = {
        "variants": {
            "short_zh": [{"text": "{model}"}, {"text": "{attr.capacity}"}],
            "short_en": [{"text": "{model_en}"}, {"text": "{attr.capacity}"}],
            "detailed_zh": [{"text": "型号 {model}"}, {"text": "料号 {mpn}"}],
            "detailed_en": [{"text": "Model {model_en}"}, {"text": "MPN {mpn}"}],
        }
    }
    template = create(client, maker, path, payload)
    template_path = f"{PATH}/templates/{template}"
    publish = template_path + "/publish"
    preview = f"{PATH}/skus/{sku}/preview"
    assert client.get(preview, headers=maker).status_code == 404
    assert client.get(preview, headers=maker, params={"template_id": template}).status_code == 200
    assert client.get(path, headers=reviewer).json()[0]["published_at"] is None
    assert write(client, maker, "POST", publish, {"version_no": 1}).status_code == 403
    assert (
        write(
            client,
            maker,
            "PATCH",
            template_path,
            {
                **payload,
                "version_no": 1,
            },
        ).status_code
        == 200
    )
    assert write(client, reviewer, "POST", publish, {"version_no": 1}).status_code == 409
    assert write(client, reviewer, "POST", publish, {"version_no": 2}).status_code == 200
    assert (
        write(
            client,
            maker,
            "PATCH",
            template_path,
            {
                **payload,
                "version_no": 3,
            },
        ).status_code
        == 409
    )
    result = client.get(preview, headers=maker, params={"variant": "detailed_en"})
    assert result.status_code == 200, result.text
    assert result.json()["description"] == "Model Synthetic model, MPN SYN-PART-22"
    assert result.json()["manufacturer_part_no"] == "SYN-PART-22"
    assert result.json()["complete"] is True
    assert (
        client.get(preview, headers=maker, params={"variant": "detailed_en"}).json()
        == result.json()
    )

    capture = f"{PATH}/skus/{sku}/snapshots"
    key = str(uuid4())
    capture_payload = {"version_no": 1, "variant": "detailed_en"}
    receipt = write(client, maker, "POST", capture, capture_payload, key)
    assert receipt.status_code == 201, receipt.text
    assert write(client, maker, "POST", capture, capture_payload, key).json() == receipt.json()
    snapshot = receipt.json()["resource_id"]
    snapshot_url = f"{PATH}/snapshots/{snapshot}"
    frozen = client.get(snapshot_url, headers=maker).json()
    assert frozen["description"] == result.json()["description"]
    assert frozen["input_sha256"] == result.json()["input_sha256"]
    assert frozen["manufacturer_part_no"] == "SYN-PART-22"
    update = write(
        client,
        maker,
        "PATCH",
        f"{ROOT}/skus/{sku}",
        {
            "version_no": 1,
            "spec_name": "新规格",
            "approved_name_cn": "新名称",
            "approved_name_en": "Updated model",
            "attributes": {"capacity": 4},
        },
    )
    assert update.status_code == 200, update.text
    next_template = create(
        client,
        maker,
        path,
        {
            **payload,
            "variants": {
                **payload["variants"],
                "detailed_en": [{"text": "Updated {model_en}"}],
            },
        },
    )
    assert (
        write(
            client, reviewer, "POST", f"{PATH}/templates/{next_template}/publish", {"version_no": 1}
        ).status_code
        == 200
    )
    assert (
        client.get(preview, headers=maker, params={"variant": "detailed_en"}).json()["description"]
        == "Updated Updated model"
    )
    assert client.get(snapshot_url, headers=maker).json() == frozen
    with session_factory().begin() as db:
        logs = db.scalars(
            select(AuditLog).where(
                AuditLog.action == "product_description_snapshot.captured",
                AuditLog.entity_id == UUID(snapshot),
            )
        ).all()
        assert len(logs) == 1
    for statement, identifier in (
        (
            "UPDATE product_description_snapshot SET description = 'changed' WHERE id = :id",
            snapshot,
        ),
        ("DELETE FROM product_description_snapshot WHERE id = :id", snapshot),
        ("UPDATE product_description_template SET revision = 5 WHERE id = :id", template),
        ("DELETE FROM product_description_template WHERE id = :id", next_template),
    ):
        with pytest.raises(IntegrityError, match="Published descriptions are immutable"):
            with session_factory().begin() as db:
                db.execute(text(statement), {"id": identifier})
