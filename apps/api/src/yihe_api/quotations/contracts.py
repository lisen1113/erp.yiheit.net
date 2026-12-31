"""T041. Only saved drafts can be created. No signing or rendering endpoint."""

import re
from datetime import date
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from yihe_api.audit.service import Actor, Category, audit_change
from yihe_api.auth.router import DB
from yihe_api.bank_accounts.models import BankAccountSnapshot, CompanyBankAccount
from yihe_api.db.models import Company
from yihe_api.errors import ApiError, ErrorCode
from yihe_api.idempotency.service import FinalFailure, Success
from yihe_api.master_data.customer_models import CustomerContact, CustomerProfile
from yihe_api.master_data.customer_router import enabled, joined
from yihe_api.master_data.router import Idempotency
from yihe_api.pricing.policy import business_date
from yihe_api.products import rates
from yihe_api.products.router import execute
from yihe_api.rbac.policy import scope_filters
from yihe_api.rbac.router import Current, current_principal

from . import conversion, joint
from .catalog import CATALOG
from .margin import check, revision
from .models import (
    Contract,
    ContractLine,
    ContractVersion,
    DocumentRelation,
    Line,
    PartySnapshot,
    Quotation,
    Revision,
)
from .router import amounts_dict, authorized

router = APIRouter(tags=["sales-contracts"])
CODE = "SALES.CONTRACT.CUSTOMER.A4"
ROOT = "/api/v1/sales-contracts"
GEN = "contract.generate"
EDIT = "contract.edit_business_fields"
VIEW = "contract.view"


class DraftContract(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    quotation_version_id: UUID
    version_no: int = Field(ge=1, strict=True)
    language: Literal["zh", "en", "bilingual"]
    template_code: Literal["SALES.CONTRACT.CUSTOMER.A4"]
    additional_reason: str | None = Field(None, min_length=1, max_length=300)
    confirm_party_details: bool = False


class EditContract(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    version_no: int = Field(ge=1, strict=True)
    delivery_address: str | None = Field(None, min_length=1, max_length=500)
    contact_id: UUID | None = None
    signing_date: date | None = None
    reason: str = Field(min_length=1, max_length=300)


class Refused(FinalFailure):
    def __init__(self, qid: UUID, reason: str):
        self.qid = qid
        self.reason = reason
        super().__init__(ErrorCode.CONFLICT)

    def audit_rejection(self, db: Session, request: Request, actor: Actor) -> None:
        audit_change(
            db,
            request=request,
            actor=actor,
            company_id=actor.company_id,
            category=Category.BUSINESS,
            action="contract.rejected",
            entity_type="quotation",
            entity_id=self.qid,
            reason=self.reason,
        )


def converted(db: Session, q: Quotation) -> bool:
    return (
        db.scalar(
            select(DocumentRelation.id).where(
                DocumentRelation.company_id == q.company_id,
                DocumentRelation.quotation_id == q.id,
                DocumentRelation.target_type == "sales_order",
            )
        )
        is not None
    )


def visible(p: Current) -> Any:
    customers = joined(p, "view").with_only_columns(CustomerProfile.id, maintain_column_froms=True)
    return (
        select(Contract)
        .join(Quotation, Quotation.id == Contract.quotation_id)
        .where(
            Contract.company_id == p.user.company_id,
            ~Quotation.is_deleted,
            Contract.customer_id.in_(customers),
            *scope_filters(p, VIEW, Quotation.company_id, owner_employee=Quotation.salesperson_id),
            *scope_filters(
                p, "quotation.create", Quotation.company_id, owner_employee=Quotation.salesperson_id
            ),
        )
    )


def get_contract(db: Session, p: Current, id: UUID) -> Contract:
    row: Contract | None = db.scalar(visible(p).where(Contract.id == id))
    if not row:
        raise ApiError(ErrorCode.NOT_FOUND)
    return row


def party_data(
    db: Session, q: Quotation, v: Revision, p: Current, confirm: bool
) -> dict[str, dict[str, Any]]:
    pair = db.execute(
        joined(p, "view").where(CustomerProfile.id == q.customer_id).with_for_update()
    ).one_or_none()
    if not pair or not enabled(pair[0], pair[1]):
        raise Refused(q.id, "CUSTOMER_INACTIVE")
    org = db.get_one(Company, q.company_id)
    h = v.header
    if (
        h["customer_name"] != pair[1].name
        or h["company_name"] != (org.legal_name_cn or org.name)
        or h.get("tax_no") != org.tax_no
    ):
        raise Refused(q.id, "LEGAL_IDENTITY_CHANGED")
    buyer = dict(name=h["customer_name"], contact=h.get("contact"), source="quotation")
    if confirm:
        buyer.update(
            tax_no=pair[1].tax_no,
            address=pair[1].registered_address,
            supplement_source=str(pair[1].id),
            confirmed_by=str(p.user.id),
        )
    return {
        "buyer": buyer,
        "seller": {
            k: h.get(k)
            for k in ("company_name", "company_name_en", "address", "tax_no", "telephone")
        },
    }


def change(
    db: Session, q: Quotation, edit: EditContract, info: dict[str, Any], buyer: dict[str, Any]
) -> None:
    if not (edit.delivery_address or edit.contact_id or edit.signing_date):
        raise Refused(q.id, "EMPTY_REVISION")
    if edit.delivery_address:
        info["delivery_address"] = edit.delivery_address
    if edit.signing_date:
        info["signing_date"] = edit.signing_date.isoformat()
    if edit.contact_id:
        contact = db.scalar(
            select(CustomerContact)
            .where(
                CustomerContact.id == edit.contact_id,
                CustomerContact.customer_id == q.customer_id,
                CustomerContact.company_id == q.company_id,
                CustomerContact.is_active,
            )
            .with_for_update()
        )
        if not contact:
            raise Refused(q.id, "INVALID_CONTACT")
        buyer["contact"] = dict(
            id=str(contact.id), name=contact.name, email=contact.email, mobile=contact.mobile
        )


def snapshot_lines(db: Session, v: Revision) -> list[Line]:
    lines = list(
        db.scalars(
            select(Line)
            .where(Line.company_id == v.company_id, Line.quotation_version_id == v.id)
            .order_by(Line.line_no)
        )
    )
    try:
        conversion.validate_lines(db, v, lines)
    except conversion.Blocked as exc:
        raise Refused(v.quotation_id, exc.reason) from exc
    return lines


def version(db: Session, c: Contract, n: int) -> ContractVersion:
    return db.scalars(
        select(ContractVersion).where(
            ContractVersion.company_id == c.company_id,
            ContractVersion.contract_id == c.id,
            ContractVersion.version_no == n,
        )
    ).one()


def parts(db: Session, v: ContractVersion) -> list[PartySnapshot]:
    return list(
        db.scalars(
            select(PartySnapshot).where(
                PartySnapshot.company_id == v.company_id, PartySnapshot.contract_version_id == v.id
            )
        )
    )


def save(
    db: Session, p: Current, request: Request, id: UUID, data: DraftContract | EditContract
) -> Response:
    perm = GEN if isinstance(data, DraftContract) else EDIT
    p.require(perm)
    rates.lock_company(db, p.user.company_id)
    p = current_principal(request, db)
    qid = id if isinstance(data, DraftContract) else get_contract(db, p, id).quotation_id
    authorized(db, p, qid)
    check(db, p, qid, perm)
    check(db, p, qid, VIEW)

    def work(tx: Session, actor: Actor) -> Success:
        company = actor.company_id
        q = authorized(tx, p, qid, True)
        v = revision(tx, q, q.version_no)
        if converted(tx, q):
            raise Refused(qid, "ALREADY_CONVERTED")
        if isinstance(data, DraftContract):
            if v.id != data.quotation_version_id or q.version_no != data.version_no:
                raise Refused(qid, "STALE_QUOTATION")
        else:
            existing = get_contract(tx, p, id)
            if (
                existing.status != "draft"
                or existing.version_no != data.version_no
                or existing.quotation_version_id != v.id
            ):
                raise Refused(qid, "LOCKED_OR_STALE")
        approved = joint.current(tx, v)
        if not approved:
            raise Refused(qid, "APPROVAL_NOT_CURRENT")
        common: dict[str, Any] = dict(
            company_id=company, created_by=actor.user_id, updated_by=actor.user_id
        )
        parties = party_data(
            tx, q, v, p, isinstance(data, DraftContract) and data.confirm_party_details
        )
        lines = snapshot_lines(tx, v)
        if isinstance(data, DraftContract):
            if CODE not in CATALOG:
                raise Refused(qid, "UNKNOWN_TEMPLATE")
            if not data.additional_reason and tx.scalar(
                select(Contract.id).where(
                    Contract.company_id == company, Contract.quotation_id == qid
                )
            ):
                raise Refused(qid, "ADDITIONAL_REASON_REQUIRED")
            prefix = business_date().strftime("SC%Y%m")
            serial = (
                tx.scalar(
                    select(func.count())
                    .select_from(Contract)
                    .where(Contract.company_id == company, Contract.contract_no.startswith(prefix))
                )
                or 0
            )
            c = Contract(
                **common,
                contract_no=f"{prefix}{serial + 1:06d}",
                quotation_id=q.id,
                quotation_version_id=v.id,
                customer_id=q.customer_id,
                language=data.language,
                contract_type="main",
                status="draft",
                is_current=False,
                currency_code="CNY",
                amount_excl_tax=v.amount_excl_tax,
                tax_amount=v.tax_amount,
                amount_incl_tax=v.amount_incl_tax,
            )
            tx.add(c)
            reason = data.additional_reason or "INITIAL_DRAFT"
            info = {
                k: v.header.get(k)
                for k in ("payment_terms", "delivery_terms", "payment_days", "language", "project")
            }
            info.update(
                quote_no=q.quote_no,
                approval_id=str(approved.id),
                source_version=v.version_no,
                tax_inclusive=v.tax_inclusive,
                template_status="DRAFT_ONLY",
            )
        else:
            c = existing
            old = version(tx, c, c.version_no)
            info = dict(old.snapshot_json)
            parties = {x.party_role: dict(x.facts) for x in parts(tx, old)}
            if info["approval_id"] != str(approved.id):
                raise Refused(qid, "APPROVAL_CHANGED")
            change(tx, q, data, info, parties["buyer"])
            c.version_no += 1
            c.updated_by = actor.user_id
            reason = data.reason
        tx.flush()
        missing = ["approved_template", "contract_review"]
        if c.language != "zh":
            missing.extend(["customer_name_en", "customer_address_en", "contact_en"])
            if not parties["seller"].get("company_name_en"):
                missing.append("company_name_en")
            if c.language == "bilingual":
                missing.append("language_precedence")
        if not v.bank_snapshot_id:
            missing.append("receipt_account")
        else:
            linked = tx.scalar(
                select(CompanyBankAccount.id)
                .join(
                    BankAccountSnapshot,
                    BankAccountSnapshot.source_bank_account_id == CompanyBankAccount.id,
                )
                .where(
                    BankAccountSnapshot.company_id == company,
                    BankAccountSnapshot.id == v.bank_snapshot_id,
                    CompanyBankAccount.company_id == company,
                    CompanyBankAccount.is_active,
                    CompanyBankAccount.version_no == BankAccountSnapshot.source_version_no,
                )
            )
            if not linked:
                missing.append("receipt_account_revalidation")
        if not info.get("payment_terms"):
            missing.append("payment_terms")
        if not info.get("delivery_terms"):
            missing.append("delivery_terms")
        if c.language == "bilingual" or c.language != v.header["language"]:
            missing.append("approved_translation")
        missing.extend(v.header.get("print_missing", []))
        for item in ("tax_no", "address", "contact"):
            if not parties["buyer"].get(item):
                missing.append("buyer." + item)
        info["missing"] = missing
        ver = ContractVersion(
            **common,
            contract_id=c.id,
            version_no=c.version_no,
            template_code=CODE,
            template_version=0,
            snapshot_json=info,
            reason=reason,
        )
        tx.add(ver)
        tx.flush()
        for role, facts in parties.items():
            tx.add(
                PartySnapshot(
                    **common,
                    contract_version_id=ver.id,
                    party_role=role,
                    facts=facts,
                    bank_snapshot_id=v.bank_snapshot_id if role == "seller" else None,
                )
            )
        for line in lines:
            tx.add(
                ContractLine(
                    **common,
                    contract_version_id=ver.id,
                    quotation_line_id=line.id,
                    facts=dict(
                        line.facts,
                        price_snapshot_id=str(line.price_snapshot_id),
                        description_snapshot_id=str(line.description_snapshot_id),
                        tax_version_id=str(line.tax_version_id),
                    ),
                    **{k: getattr(line, k) for k in COPY},
                )
            )
        tx.flush()
        audit_change(
            tx,
            actor=actor,
            request=request,
            company_id=company,
            category=Category.BUSINESS,
            action="contract.created" if isinstance(data, DraftContract) else "contract.revised",
            entity_type="sales_contract_version",
            entity_id=ver.id,
            reason=reason,
        )
        return Success(
            "sales_contract", c.id, status_code=201 if isinstance(data, DraftContract) else 200
        )

    create = isinstance(data, DraftContract)
    return execute(
        db,
        request,
        "create" if create else "revise",
        "sales_contract",
        "/api/v1/quotations/{id}/contract-drafts" if create else ROOT + "/{id}/versions",
        data.model_dump(mode="json"),
        work,
        id,
    )


COPY = (
    "line_no",
    "sku_id",
    "quantity",
    "unit_price",
    "unit_price_incl_tax",
    "tax_rate",
    "adjustment",
    "amount_excl_tax",
    "tax_amount",
    "amount_incl_tax",
)


@router.post("/quotations/{id}/contract-drafts", status_code=201)
def generate(
    id: UUID, data: DraftContract, db: DB, principal: Current, request: Request, key: Idempotency
) -> Response:
    return save(db, principal, request, id, data)


@router.put("/sales-contracts/{id}")
@router.post("/sales-contracts/{id}/versions")
def revise_contract(
    id: UUID, data: EditContract, db: DB, principal: Current, request: Request, key: Idempotency
) -> Response:
    return save(db, principal, request, id, data)


def summary(c: Contract) -> dict[str, Any]:
    return dict(
        id=c.id,
        contract_no=c.contract_no,
        quotation_id=c.quotation_id,
        quotation_version_id=c.quotation_version_id,
        customer_id=c.customer_id,
        language=c.language,
        status=c.status,
        version_no=c.version_no,
        currency_code=c.currency_code,
        **amounts_dict(c),
    )


@router.get("/sales-contracts")
def contracts(
    db: DB,
    principal: Current,
    response: Response,
    offset: int = 0,
    limit: int = 30,
    customer_id: UUID | None = None,
    quotation_id: UUID | None = None,
    salesperson_id: UUID | None = None,
    status: str | None = None,
    created_from: date | None = None,
    created_to: date | None = None,
    min_amount: str | None = None,
    max_amount: str | None = None,
) -> list[dict[str, Any]]:
    response.headers["Cache-Control"] = "private, no-store"
    stmt = visible(principal)
    if salesperson_id:
        stmt = stmt.where(Quotation.salesperson_id == salesperson_id)
    if status:
        stmt = stmt.where(Contract.status == status)
    local = func.date(func.timezone("Asia/Shanghai", Contract.created_at))
    if created_from:
        stmt = stmt.where(local >= created_from)
    if created_to:
        stmt = stmt.where(local <= created_to)
    for amount in [min_amount, max_amount]:
        if amount is not None and not re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]{1,2})?", amount):
            raise ApiError(ErrorCode.VALIDATION_ERROR)
    if min_amount:
        stmt = stmt.where(Contract.amount_incl_tax >= Decimal(min_amount))
    if max_amount:
        stmt = stmt.where(Contract.amount_incl_tax <= Decimal(max_amount))
    if customer_id:
        stmt = stmt.where(Contract.customer_id == customer_id)
    if quotation_id:
        stmt = stmt.where(Contract.quotation_id == quotation_id)
    return [
        summary(c)
        for c in db.scalars(
            stmt.order_by(Contract.created_at.desc(), Contract.id)
            .offset(max(0, offset))
            .limit(max(1, min(limit, 100)))
        )
    ]


@router.get("/sales-contracts/{id}")
def contract_detail(
    id: UUID, db: DB, principal: Current, response: Response, version_no: int | None = None
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "private, no-store"
    c = get_contract(db, principal, id)
    q = authorized(db, principal, c.quotation_id)
    n = c.version_no if version_no is None else version_no
    if not 1 <= n <= c.version_no:
        raise ApiError(ErrorCode.NOT_FOUND)
    v = version(db, c, n)
    return dict(
        summary(c),
        selected_version=n,
        reason=v.reason,
        created_at=v.created_at,
        created_by=v.created_by,
        template_code=v.template_code,
        template_version=v.template_version,
        source_stale=q.version_no != v.snapshot_json["source_version"] or converted(db, q),
        snapshot=v.snapshot_json,
        parties={x.party_role: x.facts for x in parts(db, v)},
        lines=[
            dict(
                line.facts,
                quotation_line_id=line.quotation_line_id,
                **{k: str(getattr(line, k)) for k in COPY},
            )
            for line in db.scalars(
                select(ContractLine)
                .where(
                    ContractLine.contract_version_id == v.id,
                    ContractLine.company_id == c.company_id,
                )
                .order_by(ContractLine.line_no)
            )
        ],
    )
