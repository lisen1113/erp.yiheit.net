"""Company profile permissions and transaction behavior on PostgreSQL."""

from datetime import date
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from test_authorization import ORIGIN, create_company, create_user, grant
from test_authorization import auth_env as auth_env
from test_suppliers import write
from yihe_api.auth.router import session_factory
from yihe_api.bank_accounts.models import CompanyBankAccount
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


def test_default_receipt_is_masked_and_derived(profile_env):
    client, maker, _, outsider = profile_env
    company = UUID(client.get(PATH, headers=maker).json()["id"])
    actor = uuid4()
    bank_id = uuid4()
    with session_factory().begin() as db:
        db.add(
            CompanyBankAccount(
                id=bank_id,
                company_id=company,
                created_by=actor,
                updated_by=actor,
                account_code="T019-BANK",
                account_name="Synthetic receipt account",
                bank_name="Synthetic bank",
                account_type="GENERAL",
                account_no_encrypted=b"fixture",
                account_no_fingerprint="a" * 64,
                account_no_last4="1234",
                encryption_key_version="v1",
                opening_balance_date=date(2026, 1, 1),
                is_active=True,
                is_default_receipt=True,
            )
        )
    row = client.get(PATH, headers=maker).json()
    assert row["default_bank_account_id"] == str(bank_id)
    assert row["default_receipt"] == {
        "id": str(bank_id),
        "account_name": "Synthetic receipt account",
        "bank_name": "Synthetic bank",
        "masked_account_no": "****1234",
    }
    assert client.get(PATH, headers=outsider).json()["default_receipt"] is None
    assert (
        write(
            client,
            maker,
            "PATCH",
            PATH,
            {
                "version_no": row["version_no"],
                "default_bank_account_id": str(bank_id),
            },
        ).status_code
        == 422
    )
    with session_factory().begin() as db:
        db.get_one(CompanyBankAccount, bank_id).is_default_receipt = False
    assert client.get(PATH, headers=maker).json()["default_receipt"] is None
