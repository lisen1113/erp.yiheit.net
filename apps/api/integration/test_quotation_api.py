from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from test_authorization import auth_env as auth_env
from test_authorization import create_company, create_user, grant
from test_bank_account_security import key_versions as key_versions
from test_p1_acceptance import DESCRIPTIONS, setup_sales
from test_products import catalog as catalog
from test_products import create
from test_suppliers import write
from yihe_api.audit.models import AuditLog
from yihe_api.auth.models import User
from yihe_api.auth.router import session_factory
from yihe_api.pricing.models import PriceSnapshot
from yihe_api.products.models import ProductSKU
from yihe_api.quotations.models import Line, Revision

URL = "/api/v1/quotations"


@pytest.fixture
def draft(catalog):  # noqa: F811
    client, maker, reviewer = catalog
    actor, category, line = setup_sales(catalog)
    sku = line["sku_id"]
    customer = line["customer_id"]
    template = create(
        client,
        maker,
        f"{DESCRIPTIONS}/categories/{category}/templates",
        {
            "variants": {
                "short_zh": [{"text": "{model}"}, {"text": "{attr.capacity}"}],
                "short_en": [{"text": "{model_en}"}, {"text": "{attr.capacity}"}],
                "detailed_zh": [{"text": "型号 {model}"}, {"text": "料号 {mpn}"}],
                "detailed_en": [{"text": "Model {model_en}"}, {"text": "MPN {mpn}"}],
            }
        },
    )
    assert (
        write(
            client,
            reviewer,
            "POST",
            f"{DESCRIPTIONS}/templates/{template}/publish",
            {"version_no": 1},
        ).status_code
        == 200
    )
    with session_factory().begin() as db:
        user = db.get_one(User, actor.user_id)
        for permission in ("quotation.create", "customer.view", "quotation.render"):
            grant(db, user, permission, "company")
    payload = {
        "customer_id": str(customer),
        "lines": [{"sku_id": str(sku), "quantity": "1.0000", "unit_price": "110.000000"}],
    }
    return client, maker, reviewer, payload


def test_quote_version_history(draft):
    client, maker, other, payload = draft
    key = str(uuid4())
    result = write(client, maker, "POST", URL, payload, key)
    assert result.status_code == 201, result.text
    path = URL + "/" + result.json()["resource_id"]
    assert write(client, maker, "POST", URL, payload, key).headers["Idempotency-Replayed"] == "true"
    assert (
        write(client, maker, "POST", URL, {**payload, "tax_inclusive": False}, key).status_code
        == 409
    )
    assert client.get(path, headers=other).status_code in (403, 404)
    original = client.get(path, headers=maker).json()
    assert original["amount_excl_tax"] == "100.00" and original["tax_amount"] == "10.00"
    line = original["lines"][0]
    assert line["price_version"] and line["description"] and line["mpn"] == "SYN-P1"
    with session_factory().begin() as db:
        assert db.get_one(PriceSnapshot, UUID(line["price_snapshot_id"])).decision[
            "actual_quoted_unit_price_excl_tax"
        ]
        assert db.scalar(select(AuditLog.id).where(AuditLog.action == "quotation.created"))
    change = {**payload, "version_no": 1, "tax_inclusive": False, "lines": payload["lines"] * 2}

    def revise(_):
        return write(client, maker, "POST", path + "/versions", change).status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(revise, range(2))) == [200, 409]
    assert client.get(path, headers=maker).json()["amount_incl_tax"] == "242.00"
    with session_factory().begin() as db:
        db.get_one(ProductSKU, UUID(line["sku_id"])).approved_name_cn = "新名称"
    assert client.get(path + "?version_no=1", headers=maker).json() == original
    for sql in ("DELETE FROM quotation_line", "UPDATE quotation_version SET tax_amount=tax_amount"):
        with pytest.raises(IntegrityError), session_factory().begin() as db:
            db.execute(text(sql))


def test_quote_rejects_untrusted_and_low(draft):
    client, maker, other, data = draft
    assert write(client, other, "POST", URL, data).status_code == 403
    assert (
        write(client, maker, "POST", URL, {**data, "shipment_owner_id": str(uuid4())}).status_code
        == 422
    )
    for field in ("contact_id", "customer_id"):
        assert write(client, maker, "POST", URL, {**data, field: str(uuid4())}).status_code == 404
    lines = data["lines"]
    response = write(
        client,
        maker,
        "POST",
        URL,
        {**data, "lines": [*lines, {**lines[0], "unit_price": "87.999999"}]},
    )
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "QUOTATION_LOW_PRICE"
    with session_factory().begin() as db:
        company = db.get_one(ProductSKU, UUID(lines[0]["sku_id"])).company_id
        assert not db.scalar(select(Revision.id).where(Revision.company_id == company))
        assert not db.scalar(select(Line.id).where(Line.company_id == company))
        assert not db.scalar(select(PriceSnapshot.id).where(PriceSnapshot.company_id == company))


def test_null_floor_contact_and_isolation(draft):
    client, maker, _, data = draft
    with session_factory().begin() as db:
        sku = db.get_one(ProductSKU, UUID(data["lines"][0]["sku_id"]))
        spu = str(sku.spu_id)
        user, _, foreign = create_user(db, create_company(db), verified=True)
        for permission in ("quotation.create", "customer.view"):
            grant(db, user, permission, "company")
    assert write(client, foreign, "POST", URL, data).status_code == 404
    contact = write(
        client,
        maker,
        "POST",
        f"/api/v1/customers/{data['customer_id']}/contacts",
        {"action": "create", "name": "合成联系人"},
    )
    assert contact.status_code == 200, contact.text
    sku_id = create(
        client,
        maker,
        "/api/v1/products/skus",
        {
            "sku_no": "Q-NO-FLOOR",
            "spu_id": spu,
            "spec_name": "合成规格",
            "approved_name_cn": "合成无底价",
            "approved_name_en": "Sample",
            "manufacturer_part_no": "SYNTH-Q",
            "attributes": {"capacity": 5},
        },
    )
    body = {
        **data,
        "contact_id": contact.json()["resource_id"],
        "lines": [{"sku_id": sku_id, "unit_price": "0.010000", "quantity": "1.0000"}],
    }
    path = URL + "/" + create(client, maker, URL, body)
    assert client.get(path, headers=foreign).status_code == 404
    frozen = client.get(path, headers=maker).json()
    assert frozen["header"]["contact"]["name"] == "合成联系人"
    with session_factory().begin() as db:
        decision = db.get_one(PriceSnapshot, UUID(frozen["lines"][0]["price_snapshot_id"])).decision
        assert decision["min_floor_price_excl_tax"] is None
        assert decision["low_price_approval_status"] == "NOT_REQUIRED"
        db.get_one(ProductSKU, UUID(sku_id)).is_active = False
    assert write(client, maker, "POST", URL, body).status_code == 409
    assert client.get(path, headers=maker).json() == frozen


def test_bank_snapshot_requires_permission(draft, key_versions):  # noqa: F811
    from datetime import date

    from yihe_api.bank_accounts.models import CompanyBankAccount
    from yihe_api.bank_accounts.security import protect_number

    client, maker, _, data = draft
    account = uuid4()
    data["company_bank_account_id"] = str(account)
    assert write(client, maker, "POST", URL, data).status_code == 403
    with session_factory().begin() as db:
        sku = db.get_one(ProductSKU, UUID(data["lines"][0]["sku_id"]))
        company = sku.company_id
        bank_role = grant(db, db.get_one(User, sku.created_by), "quotation.include_bank", "company")
        number = protect_number("TEST-0031", company, account)
        db.add(
            CompanyBankAccount(
                id=account,
                company_id=company,
                created_by=sku.created_by,
                updated_by=sku.created_by,
                account_name="Synthetic",
                account_code="T031",
                bank_name="Synthetic bank",
                account_type="GENERAL",
                account_no_encrypted=number.encrypted,
                account_no_last4=number.last4,
                account_no_fingerprint=number.fingerprint,
                encryption_key_version=number.key_version,
                is_active=True,
                opening_balance_date=date(2026, 1, 1),
            )
        )
        db.flush()
    path = URL + "/" + create(client, maker, URL, data)
    frozen = client.get(path, headers=maker)
    assert frozen.json()["bank_snapshot_id"] and "TEST-0031" not in frozen.text
    with session_factory().begin() as db:
        db.get_one(CompanyBankAccount, account).is_active = False
    assert client.get(path, headers=maker).json() == frozen.json()

    from yihe_api.quotations import print_data
    from yihe_api.quotations.models import DocumentRender, PrintJob
    from yihe_api.rbac.models import Role

    preview = path.replace("/quotations/", "/documents/quotation/") + "/print-preview"
    payload = {"revision_id": frozen.json()["version_id"], "version_no": 1}

    def enqueue():
        response = write(client, maker, "POST", preview, payload, str(uuid4()))
        assert response.status_code == 202, response.text
        return UUID(response.json()["resource_id"])

    first = enqueue()

    def synthetic(html, footer):
        assert "TEST-0031" in html and "TEST-0031" not in footer
        return b"%PDF-1.7 synthetic\\n%%EOF"

    with session_factory().begin() as db:
        assert print_data.process(db, synthetic)
        assert db.get_one(PrintJob, first).status == "ready"
        rendered = db.scalar(select(DocumentRender).where(DocumentRender.job_id == first))
        assert "TEST-0031" not in str(rendered.snapshot)
    second = enqueue()
    with session_factory().begin() as db:
        db.get_one(Role, bank_role).is_active = False
    with session_factory().begin() as db:
        for _ in range(2):
            assert print_data.process(db, lambda *_: pytest.fail("rendered after revocation"))
        assert db.get_one(PrintJob, second).status == "failed"
        assert db.scalar(select(DocumentRender).where(DocumentRender.job_id == second)) is None
    target = URL.rsplit("/", 1)[0] + f"/document-renders/{first}/pdf"
    assert client.get(target, headers=maker).status_code == 403
    assert write(client, maker, "POST", preview, payload, str(uuid4())).status_code == 403


def test_margin_flow(draft):
    from yihe_api.pricing.policy import business_date
    from yihe_api.quotations.models import Quotation

    client, maker, _, payload = draft
    qid = write(client, maker, "POST", URL, payload).json()["resource_id"]
    path = f"{URL}/{qid}/margin"
    rules = URL + "/margin/rules"
    with session_factory().begin() as db:
        q = db.get_one(Quotation, UUID(qid))
        user = db.get_one(User, q.created_by)
        reviewer, _, other = create_user(db, q.company_id, verified=True)
        for code in ("quotation.create", "customer.view"):
            grant(db, reviewer, code, "company")
        for person in (user, reviewer):
            for code in (
                "quotation.view_cost",
                "quotation.margin_finance",
                "quotation.approve",
                "quotation.margin_manager",
            ):
                grant(db, person, code, "company")
        for code in ("quotation.margin_configure", "quotation.margin_estimate"):
            grant(db, user, code, "company")

    def post(who, url, data):
        return write(client, who, "POST", url, data)

    proposal = dict(
        effective_from=str(business_date()),
        minimum_rate="0.20",
        escalation_amount="500",
        reason="synthetic",
        version_no=1,
    )
    res = post(maker, rules, proposal)
    assert res.status_code == 200, res.text
    endpoint = rules + "/" + res.json()["resource_id"]
    decision = dict(decision="APPROVED", reason="synthetic", version_no=1)
    assert post(maker, endpoint, decision).status_code == 403
    assert post(other, endpoint, decision).status_code == 200
    data = dict(
        action="estimate",
        quotation_version=1,
        version_no=0,
        costs=[dict(line_no=1, estimated_cost="90", basis="synthetic")],
        rebate_claimed=False,
        reason="test",
    )
    assert post(other, path, data).status_code == 403
    res = post(maker, path, data)
    assert res.status_code == 200, res.text
    submit = dict(action="submit", quotation_version=1, version_no=1, reason="test")
    key = str(uuid4())
    assert write(client, maker, "POST", path, submit, key).status_code == 200
    assert write(client, maker, "POST", path, submit, key).headers["Idempotency-Replayed"] == "true"
    state = client.get(path, headers=maker).json()
    assert state["status"] == "PENDING" and "history" not in state
    approval = dict(submit, action="approve", version_no=2)
    assert post(maker, path, approval).status_code == 403
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(lambda _: post(other, path, approval).status_code, range(2))) == [
            200,
            409,
        ]
    assert client.get(path, headers=maker).json()["margin_valid"]
    assert post(maker, path, dict(data, version_no=3, rebate_claimed=True)).status_code == 200
    assert not client.get(path, headers=maker).json()["margin_valid"]
    assert post(maker, path, dict(submit, version_no=4)).status_code == 200
    assert client.get(path, headers=maker).json()["status"] == "HELD"
    with session_factory().begin() as db:
        assert db.scalar(select(AuditLog.id).where(AuditLog.action == "margin_event.approved"))
    loss = dict(data, version_no=5, costs=[dict(line_no=1, estimated_cost="110", basis="fixture")])
    assert post(maker, path, loss).status_code == 200
    assert post(maker, path, dict(submit, version_no=6)).status_code == 200
    assert post(other, path, dict(approval, version_no=7)).status_code == 403
    with session_factory().begin() as db:
        grant(db, db.get_one(User, reviewer.id), "quotation.margin_special", "company")
    assert post(other, path, dict(approval, version_no=7, action="reject")).status_code == 200
    assert post(maker, path, dict(submit, version_no=8)).status_code == 200
    assert post(other, path, dict(approval, version_no=9)).status_code == 200
    assert client.get(path, headers=maker).json()["margin_valid"]
    assert post(maker, f"{URL}/{qid}/versions", dict(payload, version_no=1)).status_code == 200
    assert not client.get(path + "?version=1", headers=maker).json()["margin_valid"]
    assert post(other, path, dict(approval, version_no=10)).status_code == 409
    with pytest.raises(IntegrityError), session_factory().begin() as db:
        db.execute(text("DELETE FROM margin_event"))


def build_converted(draft, monkeypatch, lifecycle=False, existing=None, joint_only=False):
    from yihe_api.pricing.policy import business_date
    from yihe_api.quotations.models import Quotation

    client, maker, _, payload = draft
    payload["valid_until"] = str(business_date())
    if joint_only:
        payload["payment_origin"] = "custom"
    payload["lines"] = payload["lines"][:1] * 2
    qid = write(client, maker, "POST", URL, payload).json()["resource_id"]
    path = f"{URL}/{qid}/margin"
    rules = URL + "/margin/rules"
    with session_factory().begin() as db:
        q = db.get_one(Quotation, UUID(qid))
        user = db.get_one(User, q.created_by)
        if existing:
            reviewer, other = existing
        else:
            grant(db, user, "quotation.convert", "company")
            reviewer, _, other = create_user(db, q.company_id, verified=True)
            for code in ("quotation.create", "customer.view"):
                grant(db, reviewer, code, "company")
            for person in (user, reviewer):
                for code in (
                    "quotation.view_cost",
                    "quotation.margin_finance",
                    "quotation.approve",
                    "quotation.margin_manager",
                ):
                    grant(db, person, code, "company")
            for code in ("quotation.margin_configure", "quotation.margin_estimate"):
                grant(db, user, code, "company")

    def post(who, url, data):
        return write(client, who, "POST", url, data)

    if not existing:
        proposal = dict(
            effective_from=str(business_date()),
            minimum_rate="0.20",
            escalation_amount="500",
            reason="synthetic",
            version_no=1,
        )
        res = post(maker, rules, proposal)
        assert res.status_code == 200, res.text
        endpoint = rules + "/" + res.json()["resource_id"]
        decision = dict(decision="APPROVED", reason="synthetic", version_no=1)
        assert post(maker, endpoint, decision).status_code == 403
        assert post(other, endpoint, decision).status_code == 200

    from dataclasses import replace

    from sqlalchemy import func
    from yihe_api.quotations import conversion
    from yihe_api.quotations.models import DocumentRelation, OrderLine, SalesOrder

    quote = f"{URL}/{qid}"
    endpoint = quote + "/convert-to-order"
    frozen = client.get(quote, headers=maker).json()
    data = dict(version_no=1, version_id=frozen["version_id"])
    assert post(other, endpoint, data).status_code == 403
    assert post(maker, endpoint, dict(data, approved=True)).status_code == 422
    assert post(maker, endpoint, dict(data, version_id=str(uuid4()))).status_code == 409
    assert post(maker, endpoint, data).status_code == 409
    proof = conversion.Evidence(
        q.company_id,
        UUID(data["version_id"]),
        "accepted",
        uuid4(),
        uuid4(),
        uuid4(),
        "approved",
        "not_required",
        "not_required",
        0,
    )
    monkeypatch.setattr(conversion, "locked_evidence", lambda db, rev: proof)
    assert post(maker, endpoint, data).status_code == 409
    base = dict(quotation_version=1, reason="fixture")
    costs = [dict(line_no=i, estimated_cost="30", basis="fixture") for i in (1, 2)]
    assert (
        post(
            maker,
            path,
            dict(base, action="estimate", version_no=0, costs=costs, rebate_claimed=False),
        ).status_code
        == 200
    )
    assert post(maker, path, dict(base, action="submit", version_no=1)).status_code == 200
    if joint_only:
        with session_factory().begin() as db:
            for person in (user, reviewer):
                for code in (
                    "quotation.terms_finance",
                    "quotation.terms_business",
                    "quotation.credit_review",
                ):
                    grant(db, person, code, "company")
        return quote, data["version_id"], q.company_id, q.customer_id, other
    for change in (
        dict(state="sent"),
        dict(credit="unknown"),
        dict(terms="pending"),
        dict(special="rejected"),
        dict(version_id=uuid4()),
    ):
        monkeypatch.setattr(
            conversion, "locked_evidence", lambda db, rev, change=change: replace(proof, **change)
        )
        assert post(maker, endpoint, data).status_code == 409
    monkeypatch.setattr(conversion, "locked_evidence", lambda db, rev: proof)
    keys = [str(uuid4()), str(uuid4())]

    def send(k):
        return write(client, maker, "POST", endpoint, data, k)

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(send, keys))
    assert sorted(x.status_code for x in results) == [201, 409], [x.text for x in results]
    index = next(i for i, x in enumerate(results) if x.status_code == 201)
    order = results[index].json()["resource_id"]
    assert send(keys[index]).headers["Idempotency-Replayed"] == "true"
    assert (
        client.get(f"{URL}/orders/{order}/source", headers=maker).json()["version_id"]
        == data["version_id"]
    )
    assert post(maker, quote + "/versions", dict(payload, version_no=1)).status_code == 409
    with session_factory().begin() as db:
        row = db.get_one(SalesOrder, UUID(order))
        assert str(row.amount_incl_tax) == frozen["amount_incl_tax"]
        assert (
            db.scalar(
                select(func.count())
                .select_from(DocumentRelation)
                .where(DocumentRelation.quotation_id == q.id)
            )
            == 1
        )
        lines = list(
            db.scalars(
                select(OrderLine)
                .where(OrderLine.sales_order_id == row.id)
                .order_by(OrderLine.line_no)
            )
        )
        assert len(lines) == 2
        for item, original in zip(lines, frozen["lines"], strict=True):
            assert str(item.price_snapshot_id) == original["price_snapshot_id"]
            assert str(item.description_snapshot_id) == original["description_snapshot_id"]
            assert str(item.adjustment) == original["adjustment"]
        if lifecycle:
            return client, maker, other, user, reviewer, order, lines
        row.status = "cancelled"
    assert post(maker, endpoint, data).status_code == 409
    assert send(keys[index]).json()["resource_id"] == order


def test_convert_order(draft, monkeypatch):
    build_converted(draft, monkeypatch)


@pytest.mark.parametrize("undo", [False, True])
def test_order_state(draft, monkeypatch, undo):
    from datetime import UTC, datetime
    from decimal import Decimal

    from yihe_api.quotations import lifecycle as lc

    client, maker, other, user, reviewer, order, lines = build_converted(draft, monkeypatch, True)
    path = "/api/v1/sales-orders/" + order
    assert client.get(path, headers=maker).status_code in (403, 404)
    with session_factory().begin() as db:
        third, _, checker = create_user(db, user.company_id, verified=True)
        grant(db, third, "customer.view", "company")
        for person in (db.get_one(User, user.id), db.get_one(User, reviewer.id), third):
            for code in "view submit withdraw approve sync close unapprove void".split():
                grant(db, person, "sales_order." + code, "company")

    def read():
        res = client.get(path, headers=maker)
        assert res.status_code == 200, res.text
        return res.json()

    def act(name, who, expected=200, **extra):
        data = dict(version_no=read()["version_no"], reason="synthetic", **extra)
        res = write(client, who, "POST", path + "/" + name, data)
        assert res.status_code == expected, res.text

    assert set(read()["dimensions"].values()) == {"UNKNOWN"}
    act("close", other, 409)
    act("submit", maker, 422, status="approved")
    data = dict(version_no=read()["version_no"], reason="test")
    keys = [str(uuid4()), str(uuid4())]

    def submit(key):
        return write(client, maker, "POST", path + "/submit", data, key)

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(submit, keys))
    codes = [x.status_code for x in results]
    assert sorted(codes) == [200, 409], [x.text for x in results]
    assert submit(keys[codes.index(200)]).headers["Idempotency-Replayed"] == "true"
    assert len(read()["history"]) == 1
    act("withdraw", other, 403)
    act("withdraw", maker)
    act("submit", maker)
    act("reject", other)
    act("submit", maker)
    act("approve", maker, 403)
    act("approve", other, 409)
    assert read()["status"] == "pending_approval"
    sequence = 1

    def provider(db, o, action):
        return lc.Facts(
            o.company_id,
            o.customer_id,
            o.id,
            o.version_no,
            o.amount_incl_tax,
            o.payment_term_days,
            uuid4(),
            datetime.now(UTC),
            {g: "passed" for g in lc.GATES.get(action, ())},
            sequence=sequence,
            started=True,
            delivered={
                x.id: x.quantity if i == 0 or sequence > 1 else Decimal(0)
                for i, x in enumerate(lines)
            },
        )

    original = lc.locked_facts
    monkeypatch.setattr(lc, "locked_facts", provider)
    from yihe_api.quotations import credit

    act("approve", other, 409)
    monkeypatch.setattr(credit, "locked_ledger", _ledger)
    with session_factory().begin() as db:
        set_limit(db, draft[3]["customer_id"], "220")
    act("approve", other)
    monkeypatch.setattr(lc, "locked_facts", original)
    act("sync", other, 409)
    act("unapprove", checker, 409)
    monkeypatch.setattr(lc, "locked_facts", provider)
    if undo:
        act("unapprove", other, 403)
        act("unapprove", checker)
        act("void", maker)
        assert read()["status"] == "void"
    else:
        act("sync", other)
        assert read()["status"] == "partial"
        act("sync", other, 409)
        act("close", other, 409)
        sequence = 2
        act("sync", other)
        assert read()["status"] == "completed"
        monkeypatch.setattr(lc, "locked_facts", original)
        act("close", other, 409)
        monkeypatch.setattr(lc, "locked_facts", provider)
        act("close", other)
        assert read()["status"] == "closed"
    act("submit", maker, 409)


def _ledger(db, o):
    from datetime import UTC, datetime, timedelta
    from decimal import Decimal

    from yihe_api.quotations import credit

    now = datetime.now(UTC)
    converted = {
        UUID(x["id"]): Decimal("0") for h in credit.holds(db, o) for x in h.evidence["lines"]
    }
    return credit.Ledger(
        o.company_id,
        o.customer_id,
        o.id,
        o.version_no,
        o.amount_incl_tax,
        o.payment_term_days,
        uuid4(),
        now,
        now + timedelta(minutes=1),
        True,
        {},
        converted,
    )


def set_limit(db, customer, value):
    from decimal import Decimal

    from yihe_api.master_data.customer_models import CustomerProfile
    from yihe_api.master_data.models import BusinessPartner

    p = db.get_one(CustomerProfile, UUID(customer))
    db.get_one(BusinessPartner, p.business_partner_id).credit_limit = Decimal(value)


def test_concurrent_customer_credit(draft, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from yihe_api.quotations import credit, lifecycle

    client, maker, other, user, reviewer, first, _ = build_converted(draft, monkeypatch, True)
    second = build_converted(draft, monkeypatch, True, (reviewer, other))[5]
    with session_factory().begin() as db:
        set_limit(db, draft[3]["customer_id"], "300")
        third, _, finance = create_user(db, user.company_id, verified=True)
        grant(db, third, "customer.view", "company")
        for person in (db.get_one(User, user.id), db.get_one(User, reviewer.id), third):
            for code in "view submit approve credit_view credit_approve".split():
                grant(db, person, "sales_order." + code, "company")
    monkeypatch.setattr(credit, "locked_ledger", _ledger)

    def facts(db, o, action):
        return lifecycle.Facts(
            o.company_id,
            o.customer_id,
            o.id,
            o.version_no,
            o.amount_incl_tax,
            o.payment_term_days,
            uuid4(),
            datetime.now(UTC),
            {g: "passed" for g in lifecycle.GATES.get(action, ())},
        )

    monkeypatch.setattr(lifecycle, "locked_facts", facts)
    paths = ["/api/v1/sales-orders/" + x for x in [first, second]]
    keys = [str(uuid4()), str(uuid4())]
    for path in paths:
        res = write(client, maker, "POST", path + "/submit", dict(version_no=1, reason="fixture"))
        assert res.status_code == 200, res.text
    payload = dict(version_no=2, reason="fixture")

    def send(i):
        return write(client, other, "POST", paths[i] + "/approve", payload, keys[i])

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(send, [0, 1]))
    codes = [x.status_code for x in results]
    assert sorted(codes) == [200, 409], [x.text for x in results]
    i = codes.index(409)
    path = paths[i]
    token = results[i].headers["X-Approval-Request-Id"]
    assert send(i).headers["X-Approval-Request-Id"] == token
    assert send(1 - i).headers["Idempotency-Replayed"] == "true"

    def log():
        return client.get(path + "/credit/history", headers=finance).json()

    assert len(log()) == 1 and log()[0]["excess"] == "140.00", log()
    data = dict(
        payload,
        request_id=token,
        decision="approve",
        valid_until=(datetime.now(UTC) + timedelta(hours=1)).isoformat(),
    )
    for who in [maker, other]:
        assert write(client, who, "POST", path + "/credit/decision", data).status_code == 403
    key = str(uuid4())
    for _ in range(2):
        res = write(client, finance, "POST", path + "/credit/decision", data, key)
        assert res.status_code == 200, res.text
    assert client.get(path, headers=other).json()["status"] == "pending_approval"
    assert send(i).status_code == 409
    keys[i] = str(uuid4())
    res = send(i)
    assert res.status_code == 200, res.text
    assert [x["kind"] for x in log()] == ["hold", "decision", "request"]


@pytest.fixture
def stock_tables():
    with session_factory().begin() as db:
        db.execute(
            text("""CREATE TABLE t036_balance (
            company uuid, warehouse uuid, sku uuid, capacity numeric(18,4), held numeric(18,4),
            ver integer, PRIMARY KEY(company,warehouse,sku), CHECK(held BETWEEN 0 AND capacity))""")
        )
        db.execute(
            text("""CREATE TABLE t036_serial (
            company uuid, warehouse uuid, sku uuid, id uuid PRIMARY KEY, status text)""")
        )
    yield
    with session_factory().begin() as db:
        db.execute(text("DROP TABLE t036_balance,t036_serial"))


@pytest.mark.parametrize("mode", ["quantity", "serial"])
def test_reservation_race(draft, monkeypatch, stock_tables, mode):
    from datetime import UTC, datetime, timedelta
    from decimal import Decimal
    from threading import Barrier

    from yihe_api.errors import ApiError
    from yihe_api.quotations import credit, lifecycle
    from yihe_api.quotations import reservation as rs
    from yihe_api.warehouses.models import Warehouse
    from yihe_api.warehouses.service import assert_warehouse_can_disable

    client, maker, other, user, reviewer, first, lines = build_converted(draft, monkeypatch, True)
    sku = lines[0].sku_id
    company = user.company_id
    wid, sn = uuid4(), uuid4()
    orders = [(first, lines)]
    for _ in range(9):
        pair = build_converted(draft, monkeypatch, True, (reviewer, other))
        orders.append((pair[5], pair[6]))
    paths = ["/api/v1/sales-orders/" + x[0] for x in orders]
    workers = []
    with session_factory().begin() as db:
        set_limit(db, draft[3]["customer_id"], "5000")
        db.get_one(ProductSKU, sku).tracking_mode = mode
        db.add(
            Warehouse(
                id=wid,
                company_id=company,
                warehouse_no="TEST",
                name="Test",
                created_by=user.id,
                updated_by=user.id,
            )
        )
        for person in (db.get_one(User, user.id), db.get_one(User, reviewer.id)):
            for code in "view submit approve".split():
                grant(db, person, "sales_order." + code, "company")
        for _ in range(10):
            person, _, who = create_user(db, company, verified=True)
            for code in (
                "customer.view",
                "sales_order.view",
                "sales_order.reserve",
                "sales_order.release",
            ):
                grant(db, person, code, "company")
            workers.append(who)
        params = dict(c=company, w=wid, s=sku, i=sn)
        db.execute(text("INSERT INTO t036_balance VALUES(:c,:w,:s,1,0,1)"), params)
        db.execute(text("INSERT INTO t036_serial VALUES(:c,:w,:s,:i,'available')"), params)
    monkeypatch.setattr(credit, "locked_ledger", _ledger)

    def facts(db, o, action):
        return lifecycle.Facts(
            o.company_id,
            o.customer_id,
            o.id,
            o.version_no,
            o.amount_incl_tax,
            o.payment_term_days,
            uuid4(),
            datetime.now(UTC),
            {g: "passed" for g in lifecycle.GATES.get(action, ())},
            delivered={k: Decimal(0) for k in rs.order_lines(db, o)},
        )

    monkeypatch.setattr(lifecycle, "locked_facts", facts)
    monkeypatch.setattr(rs, "locked_facts", facts)
    for path in paths:
        for who, act, v in [(maker, "submit", 1), (other, "approve", 2)]:
            res = write(client, who, "POST", path + "/" + act, dict(reason="test", version_no=v))
            assert res.status_code == 200, res.text

    def stock(db, c, w, s, serials):
        p = dict(c=c, w=w, s=s)
        cap, held, ver = db.execute(
            text("""SELECT capacity,held,ver FROM t036_balance
            WHERE company=:c AND warehouse=:w AND sku=:s FOR UPDATE"""),
            p,
        ).one()
        states = {
            k: (w, s, state)
            for k, state in db.execute(
                text("""SELECT id,status FROM t036_serial
          WHERE company=:c AND warehouse=:w AND sku=:s ORDER BY id FOR UPDATE"""),
                p,
            )
            if k in serials
        }
        now = datetime.now(UTC)
        return rs.Stock(
            c, w, s, ver, uuid4(), now, now + timedelta(minutes=1), cap, Decimal(0), held, states
        )

    def adjust(db, f, delta, serials):
        p = dict(c=f.company, w=f.warehouse, s=f.sku, v=f.version, d=delta)
        if not db.scalar(
            text("""UPDATE t036_balance SET held=held+:d,ver=ver+1
           WHERE company=:c AND warehouse=:w AND sku=:s AND ver=:v
           AND held+:d BETWEEN 0 AND capacity RETURNING ver"""),
            p,
        ):
            return False
        for serial in serials:
            status = "reserved" if delta > 0 else "available"
            if not db.scalar(
                text("""UPDATE t036_serial SET status=:status WHERE id=:i AND
              status<>:status RETURNING id"""),
                dict(i=serial, status=status),
            ):
                return False
        return True

    versions = [3] * 10

    def body(i):
        item = dict(line_id=str(orders[i][1][0].id), warehouse_id=str(wid), quantity="1")
        if mode == "serial":
            item["serial_id"] = str(sn)
        return dict(version_no=versions[i], reason="test", items=[item])

    def send(i, key):
        return write(client, workers[i], "POST", paths[i] + "/reserve", body(i), key)

    def view(i):
        return client.get(paths[i] + "/reservations", headers=workers[i]).json()

    assert write(client, maker, "POST", paths[0] + "/reserve", body(0)).status_code == 403
    assert send(0, str(uuid4())).status_code == 409
    monkeypatch.setattr(rs, "locked_stock", stock)
    monkeypatch.setattr(rs, "adjust", adjust)
    multi = body(0)
    multi["items"].append(dict(multi["items"][0], line_id=str(lines[1].id)))
    key = str(uuid4())
    for _ in range(2):
        conflict = write(client, workers[0], "POST", paths[0] + "/reserve", multi, key)
        assert conflict.status_code == 409
        assert [x["field"] for x in conflict.json()["field_errors"]] == ["lines.1", "lines.2"]

    assert not view(0)["active"]
    for count in (2, 10):
        barrier = Barrier(count)
        keys = [str(uuid4()) for _ in range(count)]

        def run(i, keys=keys, barrier=barrier):
            barrier.wait(timeout=20)
            return send(i, keys[i])

        with ThreadPoolExecutor(count) as pool:
            results = list(pool.map(run, range(count)))
        codes = [x.status_code for x in results]
        assert sorted(codes) == [200] + [409] * (count - 1), [x.text for x in results]
        i = codes.index(200)
        assert send(i, keys[i]).headers["Idempotency-Replayed"] == "true"
        versions[i] += 1
        current = view(i)
        assert len(current["active"]) == 1
        assert current["lines"][0]["reserved"] == "1.0000"
        assert client.get(paths[i], headers=maker).json()["status"] == "executing"
        with session_factory().begin() as db:
            assert db.scalar(text("SELECT held FROM t036_balance")) == 1
            with pytest.raises(ApiError):
                assert_warehouse_can_disable(db, company, wid)

        def free(q, i=i):
            entry = view(i)["active"][0]
            data = dict(
                reason="test", version_no=versions[i], reservation_id=entry["id"], quantity=q
            )
            key = str(uuid4())
            for _ in range(2):
                res = write(client, workers[i], "POST", paths[i] + "/release", data, key)
                assert res.status_code == 200, res.text
            versions[i] += 1

        if mode == "quantity":
            free("0.4")
            assert view(i)["active"][0]["quantity"] == "0.6000"
            free("0.6")
        else:
            free("1")
        assert not view(i)["active"]
        assert client.get(paths[i], headers=maker).json()["status"] == "executing"
        with session_factory().begin() as db:
            assert db.scalar(text("SELECT held FROM t036_balance")) == 0
            assert db.scalar(text("SELECT status FROM t036_serial")) == "available"

    # Opposite item order on two warehouses, with a failure on the final balance.
    if mode == "quantity":
        wid2 = uuid4()
        with session_factory().begin() as db:
            db.add(
                Warehouse(
                    id=wid2,
                    company_id=company,
                    warehouse_no="TEST2",
                    name="Second",
                    created_by=user.id,
                    updated_by=user.id,
                )
            )
            db.execute(
                text("INSERT INTO t036_balance VALUES(:c,:w,:s,1,0,1)"),
                dict(c=company, w=wid2, s=sku),
            )

        def both(j):
            b = body(j)
            b["items"].append(
                dict(b["items"][0], line_id=str(orders[j][1][1].id), warehouse_id=str(wid2))
            )
            if j:
                b["items"].reverse()
            return write(client, workers[j], "POST", paths[j] + "/reserve", b)

        def fail_last(db, f, delta, serials):
            return f.warehouse != max(wid, wid2) and adjust(db, f, delta, serials)

        monkeypatch.setattr(rs, "adjust", fail_last)
        assert both(0).status_code == 409
        with session_factory().begin() as db:
            assert db.scalar(text("SELECT sum(held) FROM t036_balance")) == 0
        assert not view(0)["active"]
        monkeypatch.setattr(rs, "adjust", adjust)
        with ThreadPoolExecutor(2) as pool:
            result = list(pool.map(both, [0, 1]))
        assert sorted(x.status_code for x in result) == [200, 409]
        winner = next(j for j, x in enumerate(result) if x.status_code == 200)
        assert view(winner)["logistics"] == "已锁定"
    else:
        winner = 0
        assert send(winner, str(uuid4())).status_code == 200
    # Only the reservation terminal transition is simulated. No shipment is posted.
    entry = view(winner)["active"][0]
    rid = UUID(entry["id"])
    start = Barrier(2)

    def terminal(consumed):
        start.wait(timeout=20)
        with session_factory().begin() as db:
            row = db.get_one(rs.R, rid, with_for_update=True)
            try:
                rs.finish(row, user.id, datetime.now(UTC), consumed)
            except rs.FinalFailure:
                return False
            db.flush()
            return True

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(terminal, [False, True])) == [False, True]
    with pytest.raises(IntegrityError), session_factory().begin() as db:
        db.execute(text("UPDATE stock_reservation SET status='active' WHERE id=:id"), dict(id=rid))


def test_quotation_print(draft, monkeypatch):
    import hashlib

    from yihe_api.quotations import print_data
    from yihe_api.quotations.models import DocumentRender, PrintJob

    client, maker, other, payload = draft

    def post(path, data):
        return write(client, maker, "POST", path, data, str(uuid4()))

    path = URL + "/" + post(URL, payload).json()["resource_id"]
    v = client.get(path, headers=maker).json()
    data = {"revision_id": v["version_id"], "version_no": 1}
    assert post(path + "/render", data).status_code == 409
    url = path.replace("/quotations/", "/documents/quotation/") + "/print-preview"
    key = str(uuid4())
    res = write(client, maker, "POST", url, data, key)
    assert res.status_code == 202, res.text
    jid = res.json()["resource_id"]
    assert write(client, maker, "POST", url, data, key).json()["resource_id"] == jid
    pdf = b"%PDF-1.7 synthetic\n%%EOF"
    with session_factory().begin() as db:
        assert print_data.process(db, lambda *_: b"partial")
    with session_factory().begin() as db:
        assert db.get_one(PrintJob, UUID(jid)).attempts == 1
        assert print_data.process(db, lambda *_: pdf)
    target = URL.rsplit("/", 1)[0] + "/document-renders/" + jid
    assert client.get(target, headers=maker).json()["sha256"] == hashlib.sha256(pdf).hexdigest()
    assert client.get(target + "/pdf", headers=maker).content == pdf
    assert client.get(target + "/pdf", headers=other).status_code in (403, 404)
    with session_factory().begin() as db:
        row = db.scalars(select(DocumentRender).where(DocumentRender.job_id == UUID(jid))).one()
        assert row.snapshot["totals"] == ["100.00", "10.00", "110.00"]
        assert "price_version" not in str(row.snapshot)
    monkeypatch.setattr(print_data, "approval", lambda *_: True)
    monkeypatch.setattr(print_data, "missing", lambda *_: [])
    from yihe_api.quotations import print_api

    monkeypatch.setattr(print_api, "approval", print_data.approval)
    monkeypatch.setattr(print_api, "missing", print_data.missing)
    monkeypatch.setattr(print_api, "approval", lambda *_: "UNKNOWN")
    assert post(path + "/render", data).status_code == 409
    monkeypatch.setattr(print_api, "approval", print_data.approval)
    original = post(path + "/render", data).json()["resource_id"]
    assert post(path + "/render", data).json()["resource_id"] == original
    with session_factory().begin() as db:
        with monkeypatch.context() as ctx:
            ctx.setattr(print_data, "approval", lambda *_: "UNKNOWN")
            assert print_data.process(db, lambda *_: pytest.fail("unexpected rendering"))
    with session_factory().begin() as db:
        assert db.get_one(PrintJob, UUID(original)).status == "queued"
        assert print_data.process(db, lambda *_: pdf)

    from sqlalchemy.exc import DBAPIError

    with pytest.raises(DBAPIError), session_factory().begin() as db:
        db.execute(text("DELETE FROM document_render WHERE job_id=:id"), {"id": UUID(original)})
    with pytest.raises(DBAPIError), session_factory().begin() as db:
        db.execute(
            text("UPDATE document_render SET sha256='bad' WHERE job_id=:id"), {"id": UUID(original)}
        )
    assert client.get(target + "/pdf", headers=maker).content == pdf


def test_template_freeze(draft):
    from sqlalchemy.exc import DBAPIError

    client, maker, _, payload = draft
    with session_factory().begin() as db:
        sku = db.get_one(ProductSKU, UUID(str(payload["lines"][0]["sku_id"])))
        grant(db, db.get_one(User, sku.created_by), "template.manage", "company")

    def publish(n):
        return write(
            client,
            maker,
            "POST",
            "/api/v1/quotation-templates/publish",
            {"language": "zh", "version_no": n, "show_sku": bool(n)},
            str(uuid4()),
        )

    first = publish(0)
    assert first.status_code == 200, first.text
    saved = write(client, maker, "POST", URL, payload, str(uuid4()))
    path = URL + "/" + saved.json()["resource_id"]
    assert publish(0).status_code == 409
    assert publish(1).status_code == 200
    h = client.get(path, headers=maker).json()["header"]
    assert h["edition"] == 1 and not h["show_sku"]
    with pytest.raises(DBAPIError), session_factory().begin() as db:
        db.execute(
            text("UPDATE print_template SET show_sku=true WHERE id=:id"),
            {"id": UUID(first.json()["resource_id"])},
        )


def test_catalog_boundary(draft):
    from yihe_api.quotations.models import PrintTemplate

    client, maker, _, payload = draft
    prefix = "/api/v1/"
    endpoint = prefix + "quotation-templates/publish"
    assert client.get(prefix + "print-catalog", headers=maker).status_code == 403
    with session_factory().begin() as db:
        sku = db.get_one(ProductSKU, UUID(str(payload["lines"][0]["sku_id"])))
        grant(db, db.get_one(User, sku.created_by), "template.manage", "company")
        db.add(
            PrintTemplate(
                company_id=sku.company_id,
                language="zh",
                edition=90,
                show_sku=True,
                published=True,
                logo={},
                created_by=sku.created_by,
                updated_by=sku.created_by,
                document_type="SALES.ORDER",
                template_code="SALES.ORDER.CUSTOMER.A4",
            )
        )
    assert client.get(prefix + "quotation-templates", headers=maker).json() == []
    body = {"version_no": 0, "language": "zh"}
    bad = write(
        client,
        maker,
        "POST",
        endpoint,
        {**body, "template_code": "SALES.ORDER.CUSTOMER.A4"},
        str(uuid4()),
    )
    assert bad.status_code in (400, 422)

    assert (
        client.post(
            "/api/v1/documents/order/" + str(uuid4()) + "/render", headers=maker, json={}
        ).status_code
        == 404
    )

    def publish(key):
        return write(client, maker, "POST", endpoint, body, key)

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(publish, [str(uuid4()), str(uuid4())]))
    assert sorted(x.status_code for x in results) == [200, 409]
    key = str(uuid4())
    for _ in range(2):
        result = write(
            client, maker, "POST", endpoint, {**body, "version_no": 1, "is_active": False}, key
        )
        assert result.status_code == 200, result.text
    records = client.get(prefix + "print-catalog", headers=maker).json()
    assert len(records["history"]) == 3
    assert len([x for x in records["entries"] if x["state"] == "LIVE"]) == 1
    saved = write(client, maker, "POST", URL, payload, str(uuid4()))
    path = URL + "/" + saved.json()["resource_id"]
    assert client.get(path, headers=maker).json()["header"]["edition"] == 0


def test_low_preapproval_binding(draft):
    from yihe_api.pricing.models import ProductOwnerAssignment
    from yihe_api.pricing.policy import business_date

    client, maker, _, payload = draft
    payload["lines"][0]["unit_price"] = "80"
    with session_factory().begin() as db:
        sku = db.get_one(ProductSKU, UUID(payload["lines"][0]["sku_id"]))
        user = db.get_one(User, sku.created_by)
        admin, _, assigner = create_user(db, sku.company_id, verified=True)
        for code in ("customer.view", "quotation.approve", "quotation.assign_shipment"):
            grant(db, admin, code, "company")
        for code in ("quotation.approve", "quotation.low_price"):
            grant(db, user, code, "company")
        db.add(
            ProductOwnerAssignment(
                company_id=sku.company_id,
                sku_id=sku.id,
                product_owner_user_id=user.id,
                effective_from=business_date(),
                created_by=user.id,
                updated_by=user.id,
            )
        )
        owner = str(user.id)
    path = URL + "/low-requests"
    pre = write(client, maker, "POST", path, dict(quote=payload, version_no=0, reason="test"))
    assert pre.status_code == 200, pre.text
    stream = pre.json()["resource_id"]
    path += "/" + stream
    sign = dict(action="approve", line_no=1, reason="project", version_no=1)
    assert write(client, maker, "POST", path, sign).status_code == 409
    assignment = dict(action="assign", owner_id=owner, reason="dispatch", version_no=1)
    assert write(client, maker, "POST", path, assignment).status_code == 403
    assigned = write(client, assigner, "POST", path, assignment)
    assert assigned.status_code == 200, assigned.text
    res = write(client, maker, "POST", path, dict(sign, version_no=2))
    assert res.status_code == 200, res.text
    payload["low_request_id"] = stream
    assert write(client, maker, "POST", URL, dict(payload, project="changed")).status_code == 409
    result = write(client, maker, "POST", URL, payload)
    assert result.status_code == 201, result.text
    assert write(client, maker, "POST", URL, payload).status_code == 409
    saved = client.get(URL + "/" + result.json()["resource_id"], headers=maker).json()
    with session_factory().begin() as db:
        d = db.get_one(PriceSnapshot, UUID(saved["lines"][0]["price_snapshot_id"])).decision
        assert d["self_approved_by_product_owner"] and d["approved_by"] == owner
        assert db.scalar(
            select(AuditLog.id).where(AuditLog.action == "quotation.low_self_approved")
        )


def test_joint_approval(draft, monkeypatch):
    from dataclasses import replace
    from datetime import UTC, datetime, timedelta
    from decimal import Decimal

    from yihe_api.quotations import joint, print_data

    client, maker, _, _ = draft
    path, rid, company, customer, other = build_converted(draft, monkeypatch, joint_only=True)
    now = datetime.now(UTC)
    facts = joint.Facts(
        company,
        customer,
        UUID(rid),
        now,
        now + timedelta(hours=1),
        uuid4(),
        Decimal("9999999999999999"),
        Decimal(0),
        Decimal(1),
        uuid4(),
        "standard",
        True,
        Decimal(0),
        Decimal("0.3"),
        False,
        False,
        False,
    )
    url = path + "/approval"

    def read():
        return client.get(url + "?revision_id=" + rid, headers=maker).json()

    assert read()["gates"]["credit"] == "unknown"
    monkeypatch.setattr(joint, "locked_facts", lambda *_: facts)
    with session_factory().begin() as db:
        person, _, second = create_user(db, company, verified=True)
        for code in (
            "customer.view",
            "quotation.create",
            "quotation.approve",
            "quotation.terms_business",
        ):
            grant(db, person, code, "company")

    def post(who, n, action, gate=None, key=None):
        return write(
            client,
            who,
            "POST",
            url,
            dict(revision_id=rid, version_no=n, action=action, gate=gate, reason="synthetic"),
            key or str(uuid4()),
        )

    key = str(uuid4())
    res = post(maker, 0, "submit", key=key)
    assert res.status_code == 200, res.text
    assert post(maker, 0, "submit", key=key).headers["Idempotency-Replayed"] == "true"
    assert post(maker, 1, "approve", "terms.finance").status_code == 403
    assert post(other, 1, "approve", "terms.finance").status_code == 200
    assert post(other, 2, "approve", "terms.business").status_code == 403
    assert post(second, 2, "reject", "terms.business").status_code == 200
    assert read()["status"] == "rejected"
    assert post(maker, 3, "submit").status_code == 200
    for n, gate in enumerate(
        [
            "credit.excess",
            "credit.overdue",
            "terms.finance",
            "terms.business",
            "special.finance",
            "special.business",
        ],
        4,
    ):
        result = post(second if gate.endswith("business") else other, n, "approve", gate)
        assert result.status_code == 200, result.text
    assert read()["status"] == "approved"
    with session_factory().begin() as db:
        assert print_data.approval(db, db.get_one(Revision, UUID(rid)))
    saved = facts
    facts = replace(facts, ar=None)
    assert read()["status"] == "stale"
    with session_factory().begin() as db:
        assert not print_data.approval(db, db.get_one(Revision, UUID(rid)))
    facts = saved
    assert post(maker, 10, "withdraw").status_code == 200
    assert read()["status"] == "withdrawn"
    with pytest.raises(IntegrityError), session_factory().begin() as db:
        db.execute(
            text("DELETE FROM quotation_approval_event WHERE stream_id=:rid"), {"rid": UUID(rid)}
        )


def test_contract_missing_approval_and_revision(draft, monkeypatch):
    from types import SimpleNamespace

    from yihe_api.pricing.policy import business_date
    from yihe_api.quotations import joint
    from yihe_api.quotations.models import Quotation

    client, maker, _, payload = draft
    payload["valid_until"] = str(business_date())
    qid = write(client, maker, "POST", URL, payload).json()["resource_id"]
    path = URL + "/" + qid
    source = client.get(path, headers=maker).json()
    url = path + "/contract-drafts"
    with session_factory().begin() as db:
        q = db.get_one(Quotation, UUID(qid))
        for code in ("contract.view", "contract.generate", "contract.edit_business_fields"):
            grant(db, db.get_one(User, q.created_by), code, "company")
    body = dict(
        version_no=1,
        quotation_version_id=source["version_id"],
        template_code="SALES.CONTRACT.CUSTOMER.A4",
        language="zh",
        confirm_party_details=True,
    )
    assert write(client, maker, "POST", url, body).status_code == 409
    with session_factory().begin() as db:
        assert db.scalar(select(AuditLog.id).where(AuditLog.action == "contract.rejected"))
    proof = SimpleNamespace(id=uuid4())
    monkeypatch.setattr(joint, "current", lambda *_: proof)
    res = write(client, maker, "POST", url, body)
    assert res.status_code == 201, res.text
    detail = "/api/v1/sales-contracts/" + res.json()["resource_id"]
    frozen = client.get(detail, headers=maker).json()
    assert frozen["parties"]["buyer"]["confirmed_by"]
    assert (
        write(client, maker, "POST", path + "/versions", {**payload, "version_no": 1}).status_code
        == 200
    )
    assert (
        write(
            client, maker, "PUT", detail, dict(version_no=1, reason="stale", delivery_address="new")
        ).status_code
        == 409
    )
    saved = client.get(detail, headers=maker).json()
    assert saved["source_stale"] and saved["snapshot"] == frozen["snapshot"]
    assert saved["lines"] == frozen["lines"] and saved["parties"] == frozen["parties"]


def exercise_contracts(client, maker, path, rid, other):
    from sqlalchemy.exc import DBAPIError
    from yihe_api.quotations.models import Quotation

    base = "/api/v1/sales-contracts"
    url = path + "/contract-drafts"
    data = dict(
        quotation_version_id=rid,
        version_no=1,
        language="zh",
        template_code="SALES.CONTRACT.CUSTOMER.A4",
    )
    assert write(client, maker, "POST", url, data).status_code == 403
    with session_factory().begin() as db:
        q = db.get_one(Quotation, UUID(path.split("/")[-1]))
        for code in ("contract.generate", "contract.view", "contract.edit_business_fields"):
            grant(db, db.get_one(User, q.created_by), code, "company")
    assert (
        write(
            client, maker, "POST", url, {**data, "quotation_version_id": str(uuid4())}
        ).status_code
        == 409
    )
    key = str(uuid4())
    first = write(client, maker, "POST", url, data, key)
    assert first.status_code == 201, first.text
    assert write(client, maker, "POST", url, data, key).headers["Idempotency-Replayed"] == "true"
    assert write(client, maker, "POST", url, {**data, "language": "en"}, key).status_code == 409
    assert write(client, maker, "POST", url, data).status_code == 409
    second = write(
        client,
        maker,
        "POST",
        url,
        {**data, "additional_reason": "alternate", "language": "bilingual"},
    )
    assert second.status_code == 201, second.text
    assert len(client.get(base, headers=maker).json()) == 2
    detail = base + "/" + first.json()["resource_id"]
    assert client.get(detail, headers=other).status_code in (403, 404)
    old = client.get(detail, headers=maker).json()
    assert old["quotation_version_id"] == rid and len(old["lines"]) == 2
    assert old["amount_incl_tax"] == client.get(path, headers=maker).json()["amount_incl_tax"]
    assert (
        "language_precedence"
        in client.get(base + "/" + second.json()["resource_id"], headers=maker).json()["snapshot"][
            "missing"
        ]
    )
    edit = dict(version_no=1, delivery_address="Synthetic", reason="synthetic")
    assert write(client, maker, "PUT", detail, {**edit, "status": "signed"}).status_code in (
        400,
        422,
    )
    assert (
        write(client, maker, "PUT", detail, {**edit, "contact_id": str(uuid4())}).status_code == 409
    )
    with ThreadPoolExecutor(2) as pool:
        assert sorted(
            pool.map(
                lambda _: write(client, maker, "POST", detail + "/versions", edit).status_code,
                range(2),
            )
        ) == [200, 409]
    assert client.get(detail, headers=maker).json()["snapshot"]["delivery_address"] == "Synthetic"
    hist = client.get(detail + "?version_no=1", headers=maker).json()
    for k in ("lines", "parties", "snapshot", "created_at"):
        assert old[k] == hist[k]
    for stmt in (
        "UPDATE sales_contract_version SET reason='changed' WHERE contract_id=:id",
        "DELETE FROM contract_party_snapshot WHERE contract_version_id IN "
        "(SELECT id FROM sales_contract_version WHERE contract_id=:id)",
        "UPDATE sales_contract_line SET quantity=1 WHERE contract_version_id IN "
        "(SELECT id FROM sales_contract_version WHERE contract_id=:id)",
    ):
        with pytest.raises(DBAPIError), session_factory().begin() as db:
            db.execute(text(stmt), dict(id=UUID(first.json()["resource_id"])))
    # Synthetic current formal contracts only in a rollback-only transaction.
    with session_factory()() as db:
        insert = text("""INSERT INTO sales_contract
        (company_id,contract_no,quotation_id,quotation_version_id,customer_id,language,
        contract_type,status,is_current,currency_code,created_by,updated_by,
        amount_excl_tax,tax_amount,amount_incl_tax)
        SELECT company_id,:number,quotation_id,quotation_version_id,customer_id,language,
        'main','signed',true,currency_code,created_by,updated_by,
        amount_excl_tax,tax_amount,amount_incl_tax FROM sales_contract WHERE id=:id RETURNING id""")
        signed = db.scalar(insert, dict(number="TEST-A", id=UUID(first.json()["resource_id"])))
        with pytest.raises(IntegrityError), db.begin_nested():
            db.execute(insert, dict(number="TEST-B", id=UUID(second.json()["resource_id"])))
        with pytest.raises(DBAPIError), db.begin_nested():
            db.execute(
                text("UPDATE sales_contract SET status='void',is_current=false WHERE id=:id"),
                dict(id=signed),
            )
        db.rollback()
    return detail, data


def test_joint_pdf_conversion_boundary(draft, monkeypatch):
    from datetime import UTC, datetime, timedelta
    from decimal import Decimal

    from yihe_api.quotations import conversion, joint, print_api, print_data

    client, maker, _, _ = draft
    original = conversion.locked_evidence
    path, rid, company, customer, other = build_converted(draft, monkeypatch, joint_only=True)
    monkeypatch.setattr(conversion, "locked_evidence", original)
    url = path + "/approval"
    now = datetime.now(UTC)
    facts = joint.Facts(
        company,
        customer,
        UUID(rid),
        now,
        now + timedelta(hours=1),
        uuid4(),
        Decimal(0),
        Decimal(0),
        Decimal(0),
        uuid4(),
        "standard",
        True,
        Decimal(1),
        Decimal(1),
        False,
        False,
        False,
    )
    monkeypatch.setattr(joint, "locked_facts", lambda *_: facts)
    with session_factory().begin() as db:
        person, _, second = create_user(db, company, verified=True)
        for code in (
            "customer.view",
            "quotation.create",
            "quotation.approve",
            "quotation.terms_business",
        ):
            grant(db, person, code, "company")

    def send(who, n, action, gate=None):
        return write(
            client,
            who,
            "POST",
            url,
            dict(revision_id=rid, version_no=n, action=action, gate=gate, reason="synthetic"),
        )

    assert send(maker, 0, "submit").status_code == 200
    pending = client.get(url + "?revision_id=" + rid, headers=maker).json()["pending"]
    assert "terms.finance" in pending
    with ThreadPoolExecutor(2) as pool:
        assert sorted(
            pool.map(lambda _: send(other, 1, "approve", "terms.finance").status_code, range(2))
        ) == [200, 409]
    pending.remove("terms.finance")
    for n, g in enumerate(pending, 2):
        assert send(second if g.endswith("business") else other, n, "approve", g).status_code == 200
    monkeypatch.setattr(print_data, "missing", lambda *_: [])
    monkeypatch.setattr(print_api, "missing", lambda *_: [])
    request = write(client, maker, "POST", path + "/render", dict(revision_id=rid, version_no=1))
    assert request.status_code == 202, request.text
    with session_factory().begin() as db:
        assert print_data.process(db, lambda *_: b"%PDF-1.7 synthetic\n%%EOF")
    data = dict(version_no=1, version_id=rid)
    target = path + "/convert-to-order"
    assert write(client, maker, "POST", target, data).status_code == 409

    def delivered(db, v, approval_id, job_id, sha):
        assert str(v.id) == rid and str(job_id) == request.json()["resource_id"] and len(sha) == 64
        return uuid4(), uuid4()

    detail, contract_input = exercise_contracts(client, maker, path, rid, other)
    monkeypatch.setattr(conversion, "locked_delivery", delivered)
    res = write(client, maker, "POST", target, data)
    assert res.status_code == 201, res.text
    assert client.get(detail, headers=maker).json()["source_stale"]
    assert (
        write(
            client,
            maker,
            "POST",
            path + "/contract-drafts",
            {**contract_input, "additional_reason": "late"},
        ).status_code
        == 409
    )
    assert write(client, maker, "POST", target, data).status_code == 409


@pytest.mark.parametrize("governed", [False, True])
def test_contract_content_approval_binding(draft, monkeypatch, governed):
    from types import SimpleNamespace

    from yihe_api.pricing.policy import business_date
    from yihe_api.quotations import joint
    from yihe_api.quotations.models import Quotation

    client, maker, _, payload = draft
    payload["valid_until"] = str(business_date())
    qid = write(client, maker, "POST", URL, payload).json()["resource_id"]
    path = URL + "/" + qid
    source = client.get(path, headers=maker).json()
    with session_factory().begin() as db:
        q = db.get_one(Quotation, UUID(qid))
        author = db.get_one(User, q.created_by)
        for code in (
            "contract.view",
            "contract.generate",
            "contract.edit_business_fields",
            "contract.template_manage",
            "contract.template_legal",
            "contract.translation_review",
        ):
            grant(db, author, code, "company")
        reviewer, _, legal = create_user(db, q.company_id, verified=True)
        for code in (
            "contract.template_legal",
            "contract.translation_review",
            "contract.view",
            "quotation.create",
            "customer.view",
        ):
            grant(db, reviewer, code, "company")
        publisher, _, pub = create_user(db, q.company_id, verified=True)
        grant(db, publisher, "contract.template_publish", "company")
        stranger, _, foreign = create_user(db, create_company(db), verified=True)
        grant(db, stranger, "contract.template_legal", "company")
        if governed:
            for u, perm in (
                (author, "manage"),
                (author, "legal"),
                (reviewer, "legal"),
                (publisher, "publish"),
                (stranger, "legal"),
            ):
                grant(db, u, "contract.clause_" + perm, "company")
            grant(db, author, "contract.edit_clause", "company")
            grant(db, author, "contract.submit", "company")
            grant(db, reviewer, "contract.submit", "company")
            grant(db, reviewer, "contract.approve", "company")
    proof = SimpleNamespace(id=uuid4())
    monkeypatch.setattr(joint, "current", lambda *_: proof)
    body = dict(
        version_no=1,
        quotation_version_id=source["version_id"],
        template_code="SALES.CONTRACT.CUSTOMER.A4",
        language="bilingual",
        confirm_party_details=True,
    )
    c = (
        "/api/v1/sales-contracts/"
        + write(client, maker, "POST", path + "/contract-drafts", body).json()["resource_id"]
    )
    base = "/api/v1/contract-templates"
    fields = "{contract_no} {date} {buyer} {seller} {items} {currency} {total} {payment} {delivery}"
    content = dict(
        code="LAB",
        language="bilingual",
        priority="zh",
        synthetic=False,
        clauses=[
            dict(key="HEADER", zh="合同 " + fields, en="Agreement " + fields),
            dict(key="PRIORITY", zh="{priority}", en="{priority}"),
        ],
    )

    def post(user, url, body, status=200, key=None):
        response = write(client, user, "POST", url, body, key)
        assert response.status_code == status, response.text
        return response.json()

    def issue(sample):
        data = dict(
            version_no=0,
            content={**content, "synthetic": sample, "code": "DEMO" if sample else "LAB"},
        )
        post(pub, base, data, 403)
        tid = post(maker, base, data, 201)["resource_id"]
        rec = next(
            x for x in client.get(base + "?mode=manage", headers=maker).json() if x["id"] == tid
        )
        url = base + "/" + tid + "/actions"

        def step(who, n, action, status=200):
            post(
                who,
                url,
                dict(version_no=n, sha256=rec["sha256"], action=action, reason="法务核对 测试凭据"),
                status,
            )

        if sample:
            step(maker, 1, "submit", 409)
            candidate = dict(template_id=tid, version_no=1)
            result = client.post(c + "/sample-preview", headers=maker, json=candidate).json()
            assert result["status"] == "DRAFT_ONLY"
            post(
                maker,
                c + "/bind-template",
                dict(**candidate, preview_hash=result["preview_hash"], reason="sample"),
                409,
            )
            return tid, step
        step(maker, 1, "submit")
        step(maker, 2, "review", 409)
        step(foreign, 2, "review", 404)
        step(legal, 2, "review")
        step(pub, 3, "activate", 409 if sample else 200)
        return tid, step

    if governed:
        lib = "/api/v1/contract-clauses"
        wording = dict(
            title_zh="争议", title_en="Dispute", body_zh="约定管辖", body_en="Agreed jurisdiction"
        )
        standard = dict(
            code="DISPUTE",
            language="bilingual",
            category="dispute",
            risk_level="HIGH",
            tag="common",
            editable_mode="CONTROLLED_TEXT",
            wording=wording,
            synthetic=False,
        )
        request = dict(version_no=0, content=standard)
        post(pub, lib, request, 403)
        sid = post(maker, lib, request, 201)["resource_id"]
        clause_record = client.get(lib + "?mode=manage", headers=maker).json()[0]
        endpoint = lib + "/" + sid + "/actions"

        def act(who, n, action, status=200):
            post(
                who,
                endpoint,
                dict(
                    version_no=n,
                    action=action,
                    reason="法务核验合成场景",
                    sha256=clause_record["sha256"],
                ),
                status,
            )

        act(maker, 1, "submit")
        act(maker, 2, "review", 409)
        act(foreign, 2, "review", 404)
        act(legal, 2, "review")
        act(pub, 3, "activate")
        content["pack"] = [dict(id=sid, sha256=clause_record["sha256"])]
        changes = {
            "DISPUTE": dict(reason="合成管辖修改", wording={**wording, "body_zh": "变更约定管辖"})
        }
    issue(True)
    tid, step = issue(False)
    choice = dict(version_no=1, template_id=tid)
    if governed:
        choice["edits"] = changes

    def preview():
        return client.post(c + "/template-preview", headers=maker, json=choice).json()

    first = preview()
    assert "en.buyer" in first["missing"] and not first["differences"]
    post(
        maker,
        c + "/translations",
        dict(version_no=1, fields=dict(buyer_en="Sample Buyer"), evidence="sample"),
    )
    item = client.get(c + "/translations", headers=maker).json()[0]
    verify = dict(version_no=1, translation_id=item["id"], sha256=item["sha256"])
    post(maker, c + "/translations/review", verify, 409)
    post(legal, c + "/translations/review", verify)
    bind = c + "/bind-template"
    data = dict(**choice, preview_hash=first["preview_hash"], reason="确认绑定 测试")
    post(maker, bind, data, 409)
    latest = preview()
    assert latest["localized"]["en"]["buyer"] == "Sample Buyer"
    data["preview_hash"] = latest["preview_hash"]
    keys = [str(uuid4()), str(uuid4())]
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda k: write(client, maker, "POST", bind, data, k), keys))
    assert sorted(x.status_code for x in results) == [200, 409], [x.text for x in results]
    key = next(k for k, x in zip(keys, results, strict=True) if x.status_code == 200)
    post(maker, bind, data, key=key)
    post(maker, bind, data, 409)
    if governed:
        plan = latest["governance"]
        assert plan["required"]["LEGAL"] == ["DISPUTE"]
        assert plan["required"]["TRANSLATION_REVIEW"] == ["DISPUTE"]
        assert plan["instances"][0]["diff"] == ["body_zh"]
        assert "T044_PENDING" in plan["blockers"]
        from sqlalchemy.exc import DBAPIError

        with pytest.raises(DBAPIError), session_factory().begin() as db:
            db.execute(
                text("DELETE FROM contract_clause_instance WHERE source_template_id=:id"),
                {"id": UUID(sid)},
            )
        req = c + "/clause-requirements"
        check = client.get(req, headers=maker).json()
        assert (
            check["required"] == plan["required"] and "STALE_CLAUSE_BASIS" not in check["blockers"]
        )
        assert client.get(req, headers=foreign).status_code in (403, 404)
        from yihe_api.quotations import contract_flow as flow

        endpoint = c + "/approvals"

        def current():
            return client.get(endpoint, headers=maker).json()

        before = current()
        assert any("UNKNOWN" in item for item in before["blockers"])
        command = dict(
            action="submit",
            route="SUBMIT",
            version_no=2,
            sequence=0,
            basis=before["basis"],
            comment="合成申请",
        )
        post(maker, endpoint, command, 409)
        assert current()["sequence"] == 0
        assert client.get(endpoint, headers=foreign).status_code in (403, 404)
        # Only the test supplies a verified risk report. No input on the API can do this.
        with monkeypatch.context() as lab:
            simulated = dict(
                before,
                blockers=[],
                routes=["MANAGEMENT"],
                required={"MANAGEMENT": ["LAB"]},
                risk="HIGH",
            )
            lab.setattr(
                flow,
                "assess",
                lambda *_: {
                    k: simulated[k]
                    for k in (
                        "basis",
                        "risk",
                        "required",
                        "routes",
                        "risks",
                        "blockers",
                        "plan_hash",
                    )
                },
            )
            post(legal, endpoint, command)
            post(legal, endpoint, dict(command, action="withdraw", sequence=1))
            post(legal, endpoint, dict(command, sequence=2))
            final = dict(
                command,
                sequence=3,
                action="approve",
                route="MANAGEMENT",
                acknowledge=True,
                exception=True,
            )
            post(maker, endpoint, final, 403)
            post(legal, endpoint, dict(final, acknowledge=False), 409)
            pairs = [str(uuid4()), str(uuid4())]
            with ThreadPoolExecutor(2) as pool:
                replies = list(
                    pool.map(lambda k: write(client, legal, "POST", endpoint, final, k), pairs)
                )
            assert sorted(r.status_code for r in replies) == [200, 409], [r.text for r in replies]
            post(
                legal,
                endpoint,
                final,
                key=pairs[next(i for i, r in enumerate(replies) if r.status_code == 200)],
            )
            result = current()
            assert result["sequence"] == 4 and result["status"] == "approved"
            assert result["history"][-1]["evidence"]["self_approved"]
            with session_factory().begin() as session:
                assert (
                    len(
                        session.scalars(
                            select(AuditLog).where(
                                AuditLog.action == "contract.gm_self_approved",
                                AuditLog.trace_id == result["history"][-1]["trace"],
                            )
                        ).all()
                    )
                    == 1
                )
            for sql in (
                "DELETE FROM contract_approval",
                "UPDATE contract_approval SET comment='changed'",
            ):
                with pytest.raises(DBAPIError), session_factory().begin() as session:
                    session.execute(
                        text(sql + " WHERE contract_id=:id"), {"id": UUID(c.split("/")[-1])}
                    )
        post(
            pub,
            endpoint,
            dict(version_no=4, action="disable", reason="错误摘要应拒绝", sha256=item["sha256"]),
            409,
        )
        act(pub, 4, "disable")
        assert "STANDARD_UNAVAILABLE" in client.get(req, headers=maker).json()["blockers"]
        assert (
            client.post(
                c + "/template-preview", headers=maker, json={**choice, "version_no": 2}
            ).status_code
            == 409
        )
    step(pub, 4, "disable")
    assert (
        client.post(
            c + "/template-preview", headers=maker, json={**choice, "version_no": 2}
        ).status_code
        == 409
    )
    saved = client.get(c, headers=maker).json()
    assert saved["version_no"] == 2 and saved["snapshot"]["binding"] == latest
    assert saved["snapshot"]["template_status"] == "DRAFT_ONLY"
    assert client.get(c + "?version_no=1", headers=maker).json()["template_version"] == 0
