"""Bank key rotation, snapshot integrity and retirement."""

import base64
from datetime import date
from secrets import token_bytes
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from test_authorization import ORIGIN, create_company, create_user, grant
from test_authorization import auth_env as auth_env
from yihe_api.audit.models import SecurityEvent
from yihe_api.auth.router import session_factory
from yihe_api.bank_accounts.models import BankAccountSnapshot, CompanyBankAccount
from yihe_api.bank_accounts.rotation import assert_key_version_can_retire, reencrypt_bank_accounts
from yihe_api.bank_accounts.security import protect_number, reveal_number
from yihe_api.bank_accounts.snapshots import (
    capture_bank_account_snapshot,
    render_bank_account_snapshot,
)
from yihe_api.errors import ApiError
from yihe_api.main import app


@pytest.fixture
def key_versions(monkeypatch):
    for version in (1, 2):
        generated = base64.b64encode(token_bytes(32)).decode()
        monkeypatch.setenv(f"ERP_BANK_ACCOUNT_ENCRYPTION_KEY_V{version}", generated)
    fingerprint_material = base64.b64encode(token_bytes(32)).decode()
    monkeypatch.setenv("ERP_BANK_ACCOUNT_FINGERPRINT_KEY", fingerprint_material)
    monkeypatch.setenv("ERP_BANK_ACCOUNT_ACTIVE_KEY_VERSION", "v1")
    return monkeypatch


def test_active_key_and_unknown_version(key_versions):
    company, id = uuid4(), uuid4()
    one = protect_number("TEST-0001", company, id)
    key_versions.setenv("ERP_BANK_ACCOUNT_ACTIVE_KEY_VERSION", "v2")
    two = protect_number("TEST-0001", company, id)
    assert (one.key_version, two.key_version) == ("v1", "v2")
    assert one.fingerprint == two.fingerprint
    for value in (one, two):
        assert reveal_number(value.encrypted, company, id, value.key_version) == "TEST-0001"
    with pytest.raises(RuntimeError):
        reveal_number(one.encrypted, company, id, "v99")


def test_rotation_snapshot_and_retirement(auth_env, key_versions):  # noqa: F811
    for version in ("V101", "V102"):
        key_versions.setenv(
            f"ERP_BANK_ACCOUNT_ENCRYPTION_KEY_{version}", base64.b64encode(token_bytes(32)).decode()
        )
    key_versions.setenv("ERP_BANK_ACCOUNT_ACTIVE_KEY_VERSION", "v101")
    id, actor = uuid4(), uuid4()
    with session_factory().begin() as db:
        company = create_company(db)
        outsider = create_company(db)
        number = protect_number("TEST-0001", company, id)
        row = CompanyBankAccount(
            id=id,
            company_id=company,
            created_by=actor,
            updated_by=actor,
            account_name="Synthetic account",
            account_code="T020",
            bank_name="Synthetic bank",
            account_type="GENERAL",
            account_no_encrypted=number.encrypted,
            account_no_last4=number.last4,
            account_no_fingerprint=number.fingerprint,
            encryption_key_version=number.key_version,
            is_active=True,
            opening_balance_date=date(2026, 1, 1),
        )
        db.add(row)
        db.flush()
        snapshot = capture_bank_account_snapshot(db, company, id)
        snapshot_id = snapshot.id
        assert snapshot.account_no_encrypted != number.encrypted
        with pytest.raises(ApiError):
            render_bank_account_snapshot(db, outsider, snapshot_id)
        row.account_name = "Updated account"
        row.is_active = False
        db.flush()
        with pytest.raises(ApiError):
            capture_bank_account_snapshot(db, company, id)
        assert (
            render_bank_account_snapshot(db, company, snapshot_id).account_name
            == "Synthetic account"
        )
    key_versions.setenv("ERP_BANK_ACCOUNT_ACTIVE_KEY_VERSION", "v102")
    with session_factory().begin() as db:
        first = reencrypt_bank_accounts(db, company, "v101", "v102", limit=1)
        assert first.accounts == (id,) and not first.snapshots
        with pytest.raises(ValueError):
            assert_key_version_can_retire(db, "v101")
        second = reencrypt_bank_accounts(db, company, "v101", "v102", limit=1)
        assert second.snapshots == (snapshot_id,)
        assert_key_version_can_retire(db, "v101")
        assert not reencrypt_bank_accounts(db, company, "v101", "v102").accounts
        row = db.get_one(CompanyBankAccount, id)
        assert (
            row.account_no_fingerprint == number.fingerprint
            and row.account_no_last4 == number.last4
        )
        assert render_bank_account_snapshot(db, company, snapshot_id).account_no == "TEST-0001"
        with pytest.raises(IntegrityError), db.begin_nested():
            db.execute(
                update(BankAccountSnapshot)
                .where(BankAccountSnapshot.id == snapshot_id)
                .values(account_name="Altered history")
            )
        with pytest.raises(IntegrityError), db.begin_nested():
            db.execute(delete(BankAccountSnapshot).where(BankAccountSnapshot.id == snapshot_id))


def test_rotation_permissions_and_distinct_management_views(auth_env, key_versions):  # noqa: F811
    with session_factory().begin() as db:
        company = create_company(db)
        actor, _, headers = create_user(db, company, verified=True)
        unverified, _, no_mfa = create_user(db, company)
        _, _, denied = create_user(db, company, verified=True)
        for user in (actor, unverified):
            grant(db, user, "bank_account.key_rotation.execute", "company")
        grant(db, actor, "bank_account.view_full", "company")
        grant(db, actor, "company.profile.view", "company")
        accounts = []
        for index in range(5):
            id = uuid4()
            accounts.append(id)
            number = protect_number(f"SYNTHETIC-{index:04}", company, id)
            db.add(
                CompanyBankAccount(
                    id=id,
                    company_id=company,
                    created_by=actor.id,
                    updated_by=actor.id,
                    account_name="Synthetic account",
                    account_code=f"T020-{index}",
                    bank_name="Synthetic bank",
                    account_type="GENERAL",
                    account_no_encrypted=number.encrypted,
                    account_no_last4=number.last4,
                    account_no_fingerprint=number.fingerprint,
                    encryption_key_version=number.key_version,
                    is_active=True,
                    is_default_receipt=index == 0,
                    opening_balance_date=date(2026, 1, 1),
                )
            )
    rotation = "/api/v1/bank-account-security/rotation"
    key_versions.setenv("ERP_BANK_ACCOUNT_ACTIVE_KEY_VERSION", "v2")
    with TestClient(app, base_url=ORIGIN) as client:
        for auth in (denied, no_mfa):
            assert (
                client.post(rotation, headers=auth, json={"from_version": "v1"}).status_code == 403
            )
        success = client.post(rotation, headers=headers, json={"from_version": "v1", "limit": 2})
        assert success.status_code == 200, success.text
        assert len(success.json()["account_ids"]) == 2 and success.json()["remaining"] == 3
        with session_factory().begin() as db:
            pending = list(
                db.scalars(
                    select(CompanyBankAccount)
                    .where(
                        CompanyBankAccount.company_id == company,
                        CompanyBankAccount.encryption_key_version == "v1",
                    )
                    .order_by(CompanyBankAccount.id)
                )
            )
            bad_id = pending[-1].id
            original = pending[-1].account_no_encrypted
            pending[-1].account_no_encrypted = b"invalid test ciphertext"
        failed = client.post(rotation, headers=headers, json={"from_version": "v1", "limit": 3})
        assert failed.status_code == 200, failed.text
        assert failed.json()["error_code"] == "BANK_KEY_ROTATION_BATCH_FAILED"
        assert failed.json()["remaining"] == 3 and failed.json()["account_ids"] == []
        with session_factory().begin() as db:
            db.get_one(CompanyBankAccount, bad_id).account_no_encrypted = original
        retried = client.post(rotation, headers=headers, json={"from_version": "v1", "limit": 3})
        assert retried.status_code == 200, retried.text
        assert len(retried.json()["account_ids"]) == 3 and retried.json()["remaining"] == 0
        for _ in range(2):
            assert client.get("/api/v1/company-profile", headers=headers).status_code == 200
        for index, id in enumerate(accounts):
            response = client.get(
                f"/api/v1/company-bank-accounts/{id}/full-account-number", headers=headers
            )
            assert response.status_code == 200, response.text
            with session_factory().begin() as db:
                event = db.scalar(
                    select(SecurityEvent).where(
                        SecurityEvent.company_id == company,
                        SecurityEvent.event_type == "BANK_ACCOUNT_BULK_FULL_VIEW",
                    )
                )
                assert bool(event) is (index == 4)
