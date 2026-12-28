"""Sales allocations against locked inventory evidence. No client balance overrides."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Request, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictStr
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from yihe_api.audit.service import Actor, Category, audit_change
from yihe_api.auth.router import DB
from yihe_api.errors import ErrorCode, FieldCode, FieldError
from yihe_api.idempotency.service import FinalFailure, Success
from yihe_api.master_data.router import Idempotency
from yihe_api.products.models import ProductSKU
from yihe_api.products.rates import lock_company
from yihe_api.products.router import execute
from yihe_api.products.tracking import lock_product_sku
from yihe_api.rbac.router import Current, current_principal
from yihe_api.warehouses.service import eligible, lock_warehouse

from .lifecycle import Command, Denied, access, events, locked_facts, matches
from .models import OrderEvent, OrderLine, SalesOrder
from .models import Reservation as R

router = APIRouter(prefix="/sales-orders", tags=["sales-orders"])
Qty = Annotated[StrictStr, Field(pattern=r"^(0|[1-9][0-9]{0,13})(\.[0-9]{1,4})?$")]
ZERO = Decimal("0.0000")


class Allocation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    line_id: UUID
    warehouse_id: UUID
    quantity: Qty
    serial_id: UUID | None = None


class Reserve(Command):
    items: list[Allocation] = Field(min_length=1, max_length=200)
    expires_at: AwareDatetime | None = None


class Release(Command):
    reservation_id: UUID
    quantity: Qty


@dataclass(frozen=True)
class Stock:
    company: UUID
    warehouse: UUID
    sku: UUID
    version: int
    reference: UUID
    observed: datetime
    valid_until: datetime
    on_hand: Decimal
    isolated: Decimal
    reserved: Decimal
    # serial identity -> locked warehouse, SKU and state, scoped to company
    serials: dict[UUID, tuple[UUID, UUID, str]]


def locked_stock(
    db: Session, company: UUID, warehouse: UUID, sku: UUID, serials: list[UUID]
) -> Stock | None:
    """Adapter must lock authoritative balance and requested serial rows until commit."""
    return None


def adjust(db: Session, stock: Stock, delta: Decimal, serials: list[UUID]) -> bool:
    """Adapter must conditionally update reserved only and change serial state atomically."""
    return False


def validate(
    stock: Stock | None,
    key: tuple[UUID, UUID, UUID],
    now: datetime,
    total: Decimal,
    delta: Decimal,
    serials: list[UUID],
    order: UUID,
) -> Stock:
    if (
        not stock
        or (stock.company, stock.warehouse, stock.sku) != key
        or stock.version < 1
        or not isinstance(stock.reference, UUID)
        or not stock.observed.tzinfo
        or not stock.valid_until.tzinfo
        or not stock.observed <= now < stock.valid_until
    ):
        raise Denied(order, "INVENTORY_UNKNOWN")
    if (
        any(
            not isinstance(x, Decimal) or not x.is_finite() or x < 0 or x != x.quantize(ZERO)
            for x in (stock.on_hand, stock.isolated, stock.reserved)
        )
        or stock.reserved != total
        or total + delta < 0
    ):
        raise Denied(order, "INVENTORY_UNRECONCILED")
    if delta > 0 and stock.on_hand - stock.isolated - total < delta:
        raise Denied(order, "INSUFFICIENT_STOCK")
    state = "available" if delta > 0 else "reserved"
    if len(set(serials)) != len(serials) or any(
        stock.serials.get(x) != (stock.warehouse, stock.sku, state) for x in serials
    ):
        raise Denied(order, "SERIAL_UNAVAILABLE")
    return stock


def active(db: Session, company: UUID, lines: list[UUID]) -> list[R]:
    return list(
        db.scalars(
            select(R)
            .where(R.company_id == company, R.sales_order_line_id.in_(lines), R.status == "active")
            .order_by(R.id)
        )
    )


def order_lines(db: Session, o: SalesOrder, lock: bool = False) -> dict[UUID, OrderLine]:
    stmt = (
        select(OrderLine)
        .where(
            OrderLine.company_id == o.company_id,
            OrderLine.sales_order_id == o.id,
            ~OrderLine.is_deleted,
        )
        .order_by(OrderLine.line_no)
    )
    return {x.id: x for x in db.scalars(stmt.with_for_update() if lock else stmt)}


@router.get("/{id}/reservations")
def view(id: UUID, db: DB, principal: Current, response: Response) -> dict[str, Any]:
    o = access(db, principal, id)
    lines = order_lines(db, o)
    now: datetime = db.execute(select(func.clock_timestamp())).scalar_one()
    rows = active(db, o.company_id, list(lines))
    modes = dict(
        db.execute(
            select(ProductSKU.id, ProductSKU.tracking_mode).where(
                ProductSKU.company_id == o.company_id,
                ProductSKU.id.in_([x.sku_id for x in lines.values()]),
            )
        ).all()
    )
    pending = [
        x
        for x in lines.values()
        if modes.get(x.sku_id) != "non_stock" and x.quantity > x.shipped_qty
    ]
    label = "未锁定"
    if rows:
        label = (
            "已锁定"
            if pending and all(x.reserved_qty + x.shipped_qty == x.quantity for x in pending)
            else "部分锁定"
        )
        if any(x.expires_at and x.expires_at <= now for x in rows):
            label = "到期待释放"
    response.headers["Cache-Control"] = "private, no-store"
    return dict(
        version_no=o.version_no,
        logistics=label,
        lines=[
            dict(
                line_id=x.id,
                line_no=x.line_no,
                sku_id=x.sku_id,
                quantity=str(x.quantity),
                reserved=str(x.reserved_qty),
            )
            for x in lines.values()
        ],
        active=[
            dict(
                id=y.id,
                line_id=y.sales_order_line_id,
                warehouse_id=y.warehouse_id,
                serial_id=y.serial_id,
                quantity=str(y.quantity),
                expires_at=y.expires_at,
                expired=bool(y.expires_at and y.expires_at <= now),
            )
            for y in rows
        ],
    )


def finish(row: R, actor: UUID, now: datetime, consumed: bool = False) -> None:
    # Future posting code must hold the same locks and update inventory in its transaction.
    if row.status != "active" or (consumed and row.expires_at and row.expires_at <= now):
        raise FinalFailure(ErrorCode.CONFLICT)
    row.status = "consumed" if consumed else "released"
    row.version_no += 1
    row.updated_by = actor


def apply(
    db: Session, o: SalesOrder, data: Reserve | Release, request: Request, actor: Actor
) -> Success:
    company = o.company_id
    last = db.scalar(events(o).limit(1))
    reserve = isinstance(data, Reserve)
    action = "reserve" if reserve else "release"
    if data.version_no != o.version_no:
        raise FinalFailure(ErrorCode.VERSION_CONFLICT)
    if (
        not last
        or last.current != o.status
        or last.version_no != o.version_no
        or last.approval != "approved"
        or o.status not in ("approved", "executing", "partial")
    ):
        raise Denied(o.id, "RESERVATION_STATE")
    lines = order_lines(db, o, True)
    rows = active(db, company, list(lines))
    facts = locked_facts(db, o, action)
    if (
        not facts
        or not matches(o, facts)
        or set(facts.delivered) != set(lines)
        or facts.sequence < last.evidence.get("sequence", 0)
    ):
        raise Denied(o.id, "FULFILMENT_UNKNOWN")
    for line in lines.values():
        shipped = facts.delivered[line.id]
        line_total = sum((x.quantity for x in rows if x.sales_order_line_id == line.id), ZERO)
        if (
            not isinstance(shipped, Decimal)
            or not shipped.is_finite()
            or not 0 <= shipped <= line.quantity
            or shipped < line.shipped_qty
            or shipped != Decimal(last.evidence.get("delivered", {}).get(str(line.id), "0"))
            or line_total != line.reserved_qty
        ):
            raise Denied(o.id, "FULFILMENT_UNRECONCILED")
    old = None
    if isinstance(data, Release):
        old = next((x for x in rows if x.id == data.reservation_id), None)
        if not old or Decimal(data.quantity) > old.quantity:
            raise Denied(o.id, "RELEASE_INVALID")
        items = [
            Allocation(
                line_id=old.sales_order_line_id,
                warehouse_id=old.warehouse_id,
                quantity=data.quantity,
                serial_id=old.serial_id,
            )
        ]
    else:
        items = data.items
    if any(x.line_id not in lines for x in items):
        raise Denied(o.id, "LINE_MISMATCH")
    skus = {
        k: lock_product_sku(db, company, k)
        for k in sorted({lines[x.line_id].sku_id for x in items})
    }
    warehouses = {
        w: lock_warehouse(db, company, w) for w in sorted({x.warehouse_id for x in items})
    }
    grouped: dict[tuple[UUID, UUID], list[Allocation]] = {}
    for item in items:
        line = lines[item.line_id]
        sku = skus[line.sku_id]
        qty = Decimal(item.quantity)
        if reserve and (
            not sku.is_active
            or sku.status != "ACTIVE"
            or not eligible(warehouses[item.warehouse_id], "issue")
        ):
            raise Denied(o.id, "INELIGIBLE_LINE_" + str(line.line_no))
        if (
            qty <= 0
            or sku.tracking_mode not in ("quantity", "serial")
            or (sku.tracking_mode == "serial") != (item.serial_id is not None)
            or (item.serial_id and qty != 1)
        ):
            raise Denied(o.id, "INVALID_MODE_OR_QTY_" + str(line.line_no))
        line.reserved_qty += qty if reserve else -qty
        if not 0 <= line.reserved_qty <= line.quantity - facts.delivered[line.id]:
            raise Denied(o.id, "ORDER_REMAINDER_" + str(line.line_no))
        grouped.setdefault((item.warehouse_id, sku.id), []).append(item)
    now: datetime = db.execute(select(func.clock_timestamp())).scalar_one()
    expiry = data.expires_at if isinstance(data, Reserve) else None
    if expiry and expiry <= now:
        raise Denied(o.id, "EXPIRED_REQUEST")
    changes = []
    for (wid, sid), part in sorted(grouped.items()):
        serials = sorted(x.serial_id for x in part if x.serial_id)
        delta = sum((Decimal(x.quantity) for x in part), ZERO) * (1 if reserve else -1)
        try:
            stock = locked_stock(db, company, wid, sid, serials)
            held = list(
                db.scalars(
                    select(R)
                    .where(
                        R.company_id == company,
                        R.warehouse_id == wid,
                        R.sku_id == sid,
                        R.status == "active",
                    )
                    .order_by(R.id)
                    .with_for_update()
                )
            )
            now = db.execute(select(func.clock_timestamp())).scalar_one()
            if reserve and any(y.expires_at and y.expires_at <= now for y in held):
                raise Denied(o.id, "EXPIRED_RELEASE_REQUIRED")
            if reserve and any(y.serial_id in serials for y in held):
                raise Denied(o.id, "SN_RESERVED")
            checked = validate(
                stock,
                (company, wid, sid),
                now,
                sum((y.quantity for y in held), ZERO),
                delta,
                serials,
                o.id,
            )
            if not adjust(db, checked, delta, serials):
                raise Denied(o.id, "STALE_STOCK")
        except Denied as exc:
            positions = sorted({lines[x.line_id].line_no for x in part})
            exc.fields = [
                FieldError(
                    field=f"lines.{n}",
                    code=FieldCode.INVALID_VALUE,
                    message=f"订单行 {n}：{exc.reason}",
                )
                for n in positions
            ]
            raise
        for item in part:
            quantity = Decimal(item.quantity)
            if old:
                locked = next((y for y in held if y.id == old.id), None)
                if not locked:
                    raise Denied(o.id, "ALREADY_RELEASED")
                finish(locked, actor.user_id, now)
                quantity = old.quantity - quantity
            new_id = None
            if quantity:
                new_id = uuid4()
                db.add(
                    R(
                        id=new_id,
                        company_id=company,
                        sales_order_line_id=item.line_id,
                        warehouse_id=wid,
                        sku_id=sid,
                        serial_id=item.serial_id,
                        quantity=quantity,
                        expires_at=old.expires_at if old else expiry,
                        parent_id=old.id if old else None,
                        source_id=checked.reference,
                        created_by=actor.user_id,
                        updated_by=actor.user_id,
                    )
                )
            changes.append(
                dict(
                    line=str(item.line_id),
                    quantity=item.quantity,
                    source=str(checked.reference),
                    stock_version=checked.version,
                    previous=str(old.id) if old else None,
                    active=str(new_id) if new_id else None,
                )
            )
    if expiry and expiry <= db.execute(select(func.clock_timestamp())).scalar_one():
        raise Denied(o.id, "EXPIRED_REQUEST")
    before = o.status
    if reserve and before == "approved":
        o.status = "executing"
    o.version_no += 1
    o.updated_by = actor.user_id
    for lid in {x.line_id for x in items}:
        lines[lid].updated_by = actor.user_id
        lines[lid].version_no += 1
    entry = OrderEvent(
        company_id=company,
        created_by=actor.user_id,
        updated_by=actor.user_id,
        sales_order_id=o.id,
        version_no=o.version_no,
        action=action,
        previous=before,
        current=o.status,
        approval="approved",
        reason=data.reason,
        evidence=dict(
            changes=changes,
            reference=str(facts.reference),
            sequence=facts.sequence,
            delivered={str(k): str(v) for k, v in facts.delivered.items()},
        ),
    )
    db.add(entry)
    db.flush()
    audit_change(
        db,
        request=request,
        actor=actor,
        company_id=company,
        category=Category.BUSINESS,
        action="sales_order." + action,
        entity_type="sales_order",
        entity_id=o.id,
        metadata={"related_id": entry.id},
    )
    return Success("sales_order", o.id, status_code=200)


def change(
    id: UUID, data: Reserve | Release, db: Session, principal: Current, request: Request
) -> Response:
    action = "reserve" if isinstance(data, Reserve) else "release"
    lock_company(db, principal.user.company_id)
    p = current_principal(request, db)
    access(db, p, id, action)

    def work(tx: Session, actor: Actor) -> Success:
        try:
            return apply(tx, access(tx, p, id, action, True), data, request, actor)
        except Denied as exc:
            if not exc.fields:
                exc.fields = [
                    FieldError(
                        field="reservation", code=FieldCode.INVALID_VALUE, message=exc.reason
                    )
                ]
            raise

    return execute(
        db,
        request,
        action,
        "sales_order",
        "/api/v1/sales-orders/{id}/" + action,
        data.model_dump(mode="json"),
        work,
        id,
    )


@router.post("/{id}/reserve", responses={409: {"description": "Stock unavailable or unknown"}})
def reserve_order(
    id: UUID, data: Reserve, db: DB, principal: Current, request: Request, key: Idempotency
) -> Response:
    return change(id, data, db, principal, request)


@router.post("/{id}/release")
def release_order(
    id: UUID, data: Release, db: DB, principal: Current, request: Request, key: Idempotency
) -> Response:
    return change(id, data, db, principal, request)
