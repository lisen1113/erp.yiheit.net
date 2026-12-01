"""Company profile permissions and transaction behavior on PostgreSQL."""

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_authorization import ORIGIN, create_company, create_user, grant
from test_authorization import auth_env as auth_env
from test_suppliers import write
from yihe_api.auth.router import session_factory
from yihe_api.main import app

PATH = "/api/v1/company-profile"


@pytest.fixture
def profile_env(auth_env):  # noqa: F811
    with session_factory().begin() as db:
        company = create_company(db)
        maker, _, maker_headers = create_user(db, company, verified=True)
        checker, _, checker_headers = create_user(db, company, verified=True)
        viewer, _, viewer_headers = create_user(db, create_company(db), verified=True)
        for user in (maker, checker, viewer):
            grant(db, user, "company.profile.view", "company")
        grant(db, maker, "company.profile.edit", "company")
        for user in (maker, checker):
            grant(db, user, "company.profile.approve", "company")
    with TestClient(app, base_url=ORIGIN) as client:
        yield client, maker_headers, checker_headers, viewer_headers


def test_company_profile_approval_and_isolation(profile_env):
    client, maker, checker, viewer = profile_env
    row = client.get(PATH, headers=maker).json()
    assert row["default_receipt"] is None
    assert write(client, maker, "PATCH", PATH, {"version_no": 1, "tax_no": "X"}).status_code == 422
    assert (
        write(
            client, maker, "PATCH", PATH, {"version_no": 1, "website": "javascript:alert(1)"}
        ).status_code
        == 422
    )
    values = {
        "version_no": row["version_no"],
        "changes": {"tax_no": " ｔｅｓｔ ００１ "},
        "reason": "Synthetic tax update",
    }
    key = str(uuid4())
    response = write(client, maker, "PUT", f"{PATH}/change-requests", values, key=key)
    assert response.status_code == 201, response.text
    assert (
        write(client, maker, "PUT", f"{PATH}/change-requests", values, key=key).json()
        == response.json()
    )
    request = f"{PATH}/change-requests/{response.json()['resource_id']}"
    assert client.get(request, headers=viewer).status_code == 404
    assert write(client, maker, "POST", f"{request}/approve", {"version_no": 1}).status_code == 403
    approved = write(client, checker, "POST", f"{request}/approve", {"version_no": 1})
    assert approved.status_code == 200, approved.text
    assert client.get(request, headers=maker).json()["status"] == "APPLIED"
    assert client.get(PATH, headers=maker).json()["tax_no"] == "TEST001"


def test_company_profile_stale_after_patch(profile_env):
    client, maker, checker, _ = profile_env
    values = {
        "version_no": 1,
        "changes": {"legal_name_cn": "Synthetic company"},
        "reason": "Synthetic change",
    }
    response = write(client, maker, "PUT", f"{PATH}/change-requests", values)
    assert response.status_code == 201, response.text
    request = f"{PATH}/change-requests/{response.json()['resource_id']}"
    patched = write(
        client,
        maker,
        "PATCH",
        PATH,
        {"version_no": 1, "telephone": "001 0123", "website": "HTTPS://EXAMPLE.INVALID/test"},
    )
    assert patched.status_code == 200, patched.text
    assert client.get(request, headers=maker).json()["status"] == "STALE"
    approval = write(client, checker, "POST", f"{request}/approve", {"version_no": 1})
    assert approval.status_code == 409 and approval.json()["code"] == "COMPANY_PROFILE_CHANGE_STALE"
    row = client.get(PATH, headers=maker).json()
    assert row["telephone"] == "001 0123" and row["website"] == "https://example.invalid/test"
