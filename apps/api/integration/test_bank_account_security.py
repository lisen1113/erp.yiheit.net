"""Bank key rotation, snapshot integrity and retirement."""

import base64
from datetime import date
from secrets import token_bytes
from uuid import uuid4

import pytest
from sqlalchemy import delete, update
from sqlalchemy.exc import IntegrityError
from test_authorization import auth_env as auth_env
from test_authorization import create_company
from yihe_api.auth.router import session_factory
from yihe_api.bank_accounts.models import BankAccountSnapshot, CompanyBankAccount
from yihe_api.bank_accounts.rotation import assert_key_version_can_retire, reencrypt_bank_accounts
from yihe_api.bank_accounts.security import protect_number, reveal_number
from yihe_api.bank_accounts.snapshots import (
    capture_bank_account_snapshot,
    render_bank_account_snapshot,
)
from yihe_api.errors import ApiError


@pytest.fixture
def key_versions(monkeypatch):
    for name in ("ENCRYPTION_KEY_V1", "ENCRYPTION_KEY_V2", "FINGERPRINT_KEY"):
        monkeypatch.setenv(f"ERP_BANK_ACCOUNT_{name}", base64.b64encode(token_bytes(32)).decode())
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
    key_versions.setenv("ERP_BANK_ACCOUNT_ACTIVE_KEY_VERSION", "v2")
    with session_factory().begin() as db:
        first = reencrypt_bank_accounts(db, company, "v1", "v2", limit=1)
        assert first.accounts == (id,) and not first.snapshots
        with pytest.raises(ValueError):
            assert_key_version_can_retire(db, "v1")
        second = reencrypt_bank_accounts(db, company, "v1", "v2", limit=1)
        assert second.snapshots == (snapshot_id,)
        assert_key_version_can_retire(db, "v1")
        assert not reencrypt_bank_accounts(db, company, "v1", "v2").accounts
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
