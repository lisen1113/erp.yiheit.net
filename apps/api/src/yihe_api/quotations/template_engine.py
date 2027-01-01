"""T042 declarative paired clauses. No evaluation, HTML, external assets or arithmetic."""

import re
from typing import Any, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .approval_log import digest

LANGS = {"zh": ["zh"], "en": ["en"], "bilingual": ["zh", "en"]}
TOKEN = re.compile(r"\{([a-z_]+)\}")
FIELDS = {
    "contract_no",
    "date",
    "currency",
    "net",
    "tax",
    "total",
    "buyer",
    "seller",
    "payment",
    "delivery",
    "bank",
    "items",
    "priority",
    "address",
    "seller_address",
    "contact",
}
DANGER = re.compile(
    r"[<>$\x00-\x08\x0b-\x1f\u202a-\u202e]|://|www\.|javascript:|data:|ftp:|mailto:|\\", re.I
)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Clause(Strict):
    key: str = Field(pattern=r"^[A-Z][A-Z_]{0,39}$")
    level: int = Field(1, ge=1, le=3, strict=True)
    zh: str = Field("", max_length=3000)
    en: str = Field("", max_length=3000)


class Content(Strict):
    code: str = Field(pattern=r"^[A-Z][A-Z0-9_]{1,39}$")
    contract_type: Literal["main", "supplement", "termination"] = "main"
    language: Literal["zh", "en", "bilingual"]
    priority: Literal["zh", "en"] | None = None
    synthetic: bool = True
    clauses: list[Clause] = Field(min_length=1, max_length=60)

    @model_validator(mode="after")
    def validate_pairs(self) -> Self:
        if (self.language == "bilingual") != (self.priority is not None):
            raise ValueError("双语版本须明确优先语言")
        if len({x.key for x in self.clauses}) != len(self.clauses):
            raise ValueError("条款标识重复")
        all_tokens: list[str] = []
        previous = 0
        for clause in self.clauses:
            if clause.level > previous + 1:
                raise ValueError("条款层级跳跃")
            previous = clause.level
            pair = []
            for lang in ("zh", "en"):
                value = getattr(clause, lang)
                if bool(value) != (lang in LANGS[self.language]):
                    raise ValueError(f"{clause.key}.{lang} 译文不匹配")
                if not value:
                    continue
                tokens = TOKEN.findall(value)
                literal = TOKEN.sub("", value)
                if DANGER.search(value) or re.search(r"[{}\d￥%]", literal) or set(tokens) - FIELDS:
                    raise ValueError(
                        f"{clause.key}.{lang} 仅允许白名单字段和纯文本，数字由快照提供"
                    )
                pair.append(sorted(tokens))
            if pair[0] != pair[-1]:
                raise ValueError(f"{clause.key} 绑定字段不一致")
            all_tokens.extend(pair[0])
        required = {
            "buyer",
            "seller",
            "contract_no",
            "date",
            "items",
            "currency",
            "total",
            "payment",
            "delivery",
        }
        if required - set(all_tokens) or all_tokens.count("priority") != int(bool(self.priority)):
            raise ValueError("核心绑定字段或优先条款缺失")
        if self.priority and not any(
            c.key == "PRIORITY" and c.zh == "{priority}" and c.en == "{priority}"
            for c in self.clauses
        ):
            raise ValueError("优先条款必须以独立受控模块绑定")
        return self


class Choice(Strict):
    version_no: int = Field(ge=1, strict=True)
    template_id: UUID


class Bind(Choice):
    preview_hash: str = Field(pattern="^[a-f0-9]{64}$")
    reason: str = Field(min_length=1, max_length=100)


class Translation(Strict):
    version_no: int = Field(ge=1, strict=True)
    evidence: str = Field(min_length=1, max_length=200)
    fields: dict[
        Literal[
            "buyer_en",
            "buyer_address_en",
            "contact_en",
            "seller_en",
            "seller_address_en",
            "payment_en",
            "delivery_en",
            "payment_zh",
            "delivery_zh",
        ],
        str,
    ]

    @field_validator("fields")
    @classmethod
    def clean(cls, fields: dict[str, str]) -> dict[str, str]:
        if not fields or any(
            not v.strip() or len(v) > 600 or DANGER.search(v) or re.search(r"[{}]|\d{12,}", v)
            for v in fields.values()
        ):
            raise ValueError("补充字段无效")
        if any(
            (k.endswith("_en") and re.search(r"[一-鿿]", v)) or re.search(r"(?:\d[ .-]*){12}", v)
            for k, v in fields.items()
        ):
            raise ValueError("禁止中文回填英文或录入完整账号")
        return {k: v.strip() for k, v in fields.items()}


def compose(
    content: Content,
    shared: dict[str, str],
    localized: dict[str, dict[str, str]],
    missing: list[str],
) -> list[dict[str, Any]]:
    sections = []
    counters = [0, 0, 0]
    for clause in content.clauses:
        counters[clause.level - 1] += 1
        counters[clause.level :] = [0] * (3 - clause.level)
        n = ".".join(str(x) for x in counters[: clause.level])
        block: dict[str, Any] = {"number": n, "key": clause.key}
        for lang in LANGS[content.language]:
            values = {**localized[lang], **shared}
            if content.priority:
                values["priority"] = {
                    "zh": {"zh": "以中文版本为准", "en": "The Chinese version prevails."},
                    "en": {"zh": "以英文版本为准", "en": "The English version prevails."},
                }[content.priority][lang]

            def replace(
                match: re.Match[str],
                values: dict[str, str] = values,
                clause: Clause = clause,
                lang: str = lang,
            ) -> str:
                key = match.group(1)
                value = values.get(key)
                if not value:
                    missing.append(f"{clause.key}.{lang}.{key}")
                    return "〔待补〕" if lang == "zh" else "[MISSING]"
                return value

            block[lang] = TOKEN.sub(replace, getattr(clause, lang))
        sections.append(block)
    return sections


def fingerprint(content: Content) -> str:
    return digest(content.model_dump(mode="json"))
