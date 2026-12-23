import hashlib
import json
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from yihe_api.audit.service import Actor, Category, audit_change
from yihe_api.auth.router import DB
from yihe_api.errors import ApiError, ErrorCode
from yihe_api.idempotency.service import FinalFailure, Success
from yihe_api.master_data.router import Idempotency
from yihe_api.pricing.policy import business_date
from yihe_api.products.rates import lock_company
from yihe_api.products.router import execute
from yihe_api.rbac.policy import scope_filters
from yihe_api.rbac.router import Current

from .models import Line, MarginEvent, MarginRule, Quotation, Revision
from .router import PATH, authorized

router = APIRouter(prefix="/quotations", tags=["margin"])
CONFIG = "quotation.margin_configure"
FIN = "quotation.margin_finance"
VIEW = "quotation.view_cost"


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)

    @field_validator("*", mode="before")
    @classmethod
    def exact(cls, v: Any) -> Any:
        if isinstance(v, float):
            raise ValueError("use decimal strings")
        return v


class Proposal(Input):
    effective_from: date
    minimum_rate: Decimal = Field(ge=0, le=1, max_digits=9, decimal_places=6)
    escalation_amount: Decimal = Field(ge=0, max_digits=18, decimal_places=2)
    reason: str = Field(min_length=1, max_length=500)
    version_no: Literal[1]


class Decision(Input):
    decision: Literal["APPROVED", "REJECTED"]
    reason: str = Field(min_length=1, max_length=500)
    version_no: Literal[1]


def save(tx: Session, actor: Actor, request: Request, row: MarginRule | MarginEvent) -> Success:
    row.company_id = actor.company_id
    row.created_by = row.updated_by = actor.user_id
    tx.add(row)
    tx.flush()
    kind = "margin_rule" if isinstance(row, MarginRule) else "margin_event"
    audit_change(
        tx,
        request=request,
        actor=actor,
        company_id=actor.company_id,
        category=Category.BUSINESS,
        action=kind + "." + row.status.lower(),
        entity_type=kind,
        entity_id=row.id,
    )
    return Success(kind, row.id, status_code=200)


def rules_for(company: UUID) -> Select[MarginRule]:
    return (
        select(MarginRule)
        .where(MarginRule.company_id == company)
        .order_by(MarginRule.effective_from.desc())
    )


def active(db: Session, company: UUID) -> MarginRule | None:
    return db.scalar(
        rules_for(company)
        .where(MarginRule.status == "APPROVED", MarginRule.effective_from <= business_date())
        .limit(1)
    )


def fields(x: MarginRule) -> dict[str, Any]:
    return dict(
        id=str(x.id),
        minimum_rate=str(x.minimum_rate),
        escalation_amount=str(x.escalation_amount),
        effective_from=str(x.effective_from),
    )


@router.get("/margin/rules")
def rules(db: DB, principal: Current, response: Response) -> list[dict[str, Any]]:
    principal.require(CONFIG if CONFIG in principal.grants else FIN, company=True)
    response.headers["Cache-Control"] = "no-store"
    return [
        {
            **fields(x),
            "status": x.status,
            "proposal_id": x.proposal_id,
            "reason": x.reason,
            "actor": x.created_by,
            "at": x.created_at,
        }
        for x in db.scalars(rules_for(principal.user.company_id))
    ]


@router.post("/margin/rules")
def propose(
    data: Proposal, db: DB, principal: Current, request: Request, key: Idempotency
) -> Response:
    principal.require(CONFIG, company=True)

    def work(tx: Session, actor: Actor) -> Success:
        if data.effective_from < business_date():
            raise FinalFailure(ErrorCode.VALIDATION_ERROR)
        return save(tx, actor, request, MarginRule(**data.model_dump(), status="PROPOSED"))

    return execute(
        db,
        request,
        "propose",
        "margin_rule",
        PATH + "/margin/rules",
        data.model_dump(mode="json"),
        work,
    )


@router.post("/margin/rules/{id}")
def ratify(
    id: UUID, data: Decision, db: DB, principal: Current, request: Request, key: Idempotency
) -> Response:
    principal.require(FIN, company=True)

    def work(tx: Session, actor: Actor) -> Success:
        lock_company(tx, actor.company_id)
        stmt = rules_for(actor.company_id)
        x = tx.scalar(stmt.where(MarginRule.id == id, MarginRule.status == "PROPOSED"))
        if not x:
            raise FinalFailure(ErrorCode.NOT_FOUND)
        if x.created_by == actor.user_id:
            raise FinalFailure(ErrorCode.FORBIDDEN)
        if tx.scalar(stmt.where(MarginRule.proposal_id == id)) or (
            data.decision == "APPROVED"
            and (
                x.effective_from < business_date()
                or tx.scalar(
                    stmt.where(
                        MarginRule.status == "APPROVED",
                        MarginRule.effective_from == x.effective_from,
                    )
                )
            )
        ):
            raise FinalFailure(ErrorCode.CONFLICT)
        return save(
            tx,
            actor,
            request,
            MarginRule(
                proposal_id=id,
                status=data.decision,
                version_no=2,
                reason=data.reason,
                effective_from=x.effective_from,
                minimum_rate=x.minimum_rate,
                escalation_amount=x.escalation_amount,
            ),
        )

    return execute(
        db,
        request,
        "decide",
        "margin_rule",
        PATH + "/margin/rules/{id}",
        data.model_dump(mode="json"),
        work,
        id,
    )


class Cost(Input):
    line_no: int = Field(gt=0)
    estimated_cost: Decimal = Field(ge=0, max_digits=18, decimal_places=6)
    basis: str = Field(min_length=1, max_length=500)


class Estimate(Input):
    action: Literal["estimate"]
    quotation_version: int = Field(gt=0)
    version_no: int = Field(ge=0)
    costs: list[Cost] = Field(min_length=1)
    rebate_claimed: bool = Field(strict=True)
    reason: str = Field(min_length=1, max_length=500)


class Review(Input):
    action: Literal["submit", "approve", "reject"]
    quotation_version: int = Field(gt=0)
    version_no: int = Field(gt=0)
    reason: str = Field(min_length=1, max_length=500)


def loss_level(loss: Decimal, verified: Decimal | None) -> str:
    if verified is None or verified <= 0:
        return "special"
    return "management" if verified < loss else "manager"


def measure(lines: list[Line], costs: dict[int, Decimal], rule: MarginRule) -> dict[str, Any]:
    with localcontext() as ctx:
        ctx.prec = 50

        def calc(net: Decimal, cost: Decimal) -> dict[str, Any]:
            margin = net - cost
            risk = (
                "LOSS"
                if margin < 0
                else "ZERO"
                if not net
                else "LOW"
                if margin < net * rule.minimum_rate
                else "NORMAL"
            )
            return dict(
                net=str(net),
                cost=str(cost),
                margin=str(margin),
                rate=str((margin / net).quantize(Decimal(".000001"), ROUND_HALF_UP))
                if net
                else None,
                risk=risk,
            )

        net = Decimal(0)
        total = Decimal(0)
        rows = []
        for line in lines:
            amount = (line.quantity * costs[line.line_no]).quantize(Decimal(".01"), ROUND_HALF_UP)
            net += line.amount_excl_tax
            total += amount
            if total >= 10**16:
                raise FinalFailure(ErrorCode.VALIDATION_ERROR)
            rows.append(dict(line_no=line.line_no, **calc(line.amount_excl_tax, amount)))
        summary = calc(net, total)
        risks = {x["risk"] for x in rows + [summary]}
        levels = []
        if "LOSS" in risks:
            levels = [loss_level(max(-Decimal(x["margin"]) for x in rows + [summary]), None)]
        elif risks != {"NORMAL"}:
            levels = ["manager"]
        if levels and net >= rule.escalation_amount:
            levels.append("management")
        return dict(lines=rows, total=summary, levels=levels, rule=fields(rule))


def check(db: Session, p: Current, id: UUID, code: str) -> None:
    if not db.scalar(
        select(Quotation.id).where(
            Quotation.id == id,
            *scope_filters(p, code, Quotation.company_id, owner_employee=Quotation.salesperson_id),
        )
    ):
        raise ApiError(ErrorCode.FORBIDDEN)


def history(company: UUID, rev: UUID) -> Select[MarginEvent]:
    return (
        select(MarginEvent)
        .where(MarginEvent.company_id == company, MarginEvent.quotation_version_id == rev)
        .order_by(MarginEvent.version_no.desc())
    )


def revision(db: Session, q: Quotation, v: int) -> Revision:
    return db.scalars(
        select(Revision).where(
            Revision.company_id == q.company_id,
            Revision.quotation_id == q.id,
            Revision.version_no == v,
        )
    ).one()


@router.get("/{id}/margin")
def read_margin(
    id: UUID,
    db: DB,
    principal: Current,
    response: Response,
    version: int | None = None,
    detail: bool = False,
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "private, no-store"
    q = authorized(db, principal, id)
    if detail:
        check(db, principal, id, VIEW)
    if version is not None and not 1 <= version <= q.version_no:
        raise ApiError(ErrorCode.NOT_FOUND)
    rev = revision(db, q, version or q.version_no)
    events = list(db.scalars(history(q.company_id, rev.id)))
    last = events[0] if events else None
    rule = active(db, q.company_id)
    valid = bool(
        last
        and last.status in ("CLEARED", "APPROVED")
        and rule
        and rule.id == last.rule_id
        and rev.version_no == q.version_no
    )
    result: dict[str, Any] = dict(
        version_no=last.version_no if last else 0,
        status=last.status if last else "DRAFT",
        margin_valid=valid,
    )
    if detail:
        result["history"] = [
            dict(
                status=x.status,
                at=x.created_at,
                actor=x.created_by,
                version_no=x.version_no,
                **x.snapshot,
            )
            for x in events
        ]
    return result


@router.post("/{id}/margin")
def review(
    id: UUID,
    data: Estimate | Review,
    db: DB,
    principal: Current,
    request: Request,
    key: Idempotency,
) -> Response:
    authorized(db, principal, id)
    if data.action != "submit":
        check(db, principal, id, VIEW)
        check(
            db,
            principal,
            id,
            "quotation.margin_estimate" if data.action == "estimate" else "quotation.approve",
        )

    def work(tx: Session, actor: Actor) -> Success:
        company = actor.company_id
        lock_company(tx, company)
        q = authorized(tx, principal, id, True)
        if q.version_no != data.quotation_version:
            raise FinalFailure(ErrorCode.VERSION_CONFLICT)
        rev = revision(tx, q, q.version_no)
        last = tx.scalar(history(company, rev.id).limit(1))
        if (last.version_no if last else 0) != data.version_no:
            raise FinalFailure(ErrorCode.VERSION_CONFLICT)
        lines = list(
            tx.scalars(
                select(Line)
                .where(Line.company_id == company, Line.quotation_version_id == rev.id)
                .order_by(Line.line_no)
            )
        )
        rule = active(tx, company)
        uid = str(actor.user_id)
        snap: dict[str, Any]
        if isinstance(data, Estimate):
            costs = {c.line_no: c.model_dump(mode="json") for c in data.costs}
            if len(costs) != len(data.costs) or set(costs) != {x.line_no for x in lines}:
                raise FinalFailure(ErrorCode.VALIDATION_ERROR)
            snap = dict(
                costs=[
                    dict(
                        **costs[x.line_no],
                        sku=str(x.sku_id),
                        unit=x.facts["unit"],
                        quantity=str(x.quantity),
                    )
                    for x in lines
                ],
                estimator=uid,
                estimate_reason=data.reason,
                rebate_claimed=data.rebate_claimed,
                quote_date=str(rev.quote_date),
            )
            status = "ESTIMATED"
        else:
            if not last or not rule:
                raise FinalFailure(ErrorCode.CONFLICT)
            prior = last.snapshot
            if data.action == "submit":
                if last.status not in ("ESTIMATED", "REJECTED") and last.rule_id == rule.id:
                    raise FinalFailure(ErrorCode.CONFLICT)
                snap = {
                    k: prior[k]
                    for k in (
                        "costs",
                        "estimator",
                        "estimate_reason",
                        "rebate_claimed",
                        "quote_date",
                    )
                }
                snap.update(
                    measure(
                        lines,
                        {c["line_no"]: Decimal(c["estimated_cost"]) for c in snap["costs"]},
                        rule,
                    )
                )
                snap.update(applicant=uid, submission=data.reason, approvers=[])
                status = (
                    "HELD" if snap["rebate_claimed"] else "PENDING" if snap["levels"] else "CLEARED"
                )
            else:
                if last.status != "PENDING" or last.rule_id != rule.id:
                    raise FinalFailure(ErrorCode.VERSION_CONFLICT)
                if uid in [
                    str(q.created_by),
                    str(rev.created_by),
                    prior["applicant"],
                    prior["estimator"],
                    *prior["approvers"],
                ]:
                    raise FinalFailure(ErrorCode.FORBIDDEN)
                level = prior["levels"][len(prior["approvers"])]
                check(tx, principal, id, "quotation.margin_" + level)
                snap = dict(
                    prior,
                    approvers=[*prior["approvers"], uid],
                    decision=data.action,
                    reason=data.reason,
                    level=level,
                )
                status = (
                    "REJECTED"
                    if data.action == "reject"
                    else "APPROVED"
                    if len(snap["approvers"]) == len(snap["levels"])
                    else "PENDING"
                )
        digest = hashlib.sha256(
            json.dumps([str(rev.id), snap], sort_keys=True).encode()
        ).hexdigest()
        return save(
            tx,
            actor,
            request,
            MarginEvent(
                quotation_version_id=rev.id,
                rule_id=rule.id if rule else None,
                status=status,
                snapshot=snap,
                input_hash=digest,
                version_no=data.version_no + 1,
            ),
        )

    return execute(
        db,
        request,
        data.action,
        "margin_event",
        PATH + "/{id}/margin",
        data.model_dump(mode="json"),
        work,
        id,
    )
