"""P1 handoffs on isolated PostgreSQL. Document line identities are synthetic."""

from datetime import date
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from test_authorization import auth_env as auth_env
from test_authorization import create_user, grant
from test_bank_account_security import key_versions as key_versions
from test_customers import payload
from test_customers import users as users
from test_products import ROOT, batch_action, create, model, product_file, upload
from test_products import catalog as catalog
from test_suppliers import write
from yihe_api.audit.models import AuditLog
from yihe_api.audit.service import Actor
from yihe_api.auth.models import User
from yihe_api.auth.router import session_factory
from yihe_api.bank_accounts.models import CompanyBankAccount
from yihe_api.bank_accounts.security import protect_number
from yihe_api.bank_accounts.snapshots import (
    capture_bank_account_snapshot,
    render_bank_account_snapshot,
)
from yihe_api.pricing import service as pricing
from yihe_api.pricing.models import PriceSnapshot, ProductOwnerAssignment
from yihe_api.pricing.policy import business_date
from yihe_api.products.models import ProductSKU

CUSTOMERS = "/api/v1/customers"
PRICES = "/api/v1/pricing"
DESCRIPTIONS = "/api/v1/product-descriptions"


def test_dual_role_handover_preserves_contact_and_buyer(users):  # noqa: F811
    client, ids, company = users
    employee, admin = ids["admin"]
    with session_factory().begin() as db:
        manager, _, headers = create_user(db, company, verified=True)
        for role in (
            "organization.handover",
            "customer.edit",
            "customer.view",
            "supplier.create",
            "supplier.view",
            "business_partner.edit",
            "business_partner.view",
            "business_partner.create",
        ):
            grant(db, manager, role, "company")
    cid = create(client, admin, CUSTOMERS, payload(employee))
    path = f"{CUSTOMERS}/{cid}"
    contacts = path + "/contacts"
    result = write(
        client,
        admin,
        "POST",
        contacts,
        {"action": "create", "name": "合成联系人", "is_primary": True},
    )
    assert result.status_code == 200, result.text
    contact = result.json()["resource_id"]
    partner = client.get(path, headers=admin).json()["business_partner_id"]
    sid = create(
        client,
        headers,
        "/api/v1/suppliers",
        {"supplier_no": "P1-S", "buyer_id": employee, "business_partner_id": partner},
    )
    current = client.get(path, headers=admin).json()
    assert current["partner"]["partner_type"] == "BOTH"
    assert client.get(contacts, headers=ids["foreign"][1]).status_code == 404
    transfer = {
        "kind": "customer",
        "id": cid,
        "employee_id": ids["finance"][0],
        "reason": "P1 交接",
        "version_no": current["version_no"],
    }
    key = str(uuid4())
    for _ in range(2):
        result = write(client, headers, "POST", "/api/v1/organization/handover", transfer, key)
        assert result.status_code == 200, result.text
    assert result.headers["Idempotency-Replayed"] == "true"
    assert client.get(path, headers=admin).json()["salesperson_id"] == transfer["employee_id"]
    supplier = client.get(f"/api/v1/suppliers/{sid}", headers=headers).json()
    assert supplier["business_partner_id"] == partner and supplier["buyer_id"] == employee
    rows = client.get(contacts, headers=ids["finance"][1]).json()
    assert len(rows) == 1 and rows[0]["is_primary"] and rows[0]["id"] == contact
    with session_factory().begin() as db:
        event = db.scalars(
            select(AuditLog).where(
                AuditLog.entity_id == UUID(cid), AuditLog.action == "customer.transferred"
            )
        ).one()
        assert event.details["handover_reason"] == transfer["reason"]


def test_import_then_tax_change_does_not_rewrite_sku(catalog):  # noqa: F811
    client, maker, reviewer = catalog
    _, category, defaults = model(catalog, "serial")
    batch = upload(client, maker, product_file(2))["batch_id"]
    assert batch_action(client, maker, batch, "submit", 1).status_code == 200
    assert batch_action(client, reviewer, batch, "approve", 2).status_code == 200
    key = str(uuid4())
    for _ in range(2):
        assert batch_action(client, maker, batch, "commit", 3, key=key).status_code == 200
    before = client.get(ROOT + "/skus", headers=maker).json()
    assert len(before) == 2 and all(
        x["tax_version_id"] and x["default_tax_rate"] == "0.1000" and x["tracking_mode"] == "serial"
        for x in before
    )
    update = write(
        client,
        maker,
        "PATCH",
        ROOT + "/category-defaults/" + category,
        {**defaults, "version_no": 2, "tax_rate": "0.12", "tracking_mode": "batch"},
    )
    assert update.status_code == 200, update.text
    assert client.get(ROOT + "/skus", headers=maker).json() == before
    unit = defaults["unit_id"]
    result = write(
        client,
        maker,
        "POST",
        ROOT + f"/units/{unit}/status",
        {"version_no": 1, "active": False, "reason": "P1 引用保护"},
    )
    assert result.status_code == 409
    impact = next(
        x for x in client.get(ROOT + "/unit-impact", headers=maker).json() if x["id"] == unit
    )
    assert set(impact["skus"]) == {x["sku_no"] for x in before}
    assert impact["active"]


def setup_sales(context):
    client, maker, reviewer = context
    base, category, _ = model(context, "quantity")
    sku = create(
        client,
        maker,
        ROOT + "/skus",
        {**base, "manufacturer_part_no": "SYN-P1", "approved_name_en": "Fixture"},
    )
    with session_factory().begin() as db:
        item = db.get_one(ProductSKU, UUID(sku))
        user = db.get_one(User, item.created_by)
        for code in ("customer.create", "business_partner.create", "customer.edit"):
            grant(db, user, code, "company")
        actor = Actor(item.company_id, user.id, user.employee_id)
    customer = create(client, maker, CUSTOMERS, payload(str(actor.employee_id)))
    book = create(client, maker, PRICES + "/lists", {"code": "SYN", "name": "Synthetic"})
    for kind, value, source in (
        ("CHANNEL", "90.00", "INTERNAL_CHANNEL"),
        ("GUIDE_RETAIL", "105.00", "MANUAL"),
        ("MIN_FLOOR", "80.00", "INTERNAL_FLOOR"),
    ):
        vid = create(
            client,
            maker,
            PRICES + "/versions",
            {
                "price_list_id": book,
                "sku_id": sku,
                "price_type": kind,
                "unit_price_excl_tax": value,
                "price_source": source,
                "effective_date": business_date().isoformat(),
            },
        )
        assert (
            write(
                client, reviewer, "POST", f"{PRICES}/versions/{vid}/publish", {"version_no": 1}
            ).status_code
            == 200
        )
    return (
        actor,
        category,
        dict(
            customer_id=UUID(customer),
            sku_id=UUID(sku),
            document_line_version_id=uuid4(),
            tax_rate=Decimal("0.1000"),
        ),
    )


def test_low_price_missing_identity_is_atomic(catalog, monkeypatch):  # noqa: F811
    actor, _, line = setup_sales(catalog)
    with session_factory().begin() as db:
        db.add(
            ProductOwnerAssignment(
                company_id=actor.company_id,
                sku_id=line["sku_id"],
                product_owner_user_id=actor.user_id,
                effective_from=business_date(),
                created_by=actor.user_id,
                updated_by=actor.user_id,
            )
        )

    def capture(db):
        return pricing.capture_customer_price_snapshot(
            db, actor, **line, actual_price=Decimal("79.99"), approval_reason="合成专项支持"
        )

    for applicant, owner in ((None, actor.user_id), (actor.user_id, None)):
        identity = pricing.DocumentApprovalIdentity(applicant, owner)
        monkeypatch.setattr(pricing, "DOCUMENT_APPROVAL_IDENTITY", lambda *_, value=identity: value)
        with (
            pytest.raises(PermissionError, match="DOCUMENT_APPROVAL_IDENTITY_REQUIRED"),
            session_factory().begin() as db,
        ):
            capture(db)
    with session_factory().begin() as db:
        assert not db.scalar(
            select(PriceSnapshot.id).where(PriceSnapshot.company_id == actor.company_id)
        )
        monkeypatch.setattr(
            pricing,
            "DOCUMENT_APPROVAL_IDENTITY",
            lambda *_: pricing.DocumentApprovalIdentity(actor.user_id, actor.user_id),
        )
        snap = capture(db)
        assert snap.decision["self_approved_by_product_owner"] is True
        assert snap.decision["min_floor_price_excl_tax"] == "80.00"
        assert snap.decision["price_type"] == "GUIDE_RETAIL"


def test_three_snapshots_survive_master_changes(catalog, key_versions):  # noqa: F811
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
    desc = create(
        client,
        maker,
        f"{DESCRIPTIONS}/skus/{sku}/snapshots",
        {"version_no": 1, "variant": "detailed_en"},
    )
    url = f"{DESCRIPTIONS}/snapshots/{desc}"
    old = client.get(url, headers=maker).json()
    assert old["description"] == "Model Fixture, MPN SYN-P1"
    account = uuid4()
    company = actor.company_id
    with session_factory().begin() as db:
        number = protect_number("TEST-0030", company, account)
        db.add(
            CompanyBankAccount(
                id=account,
                company_id=company,
                created_by=actor.user_id,
                updated_by=actor.user_id,
                account_name="Synthetic",
                account_code="T030",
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
        bank_id = capture_bank_account_snapshot(db, company, account).id
        price = pricing.capture_customer_price_snapshot(
            db, actor, **line, actual_price=Decimal("80.00")
        )
        decision = dict(price.decision)
        price_id = price.id
        assert (
            decision["reference_unit_price_excl_tax"] == "105.00"
            and decision["low_price_approval_status"] == "NOT_REQUIRED"
        )
    assert (
        write(
            client,
            maker,
            "PATCH",
            f"{PRICES}/customers/{customer}/channel",
            {"version_no": 1, "is_channel_customer": True},
        ).status_code
        == 200
    )
    assert (
        write(
            client,
            maker,
            "PATCH",
            f"{ROOT}/skus/{sku}",
            {
                "version_no": 1,
                "spec_name": "更新",
                "approved_name_cn": "新名称",
                "approved_name_en": "Updated",
                "attributes": {"capacity": 4},
            },
        ).status_code
        == 200
    )
    with session_factory().begin() as db:
        current = db.get_one(CompanyBankAccount, account)
        current.account_name = "Changed"
        current.is_active = False
    with session_factory().begin() as db:
        line["document_line_version_id"] = uuid4()
        new = pricing.capture_customer_price_snapshot(
            db, actor, **line, actual_price=Decimal("90.00")
        )
        assert new.decision["reference_unit_price_excl_tax"] == "90.00"
        assert pricing.read_price_snapshot(db, company, price_id).decision == decision
        assert render_bank_account_snapshot(db, company, bank_id).account_name == "Synthetic"
    assert client.get(url, headers=maker).json() == old
