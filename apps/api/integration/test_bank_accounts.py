"""Company bank account cryptography and controlled actions."""

import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from secrets import token_bytes
from uuid import UUID, uuid4

import pytest
from cryptography.exceptions import InvalidTag
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_authorization import ORIGIN, create_company, create_user, grant
from test_authorization import auth_env as auth_env
from test_suppliers import write
from yihe_api.audit.models import AuditLog
from yihe_api.auth.router import session_factory
from yihe_api.bank_accounts import service
from yihe_api.bank_accounts.models import CompanyBankAccount
from yihe_api.bank_accounts.security import protect_number, reveal_number
from yihe_api.idempotency.models import IdempotencyRecord
from yihe_api.main import app

PATH = "/api/v1/company-bank-accounts"
NUMBER = "TEST-ACCOUNT-0001"


@pytest.fixture
def keys(monkeypatch):
    for suffix in ("ENCRYPTION_KEY_V1", "FINGERPRINT_KEY"):
        monkeypatch.setenv(f"ERP_BANK_ACCOUNT_{suffix}", base64.b64encode(token_bytes(32)).decode())


@pytest.fixture
def bank_env(keys, auth_env):  # noqa: F811
    with session_factory().begin() as db:
        company = create_company(db)
        maker, _, maker_headers = create_user(db, company, verified=True)
        checker, _, checker_headers = create_user(db, company, verified=True)
        reader, _, reader_headers = create_user(db, company, verified=False)
        non_mfa, _, non_mfa_headers = create_user(db, company, verified=False)
        outsider, _, outsider_headers = create_user(db, create_company(db), verified=True)
        for user in (maker, checker):
            for suffix in (
                "create",
                "edit",
                "enable",
                "disable",
                "view_masked",
                "view_full",
                "default.set",
                "opening_balance.set",
                "change.request",
                "change.approve",
            ):
                grant(db, user, f"bank_account.{suffix}", "company")
        for user in (reader, non_mfa, outsider):
            grant(db, user, "bank_account.view_masked", "company")
        grant(db, non_mfa, "bank_account.view_full", "company")
        grant(db, outsider, "bank_account.create", "company")
    with TestClient(app, base_url=ORIGIN) as client:
        yield (
            client,
            company,
            maker_headers,
            checker_headers,
            reader_headers,
            non_mfa_headers,
            outsider_headers,
        )


def new(client, headers, code="A", number=NUMBER, **body):
    return write(
        client,
        headers,
        "POST",
        PATH,
        dict(
            account_code=code,
            account_name="Synthetic account",
            bank_name="Synthetic bank",
            bank_account_no=number,
            account_type="GENERAL",
            **body,
        ),
    )


def row_id(response):
    assert response.status_code == 201, response.text
    return response.json()["resource_id"]


def action(client, headers, id, route, version, **body):
    return write(client, headers, "POST", f"{PATH}/{id}/{route}", {"version_no": version, **body})


def test_crypto_normalization_and_context(keys, monkeypatch):
    company, id = uuid4(), uuid4()
    normalized = protect_number(" ００ 1 ", company, id)
    again = protect_number("001", company, id)
    assert normalized.fingerprint == again.fingerprint
    assert normalized.encrypted != again.encrypted
    assert normalized.key_version == "v1"
    assert reveal_number(again.encrypted, company, id, again.key_version) == "001"
    with pytest.raises(InvalidTag):
        reveal_number(again.encrypted, company, uuid4(), "v1")
    monkeypatch.setenv(
        "ERP_BANK_ACCOUNT_ENCRYPTION_KEY_V1", base64.b64encode(token_bytes(32)).decode()
    )
    with pytest.raises(InvalidTag):
        reveal_number(again.encrypted, company, id, "v1")
    with pytest.raises(RuntimeError):
        reveal_number(again.encrypted, company, id, "v2")


def test_masking_isolation_and_audited_reveal(bank_env, caplog):
    client, company, maker, _, reader, non_mfa, outsider = bank_env
    assert new(client, maker, currency_code="USD").status_code == 422
    id = row_id(new(client, maker))
    assert new(client, outsider).status_code == 201
    assert client.get(f"{PATH}/{id}", headers=outsider).status_code == 404
    for endpoint in (PATH, f"{PATH}/{id}"):
        response = client.get(endpoint, headers=maker)
        assert response.status_code == 200
        assert "****0001" in response.text and NUMBER not in response.text
    endpoint = f"{PATH}/{id}/full-account-number"
    assert client.get(endpoint, headers=reader).status_code == 403
    assert client.get(endpoint, headers=non_mfa).status_code == 403
    full = client.get(endpoint, headers=maker)
    assert full.status_code == 200 and full.json()["bank_account_no"] == NUMBER
    assert "no-store" in full.headers["cache-control"]
    with session_factory().begin() as db:
        stored = db.get_one(CompanyBankAccount, UUID(id))
        assert NUMBER.encode() not in stored.account_no_encrypted
        assert "bank_account_no" not in CompanyBankAccount.__table__.columns
        events = db.scalars(select(AuditLog).where(AuditLog.company_id == company)).all()
        assert any(
            event.action == "company_bank_account.full_account_number_viewed" for event in events
        )
        assert NUMBER not in repr([vars(event) for event in events])
        responses = db.scalars(
            select(IdempotencyRecord).where(IdempotencyRecord.company_id == company)
        ).all()
        assert NUMBER not in repr([rec.response_body for rec in responses])
    assert NUMBER not in caplog.text


def test_duplicate_number_and_default_concurrency(bank_env):
    client, _, maker, _, _, _, _ = bank_env
    with ThreadPoolExecutor(2) as pool:
        outcomes = list(
            pool.map(lambda code: new(client, maker, code, " TEST-ACCOUNT- 0001 "), ("A", "B"))
        )
    assert sorted(res.status_code for res in outcomes) == [201, 409]
    conflict = next(res for res in outcomes if res.status_code == 409)
    assert conflict.json()["code"] == "COMPANY_BANK_ACCOUNT_CONFLICT"
    first = row_id(next(res for res in outcomes if res.status_code == 201))
    second = row_id(new(client, maker, "C", "TEST-ACCOUNT-0002"))
    today = date.today().isoformat()
    for id in (first, second):
        assert action(client, maker, id, "set-default-receipt", 1).status_code == 409
        assert action(client, maker, id, "enable", 1, confirm_zero_as_of=today).status_code == 200
    for purpose, version in (("receipt", 2), ("payment", None)):
        route = f"set-default-{purpose}"
        with ThreadPoolExecutor(2) as pool:
            list(
                pool.map(
                    lambda id, route=route, version=version: action(
                        client,
                        maker,
                        id,
                        route,
                        version or client.get(f"{PATH}/{id}", headers=maker).json()["version_no"],
                    ),
                    (first, second),
                )
            )
        rows = client.get(PATH, headers=maker).json()
        assert sum(row[f"is_default_{purpose}"] for row in rows) == 1
        options = client.get(f"{PATH}/options?purpose={purpose}", headers=maker).json()
        assert options[0]["id"] == next(row["id"] for row in rows if row[f"is_default_{purpose}"])
        assert "bank_account_no" not in options[0]
        default = next(row for row in rows if row[f"is_default_{purpose}"])
        assert (
            action(client, maker, default["id"], "disable", default["version_no"]).status_code
            == 409
        )


def test_opening_and_number_approval(bank_env, monkeypatch):
    client, _, maker, checker, _, _, _ = bank_env
    id = row_id(new(client, maker))
    today = date.today().isoformat()
    for key in ("opening_balance", "bank_account_no"):
        assert (
            write(
                client, maker, "PATCH", f"{PATH}/{id}", {"version_no": 1, key: NUMBER}
            ).status_code
            == 422
        )
    change = row_id(
        action(
            client,
            maker,
            id,
            "request-opening-balance",
            1,
            amount="123.45",
            as_of_date=today,
            reason="Synthetic opening",
        )
    )
    route = f"change-requests/{change}/approve"
    assert action(client, maker, id, route, 1).status_code == 403
    assert action(client, checker, id, route, 1).status_code == 200
    assert client.get(f"{PATH}/{id}", headers=maker).json()["opening_balance"] == "123.45"
    assert action(client, maker, id, "enable", 2).status_code == 200
    change = row_id(
        action(
            client,
            maker,
            id,
            "request-number-change",
            3,
            bank_account_no="TEST-ACCOUNT-0003",
            reason="Synthetic change",
        )
    )
    route = f"change-requests/{change}/approve"
    assert action(client, maker, id, route, 1).status_code == 403
    assert action(client, checker, id, route, 1).status_code == 200
    assert (
        client.get(f"{PATH}/{id}/full-account-number", headers=maker)
        .json()["bank_account_no"]
        .endswith("0003")
    )
    monkeypatch.setattr(
        service, "CASH_FACT_PROVIDERS", (lambda *_: frozenset({service.CashDependency.RECEIPT}),)
    )
    assert (
        action(
            client,
            maker,
            id,
            "request-number-change",
            4,
            bank_account_no="TEST-ACCOUNT-0004",
            reason="Blocked change",
        ).status_code
        == 409
    )
    assert (
        action(
            client,
            maker,
            id,
            "request-opening-balance",
            4,
            amount="0.01",
            as_of_date=today,
            reason="Blocked opening",
        ).status_code
        == 409
    )
    assert action(client, maker, id, "disable", 4).status_code == 409


def test_replay_stale_approval_and_open_disable(bank_env):
    client, _, maker, checker, _, _, _ = bank_env
    key = str(uuid4())
    payload = dict(
        account_code="A",
        account_name="Synthetic account",
        bank_name="Synthetic bank",
        bank_account_no=NUMBER,
        account_type="GENERAL",
    )
    first = write(client, maker, "POST", PATH, payload, key=key)
    id = row_id(first)
    assert write(client, maker, "POST", PATH, payload, key=key).json() == first.json()
    changed = payload | {"bank_account_no": "TEST-ACCOUNT-0009"}
    assert write(client, maker, "POST", PATH, changed, key=key).status_code == 409
    assert new(client, maker, "A", "TEST-ACCOUNT-0005").status_code == 409
    opening = row_id(
        action(
            client,
            maker,
            id,
            "request-opening-balance",
            1,
            amount="0.01",
            as_of_date=date.today().isoformat(),
            reason="Synthetic",
        )
    )
    assert (
        action(
            client, maker, id, "enable", 1, confirm_zero_as_of=date.today().isoformat()
        ).status_code
        == 409
    )
    assert (
        write(
            client,
            maker,
            "PATCH",
            f"{PATH}/{id}",
            {"version_no": 1, "description": "Synthetic update"},
        ).status_code
        == 200
    )
    assert action(client, checker, id, f"change-requests/{opening}/approve", 1).status_code == 409
    assert (
        action(
            client, checker, id, f"change-requests/{opening}/reject", 1, reason="Stale"
        ).status_code
        == 200
    )
    assert (
        action(
            client, maker, id, "enable", 2, confirm_zero_as_of=date.today().isoformat()
        ).status_code
        == 200
    )
    assert action(client, maker, id, "disable", 3).status_code == 200
    assert (
        action(
            client,
            maker,
            id,
            "request-opening-balance",
            4,
            amount="1.01",
            as_of_date=date.today().isoformat(),
            reason="Never unlock",
        ).status_code
        == 409
    )
