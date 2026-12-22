"""Immutable quotation versions and their ordered lines."""

import sqlalchemy as sa
from alembic import op

revision = "0026_quotation"
down_revision = "0025_import_draft"


def upgrade() -> None:
    op.execute("""CREATE TABLE quotation (
    quote_no VARCHAR(40) NOT NULL,
    customer_id UUID NOT NULL,
    salesperson_id UUID NOT NULL,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    company_id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    created_by UUID NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_by UUID NOT NULL,
    version_no INTEGER DEFAULT 1 NOT NULL,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    CONSTRAINT pk_quotation PRIMARY KEY (id),
    CONSTRAINT uq_quotation_company_id_id UNIQUE (company_id, id),
    CONSTRAINT uq_quotation_company_id_quote_no UNIQUE (company_id, quote_no),
    CONSTRAINT fk_quotation_company_id_customer_profile FOREIGN KEY(company_id, customer_id)
        REFERENCES customer_profile (company_id, id) ON DELETE RESTRICT,
    CONSTRAINT fk_quotation_company_id_employee FOREIGN KEY(company_id, salesperson_id)
        REFERENCES employee (company_id, id) ON DELETE RESTRICT,
    CONSTRAINT fk_quotation_company_id_company FOREIGN KEY(company_id) REFERENCES company (id)
        ON DELETE RESTRICT
)""")
    op.execute("""CREATE INDEX ix_quotation_company_id ON quotation (company_id)""")
    op.execute("""CREATE INDEX ix_quotation_created_at ON quotation (created_at)""")
    op.execute("""CREATE INDEX ix_quotation_is_deleted ON quotation (is_deleted)""")
    op.execute("""CREATE TABLE quotation_version (
    quotation_id UUID NOT NULL,
    quote_date DATE NOT NULL,
    valid_until DATE,
    tax_inclusive BOOLEAN NOT NULL,
    currency_code VARCHAR(3) DEFAULT 'CNY' NOT NULL,
    contact_id UUID,
    bank_snapshot_id UUID,
    header JSONB NOT NULL,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    company_id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    created_by UUID NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_by UUID NOT NULL,
    version_no INTEGER DEFAULT 1 NOT NULL,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    amount_excl_tax NUMERIC(18, 2) NOT NULL,
    tax_amount NUMERIC(18, 2) NOT NULL,
    amount_incl_tax NUMERIC(18, 2) NOT NULL,
    CONSTRAINT pk_quotation_version PRIMARY KEY (id),
    CONSTRAINT uq_quotation_version_company_id_id UNIQUE (company_id, id),
    CONSTRAINT uq_quotation_version_company_id_quotation_id_version_no UNIQUE (company_id,
        quotation_id, version_no),
    CONSTRAINT fk_quotation_version_company_id_quotation FOREIGN KEY(company_id, quotation_id)
        REFERENCES quotation (company_id, id) ON DELETE RESTRICT,
    CONSTRAINT ck_quotation_version_cny CHECK (currency_code='CNY'),
    CONSTRAINT ck_quotation_version_balanced CHECK (amount_excl_tax>=0 AND tax_amount>=0 AND
        amount_excl_tax+tax_amount=amount_incl_tax),
    CONSTRAINT fk_quotation_version_contact_id_customer_contact FOREIGN KEY(contact_id)
        REFERENCES customer_contact (id),
    CONSTRAINT fk_quotation_version_bank_snapshot_id_bank_account_snapshot FOREIGN
        KEY(bank_snapshot_id) REFERENCES bank_account_snapshot (id),
    CONSTRAINT fk_quotation_version_company_id_company FOREIGN KEY(company_id) REFERENCES
        company (id) ON DELETE RESTRICT
)""")
    op.execute("""CREATE INDEX ix_quotation_version_company_id ON quotation_version (company_id)""")
    op.execute("""CREATE INDEX ix_quotation_version_created_at ON quotation_version (created_at)""")
    op.execute("""CREATE INDEX ix_quotation_version_is_deleted ON quotation_version (is_deleted)""")
    op.execute("""CREATE TABLE quotation_line (
    quotation_version_id UUID NOT NULL,
    line_no INTEGER NOT NULL,
    sku_id UUID NOT NULL,
    quantity NUMERIC(18, 4) NOT NULL,
    unit_price NUMERIC(18, 6) NOT NULL,
    unit_price_incl_tax NUMERIC(18, 6) NOT NULL,
    tax_version_id UUID NOT NULL,
    tax_rate NUMERIC(7, 4) NOT NULL,
    adjustment NUMERIC(18, 2) NOT NULL,
    price_snapshot_id UUID NOT NULL,
    description_snapshot_id UUID NOT NULL,
    facts JSONB NOT NULL,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    company_id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    created_by UUID NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_by UUID NOT NULL,
    version_no INTEGER DEFAULT 1 NOT NULL,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    amount_excl_tax NUMERIC(18, 2) NOT NULL,
    tax_amount NUMERIC(18, 2) NOT NULL,
    amount_incl_tax NUMERIC(18, 2) NOT NULL,
    CONSTRAINT pk_quotation_line PRIMARY KEY (id),
    CONSTRAINT fk_quotation_line_company_id_quotation_version FOREIGN KEY(company_id,
        quotation_version_id) REFERENCES quotation_version (company_id, id) ON DELETE RESTRICT,
    CONSTRAINT fk_quotation_line_company_id_product_sku FOREIGN KEY(company_id, sku_id)
        REFERENCES product_sku (company_id, id) ON DELETE RESTRICT,
    CONSTRAINT fk_quotation_line_company_id_tax_rate_version FOREIGN KEY(company_id,
        tax_version_id) REFERENCES tax_rate_version (company_id, id) ON DELETE RESTRICT,
    CONSTRAINT uq_quotation_line_company_id_quotation_version_id_line_no UNIQUE (company_id,
        quotation_version_id, line_no),
    CONSTRAINT ck_quotation_line_valid CHECK (quantity>0 AND unit_price>=0 AND line_no>0 AND
        tax_rate BETWEEN 0 AND 1),
    CONSTRAINT ck_quotation_line_balanced CHECK (amount_excl_tax>=0 AND tax_amount>=0 AND
        amount_excl_tax+tax_amount=amount_incl_tax),
    CONSTRAINT fk_quotation_line_price_snapshot_id_price_snapshot FOREIGN KEY(price_snapshot_id)
        REFERENCES price_snapshot (id),
    CONSTRAINT fk_quotation_line_description_snapshot_id_product_descr_82b7 FOREIGN
        KEY(description_snapshot_id) REFERENCES product_description_snapshot (id),
    CONSTRAINT fk_quotation_line_company_id_company FOREIGN KEY(company_id) REFERENCES company
        (id) ON DELETE RESTRICT
)""")
    op.execute("""CREATE INDEX ix_quotation_line_company_id ON quotation_line (company_id)""")
    op.execute("""CREATE INDEX ix_quotation_line_created_at ON quotation_line (created_at)""")
    op.execute("""CREATE INDEX ix_quotation_line_is_deleted ON quotation_line (is_deleted)""")

    op.execute("""CREATE FUNCTION reject_quotation_rewrite() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN RAISE EXCEPTION 'Frozen quotation version' USING ERRCODE='23514'; END; $$""")
    for table in ("quotation_line", "quotation_version"):
        op.execute(
            f"CREATE TRIGGER no_rewrite BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION reject_quotation_rewrite()"
        )


def downgrade() -> None:
    op.execute("LOCK TABLE quotation IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT FROM quotation)")):
        raise RuntimeError("Refusing to remove saved quotations")
    for table in ("quotation_line", "quotation_version", "quotation"):
        op.drop_table(table)
    op.execute("DROP FUNCTION reject_quotation_rewrite()")
