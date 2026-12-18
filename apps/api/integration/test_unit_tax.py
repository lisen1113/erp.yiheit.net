"""T029 real PostgreSQL integration and isolation tests."""

from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

from test_products import ROOT, batch_action, create, model, product_file, upload
from test_products import auth_env as auth_env
from test_products import catalog as catalog
from test_suppliers import write
from yihe_api.products.rates import today

R = ROOT + "/tax-versions"


def rate(context, code="ZERO", value="0", **extra):
    client, maker, _ = context
    return create(
        client,
        maker,
        R,
        {
            "code": code,
            "name": "Synthetic",
            "rate": value,
            "starts": str(today()),
            "reason": "test",
            **extra,
        },
    )


def act(client, user, id, version=1, action="approve", **extra):
    return write(
        client,
        user,
        "POST",
        f"{R}/{id}/decision",
        dict(action=action, version_no=version, reason="test", **extra),
    )


def test_tax_approval_and_zero(catalog):  # noqa: F811
    client, maker, reviewer = catalog
    base, _, _ = model(catalog, "quantity")
    one = rate(catalog)
    assert act(client, maker, one).status_code == 403
    assert (
        write(client, maker, "POST", ROOT + "/skus", {**base, "default_tax_rate": "0"}).status_code
        == 422
    )
    assert act(client, reviewer, one).status_code == 200
    sku = create(client, maker, ROOT + "/skus", {**base, "default_tax_rate": "0"})
    two = rate(catalog, "EXEMPT")
    assert act(client, reviewer, two).status_code == 200
    payload = {**base, "sku_no": "SECOND", "default_tax_rate": "0"}
    assert write(client, maker, "POST", ROOT + "/skus", payload).status_code == 422
    create(client, maker, ROOT + "/skus", {**payload, "tax_code": "EXEMPT"})
    assert act(client, maker, one, 2, "request_disable").status_code == 200
    assert act(client, reviewer, one, 3).status_code == 200
    original = next(x for x in client.get(ROOT + "/skus", headers=maker).json() if x["id"] == sku)
    assert original["tax_version_id"] == one and original["default_tax_rate"] == "0.0000"
    assert any(
        x["state"] == "EXPIRED" for x in client.get(ROOT + "/tax-impact", headers=maker).json()
    )


def test_tax_concurrency(catalog):  # noqa: F811
    client, _, reviewer = catalog
    ids = [rate(catalog, "ｚｅｒｏ"), rate(catalog)]
    barrier = Barrier(2)

    def approve(i):
        barrier.wait(timeout=15)
        return act(client, reviewer, i).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(approve, ids)) == [200, 409]


def test_tax_dates_and_overlap(catalog):  # noqa: F811
    client, maker, reviewer = catalog
    first = rate(catalog)
    assert act(client, reviewer, first).status_code == 200
    end = today() + timedelta(days=5)
    assert act(client, maker, first, 2, "request_close", ends=str(end)).status_code == 200
    assert act(client, reviewer, first, 3).status_code == 200
    assert act(client, reviewer, rate(catalog, starts=str(end))).status_code == 409
    assert (
        act(client, reviewer, rate(catalog, starts=str(end + timedelta(days=1)))).status_code == 200
    )
    assert act(client, reviewer, first, 3).status_code == 409


def test_unit_reference_and_replay(catalog):  # noqa: F811
    client, maker, reviewer = catalog
    _, _, defaults = model(catalog, "quantity")
    body = dict(active=False, reason="test", version_no=1)
    url = ROOT + "/units/" + defaults["unit_id"] + "/status"
    assert write(client, maker, "POST", url, body).status_code == 409
    assert write(client, reviewer, "POST", url, body).status_code == 403
    second = create(client, maker, ROOT + "/units", {"name": "件", "code": "BOX"})
    assert all(x["similar"] for x in client.get(ROOT + "/unit-impact", headers=maker).json())
    key = str(uuid4())
    for _ in range(2):
        assert (
            write(
                client, maker, "POST", ROOT + "/units/" + second + "/status", body, key
            ).status_code
            == 200
        )
    assert (
        write(
            client, maker, "POST", ROOT + "/units", {"name": "箱", "code": " ｂｏｘ "}
        ).status_code
        == 409
    )


def test_directory_import(catalog):  # noqa: F811
    client, maker, _ = catalog
    for kind, lines in [("units", "U1,One\nU2,Two"), ("taxes", f"TAX,Synthetic,0,{today()},,test")]:
        url = ROOT + "/directories/" + kind
        header = client.get(url + "/template", headers=maker).content
        for bad in [True, False]:
            raw = header + lines.encode() + (b"\nbad" if bad else b"")
            file = {"format": "csv", "content_b64": b64encode(raw).decode()}
            report = client.post(url + "/preview", json=file, headers=maker).json()
            body = dict(version_no=1, file=file, preview_hash=report["preview_hash"])
            response = write(client, maker, "POST", url + "/commit", body)
            if bad:
                assert report["errors"][-1]["row"] == lines.count("\n") + 3
                assert response.status_code == 409
            else:
                assert response.status_code == 200, response.text
    assert any(v["status"] == "DRAFT" for v in client.get(R, headers=maker).json())


def test_stale_rate_import(catalog):  # noqa: F811
    client, maker, reviewer = catalog
    model(catalog, "quantity")
    batch = upload(client, maker, product_file())["batch_id"]
    assert batch_action(client, maker, batch, "submit", 1).status_code == 200
    assert batch_action(client, reviewer, batch, "approve", 2).status_code == 200
    v = next(v for v in client.get(R, headers=maker).json() if v["code"] == "TEST0.10")
    assert act(client, maker, v["id"], 1, "request_disable").status_code == 200
    assert act(client, reviewer, v["id"], 2).status_code == 200
    assert batch_action(client, maker, batch, "commit", 3).status_code == 409
    assert not client.get(ROOT + "/skus", headers=maker).json()
