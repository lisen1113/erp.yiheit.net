"""Price list behavior through the reviewed API on PostgreSQL."""

from datetime import timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from test_authorization import grant
from test_customers import payload as customer_payload
from test_products import ROOT, create, model
from test_products import auth_env as auth_env
from test_products import catalog as catalog
from test_suppliers import write
from yihe_api.audit.models import AuditLog
from yihe_api.audit.service import Actor
from yihe_api.auth.models import User
from yihe_api.auth.router import session_factory
from yihe_api.pricing import service as pricing_service
from yihe_api.pricing.models import ProductOwnerAssignment
from yihe_api.pricing.policy import business_date
from yihe_api.pricing.service import DocumentApprovalIdentity, PriceCapture, capture_price_snapshot
from yihe_api.products.models import ProductSKU


def test_publishing_rejects_overlaps_and_preserves_history(catalog):  # noqa: F811
    client, maker, reviewer = catalog
    base, _, _ = model(catalog, "quantity")
    sku = create(client, maker, ROOT + "/skus", base)
    root = "/api/v1/pricing"
    book = create(client, maker, root + "/lists", {"code": "MAIN", "name": "合成价格"})
    day = business_date()
    data = dict(
        price_list_id=book,
        sku_id=sku,
        price_type="GUIDE_RETAIL",
        unit_price_excl_tax="100.00",
        effective_date=day.isoformat(),
        price_source="MANUAL",
    )

    def publish(identifier, **extra):
        return write(
            client,
            reviewer,
            "POST",
            f"{root}/versions/{identifier}/publish",
            {"version_no": 1, **extra},
        )

    first = create(client, maker, root + "/versions", data)
    assert publish(first).status_code == 200
    second = create(
        client,
        maker,
        root + "/versions",
        {
            **data,
            "unit_price_excl_tax": "120.00",
            "effective_date": (day + timedelta(days=1)).isoformat(),
        },
    )
    assert publish(second).status_code == 409
    assert publish(second, replace_version_id=first).status_code == 200
    history = client.get(f"{root}/skus/{sku}/versions", headers=maker).json()
    assert len(history) == 2 and history[1]["expiry_date"] == day.isoformat()
    current = client.get(f"{root}/skus/{sku}/effective", headers=maker).json()
    assert current["reference"]["unit_price_excl_tax"] == "100.00"
    floor = create(
        client,
        maker,
        root + "/versions",
        {
            **data,
            "price_type": "MIN_FLOOR",
            "unit_price_excl_tax": None,
            "price_source": "INTERNAL_FLOOR",
        },
    )
    assert publish(floor).status_code == 200
    current = client.get(f"{root}/skus/{sku}/effective", headers=maker).json()
    assert current["min_floor_price_excl_tax"] is None and current["floor_version"]["id"] == floor


def test_scoped_low_price_capture_persists_immutable_audited_decision(catalog, monkeypatch):  # noqa: F811
    client, maker, reviewer = catalog
    base, _, _ = model(catalog, "quantity")
    sku = create(client, maker, ROOT + "/skus", base)
    root = "/api/v1/pricing"
    book = create(client, maker, root + "/lists", {"code": "FLOOR", "name": "限价"})
    day = business_date()
    floor = create(
        client,
        maker,
        root + "/versions",
        {
            "price_list_id": book,
            "sku_id": sku,
            "price_type": "MIN_FLOOR",
            "unit_price_excl_tax": "100.00",
            "effective_date": day.isoformat(),
            "price_source": "INTERNAL_FLOOR",
        },
    )
    result = write(client, reviewer, "POST", f"{root}/versions/{floor}/publish", {"version_no": 1})
    assert result.status_code == 200, result.text
    with session_factory().begin() as db:
        row = db.get(ProductSKU, UUID(sku))
        owner = db.get(User, row.created_by)
        actor = Actor(row.company_id, owner.id, owner.employee_id)
        capture = PriceCapture(
            sku_id=row.id,
            document_line_version_id=uuid4(),
            channel_customer=False,
            actual_price=Decimal("80.00"),
        )
        with pytest.raises(PermissionError, match="DOCUMENT_APPROVAL_IDENTITY_REQUIRED"):
            capture_price_snapshot(db, actor, capture, approval_reason="项目特价")

        def governed_identity(tx, company, line_version, sku):
            if (company, line_version, sku) != (
                actor.company_id,
                capture.document_line_version_id,
                capture.sku_id,
            ):
                return None
            return DocumentApprovalIdentity(owner.id, owner.id)

        monkeypatch.setattr(pricing_service, "DOCUMENT_APPROVAL_IDENTITY", governed_identity)
        with pytest.raises(PermissionError, match="PRODUCT_OWNER_SCOPE_REQUIRED"):
            capture_price_snapshot(db, actor, capture, approval_reason="项目特价")
        db.add(
            ProductOwnerAssignment(
                company_id=actor.company_id,
                sku_id=row.id,
                product_owner_user_id=actor.user_id,
                effective_from=day,
                created_by=actor.user_id,
                updated_by=actor.user_id,
            )
        )
        db.flush()
        monkeypatch.setattr(
            pricing_service,
            "DOCUMENT_APPROVAL_IDENTITY",
            lambda *_: DocumentApprovalIdentity(uuid4(), None),
        )
        with pytest.raises(PermissionError, match="DOCUMENT_APPROVAL_IDENTITY_REQUIRED"):
            capture_price_snapshot(db, actor, capture, approval_reason="Independent approval")
        monkeypatch.setattr(
            pricing_service,
            "DOCUMENT_APPROVAL_IDENTITY",
            lambda *_: DocumentApprovalIdentity(None, owner.id),
        )
        with pytest.raises(PermissionError, match="DOCUMENT_APPROVAL_IDENTITY_REQUIRED"):
            capture_price_snapshot(db, actor, capture, approval_reason="Missing applicant")
        monkeypatch.setattr(pricing_service, "DOCUMENT_APPROVAL_IDENTITY", governed_identity)
        snapshot = capture_price_snapshot(
            db,
            actor,
            capture,
            approval_reason="项目特价",
            negative_margin=True,
        )
        assert snapshot.decision["min_floor_price_excl_tax"] == "100.00"
        assert snapshot.decision["self_approved_by_product_owner"] is True
        assert snapshot.decision["negative_margin_warning"] is True
        identifier = snapshot.id
        event = db.scalar(
            select(AuditLog).where(
                AuditLog.entity_id == identifier,
                AuditLog.action == "price_snapshot.low_price_approved",
            )
        )
        assert event.reason == "SELF_APPROVED_BY_PRODUCT_OWNER"
    with pytest.raises(IntegrityError), session_factory().begin() as db:
        db.execute(text("DELETE FROM price_snapshot WHERE id = :id"), {"id": identifier})


def test_customer_pricing_handoff_reads_frozen_decisions(catalog):  # noqa: F811
    client, maker, reviewer = catalog
    base, _, _ = model(catalog, "quantity")
    sku = create(client, maker, ROOT + "/skus", base)
    with session_factory().begin() as db:
        product = db.get(ProductSKU, UUID(sku))
        user = db.get(User, product.created_by)
        grant(db, user, "customer.create", "company")
        grant(db, user, "business_partner.create", "company")
        grant(db, user, "customer.edit", "company")
        actor = Actor(product.company_id, user.id, user.employee_id)

    customer = create(client, maker, "/api/v1/customers", customer_payload(str(actor.employee_id)))
    root = "/api/v1/pricing"
    book = create(client, maker, root + "/lists", {"code": "SALES", "name": "Sales"})
    sku_id = UUID(sku)

    def capture(db):
        return pricing_service.capture_customer_price_snapshot(
            db,
            actor,
            customer_id=UUID(customer),
            sku_id=sku_id,
            document_line_version_id=uuid4(),
            actual_price=Decimal("80.00"),
        )

    with session_factory().begin() as db:
        no_reference = capture(db)
        assert no_reference.decision["reference_unit_price_excl_tax"] is None
        assert no_reference.decision["min_floor_price_excl_tax"] is None
        assert no_reference.decision["low_price_approval_status"] == "NOT_REQUIRED"

    def publish(kind, price, source, day, **extra):
        version = create(
            client,
            maker,
            root + "/versions",
            {
                "price_list_id": book,
                "sku_id": sku,
                "price_type": kind,
                "unit_price_excl_tax": price,
                "effective_date": day.isoformat(),
                "price_source": source,
            },
        )
        response = write(
            client,
            reviewer,
            "POST",
            f"{root}/versions/{version}/publish",
            {"version_no": 1, **extra},
        )
        assert response.status_code == 200, response.text
        return version

    day = business_date()
    publish("GUIDE_RETAIL", "100.00", "MANUAL", day)
    publish("MIN_FLOOR", None, "INTERNAL_FLOOR", day)
    with session_factory().begin() as db:
        assert capture(db).decision["price_type"] == "GUIDE_RETAIL"

    response = write(
        client,
        maker,
        "PATCH",
        f"{root}/customers/{customer}/channel",
        {"version_no": 1, "is_channel_customer": True},
    )
    assert response.status_code == 200, response.text
    with session_factory().begin() as db:
        assert capture(db).decision["price_type"] == "GUIDE_RETAIL"

    channel = publish("CHANNEL", "90.00", "INTERNAL_CHANNEL", day)
    with session_factory().begin() as db:
        frozen = capture(db)
        identifier = frozen.id
        decision = dict(frozen.decision)
        assert decision["price_type"] == "CHANNEL"
        assert decision["reference_unit_price_excl_tax"] == "90.00"
        assert decision["min_floor_price_excl_tax"] is None

    publish(
        "CHANNEL",
        "95.00",
        "INTERNAL_CHANNEL",
        day + timedelta(days=1),
        replace_version_id=channel,
    )
    with session_factory().begin() as db:
        assert (
            pricing_service.read_price_snapshot(db, actor.company_id, identifier).decision
            == decision
        )
        assert pricing_service.read_price_snapshot(db, uuid4(), identifier) is None


def test_employee_disable_revokes_current_and_future_product_scope(catalog):  # noqa: F811
    from test_authorization import create_user
    from yihe_api.auth.models import Employee

    client, maker, _ = catalog
    base, _, _ = model(catalog, "quantity")
    sku = create(client, maker, ROOT + "/skus", base)
    with session_factory().begin() as db:
        row = db.get(ProductSKU, UUID(sku))
        owner = db.get(User, row.created_by)
        manager, _, auth = create_user(db, row.company_id, verified=True)
        grant(db, manager, "organization.manage", "company")
        person = db.get(Employee, owner.employee_id)
        data = {
            "employee_no": person.employee_no,
            "id": str(person.id),
            "department_id": str(person.department_id),
            "name": person.name,
            "is_active": False,
            "version_no": person.version_no,
        }
        for offset in (0, 30):
            db.add(
                ProductOwnerAssignment(
                    company_id=row.company_id,
                    sku_id=row.id,
                    product_owner_user_id=owner.id,
                    effective_from=business_date() + timedelta(days=offset),
                    created_by=manager.id,
                    updated_by=manager.id,
                )
            )
    result = write(client, auth, "POST", "/api/v1/organization/records", data)
    assert result.status_code == 200, result.text
    with session_factory().begin() as db:
        assert list(
            db.scalars(
                select(ProductOwnerAssignment.is_active).where(
                    ProductOwnerAssignment.sku_id == UUID(sku)
                )
            )
        ) == [False, False]
