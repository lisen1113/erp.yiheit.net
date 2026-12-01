"""Company profile permissions and transaction behavior on PostgreSQL."""

import base64
from datetime import date
from secrets import token_bytes
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_authorization import ORIGIN, create_company, create_user, grant
from test_authorization import auth_env as auth_env
from test_suppliers import write
from yihe_api.auth.router import session_factory
from yihe_api.bank_accounts.models import CompanyBankAccount
from yihe_api.bank_accounts.security import protect_number
from yihe_api.db.models import Company
from yihe_api.main import app
from yihe_api.rbac.bootstrap import seed_roles
from yihe_api.rbac.models import Permission, Role, RolePermission, UserRole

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


def test_auditor_business_receipt_and_read_only(profile_env, monkeypatch):
    client, maker, _, outsider = profile_env
    company = UUID(client.get(PATH, headers=maker).json()["id"])
    actor = uuid4()
    bank_id = uuid4()
    for suffix in ("ENCRYPTION_KEY_V1", "FINGERPRINT_KEY"):
        monkeypatch.setenv(f"ERP_BANK_ACCOUNT_{suffix}", base64.b64encode(token_bytes(32)).decode())
    number = protect_number("TEST-ACCOUNT-1234", company, bank_id)
    with session_factory().begin() as db:
        auditor, _, audit_headers = create_user(db, company, verified=False)
        role = seed_roles(db, company, auditor.id)["AUDITOR"]
        role_codes = set(
            db.scalars(
                select(Role.code)
                .join(RolePermission, RolePermission.role_id == Role.id)
                .join(Permission, Permission.id == RolePermission.permission_id)
                .where(
                    Role.company_id == company,
                    Role.is_system,
                    Permission.code == "company.profile.view",
                )
            )
        )
        assert role_codes == {"AUDITOR", "SYSTEM_ADMIN", "MANAGEMENT", "FINANCE"}
        db.add(
            UserRole(
                company_id=company, user_id=auditor.id, role_id=role.id, assigned_by=auditor.id
            )
        )
        profile = db.get_one(Company, company)
        profile.legal_name_cn = "合成测试公司"
        profile.tax_no = "SYNTHETIC-T019"
        profile.registered_address_cn = "合成注册地址"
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
                account_no_encrypted=number.encrypted,
                account_no_fingerprint=number.fingerprint,
                account_no_last4="1234",
                encryption_key_version="v1",
                opening_balance_date=date(2026, 1, 1),
                is_active=True,
                is_default_receipt=True,
            )
        )
    result = client.get(PATH, headers=audit_headers)
    assert result.status_code == 200, result.text
    assert "no-store" in result.headers["cache-control"]
    row = result.json()
    assert row["legal_name_cn"] == "合成测试公司"
    assert row["tax_no"] == "SYNTHETIC-T019"
    assert row["registered_address_cn"] == "合成注册地址"
    version = {"version_no": row["version_no"]}
    bank_path = f"/api/v1/company-bank-accounts/{bank_id}"
    assert client.get(f"{bank_path}/full-account-number", headers=audit_headers).status_code == 403
    for method, url, body in (
        ("PATCH", PATH, version | {"telephone": "123"}),
        (
            "PUT",
            f"{PATH}/change-requests",
            version | {"changes": {"tax_no": "OTHER"}, "reason": "Synthetic"},
        ),
        ("POST", f"{PATH}/change-requests/{uuid4()}/approve", version),
        ("PATCH", bank_path, version),
        (
            "POST",
            f"{bank_path}/request-opening-balance",
            version
            | {
                "amount": "1.00",
                "as_of_date": "2026-01-01",
                "reason": "Synthetic",
            },
        ),
    ):
        assert write(client, audit_headers, method, url, body).status_code == 403
    assert row["default_bank_account_id"] == str(bank_id)
    assert row["default_receipt"] == {
        "account_name": "Synthetic receipt account",
        "bank_name": "Synthetic bank",
        "bank_branch": None,
        "account_no": "TEST-ACCOUNT-1234",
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
