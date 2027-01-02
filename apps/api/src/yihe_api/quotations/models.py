from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Numeric,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from yihe_api.db.models import (
    AMOUNT,
    QUANTITY,
    TAX_RATE,
    AuditMixin,
    Base,
    CompanyScopeMixin,
    IdentityMixin,
    SoftDeleteMixin,
)
from yihe_api.products.models import reference


class Record(IdentityMixin, CompanyScopeMixin, AuditMixin, SoftDeleteMixin):
    pass


class Quotation(Record, Base):
    __tablename__ = "quotation"
    __table_args__ = (
        UniqueConstraint("company_id", "id"),
        UniqueConstraint("company_id", "quote_no"),
        reference("customer_id", "customer_profile"),
        reference("salesperson_id", "employee"),
    )
    quote_no: Mapped[str] = mapped_column(String(40))
    customer_id: Mapped[UUID]
    salesperson_id: Mapped[UUID]


class Totals:
    amount_excl_tax: Mapped[Decimal] = mapped_column(AMOUNT)
    tax_amount: Mapped[Decimal] = mapped_column(AMOUNT)
    amount_incl_tax: Mapped[Decimal] = mapped_column(AMOUNT)


def balance() -> CheckConstraint:
    return CheckConstraint(
        "amount_excl_tax>=0 AND tax_amount>=0 AND amount_excl_tax+tax_amount=amount_incl_tax",
        name="balanced",
    )


class Revision(Record, Totals, Base):
    __tablename__ = "quotation_version"
    __table_args__ = (
        UniqueConstraint("company_id", "id"),
        UniqueConstraint("company_id", "quotation_id", "version_no"),
        reference("quotation_id", "quotation"),
        CheckConstraint("currency_code='CNY'", name="cny"),
        balance(),
    )
    quotation_id: Mapped[UUID]
    quote_date: Mapped[date]
    valid_until: Mapped[date | None]
    tax_inclusive: Mapped[bool]
    currency_code: Mapped[str] = mapped_column(String(3), server_default="CNY")
    contact_id: Mapped[UUID | None] = mapped_column(ForeignKey("customer_contact.id"))
    bank_snapshot_id: Mapped[UUID | None] = mapped_column(ForeignKey("bank_account_snapshot.id"))
    header: Mapped[dict[str, Any]] = mapped_column(JSONB)


class Line(Record, Totals, Base):
    __tablename__ = "quotation_line"
    __table_args__ = (
        reference("quotation_version_id", "quotation_version"),
        reference("sku_id", "product_sku"),
        reference("tax_version_id", "tax_rate_version"),
        UniqueConstraint("company_id", "quotation_version_id", "line_no"),
        CheckConstraint(
            "quantity>0 AND unit_price>=0 AND line_no>0 AND tax_rate BETWEEN 0 AND 1", name="valid"
        ),
        balance(),
    )
    quotation_version_id: Mapped[UUID]
    line_no: Mapped[int]
    sku_id: Mapped[UUID]
    quantity: Mapped[Decimal] = mapped_column(QUANTITY)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(18, 6))
    unit_price_incl_tax: Mapped[Decimal] = mapped_column(Numeric(18, 6))
    tax_version_id: Mapped[UUID]
    tax_rate: Mapped[Decimal] = mapped_column(TAX_RATE)
    adjustment: Mapped[Decimal] = mapped_column(AMOUNT)
    price_snapshot_id: Mapped[UUID] = mapped_column(ForeignKey("price_snapshot.id"))
    description_snapshot_id: Mapped[UUID] = mapped_column(
        ForeignKey("product_description_snapshot.id")
    )
    facts: Mapped[dict[str, Any]] = mapped_column(JSONB)


class MarginRule(Record, Base):
    """A proposal and its independent decision are separate immutable records."""

    __tablename__ = "margin_rule"
    __table_args__ = (
        UniqueConstraint("company_id", "id"),
        UniqueConstraint("company_id", "proposal_id"),
        reference("proposal_id", "margin_rule"),
        CheckConstraint("minimum_rate BETWEEN 0 AND 1 AND escalation_amount>=0", name="thresholds"),
        CheckConstraint(
            "(status='PROPOSED' AND proposal_id IS NULL) OR "
            "(status IN ('APPROVED','REJECTED') AND proposal_id IS NOT NULL)",
            name="phase",
        ),
        Index(
            "uq_margin_effective",
            "company_id",
            "effective_from",
            unique=True,
            postgresql_where=text("status='APPROVED'"),
        ),
    )
    proposal_id: Mapped[UUID | None]
    status: Mapped[str] = mapped_column(String(16))
    effective_from: Mapped[date]
    minimum_rate: Mapped[Decimal] = mapped_column(Numeric(9, 6))
    escalation_amount: Mapped[Decimal] = mapped_column(AMOUNT)
    reason: Mapped[str] = mapped_column(String(500))


class MarginEvent(Record, Base):
    """Append-only sequence per quotation version. Corrections supersede, never update."""

    __tablename__ = "margin_event"
    __table_args__ = (
        reference("quotation_version_id", "quotation_version"),
        reference("rule_id", "margin_rule"),
        UniqueConstraint("company_id", "quotation_version_id", "version_no"),
        CheckConstraint("version_no>0", name="positive_version"),
        CheckConstraint(
            "status IN ('ESTIMATED','PENDING','HELD','CLEARED','APPROVED','REJECTED')", name="phase"
        ),
    )
    quotation_version_id: Mapped[UUID]
    rule_id: Mapped[UUID | None]
    status: Mapped[str] = mapped_column(String(16))
    input_hash: Mapped[str] = mapped_column(String(64))
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)


class SalesOrder(Record, Totals, Base):
    __tablename__ = "sales_order"
    __table_args__ = (
        UniqueConstraint("company_id", "id"),
        UniqueConstraint("company_id", "quotation_id"),
        UniqueConstraint("company_id", "order_no"),
        reference("quotation_id", "quotation"),
        reference("quotation_version_id", "quotation_version"),
        reference("customer_id", "customer_profile"),
        reference("salesperson_id", "employee"),
        CheckConstraint("currency_code='CNY' AND payment_term_days>=0", name="terms"),
        balance(),
    )
    quotation_id: Mapped[UUID]
    quotation_version_id: Mapped[UUID]
    order_no: Mapped[str] = mapped_column(String(40))
    customer_id: Mapped[UUID] = mapped_column(index=True)
    salesperson_id: Mapped[UUID] = mapped_column(index=True)
    order_date: Mapped[date] = mapped_column(index=True)
    expected_delivery_date: Mapped[date | None] = mapped_column(index=True)
    payment_term_days: Mapped[int]
    currency_code: Mapped[str] = mapped_column(String(3), server_default="CNY")
    status: Mapped[str] = mapped_column(String(20), server_default="draft")
    credit_check_result: Mapped[str] = mapped_column(String(20))
    logistics_status: Mapped[str] = mapped_column(
        String(20), server_default="unallocated", index=True
    )
    ar_status: Mapped[str] = mapped_column(String(20), server_default="not_created", index=True)
    invoice_status: Mapped[str] = mapped_column(
        String(20), server_default="not_invoiced", index=True
    )
    received_amount: Mapped[Decimal] = mapped_column(AMOUNT, server_default="0")
    invoiced_amount: Mapped[Decimal] = mapped_column(AMOUNT, server_default="0")
    tax_inclusive: Mapped[bool]
    header: Mapped[dict[str, Any]] = mapped_column(JSONB)
    contact_id: Mapped[UUID | None] = mapped_column(ForeignKey("customer_contact.id"))
    bank_snapshot_id: Mapped[UUID | None] = mapped_column(ForeignKey("bank_account_snapshot.id"))


class OrderLine(Record, Totals, Base):
    __tablename__ = "sales_order_line"
    __table_args__ = (
        reference("sales_order_id", "sales_order"),
        reference("sku_id", "product_sku"),
        reference("tax_version_id", "tax_rate_version"),
        UniqueConstraint("company_id", "id", "sku_id", name="uq_order_line_sku"),
        UniqueConstraint("company_id", "sales_order_id", "line_no"),
        CheckConstraint(
            "quantity>0 AND reserved_qty BETWEEN 0 AND quantity AND line_no>0", name="quantity"
        ),
        balance(),
    )
    sales_order_id: Mapped[UUID] = mapped_column(index=True)
    quotation_line_id: Mapped[UUID] = mapped_column(ForeignKey("quotation_line.id"))
    line_no: Mapped[int]
    sku_id: Mapped[UUID] = mapped_column(index=True)
    warehouse_id: Mapped[UUID | None] = mapped_column(ForeignKey("warehouse.id"))
    quantity: Mapped[Decimal] = mapped_column(QUANTITY)
    reserved_qty: Mapped[Decimal] = mapped_column(QUANTITY, server_default="0")
    shipped_qty: Mapped[Decimal] = mapped_column(QUANTITY, server_default="0")
    returned_qty: Mapped[Decimal] = mapped_column(QUANTITY, server_default="0")
    unit_price: Mapped[Decimal] = mapped_column(Numeric(18, 6))
    unit_price_incl_tax: Mapped[Decimal] = mapped_column(Numeric(18, 6))
    tax_rate: Mapped[Decimal] = mapped_column(TAX_RATE)
    tax_version_id: Mapped[UUID]
    adjustment: Mapped[Decimal] = mapped_column(AMOUNT)
    price_snapshot_id: Mapped[UUID] = mapped_column(ForeignKey("price_snapshot.id"))
    description_snapshot_id: Mapped[UUID] = mapped_column(
        ForeignKey("product_description_snapshot.id")
    )
    facts: Mapped[dict[str, Any]] = mapped_column(JSONB)


class DocumentRelation(Record, Base):
    __tablename__ = "document_relation"
    __table_args__ = (
        UniqueConstraint("company_id", "source_type", "source_id", "target_type", "relation_type"),
        reference("quotation_id", "quotation"),
        UniqueConstraint("company_id", "quotation_id", "target_type", "relation_type"),
    )
    quotation_id: Mapped[UUID]
    source_id: Mapped[UUID] = mapped_column(index=True)
    target_id: Mapped[UUID] = mapped_column(index=True)
    source_type: Mapped[str] = mapped_column(String(32), index=True)
    target_type: Mapped[str] = mapped_column(String(32), index=True)
    relation_type: Mapped[str] = mapped_column(String(32))
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONB)


class OrderEvent(Record, Base):
    __tablename__ = "sales_order_event"
    __table_args__ = (
        reference("sales_order_id", "sales_order"),
        UniqueConstraint("company_id", "sales_order_id", "version_no"),
        UniqueConstraint("company_id", "sales_order_id", "event_id"),
        CheckConstraint("version_no > 1 AND length(trim(reason))>0", name="valid"),
    )
    sales_order_id: Mapped[UUID]
    event_id: Mapped[UUID | None]
    action: Mapped[str] = mapped_column(String(20))
    previous: Mapped[str] = mapped_column(String(20))
    current: Mapped[str] = mapped_column(String(20))
    approval: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str] = mapped_column(String(500))
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONB)


class CreditEvent(Record, Base):
    __tablename__ = "sales_credit_event"
    __table_args__ = (
        reference("sales_order_id", "sales_order"),
        reference("customer_id", "customer_profile"),
        UniqueConstraint("company_id", "token", "kind"),
        CheckConstraint(
            "currency_code='CNY' AND kind in ('request','decision','hold','release') "
            "AND order_version>0 AND amount>=0 AND length(trim(reason))>0",
            name="valid",
        ),
    )
    sales_order_id: Mapped[UUID] = mapped_column(index=True)
    customer_id: Mapped[UUID] = mapped_column(index=True)
    order_version: Mapped[int]
    token: Mapped[UUID]
    kind: Mapped[str] = mapped_column(String(16))
    amount: Mapped[Decimal] = mapped_column(AMOUNT)
    currency_code: Mapped[str] = mapped_column(String(3), server_default="CNY")
    reason: Mapped[str] = mapped_column(String(500))
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONB)


class Reservation(Record, Base):
    __tablename__ = "stock_reservation"
    __table_args__ = (
        reference("warehouse_id", "warehouse"),
        reference("sku_id", "product_sku"),
        ForeignKeyConstraint(
            ["company_id", "sales_order_line_id", "sku_id"],
            ["sales_order_line.company_id", "sales_order_line.id", "sales_order_line.sku_id"],
            ondelete="RESTRICT",
            name="fk_reservation_order_line",
        ),
        UniqueConstraint("company_id", "id"),
        reference("parent_id", "stock_reservation"),
        CheckConstraint("quantity>0 AND (serial_id IS NULL OR quantity=1)", name="positive"),
        CheckConstraint(
            "status IN ('active','released','consumed') AND NOT is_deleted", name="status"
        ),
        Index(
            "uq_reservation_serial",
            "company_id",
            "serial_id",
            unique=True,
            postgresql_where=text("status='active' AND serial_id IS NOT NULL"),
        ),
        Index("ix_reservation_balance", "company_id", "warehouse_id", "sku_id", "status"),
    )
    sales_order_line_id: Mapped[UUID] = mapped_column(index=True)
    warehouse_id: Mapped[UUID]
    sku_id: Mapped[UUID]
    serial_id: Mapped[UUID | None]
    quantity: Mapped[Decimal] = mapped_column(QUANTITY)
    status: Mapped[str] = mapped_column(String(20), server_default="active")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    parent_id: Mapped[UUID | None]
    source_id: Mapped[UUID]


class PrintRecord(IdentityMixin, CompanyScopeMixin, AuditMixin):
    pass


class PrintTemplate(PrintRecord, Base):
    __tablename__ = "print_template"
    __table_args__ = (
        UniqueConstraint(
            "company_id", "template_code", "language", "edition", name="uq_template_edition"
        ),
        CheckConstraint(
            "split_part(template_code,'.',1)||'.'||split_part(template_code,'.',2)=document_type",
            name="identity",
        ),
        CheckConstraint("language in ('zh','en') AND edition>0", name="layout"),
    )
    language: Mapped[str]
    edition: Mapped[int]
    is_active: Mapped[bool] = mapped_column(server_default=text("true"))
    template_code: Mapped[str] = mapped_column(server_default="SALES.QUOTATION.CUSTOMER.A4")
    document_type: Mapped[str] = mapped_column(server_default="SALES.QUOTATION")
    resource_version: Mapped[str] = mapped_column(server_default="quote.v1")
    field_policy: Mapped[str] = mapped_column(server_default="customer.v1")
    paper_size: Mapped[str] = mapped_column(server_default="A4")
    orientation: Mapped[str] = mapped_column(server_default="portrait")

    show_sku: Mapped[bool]
    published: Mapped[bool]
    logo: Mapped[dict[str, Any]] = mapped_column(JSONB)


class PrintJob(PrintRecord, Base):
    __tablename__ = "print_job"
    __table_args__ = (
        reference("revision_id", "quotation_version"),
        UniqueConstraint("company_id", "id"),
        Index(
            "uq_quote_original",
            "revision_id",
            unique=True,
            postgresql_where=text("kind='original'"),
        ),
        CheckConstraint(
            "kind in ('preview','original','copy') and status in ('queued','ready','failed')",
            name="print_state",
        ),
    )
    revision_id: Mapped[UUID]
    kind: Mapped[str]
    code: Mapped[str] = mapped_column(unique=True)
    trace_id: Mapped[str]
    status: Mapped[str]
    attempts: Mapped[int]
    error: Mapped[str | None]
    source_id: Mapped[UUID | None] = mapped_column(ForeignKey("print_job.id"))
    invalid_reason: Mapped[str | None]


class DocumentRender(PrintRecord, Base):
    __tablename__ = "document_render"
    __table_args__ = (
        reference("job_id", "print_job"),
        UniqueConstraint("job_id"),
    )
    job_id: Mapped[UUID]
    sha256: Mapped[str]
    file_key: Mapped[str] = mapped_column(unique=True)
    pdf: Mapped[bytes] = mapped_column(deferred=True)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)


class ApprovalEvent(IdentityMixin, CompanyScopeMixin, AuditMixin, Base):
    __tablename__ = "quotation_approval_event"
    __table_args__ = (
        UniqueConstraint(
            "company_id", "stream_id", "kind", "version_no", name="uq_approval_event_sequence"
        ),
        CheckConstraint(
            "version_no>0 AND kind IN ('low','joint') AND length(trim(reason))>0",
            name="approval_event_kind",
        ),
    )
    stream_id: Mapped[UUID]
    kind: Mapped[str]
    action: Mapped[str]
    reason: Mapped[str]
    trace_id: Mapped[str]
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)


class Contract(PrintRecord, Totals, Base):
    __tablename__ = "sales_contract"
    __table_args__ = (
        UniqueConstraint("company_id", "id"),
        UniqueConstraint("company_id", "contract_no"),
        reference("quotation_id", "quotation"),
        reference("quotation_version_id", "quotation_version"),
        reference("customer_id", "customer_profile"),
        Index(
            "uq_current_main_contract",
            "company_id",
            "quotation_id",
            unique=True,
            postgresql_where=text("is_current AND contract_type='main'"),
        ),
        CheckConstraint("currency_code='CNY'", name="cny"),
        CheckConstraint("language in ('zh','en','bilingual')", name="language"),
        CheckConstraint("contract_type in ('main','supplement','termination')", name="kind"),
        CheckConstraint(
            """(status='draft' AND NOT is_current) OR
        (status IN ('issued','partially_signed','signed','effective') AND is_current)
        OR (status IN ('void','terminated','superseded') AND NOT is_current)""",
            name="state",
        ),
        balance(),
    )
    contract_no: Mapped[str]
    quotation_id: Mapped[UUID]
    quotation_version_id: Mapped[UUID]
    customer_id: Mapped[UUID]
    language: Mapped[str]
    contract_type: Mapped[str]
    status: Mapped[str]
    is_current: Mapped[bool]
    currency_code: Mapped[str]


class ContractVersion(PrintRecord, Base):
    __tablename__ = "sales_contract_version"
    __table_args__ = (
        UniqueConstraint("company_id", "id"),
        UniqueConstraint("company_id", "contract_id", "version_no"),
        reference("contract_id", "sales_contract"),
        CheckConstraint("version_no>0", name="positive"),
    )
    contract_id: Mapped[UUID]
    template_code: Mapped[str]
    template_version: Mapped[int]
    snapshot_json: Mapped[dict[str, Any]] = mapped_column(JSONB)
    reason: Mapped[str]


class ContractLine(PrintRecord, Totals, Base):
    __tablename__ = "sales_contract_line"
    __table_args__ = (
        reference("contract_version_id", "sales_contract_version"),
        reference("sku_id", "product_sku"),
        UniqueConstraint("company_id", "contract_version_id", "line_no"),
        UniqueConstraint("company_id", "contract_version_id", "quotation_line_id"),
        CheckConstraint("quantity>0 AND unit_price>=0 AND tax_rate BETWEEN 0 AND 1", name="valid"),
        balance(),
    )
    contract_version_id: Mapped[UUID]
    quotation_line_id: Mapped[UUID] = mapped_column(ForeignKey("quotation_line.id"))
    sku_id: Mapped[UUID]
    line_no: Mapped[int]
    quantity: Mapped[Decimal] = mapped_column(QUANTITY)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(18, 6))
    unit_price_incl_tax: Mapped[Decimal] = mapped_column(Numeric(18, 6))
    tax_rate: Mapped[Decimal] = mapped_column(TAX_RATE)
    adjustment: Mapped[Decimal] = mapped_column(AMOUNT)
    facts: Mapped[dict[str, Any]] = mapped_column(JSONB)


class PartySnapshot(PrintRecord, Base):
    __tablename__ = "contract_party_snapshot"
    __table_args__ = (
        reference("contract_version_id", "sales_contract_version"),
        UniqueConstraint("company_id", "contract_version_id", "party_role"),
        CheckConstraint("party_role in ('buyer','seller')", name="role"),
    )
    contract_version_id: Mapped[UUID]
    party_role: Mapped[str]
    bank_snapshot_id: Mapped[UUID | None] = mapped_column(ForeignKey("bank_account_snapshot.id"))
    facts: Mapped[dict[str, Any]] = mapped_column(JSONB)


class ContractRelation(PrintRecord, Base):
    __tablename__ = "contract_relation"
    __table_args__ = (
        ForeignKeyConstraint(
            ["company_id", "source_contract_id"],
            ["sales_contract.company_id", "sales_contract.id"],
            name="fk_contract_relation_source",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["company_id", "target_contract_id"],
            ["sales_contract.company_id", "sales_contract.id"],
            name="fk_contract_relation_target",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("company_id", "target_contract_id"),
        CheckConstraint(
            "source_contract_id<>target_contract_id AND length(trim(reason))>0", name="edge"
        ),
        CheckConstraint(
            """relation_type in
        ('supplement','replace','terminate','renew','resign','change')""",
            name="type",
        ),
    )
    source_contract_id: Mapped[UUID]
    target_contract_id: Mapped[UUID]
    relation_type: Mapped[str]
    reason: Mapped[str]


class ContentTemplate(PrintRecord, Base):
    __tablename__ = "contract_content_template"
    __table_args__ = (
        UniqueConstraint("company_id", "id"),
        UniqueConstraint(
            "company_id", "contract_type", "code", "language", "edition", name="uq_content_version"
        ),
        Index(
            "uq_content_active",
            "company_id",
            "contract_type",
            "code",
            "language",
            unique=True,
            postgresql_where=text("state='active'"),
        ),
        CheckConstraint("language in ('zh','en','bilingual') AND edition>0", name="lang"),
        CheckConstraint("contract_type in ('main','supplement','termination')", name="kind"),
        CheckConstraint(
            """(state in ('draft','pending') AND reviewer IS NULL AND publisher IS NULL)
        OR (state='approved' AND reviewer IS NOT NULL AND publisher IS NULL)
        OR (state in ('active','disabled') AND reviewer IS NOT NULL AND publisher IS NOT NULL
        AND NOT synthetic)""",
            name="states",
        ),
        CheckConstraint(
            """created_by<>reviewer AND created_by<>publisher
            AND reviewer<>publisher""",
            name="separate",
        ),
    )
    code: Mapped[str]
    contract_type: Mapped[str]
    language: Mapped[str]
    edition: Mapped[int]
    state: Mapped[str]
    synthetic: Mapped[bool]
    content: Mapped[dict[str, Any]] = mapped_column(JSONB)
    sha256: Mapped[str]
    reviewer: Mapped[UUID | None]
    publisher: Mapped[UUID | None]
    review_evidence: Mapped[str | None]


class ContractTranslation(PrintRecord, Base):
    __tablename__ = "contract_translation"
    __table_args__ = (
        reference("contract_version_id", "sales_contract_version"),
        CheckConstraint("reviewer<>created_by", name="separate"),
        Index(
            "uq_translation_verified",
            "company_id",
            "contract_version_id",
            unique=True,
            postgresql_where=text("reviewer IS NOT NULL"),
        ),
    )
    contract_version_id: Mapped[UUID]
    fields: Mapped[dict[str, Any]] = mapped_column(JSONB)
    evidence: Mapped[str]
    sha256: Mapped[str]
    reviewer: Mapped[UUID | None]


class ClauseTemplate(PrintRecord, Base):
    __tablename__ = "contract_clause_template"
    __table_args__ = (
        UniqueConstraint("company_id", "id"),
        UniqueConstraint(
            "company_id", "contract_type", "code", "language", "edition", name="uq_clause_version"
        ),
        Index(
            "uq_clause_active",
            "company_id",
            "contract_type",
            "code",
            "language",
            unique=True,
            postgresql_where=text("state='active'"),
        ),
        CheckConstraint("language in ('zh','en','bilingual') AND edition>0", name="lang"),
        CheckConstraint("contract_type in ('main','supplement','termination')", name="kind"),
        CheckConstraint(
            """(state in ('draft','pending') AND reviewer IS NULL AND publisher IS NULL)
        OR (state='approved' AND reviewer IS NOT NULL AND publisher IS NULL)
        OR (state in ('active','disabled') AND reviewer IS NOT NULL AND publisher IS NOT NULL
        AND NOT synthetic)""",
            name="states",
        ),
        CheckConstraint(
            """created_by<>reviewer AND created_by<>publisher
            AND reviewer<>publisher""",
            name="separate",
        ),
    )
    code: Mapped[str]
    contract_type: Mapped[str]
    language: Mapped[str]
    edition: Mapped[int]
    state: Mapped[str]
    synthetic: Mapped[bool]
    content: Mapped[dict[str, Any]] = mapped_column(JSONB)
    sha256: Mapped[str]
    reviewer: Mapped[UUID | None]
    publisher: Mapped[UUID | None]
    review_evidence: Mapped[str | None]


class ClauseInstance(PrintRecord, Base):
    __tablename__ = "contract_clause_instance"
    __table_args__ = (
        reference("contract_version_id", "sales_contract_version"),
        reference("source_template_id", "contract_clause_template"),
        UniqueConstraint("company_id", "contract_version_id", "clause_code"),
        CheckConstraint(
            "sequence_no>0 AND (NOT is_modified OR length(trim(modification_reason))>0 "
            "AND modification_reason IS NOT NULL)",
            name="evidence",
        ),
    )
    contract_version_id: Mapped[UUID]
    source_template_id: Mapped[UUID]
    clause_code: Mapped[str]
    sequence_no: Mapped[int]
    is_modified: Mapped[bool]
    modification_reason: Mapped[str | None]
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)


class ContractApproval(PrintRecord, Base):
    __tablename__ = "contract_approval"
    __table_args__ = (
        reference("contract_id", "sales_contract"),
        reference("contract_version_id", "sales_contract_version"),
        UniqueConstraint(
            "company_id", "contract_version_id", "version_no", name="uq_contract_decision"
        ),
        CheckConstraint(
            "status in ('pending','approved','rejected','withdrawn')"
            " AND version_no>0 AND length(trim(comment))>0",
            name="approval_status",
        ),
    )
    contract_id: Mapped[UUID]
    contract_version_id: Mapped[UUID]
    approval_type: Mapped[str]
    approver_id: Mapped[UUID]
    status: Mapped[str]
    comment: Mapped[str]
    acted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    risk_level: Mapped[str]
    requirement_hash: Mapped[str]
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONB)
    trace_id: Mapped[str]
