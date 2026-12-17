"""Exercise customer operations against PostgreSQL and the production API router."""

from concurrent.futures import ThreadPoolExecutor
from secrets import token_urlsafe
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_authorization import ORIGIN, create_company, create_user, grant
from test_authorization import auth_env as auth_env
from yihe_api.audit.models import AuditLog
from yihe_api.auth.models import Employee
from yihe_api.auth.router import session_factory
from yihe_api.errors import ApiError, ErrorCode
from yihe_api.main import app
from yihe_api.master_data.customer_service import assert_customer_available_for_new_transaction
from yihe_api.master_data.models import BusinessPartner

PATH = "/api/v1/customers"
PARTNERS = "/api/v1/business-partners"


@pytest.fixture
def users(auth_env, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ERP_AUDIT_IDENTIFIER_KEY", token_urlsafe(48))
    with session_factory().begin() as db:
        companies = [create_company(db), create_company(db)]
        identities = {}
        for label, company, verified, permissions in (
            (
                "admin",
                companies[0],
                False,
                [
                    "customer.create",
                    "customer.view",
                    "customer.edit",
                    "customer.disable",
                    "business_partner.create",
                    "business_partner.edit",
                    "business_partner.view",
                ],
            ),
            (
                "finance",
                companies[0],
                True,
                ["customer.view", "business_partner.bank_account.view_full"],
            ),
            (
                "unverified",
                companies[0],
                False,
                ["customer.view", "business_partner.bank_account.view_full"],
            ),
            ("foreign", companies[1], False, ["customer.view"]),
            ("inactive", companies[0], False, []),
        ):
            user, _, headers = create_user(db, company, verified=verified)
            if label == "inactive":
                db.get_one(Employee, user.employee_id).is_active = False
            for permission in permissions:
                grant(db, user, permission, "company")
            identities[label] = (str(user.employee_id), headers)
    with TestClient(app, base_url=ORIGIN) as client:
        yield client, identities, companies[0]


def write(client, headers, method, path, payload, key=None):
    return client.request(
        method, path, headers={**headers, "Idempotency-Key": key or str(uuid4())}, json=payload
    )


def payload(employee, code="C-001", **kwargs):
    return {
        "customer_no": code,
        "salesperson_id": employee,
        "partner": {"code": f"P-{code}", "name": "Synthetic partner", **kwargs},
    }


def create(client, headers, data):
    result = write(client, headers, "POST", PATH, data)
    assert result.status_code == 201, result.text
    return result.json()["resource_id"]


def test_compound_create_replay_scope_and_bank(users):
    client, identities, company = users
    salesperson, admin = identities["admin"]
    data = payload(
        salesperson,
        credit_limit="9999999999999999.99",
        payment_terms_days=45,
        invoice_bank_account="SYNTHETIC8765",
    )
    key = str(uuid4())
    first = write(client, admin, "POST", PATH, data, key)
    assert first.status_code == 201, first.text
    replay = write(client, admin, "POST", PATH, data, key)
    assert replay.status_code == 201 and replay.json() == first.json()
    assert replay.headers["Idempotency-Replayed"] == "true"
    changed = write(client, admin, "POST", PATH, {**data, "customer_no": "CHANGED"}, key)
    assert changed.status_code == 409 and changed.json()["code"] == "IDEMPOTENCY_CONFLICT"
    id = first.json()["resource_id"]
    url = f"{PATH}/{id}"
    row = client.get(url, headers=admin).json()
    assert row["partner"]["partner_type"] == "CUSTOMER"
    assert row["partner"]["id"] == row["business_partner_id"]
    assert row["partner"]["credit_limit"] == "9999999999999999.99"
    assert row["partner"]["currency_code"] == "CNY"
    assert row["partner"]["payment_terms_days"] == 45
    assert row["partner"]["invoice_bank_account"] == "****8765"
    for label, expected in (("finance", "SYNTHETIC8765"), ("unverified", "****8765")):
        res = client.get(url, params={"reveal_bank_account": True}, headers=identities[label][1])
        assert res.json()["partner"]["invoice_bank_account"] == expected
    assert client.get(PATH, headers=identities["foreign"][1]).json()["total"] == 0
    assert client.get(url, headers=identities["foreign"][1]).status_code == 404
    with session_factory().begin() as db:
        assert assert_customer_available_for_new_transaction(db, company, UUID(id)).id == UUID(id)


def test_existing_supplier_and_customer_lifecycle(users):
    client, identities, company = users
    salesperson, admin = identities["admin"]
    supplier = write(
        client,
        admin,
        "POST",
        PARTNERS,
        {
            "code": "SUP-1",
            "name": "Synthetic supplier",
            "partner_type": "SUPPLIER",
        },
    )
    assert supplier.status_code == 201
    partner_id = supplier.json()["resource_id"]
    id = create(
        client,
        admin,
        {
            "customer_no": "CUS-1",
            "salesperson_id": salesperson,
            "business_partner_id": partner_id,
        },
    )
    url = f"{PATH}/{id}"
    row = client.get(url, headers=admin).json()
    assert row["business_partner_id"] == partner_id and row["partner"]["partner_type"] == "BOTH"
    updated = write(
        client,
        admin,
        "PATCH",
        url,
        {
            "version_no": 1,
            "salesperson_id": identities["finance"][0],
            "partner": {
                "version_no": row["partner"]["version_no"],
                "credit_limit": "1200.25",
                "payment_terms_days": 30,
                "invoice_bank_account": "SYNTHETIC7890",
            },
        },
    )
    assert updated.status_code == 200, updated.text
    stale = write(client, admin, "PATCH", url, {"version_no": 1, "customer_no": "STALE"})
    assert stale.status_code == 409 and stale.json()["code"] == "VERSION_CONFLICT"
    assert write(client, admin, "POST", f"{url}/disable", {"version_no": 2}).status_code == 422
    reason = "customer_request"
    key = str(uuid4())
    for _ in range(2):
        stopped = write(
            client, admin, "POST", f"{url}/disable", {"version_no": 2, "reason": reason}, key
        )
        assert stopped.status_code == 200
    assert stopped.headers["Idempotency-Replayed"] == "true"
    assert client.get(PATH, headers=admin).json()["total"] == 0
    assert client.get(PATH, params={"active": False}, headers=admin).json()["total"] == 1
    with session_factory().begin() as db:
        with pytest.raises(ApiError) as error:
            assert_customer_available_for_new_transaction(db, company, UUID(id))
        assert error.value.code == ErrorCode.CUSTOMER_UNAVAILABLE
        partner = db.get_one(BusinessPartner, UUID(partner_id))
        assert partner.partner_type == "BOTH" and partner.is_active
        logs = db.scalars(select(AuditLog).where(AuditLog.entity_id == UUID(id))).all()
        assert next(log for log in logs if log.action == "customer.disabled").reason == reason
        assert "SYNTHETIC7890" not in repr([log.details for log in logs])
        credit = next(log for log in logs if log.action == "customer.credit_limit_changed")
        assert credit.details == {"previous_credit": "0.00", "current_credit": "1200.25"}
        invoice = next(log for log in logs if log.action == "customer.invoice_information_changed")
        assert invoice.details == {"bank_account_changed": True}
        assert {
            "customer.salesperson_changed",
            "customer.credit_limit_changed",
            "customer.payment_terms_changed",
            "customer.invoice_information_changed",
            "customer.disabled",
        } <= {log.action for log in logs}
    enable = write(client, admin, "POST", f"{url}/enable", {"version_no": 3})
    assert enable.status_code == 200, enable.text
    assert client.get(PATH, headers=admin).json()["total"] == 1


def test_employee_and_amount_validation(users):
    client, identities, _ = users
    salesperson, admin = identities["admin"]
    for label in ("foreign", "inactive"):
        result = write(client, admin, "POST", PATH, payload(identities[label][0]))
        assert result.status_code == 422
    options = client.get(f"{PATH}/salespeople", headers=admin).json()
    assert salesperson in {o["id"] for o in options}
    assert {identities["foreign"][0], identities["inactive"][0]}.isdisjoint(
        {o["id"] for o in options}
    )
    for values in (
        {"credit_limit": "-0.01"},
        {"credit_limit": 1.22},
        {"payment_terms_days": -1},
        {"currency_code": "USD"},
    ):
        assert write(client, admin, "POST", PATH, payload(salesperson, **values)).status_code == 422
    salesperson = identities["finance"][0]
    id = create(client, admin, payload(salesperson))
    with session_factory().begin() as db:
        db.get_one(Employee, UUID(salesperson)).is_active = False
    detail = client.get(f"{PATH}/{id}", headers=admin).json()
    assert detail["salesperson_id"] == salesperson


def test_customer_number_concurrent_and_rollback(users):
    client, identities, _ = users
    salesperson, admin = identities["admin"]
    requests = [payload(salesperson, "RACE-A"), payload(salesperson, "RACE-B")]
    requests[0]["customer_no"] = " Race "
    requests[1]["customer_no"] = "ＲＡＣＥ"
    barrier = Barrier(2)

    def submit(data):
        barrier.wait(timeout=5)
        return write(client, admin, "POST", PATH, data)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, requests))
    assert sorted(r.status_code for r in results) == [201, 409]
    assert next(r for r in results if r.status_code == 409).json()["code"] == "CUSTOMER_NO_CONFLICT"
    assert client.get(PATH, headers=admin).json()["items"][0]["customer_no"] == "RACE"
    partners = client.get(PARTNERS, headers=admin).json()
    assert partners["total"] == 1, "Losing compound create must roll back its business partner"


def test_scoped_handover_previews_and_reassigns_current_customer(users):
    client, identities, company = users
    original, headers = identities["admin"]
    customer = create(client, headers, payload(original))
    with session_factory().begin() as db:
        manager, _, auth = create_user(db, company, verified=True)
        grant(db, manager, "organization.handover", "company")
        grant(db, manager, "customer.edit", "company")
    route = "/api/v1/organization/handover"
    assert client.get(route, headers=headers).status_code == 403
    directory = client.get("/api/v1/organization/records", headers=auth).json()
    assert directory["employee"] and all(
        "mobile" not in person and "email" not in person for person in directory["employee"]
    )
    items = client.get(route, headers=auth, params={"employee": original}).json()
    assert len(items) == 1 and items[0]["id"] == customer
    transfer = {
        **items[0],
        "reason": "合成测试 负责人调岗",
        "employee_id": identities["foreign"][0],
    }
    assert write(client, auth, "POST", route, transfer).status_code == 422
    transfer["employee_id"] = identities["finance"][0]
    key = str(uuid4())
    result = write(client, auth, "POST", route, transfer, key)
    assert result.status_code == 200, result.text
    assert (
        write(client, auth, "POST", route, transfer, key).headers["Idempotency-Replayed"] == "true"
    )
    assert write(client, auth, "POST", route, transfer).status_code == 409
    assert client.get(route, headers=auth, params={"employee": original}).json() == []
    assert (
        client.get(PATH + "/" + customer, headers=headers).json()["salesperson_id"]
        == transfer["employee_id"]
    )
    with session_factory().begin() as db:
        event = db.scalars(
            select(AuditLog).where(
                AuditLog.entity_id == UUID(customer), AuditLog.action == "customer.transferred"
            )
        ).one()
        assert event.reason == "RESPONSIBILITY_HANDOVER"
        assert event.details["handover_reason"] == transfer["reason"]
        assert event.details["employee_id"] == original
        assert event.details["related_id"] == transfer["employee_id"]


def test_concurrent_handover_has_one_winner_and_one_audit(users):
    client, identities, company = users
    original, headers = identities["admin"]
    customer = create(client, headers, payload(original))
    with session_factory().begin() as db:
        manager, _, auth = create_user(db, company, verified=True)
        grant(db, manager, "organization.handover", "company")
        grant(db, manager, "customer.edit", "company")
        expired, _, _ = create_user(db, company)
        grant(db, expired, "customer.view", "company", expired=True)
        recipient = str(expired.employee_id)
    route = "/api/v1/organization/handover"
    item = client.get(route, headers=auth, params={"employee": original}).json()[0]
    data = {**item, "reason": "Synthetic transfer", "employee_id": recipient}
    assert write(client, auth, "POST", route, data).status_code == 403
    assert write(client, auth, "POST", route, {**data, "reason": "   "}).status_code == 422
    barrier = Barrier(2)

    def transfer(label):
        employee = identities[label][0]
        barrier.wait(timeout=5)
        return write(
            client, auth, "POST", route, {**data, "employee_id": employee}
        ).status_code, employee

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = sorted(pool.map(transfer, ["finance", "unverified"]))
    assert [s for s, _ in results] == [200, 409]
    assert (
        client.get(PATH + "/" + customer, headers=headers).json()["salesperson_id"] == results[0][1]
    )
    with session_factory().begin() as db:
        event = db.scalars(
            select(AuditLog).where(
                AuditLog.entity_id == UUID(customer), AuditLog.action == "customer.transferred"
            )
        ).one()
        assert event.details["related_id"] == results[0][1]


def test_customer_contacts_lifecycle(users):
    client, ids, _ = users
    employee, admin = ids["admin"]
    cid = create(client, admin, payload(employee))
    url = f"{PATH}/{cid}/contacts"

    def records():
        res = client.get(url, headers=admin)
        assert res.status_code == 200, res.text
        return res.json()

    def change(data, key=None):
        res = write(client, admin, "POST", url, data, key)
        assert res.status_code == 200, res.text
        return res.json()["resource_id"]

    before = client.get(PATH + "/" + cid, headers=admin).json()
    assert records() == []
    key = str(uuid4())
    body = {
        "action": "create",
        "name": "示例甲",
        "mobile": "１３８-００００ ００００",
        "email": "A@EXAMPLE.TEST",
    }
    first = change(body, key)
    assert change(body, key) == first
    assert len(records()) == 1 and not records()[0]["is_primary"]
    for fields in ({"mobile": "13800000000"}, {"email": "a@example.test"}):
        res = write(client, admin, "POST", url, {"action": "create", "name": " 示例甲 ", **fields})
        assert res.status_code == 409 and res.json()["code"] == "CUSTOMER_CONTACT_DUPLICATE"
    second = change({"action": "create", "name": "示例甲"})
    assert all(r["review_ids"] for r in records())
    change(
        {
            "action": "edit",
            "id": second,
            "version_no": 1,
            "name": "示例甲",
            "email": "b@example.test",
        }
    )
    assert len(records()) == 2
    change({"action": "primary", "id": first, "version_no": 1})
    change({"action": "primary", "id": second, "version_no": 2, "expected_primary_id": first})
    assert records()[0]["id"] == second and records()[0]["is_primary"]
    change({"action": "disable", "id": second, "version_no": 3})
    assert not any(r["is_primary"] for r in records())
    change({"action": "enable", "id": second, "version_no": 4})
    assert not any(r["is_primary"] for r in records())
    assert client.get(PATH + "/" + cid, headers=admin).json() == before
    with session_factory().begin() as db:
        events = list(
            db.scalars(
                select(AuditLog).where(
                    AuditLog.entity_id.in_([UUID(first), UUID(second)]),
                    AuditLog.entity_type == "customer_contact",
                )
            )
        )
        assert sorted(e.action for e in events) == [
            "customer_contact.create",
            "customer_contact.create",
            "customer_contact.disable",
            "customer_contact.edit",
            "customer_contact.enable",
            "customer_contact.primary",
            "customer_contact.primary",
            "customer_contact.unmark",
            "idempotency.replayed",
        ]
        assert all(
            "示例甲" not in str(e.details) and "13800000000" not in str(e.details) for e in events
        )


def test_contact_primary_concurrency(users):
    client, ids, _ = users
    employee, admin = ids["admin"]
    url = f"{PATH}/{create(client, admin, payload(employee))}/contacts"
    targets = [
        write(client, admin, "POST", url, {"name": name, "action": "create"}).json()["resource_id"]
        for name in ("Alpha", "Beta")
    ]
    barrier = Barrier(2)

    def promote(target):
        barrier.wait(timeout=10)
        return write(
            client, admin, "POST", url, {"id": target, "version_no": 1, "action": "primary"}
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(promote, targets)) == [200, 409]
    assert sum(row["is_primary"] for row in client.get(url, headers=admin).json()) == 1


def test_contact_company_scope_and_parent_tampering(users):
    client, ids, _ = users
    employee, admin = ids["admin"]
    cid = create(client, admin, payload(employee))
    other = create(client, admin, payload(employee, "OTHER"))
    url = f"{PATH}/{cid}/contacts"
    body = {"action": "create", "name": "Alpha"}
    assert client.get(url, headers=ids["foreign"][1]).status_code == 404
    assert write(client, ids["finance"][1], "POST", url, body).status_code == 403
    assert write(client, admin, "POST", url, {**body, "customer_id": other}).status_code == 422
    rid = write(client, admin, "POST", url, body).json()["resource_id"]
    assert (
        write(
            client,
            admin,
            "POST",
            f"{PATH}/{other}/contacts",
            {"action": "disable", "id": rid, "version_no": 1},
        ).status_code
        == 404
    )
    assert client.get(url, headers=admin).json()[0]["is_active"]


def test_contact_import_atomic(users):
    from base64 import b64encode

    client, ids, _ = users
    employee, admin = ids["admin"]
    url = f"{PATH}/{create(client, admin, payload(employee))}/contacts"
    header = client.get(url + "/template?format=csv", headers=admin).content

    def load(rows):
        content = b64encode(header + rows.encode()).decode()
        return write(
            client, admin, "POST", url, {"action": "import", "format": "csv", "content": content}
        )

    assert load("A,123,,1\nA,123,,0").status_code == 409
    assert client.get(url, headers=admin).json() == []
    assert load("A,123,,1\nB,123,,0").status_code == 200
    assert len(client.get(url, headers=admin).json()) == 2


def test_contacts_follow_handover_department_and_disable(users):
    client, ids, company = users
    employee, admin = ids["admin"]
    cid = create(client, admin, payload(employee))
    url = f"{PATH}/{cid}/contacts"
    with session_factory().begin() as db:
        manager, _, auth = create_user(db, company, verified=True)
        for code in ("organization.handover", "organization.manage", "customer.edit"):
            grant(db, manager, code, "company")
        user, _, viewer = create_user(db, company)
        grant(db, user, "customer.view", "department")
        person = db.get(Employee, user.employee_id)
        new_id = str(person.id)
        home = str(db.get(Employee, UUID(employee)).department_id)
        edit = {
            "id": new_id,
            "employee_no": person.employee_no,
            "department_id": home,
            "name": "Synthetic",
            "version_no": 1,
        }
    assert client.get(url, headers=viewer).status_code == 404
    org = "/api/v1/organization"
    assert write(client, auth, "POST", org + "/records", edit).status_code == 200
    assert client.get(url, headers=viewer).status_code == 200
    transfer = {
        "kind": "customer",
        "id": cid,
        "version_no": 1,
        "reason": "Synthetic",
        "employee_id": ids["finance"][0],
    }
    assert write(client, auth, "POST", org + "/handover", transfer).status_code == 200
    assert client.get(url, headers=viewer).status_code == 404
    assert (
        write(
            client, auth, "POST", org + "/records", {**edit, "version_no": 2, "is_active": False}
        ).status_code
        == 200
    )
    assert client.get(url, headers=viewer).status_code == 401


def test_contact_database_guards_and_excel_template(users):
    from base64 import b64encode
    from io import BytesIO

    from openpyxl import load_workbook
    from sqlalchemy import update
    from sqlalchemy.exc import IntegrityError
    from yihe_api.master_data.customer_models import CustomerContact

    client, ids, _ = users
    employee, admin = ids["admin"]
    cid = create(client, admin, payload(employee))
    url = f"{PATH}/{cid}/contacts"
    book = load_workbook(BytesIO(client.get(url + "/template?format=xlsx", headers=admin).content))
    book.active.append(["Alpha", "123", None, 1])
    book.active.append(["Beta", None, "test@example.test", 0])
    stream = BytesIO()
    book.save(stream)
    body = {"action": "import", "format": "xlsx", "content": b64encode(stream.getvalue()).decode()}
    response = write(client, admin, "POST", url, body)
    assert response.status_code == 200, response.text
    primary, other = client.get(url, headers=admin).json()
    assert primary["is_primary"] and not other["is_primary"]
    with session_factory().begin() as db:
        foreign = db.get(Employee, UUID(ids["foreign"][0])).company_id
    for row, values in (
        (other, {"is_primary": True}),
        (primary, {"is_active": False}),
        (other, {"company_id": foreign}),
    ):
        with pytest.raises(IntegrityError), session_factory().begin() as db:
            db.execute(
                update(CustomerContact)
                .where(CustomerContact.id == UUID(row["id"]))
                .values(**values)
            )
    assert client.get(url, headers=admin).json() == [primary, other]
