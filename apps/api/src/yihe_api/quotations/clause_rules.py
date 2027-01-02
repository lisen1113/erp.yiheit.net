"""T043. Only server-owned facts may drive special terms and routing."""

import re
from collections import defaultdict
from dataclasses import asdict, dataclass
from typing import Any, Literal, Self

from pydantic import Field, model_validator

from .template_engine import Edit, Pin, Strict, Wording

Risk = Literal["LOW", "MEDIUM", "HIGH"]
Tag = Literal["common", "hardware", "subscription", "service", "rental", "data", "compliance"]
Kind = Literal[
    "definition",
    "payment",
    "delivery",
    "acceptance",
    "invoice",
    "warranty",
    "subscription",
    "rental",
    "privacy",
    "liability",
    "force_majeure",
    "dispute",
    "notice",
    "effect",
    "compliance",
    "law",
    "jurisdiction",
]
LEVELS = ("LOW", "MEDIUM", "HIGH")
LEGAL = {"liability", "law", "jurisdiction", "dispute", "privacy", "compliance"}
FINANCE = {"payment", "invoice"}


class Standard(Strict):
    code: str = Field(pattern="^[A-Z][A-Z_]{0,39}$")
    contract_type: Literal["main", "supplement", "termination"] = "main"
    language: Literal["zh", "en", "bilingual"]
    category: Kind
    tag: Tag
    risk_level: Risk
    editable_mode: Literal["LOCKED", "PARAMETER_ONLY", "CONTROLLED_TEXT"]
    wording: Wording
    parameters: dict[str, Wording] = Field(default_factory=dict, max_length=12)
    synthetic: bool = True

    @model_validator(mode="after")
    def valid(self) -> Self:
        self.wording.validate_language(self.language)
        if self.code == "PRIORITY" or (self.editable_mode == "PARAMETER_ONLY") != bool(
            self.parameters
        ):
            raise ValueError("优先条款不可替代，参数模式须配置已审选项")
        for k, v in self.parameters.items():
            if not re.fullmatch("[A-Z_]{1,30}", k):
                raise ValueError("选项编码无效")
            v.validate_language(self.language)
        if self.category in {"rental", "subscription"} and self.category != self.tag:
            raise ValueError("特别条款场景不匹配")
        if self.category in LEGAL and self.risk_level != "HIGH":
            raise ValueError("强制法务项须高风险")
        return self


@dataclass(frozen=True)
class Facts:
    # No client field may supply these. None means the fact is unavailable.
    special: tuple[str, ...] | None = None
    finance_change: bool | None = None
    outside_terms: bool | None = None
    above_threshold: bool | None = None
    evidence: str | None = None
    rental_contract: bool = False
    quote_mismatch: bool = False
    priority_changed: bool = False


def normalized(value: str) -> str:
    return value.replace("\r\n", "\n").replace("\r", "\n")


def analyze(
    pairs: list[tuple[Pin, Standard, int]],
    tags: set[str],
    facts: Facts,
    edits: dict[str, Edit],
    dependencies: list[str],
) -> dict[str, Any]:
    blocks = set(dependencies)
    routes: dict[str, set[str]] = defaultdict(set)
    if "rental" in (facts.special or ()) and not facts.rental_contract:
        blocks.add("RENTAL_CONTEXT_REQUIRED")
    tags = tags.union({"common"}, facts.special or ())
    if not facts.rental_contract:
        tags.discard("rental")
    if not facts.evidence:
        blocks.add("EVIDENCE_UNKNOWN")
    for field, value in asdict(facts).items():
        if value is None:
            blocks.add(field.upper() + "_UNKNOWN")
    if facts.priority_changed:
        routes["LEGAL"].add("LANGUAGE_PRIORITY")
    if facts.quote_mismatch:
        blocks.add("RETURN_TO_QUOTATION")
    if facts.finance_change:
        routes["FINANCE"].add("PAYMENT_OR_ACCOUNT")
    if facts.outside_terms:
        for role in ("FINANCE", "BUSINESS_OWNER"):
            routes[role].add("TERMS_EXCEEDED")
    if facts.above_threshold:
        routes["MANAGEMENT"].add("AMOUNT_THRESHOLD")
    seen = set()
    groups: set[str] = set()
    used = set()
    mandatory = {
        "hardware": "warranty",
        "subscription": "subscription",
        "service": "acceptance",
        "rental": "rental",
        "data": "privacy",
        "compliance": "compliance",
    }
    instances: list[dict[str, Any]] = []
    risk = -1
    group_floor: dict[str, int] = {}
    for index, (pin, s, edition) in enumerate(pairs, 1):
        if s.tag not in tags:
            continue
        if s.code in seen:
            raise ValueError("DUPLICATE_CODE")
        seen.add(s.code)
        change = edits.get(s.code)
        mode = s.editable_mode
        selected = pin.default_selected
        wording = s.wording
        level = pin.level
        pos = index
        if change:
            if mode == "LOCKED":
                raise ValueError("LOCKED")
            if change.wording:
                if mode != "CONTROLLED_TEXT" or change.parameter:
                    raise ValueError("TEXT_FORBIDDEN")
                wording = change.wording
                wording.validate_language(s.language)
            if change.parameter:
                if change.parameter not in s.parameters:
                    raise ValueError("INVALID_OPTION")
                wording = s.parameters[change.parameter]
            if any(x is not None for x in (change.selected, change.position, change.level)):
                if not pin.optional or mode != "CONTROLLED_TEXT":
                    raise ValueError("REQUIRED_CLAUSE")
                selected = change.selected if change.selected is not None else selected
                pos = change.position or index
                level = change.level or level
        if selected:
            if pin.exclusive_group:
                if pin.exclusive_group in groups:
                    blocks.add("EXCLUSIVE:" + pin.exclusive_group)
                groups.add(pin.exclusive_group)
            if s.tag == "common" or mandatory.get(s.tag) == s.category:
                used.add(s.tag)
        elif not pin.optional:
            raise ValueError("REQUIRED_CLAUSE")
        if not selected and not pin.default_selected:
            if change:
                raise ValueError("INACTIVE_OPTION")
            continue
        base = dict(
            **s.wording.model_dump(), level=pin.level, position=index, selected=pin.default_selected
        )
        actual = dict(**wording.model_dump(), level=level, position=pos, selected=selected)
        diff = [k for k in actual if normalized(str(actual[k])) != normalized(str(base[k]))]
        if change and not diff:
            raise ValueError("NO_CHANGE")
        if diff:
            if pin.exclusive_group:
                group_floor[pin.exclusive_group] = max(
                    group_floor.get(pin.exclusive_group, 0), LEVELS.index(s.risk_level)
                )
            risk = max(risk, LEVELS.index(s.risk_level))
            routes["BUSINESS"].add(s.code)
            if s.category in LEGAL or s.risk_level != "LOW":
                routes["LEGAL"].add(s.code)
            if s.category in FINANCE:
                routes["FINANCE"].add(s.code)
            if s.language == "bilingual":
                routes["TRANSLATION_REVIEW"].add(s.code)
            if s.category in FINANCE and change and change.wording:
                blocks.add("VERIFY_STRUCTURED_TERMS:" + s.code)
        if selected and s.tag in {"rental", "subscription", "data", "compliance"}:
            routes["LEGAL" if s.category in LEGAL or s.risk_level != "LOW" else "BUSINESS"].add(
                s.code
            )
        instances.append(
            dict(
                group=pin.exclusive_group,
                code=s.code,
                id=str(pin.id),
                sha256=pin.sha256,
                edition=edition,
                standard=s.model_dump(mode="json"),
                base=base,
                actual=actual,
                diff=diff,
                modified=bool(diff),
                parameter=change.parameter if change else None,
                reason=change.reason if change else None,
            )
        )
    for item in instances:
        rating = LEVELS.index(item["standard"]["risk_level"])
        item["effective_risk"] = LEVELS[max(rating, group_floor.get(item["group"], 0))]
    if set(edits) - seen:
        raise ValueError("UNKNOWN_CLAUSE")
    for tag in tags - used:
        blocks.add("MISSING:" + tag)
    moved = [x for x in instances if "position" in x["diff"]]
    destinations = [x["actual"]["position"] for x in moved]
    if len(set(destinations)) != len(moved):
        raise ValueError("AMBIGUOUS_ORDER")
    for item in sorted(moved, key=lambda x: x["actual"]["position"]):
        instances.remove(item)
        instances.insert(item["actual"]["position"] - 1, item)
    counters = [0, 0, 0]
    last = 0
    for item in instances:
        if item["actual"]["selected"]:
            level = item["actual"]["level"]
            if level > last + 1:
                blocks.add("LEVEL:" + item["code"])
            counters[level - 1] += 1
            counters[level:] = [0] * (3 - level)
            item["number"] = ".".join(str(x) for x in counters[:level])
            last = level
    return dict(
        status="DRAFT_ONLY",
        rules="T043-A1",
        facts=asdict(facts),
        tags=sorted(tags),
        instances=instances,
        risk=LEVELS[risk] if risk >= 0 else None,
        required={k: sorted(v) for k, v in sorted(routes.items())},
        blockers=sorted(blocks | {"T044_PENDING"}),
    )
