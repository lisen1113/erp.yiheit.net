"""T044. Each decision appends evidence. Approval never issues a contract."""

import os
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from yihe_api.audit.service import Actor, Category, audit_change
from yihe_api.auth.router import DB
from yihe_api.errors import ApiError, ErrorCode
from yihe_api.idempotency.service import Success
from yihe_api.master_data.router import Idempotency
from yihe_api.products import rates
from yihe_api.products.router import execute
from yihe_api.rbac.router import Current, current_principal
from yihe_api.tracing import current_trace_id

from . import contracts
from .approval_log import digest
from .margin import check
from .models import Contract, ContractApproval, ContractVersion, Revision
from .router import authorized
from .template_engine import Strict

router = APIRouter(tags=["contract-approval"])
PATH = "/sales-contracts/{id}/approvals"
GM = "MANAGEMENT"
PERMS = {
    "BUSINESS": "contract.review.business",
    "BUSINESS_OWNER": "contract.review.owner",
    "FINANCE": "contract.review.finance",
    "LEGAL": "contract.review.legal",
    "TRANSLATION_REVIEW": "contract.translation_review",
    GM: "contract.approve",
    "SUBMIT": "contract.submit",
}


class Decision(Strict):
    version_no: int = Field(ge=1, strict=True)
    sequence: int = Field(ge=0, strict=True)
    basis: str = Field(pattern="^[a-f0-9]{64}$")
    action: Literal["submit", "withdraw", "approve", "reject"]
    route: Literal[
        "BUSINESS",
        "BUSINESS_OWNER",
        "FINANCE",
        "LEGAL",
        "TRANSLATION_REVIEW",
        "MANAGEMENT",
        "SUBMIT",
    ]
    comment: str = Field(min_length=1, max_length=1000)
    acknowledge: bool = Field(default=False, strict=True)
    escalate: bool = Field(default=False, strict=True)
    exception: bool = Field(default=False, strict=True)


def automatic_policy(company: UUID, plan: dict[str, Any]) -> bool:
    # Explicit company + approved template digest. A new edition must opt in again.
    template = plan.get("basis", {}).get("template", "")
    allowed = os.environ.get("ERP_CONTRACT_AUTO_LOW", "").split(",")
    return bool(
        isinstance(template, str) and len(template) == 64 and f"{company}:{template}" in allowed
    )


def assessed_risk(plan: dict[str, Any]) -> str | None:
    # T043 grades deviations only. Verify the unchanged standard explicitly.
    risk = plan.get("risk")
    if risk is not None:
        return str(risk)
    rows = plan.get("instances", [])
    if (
        plan.get("rules") == "T043-A1"
        and rows
        and any(x["actual"]["selected"] for x in rows)
        and all(x.get("modified") is False and x.get("effective_risk") == "LOW" for x in rows)
    ):
        return "LOW"
    return None


def requirements(risk: str | None, required: set[str], automatic: bool) -> set[str]:
    routes = set(required)
    if risk == "HIGH":
        routes.add(GM)
    elif not routes and (risk != "LOW" or not automatic):
        routes.add("BUSINESS")
    return routes


def assess(db: Session, p: Current, c: Contract, v: ContractVersion) -> dict[str, Any]:
    report = contracts.clause_requirements(c.id, db, p, Response())
    plan = v.snapshot_json.get("binding", {}).get("governance", {})
    blocks = (set(report["blockers"]) | set(plan.get("blockers", []))) - {
        "T044_PENDING",
        "contract_review",
    }
    facts = plan.get("facts", {})
    risk = assessed_risk(plan)
    if (
        risk not in ("LOW", "MEDIUM", "HIGH")
        or not facts.get("evidence")
        or any(x is None for x in facts.values())
    ):
        blocks.add("UNKNOWN_RISK")
    if digest({k: x for k, x in plan.items() if k != "sha256"}) != report["sha256"]:
        blocks.add("INVALID_PLAN")
    if c.status != "draft" or v.id is None:
        blocks.add("LOCKED")
    if not set(report["required"]) <= PERMS.keys() - {"SUBMIT"}:
        blocks.add("UNKNOWN_ROUTE")
    auto = automatic_policy(c.company_id, plan)
    routes = sorted(requirements(risk, set(report["required"]), auto))
    return dict(
        risk=risk,
        required=report["required"],
        routes=routes,
        blockers=sorted(blocks),
        basis=digest([v.id, v.snapshot_json, auto, routes]),
        plan_hash=report["sha256"],
        risks=[
            {k: item.get(k) for k in ("code", "effective_risk", "diff", "reason")}
            for item in plan.get("instances", [])
        ],
    )


def history(db: Session, v: ContractVersion) -> list[ContractApproval]:
    return list(
        db.scalars(
            select(ContractApproval)
            .where(
                ContractApproval.company_id == v.company_id,
                ContractApproval.contract_version_id == v.id,
            )
            .order_by(ContractApproval.version_no)
        )
    )


@router.get(PATH)
def review(
    id: UUID, db: DB, principal: Current, response: Response, version_no: int | None = None
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "private, no-store"
    c = contracts.get_contract(db, principal, id)
    if version_no is not None and not 1 <= version_no <= c.version_no:
        raise ApiError(ErrorCode.NOT_FOUND)
    v = contracts.version(db, c, version_no or c.version_no)
    events = history(db, v)
    report = (
        assess(db, principal, c, v)
        if v.version_no == c.version_no
        else dict(blockers=["OLD_VERSION"])
    )
    if (
        events
        and events[-1].status == "pending"
        and events[-1].evidence.get("escalated")
        and "routes" in report
    ):
        report["routes"] = sorted(set(report["routes"]) | {GM})
    return dict(
        **report,
        version_no=v.version_no,
        sequence=len(events),
        status=events[-1].status if events else "draft",
        history=[
            dict(
                route=e.approval_type,
                actor=e.approver_id,
                at=e.acted_at,
                comment=e.comment,
                status=e.status,
                trace=e.trace_id,
                evidence=e.evidence,
            )
            for e in events
        ],
    )


def decide(
    c: Contract,
    v: ContractVersion,
    user: UUID,
    d: Decision,
    report: dict[str, Any],
    events: list[ContractApproval],
) -> tuple[str, dict[str, Any]]:
    def guard(ok: bool, reason: str) -> None:
        if not ok:
            raise contracts.Refused(c.quotation_id, reason)

    guard(
        d.version_no == v.version_no and d.sequence == len(events) and d.basis == report["basis"],
        "STALE_DECISION",
    )
    guard(bool(d.comment.strip()), "COMMENT_REQUIRED")
    last = events[-1] if events else None
    pending = last is not None and last.status == "pending"
    guard((d.route == "SUBMIT") == (d.action in ("submit", "withdraw")), "INVALID_ROUTE")
    guard(not d.exception or (d.route == GM and d.action == "approve"), "INVALID_EXCEPTION")
    evidence: dict[str, Any] = dict(
        report=report,
        action=d.action,
        acknowledged=d.acknowledge,
        exception=d.exception,
        self_approved=False,
        completed=[],
    )
    guard(
        not d.escalate or (d.action == "submit" and report["risk"] == "MEDIUM"),
        "INVALID_ESCALATION",
    )
    if d.action == "withdraw":
        guard(
            pending and last is not None and last.evidence["submitter"] == str(user),
            "NOT_SUBMITTER",
        )
        return "withdrawn", evidence
    if report["blockers"]:
        # Only controlled reason codes and a digest enter the audit reason field.
        code = "UNKNOWN_RISK" if any("UNKNOWN" in x for x in report["blockers"]) else "INCOMPLETE"
        raise contracts.Refused(c.quotation_id, f"BLOCKED:{code}:{digest(report['blockers'])}")
    routes = set(report["routes"])
    escalated = (
        d.escalate if d.action == "submit" else bool(last and last.evidence.get("escalated"))
    )
    if escalated:
        routes.add(GM)
    evidence["escalated"] = escalated
    if d.action == "submit":
        guard(last is None or last.status == "withdrawn", "NEW_VERSION_REQUIRED")
        evidence.update(submitter=str(user), automatic=not routes)
        return ("pending" if routes else "approved"), evidence
    if not last or not pending or last.requirement_hash != d.basis:
        raise contracts.Refused(c.quotation_id, "NOT_PENDING_OR_STALE")
    submitter = last.evidence["submitter"]
    same = submitter == str(user)
    guard(user not in (c.created_by, v.created_by) and (not same or d.route == GM), "MAKER_CHECKER")
    completed = set(last.evidence["completed"])
    left = routes - completed
    guard(d.route in left or (d.route == GM and report["risk"] == "MEDIUM"), "ROUTE_NOT_REQUIRED")
    if d.route == GM and d.action == "approve":
        guard(not same or d.exception, "SELF_EXCEPTION_REQUIRED")
        guard(not (d.exception or report["risk"] == "HIGH") or d.acknowledge, "ACK_REQUIRED")
        guard(
            not left - {GM}
            or (
                d.exception and left - {GM} == {"BUSINESS"} and "BUSINESS" not in report["required"]
            ),
            "MANDATORY_REVIEWS",
        )
        completed.update(left)
    else:
        completed.add(d.route)
    evidence.update(
        submitter=submitter,
        self_approved=same and d.action == "approve",
        completed=sorted(completed) if d.action == "approve" else sorted(routes - left),
    )
    if d.action == "reject":
        return "rejected", evidence
    return ("approved" if routes <= completed else "pending"), evidence


@router.post(PATH)
def act(
    id: UUID, data: Decision, db: DB, principal: Current, request: Request, key: Idempotency
) -> Response:
    perm = PERMS[data.route]
    rates.lock_company(db, principal.user.company_id)
    p = current_principal(request, db)
    p.require(perm, company=data.route == GM)
    c = contracts.get_contract(db, p, id)
    check(db, p, c.quotation_id, perm)

    def work(tx: Session, actor: Actor) -> Success:
        quote = authorized(tx, p, c.quotation_id, True)
        tx.refresh(c, with_for_update=True)
        v = contracts.version(tx, c, c.version_no)
        report = assess(tx, p, c, v)
        if (
            data.action != "withdraw"
            and quote.version_no != tx.get_one(Revision, c.quotation_version_id).version_no
        ):
            raise contracts.Refused(c.quotation_id, "STALE_QUOTE")
        status, evidence = decide(c, v, actor.user_id, data, report, history(tx, v))
        event = ContractApproval(
            company_id=c.company_id,
            contract_id=id,
            contract_version_id=v.id,
            approval_type="AUTO" if evidence.get("automatic") else data.route,
            approver_id=actor.user_id,
            status=status,
            comment=data.comment.strip(),
            acted_at=datetime.now(UTC),
            version_no=data.sequence + 1,
            created_by=actor.user_id,
            updated_by=actor.user_id,
            requirement_hash=data.basis,
            risk_level=report["risk"] or "UNKNOWN",
            trace_id=current_trace_id(),
            evidence=evidence,
        )
        tx.add(event)
        tx.flush()
        actions = ["contract." + data.action]
        if evidence["self_approved"]:
            actions.append("contract.gm_self_approved")
        if data.exception:
            actions.append("contract.gm_exception")
        if status == "approved":
            actions.append("contract.freeze")
        for action in actions:
            audit_change(
                tx,
                request=request,
                actor=actor,
                company_id=c.company_id,
                category=Category.BUSINESS,
                action=action,
                entity_type="contract_approval",
                entity_id=event.id,
                reason=digest(data.comment),
                after={"preview_hash": data.basis},
            )
        return Success("contract_approval", event.id, status_code=200)

    return execute(
        db,
        request,
        "decide",
        "contract_approval",
        "/api/v1" + PATH,
        data.model_dump(mode="json"),
        work,
        id,
    )
