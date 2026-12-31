"""CNY quotation drafts. Every successful save appends a frozen revision."""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from yihe_api.audit.service import Actor, Category, audit_change
from yihe_api.auth.router import DB
from yihe_api.bank_accounts.snapshots import capture_bank_account_snapshot
from yihe_api.db.models import Company
from yihe_api.errors import ApiError, ErrorCode
from yihe_api.idempotency.service import FinalFailure, Success
from yihe_api.master_data.customer_models import CustomerContact, CustomerProfile
from yihe_api.master_data.customer_router import enabled, joined
from yihe_api.master_data.router import Idempotency
from yihe_api.pricing import service as pricing
from yihe_api.pricing.policy import business_date
from yihe_api.product_descriptions.service import capture_description_snapshot
from yihe_api.products import rates, service
from yihe_api.products.models import ProductBrand, ProductSPU, ProductUnit, TaxVersion
from yihe_api.products.router import execute
from yihe_api.products.tracking import lock_product_sku
from yihe_api.rbac.policy import scope_filters
from yihe_api.rbac.router import Current

from .amounts import calculate
from .models import Contract, Line, Quotation, Revision, SalesOrder
from .print_data import freeze

router = APIRouter(prefix="/quotations", tags=["quotations"])
PATH = "/api/v1/quotations"


class QuoteItem(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    sku_id: UUID
    quantity: Decimal = Field(gt=0, max_digits=18, decimal_places=4)
    unit_price: Decimal = Field(ge=0, max_digits=18, decimal_places=6)

    @field_validator("quantity", "unit_price", mode="before")
    @classmethod
    def exact(cls, value: Any) -> Any:
        if isinstance(value, (bool, float)):
            raise ValueError("Use decimal strings")
        return value


class QuoteInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    customer_id: UUID
    contact_id: UUID | None = None
    company_bank_account_id: UUID | None = None
    valid_until: date | None = None
    currency_code: Literal["CNY"] = "CNY"
    tax_inclusive: bool = True
    language: Literal["zh", "en"] = "zh"
    low_request_id: UUID | None = None
    payment_days: int | None = Field(default=None, ge=0, le=36500)
    payment_origin: Literal["standard", "custom"] = "standard"
    project: str = Field(default="", max_length=150)
    payment_terms: str = Field(default="", max_length=500)
    delivery_terms: str = Field(default="", max_length=500)
    lines: list[QuoteItem] = Field(min_length=1)


class RevisionInput(QuoteInput):
    version_no: int = Field(ge=1)


def authorized(db: Session, principal: Current, id: UUID, lock: bool = False) -> Quotation:
    stmt = select(Quotation).where(
        Quotation.id == id,
        ~Quotation.is_deleted,
        *scope_filters(
            principal,
            "quotation.create",
            Quotation.company_id,
            owner_employee=Quotation.salesperson_id,
        ),
    )
    quote = db.scalar(stmt.with_for_update() if lock else stmt)
    if (
        not quote
        or not db.execute(
            joined(principal, "view").where(CustomerProfile.id == quote.customer_id)
        ).first()
    ):
        raise ApiError(ErrorCode.NOT_FOUND)
    return quote


def save(
    db: DB, principal: Current, request: Request, data: QuoteInput, id: UUID | None
) -> Response:
    principal.require("quotation.create")
    # Also enforce current data scope before T008 can return a cached response.
    if id is not None:
        authorized(db, principal, id)
    if not db.execute(
        joined(principal, "view").where(CustomerProfile.id == data.customer_id)
    ).first():
        raise ApiError(ErrorCode.NOT_FOUND)
    if data.company_bank_account_id:
        principal.require("quotation.include_bank")

    def work(tx: Session, actor: Actor) -> Success:
        company = actor.company_id
        today = business_date()
        if data.valid_until and data.valid_until < today:
            raise FinalFailure(ErrorCode.VALIDATION_ERROR)
        rates.lock_company(tx, company)
        pair = tx.execute(
            joined(principal, "view")
            .where(CustomerProfile.id == data.customer_id)
            .with_for_update()
        ).one_or_none()
        if not pair or not enabled(pair[0], pair[1]):
            raise ApiError(ErrorCode.NOT_FOUND)
        org = tx.get_one(Company, company)
        header: dict[str, Any] = {
            "baseline_days": pair[1].payment_terms_days,
            "payment_days": pair[1].payment_terms_days
            if data.payment_days is None
            else data.payment_days,
            "payment_origin": data.payment_origin,
            "customer_name": pair[1].name,
            "customer_no": pair[0].customer_no,
            "channel": pair[0].is_channel_customer,
            "company_name": org.legal_name_cn or org.name,
            "company_name_en": org.legal_name_en,
            "tax_no": org.tax_no,
            "address": org.registered_address_cn
            if data.language == "zh"
            else org.registered_address_en,
            "website": org.website,
            "project": data.project,
            "print_missing": [],
            "telephone": org.telephone,
            "language": data.language,
            "payment_terms": data.payment_terms,
            "delivery_terms": data.delivery_terms,
        }
        if data.contact_id:
            contact = tx.scalar(
                select(CustomerContact)
                .where(
                    CustomerContact.company_id == company,
                    CustomerContact.customer_id == data.customer_id,
                    CustomerContact.id == data.contact_id,
                    CustomerContact.is_active,
                )
                .with_for_update()
            )
            if not contact:
                raise ApiError(ErrorCode.NOT_FOUND)
            header["contact"] = {
                "name": contact.name,
                "mobile": contact.mobile,
                "email": contact.email,
            }
        common: dict[str, Any] = dict(
            company_id=company, created_by=actor.user_id, updated_by=actor.user_id
        )
        if id is None:
            prefix = today.strftime("QT%Y%m")
            serial = (
                tx.scalar(
                    select(func.count())
                    .select_from(Quotation)
                    .where(Quotation.company_id == company, Quotation.quote_no.startswith(prefix))
                )
                or 0
            )
            quote = Quotation(
                **common,
                quote_no=f"{prefix}{serial + 1:06d}",
                customer_id=data.customer_id,
                salesperson_id=actor.employee_id,
            )
            tx.add(quote)
        else:
            quote = authorized(tx, principal, id, True)
            if not isinstance(data, RevisionInput) or quote.version_no != data.version_no:
                raise FinalFailure(ErrorCode.VERSION_CONFLICT)
            if quote.customer_id != data.customer_id:
                raise FinalFailure(ErrorCode.CONFLICT)
            if tx.scalar(select(SalesOrder.id).where(SalesOrder.quotation_id == quote.id)):
                raise FinalFailure(ErrorCode.CONFLICT)
            quote.version_no += 1
            quote.updated_by = actor.user_id
        tx.flush()
        bank = (
            capture_bank_account_snapshot(tx, company, data.company_bank_account_id).id
            if data.company_bank_account_id
            else None
        )
        locked = {
            key: lock_product_sku(tx, company, key)
            for key in sorted({item.sku_id for item in data.lines})
        }
        frozen = []
        from .low_price import bind

        pre = bind(tx, request, actor, data, pair[0], id)
        revision_id = UUID(pre["revision"]) if pre else uuid4()
        if pre:
            header["low_request_id"] = str(data.low_request_id)
        for index, item in enumerate(data.lines, 1):
            sku = locked[item.sku_id]
            spu = service.get(tx, ProductSPU, company, sku.spu_id)
            if (
                not sku.is_active
                or not sku.allow_sale
                or sku.status != "ACTIVE"
                or not spu.is_active
                or not spu.approved_at
                or not service.get(tx, ProductBrand, company, sku.brand_id).is_active
            ):
                raise FinalFailure(ErrorCode.CONFLICT)
            service.availability(tx, company, spu.category_id)
            rates.ensure_unit(tx, company, sku.unit_id)
            unit = service.get(tx, ProductUnit, company, sku.unit_id)
            origin = tx.scalar(
                select(TaxVersion).where(
                    TaxVersion.id == sku.tax_version_id, TaxVersion.company_id == company
                )
            )
            if not origin:
                raise FinalFailure(ErrorCode.TAX_RATE_UNAVAILABLE)
            tax = rates.resolve(tx, company, None, origin.code)
            prices = pricing.effective_prices(
                tx, company, sku.id, channel_customer=pair[0].is_channel_customer, as_of=today
            )
            for price in (prices.reference, prices.floor):
                if price and price.tax_rate is not None and price.tax_rate != tax.rate:
                    raise FinalFailure(ErrorCode.TAX_RATE_UNAVAILABLE)
            factor = 1 + tax.rate
            floor = prices.floor.unit_price_excl_tax if prices.floor else None
            if floor is not None and item.unit_price < floor * (
                factor if data.tax_inclusive else Decimal(1)
            ):
                if str(index) not in pre.get("ids", {}):
                    raise FinalFailure(ErrorCode.QUOTATION_LOW_PRICE)
            gross = (
                item.unit_price
                if data.tax_inclusive
                else (item.unit_price * factor).quantize(Decimal("0.000001"), ROUND_HALF_UP)
            )
            if gross >= 10**12:
                raise FinalFailure(ErrorCode.VALIDATION_ERROR)
            signed = pre.get("signatures", {}).get(str(index))
            line_id = UUID(pre["ids"][str(index)]) if signed else uuid4()
            evidence = (
                pricing.BoundPriceApproval(
                    actor.user_id,
                    UUID(pre["owner"]),
                    UUID(signed["by"]),
                    UUID(signed["id"]),
                    signed["at"],
                    signed["reason"],
                )
                if signed
                else None
            )
            with localcontext() as ctx:
                ctx.prec = 48
                net = item.unit_price / factor if data.tax_inclusive else item.unit_price
                try:
                    decision = pricing.capture_customer_price_snapshot(
                        tx,
                        actor,
                        customer_id=data.customer_id,
                        sku_id=sku.id,
                        document_line_version_id=line_id,
                        actual_price=net,
                        bound=evidence,
                        tax_rate=tax.rate,
                    )
                except PermissionError as exc:
                    raise FinalFailure(ErrorCode.QUOTATION_LOW_PRICE) from exc
            if business_date() != today or decision.decision["price_version"] != (
                prices.reference.price_version if prices.reference else None
            ):
                raise FinalFailure(ErrorCode.VERSION_CONFLICT)
            desc = capture_description_snapshot(
                tx,
                actor,
                sku.id,
                "detailed_zh" if data.language == "zh" else "detailed_en",
                sku.version_no,
                request=request,
            )
            if data.language == "en":
                if not sku.approved_name_en:
                    header["print_missing"].append(f"line.{index}.name_en")
                if not unit.name.isascii():
                    header["print_missing"].append(f"line.{index}.unit_en")
            frozen.append(
                Line(
                    **common,
                    id=line_id,
                    quotation_version_id=revision_id,
                    line_no=index,
                    sku_id=sku.id,
                    quantity=item.quantity,
                    unit_price=item.unit_price,
                    unit_price_incl_tax=gross,
                    tax_version_id=tax.id,
                    tax_rate=tax.rate,
                    description_snapshot_id=desc.id,
                    price_snapshot_id=decision.id,
                    facts={
                        "name": sku.approved_name_cn
                        if data.language == "zh"
                        else sku.approved_name_en,
                        "sku_no": sku.sku_no,
                        "mpn": sku.manufacturer_part_no,
                        "unit": unit.name,
                        "tax_code": tax.code,
                        "description": desc.description,
                        "price_version": decision.decision["price_version"],
                        "price_list_id": decision.decision["price_list_id"],
                    },
                )
            )
        try:
            amounts = calculate(
                [(x.quantity, x.unit_price, x.tax_rate) for x in frozen], data.tax_inclusive
            )
        except ValueError as exc:
            raise FinalFailure(ErrorCode.QUOTATION_AMOUNT_INVALID) from exc
        for row, value in zip(frozen, amounts, strict=True):
            row.amount_excl_tax, row.tax_amount, row.amount_incl_tax, row.adjustment = (
                value.net,
                value.tax,
                value.gross,
                value.adjustment,
            )
        header.update(freeze(tx, company, quote.salesperson_id, data.language))
        rev = Revision(
            **common,
            id=revision_id,
            quotation_id=quote.id,
            version_no=quote.version_no,
            header=header,
            quote_date=today,
            valid_until=data.valid_until,
            tax_inclusive=data.tax_inclusive,
            contact_id=data.contact_id,
            bank_snapshot_id=bank,
            amount_excl_tax=sum(a.net for a in amounts),
            tax_amount=sum(a.tax for a in amounts),
            amount_incl_tax=sum(a.gross for a in amounts),
        )
        tx.add(rev)
        tx.flush()
        tx.add_all(frozen)
        tx.flush()
        audit_change(
            tx,
            request=request,
            actor=actor,
            company_id=company,
            category=Category.BUSINESS,
            action="quotation.revised" if id else "quotation.created",
            entity_type="quotation",
            entity_id=quote.id,
            metadata={"related_id": revision_id},
        )
        return Success("quotation", quote.id, status_code=200 if id else 201)

    return execute(
        db,
        request,
        "revise" if id else "create",
        "quotation",
        PATH + "/{id}/versions" if id else PATH,
        data.model_dump(mode="json"),
        work,
        id,
    )


@router.post("", status_code=201)
def create_quote(
    data: QuoteInput, db: DB, principal: Current, request: Request, key: Idempotency
) -> Response:
    return save(db, principal, request, data, None)


@router.post("/{id}/versions")
def revise_quote(
    id: UUID, data: RevisionInput, db: DB, principal: Current, request: Request, key: Idempotency
) -> Response:
    return save(db, principal, request, data, id)


def amounts_dict(row: Line | Revision | SalesOrder | Contract) -> dict[str, str]:
    return {k: str(getattr(row, k)) for k in ("amount_excl_tax", "tax_amount", "amount_incl_tax")}


@router.get("/{id}")
def read_quote(
    id: UUID, db: DB, principal: Current, response: Response, version_no: int | None = None
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "private, no-store"
    quote = authorized(db, principal, id)
    rev = db.scalar(
        select(Revision).where(
            Revision.company_id == quote.company_id,
            Revision.quotation_id == id,
            Revision.version_no == (quote.version_no if version_no is None else version_no),
        )
    )
    if not rev:
        raise ApiError(ErrorCode.NOT_FOUND)
    lines = db.scalars(
        select(Line)
        .where(Line.company_id == quote.company_id, Line.quotation_version_id == rev.id)
        .order_by(Line.line_no)
    )
    return dict(
        id=id,
        quote_no=quote.quote_no,
        customer_id=quote.customer_id,
        salesperson_id=quote.salesperson_id,
        version_no=rev.version_no,
        version_id=rev.id,
        status="draft",
        currency_code=rev.currency_code,
        quote_date=rev.quote_date,
        valid_until=rev.valid_until,
        tax_inclusive=rev.tax_inclusive,
        contact_id=rev.contact_id,
        bank_snapshot_id=rev.bank_snapshot_id,
        header={k: v for k, v in rev.header.items() if k != "logo"},
        **amounts_dict(rev),
        lines=[
            dict(
                id=x.id,
                line_no=x.line_no,
                sku_id=x.sku_id,
                quantity=str(x.quantity),
                unit_price=str(x.unit_price),
                unit_price_incl_tax=str(x.unit_price_incl_tax),
                tax_rate=str(x.tax_rate),
                tax_version_id=x.tax_version_id,
                adjustment=str(x.adjustment),
                description_snapshot_id=x.description_snapshot_id,
                price_snapshot_id=x.price_snapshot_id,
                **x.facts,
                **amounts_dict(x),
            )
            for x in lines
        ],
    )
