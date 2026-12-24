from alembic import op

revision = "0028_quote_order"
down_revision = "0027_margin"


def upgrade() -> None:
    op.execute("""
CREATE TABLE sales_order ( quotation_id UUID NOT NULL, quotation_version_id UUID NOT NULL,
order_no VARCHAR(40) NOT NULL, customer_id UUID NOT NULL, salesperson_id UUID NOT NULL,
order_date DATE NOT NULL, expected_delivery_date DATE, payment_term_days INTEGER NOT NULL,
currency_code VARCHAR(3) DEFAULT 'CNY' NOT NULL, status VARCHAR(20) DEFAULT 'draft' NOT
NULL, credit_check_result VARCHAR(20) NOT NULL, logistics_status VARCHAR(20) DEFAULT
'unallocated' NOT NULL, ar_status VARCHAR(20) DEFAULT 'not_created' NOT NULL, invoice_status
VARCHAR(20) DEFAULT 'not_invoiced' NOT NULL, received_amount NUMERIC(18, 2) DEFAULT '0' NOT
NULL, invoiced_amount NUMERIC(18, 2) DEFAULT '0' NOT NULL, tax_inclusive BOOLEAN NOT NULL,
header JSONB NOT NULL, contact_id UUID, bank_snapshot_id UUID, id UUID DEFAULT
gen_random_uuid() NOT NULL, company_id UUID NOT NULL, created_at TIMESTAMP WITH TIME ZONE
DEFAULT now() NOT NULL, created_by UUID NOT NULL, updated_at TIMESTAMP WITH TIME ZONE
DEFAULT now() NOT NULL, updated_by UUID NOT NULL, version_no INTEGER DEFAULT 1 NOT NULL,
is_deleted BOOLEAN DEFAULT false NOT NULL, amount_excl_tax NUMERIC(18, 2) NOT NULL,
tax_amount NUMERIC(18, 2) NOT NULL, amount_incl_tax NUMERIC(18, 2) NOT NULL, CONSTRAINT
pk_sales_order PRIMARY KEY (id), CONSTRAINT uq_sales_order_company_id_id UNIQUE (company_id,
id), CONSTRAINT uq_sales_order_company_id_quotation_id UNIQUE (company_id, quotation_id),
CONSTRAINT uq_sales_order_company_id_order_no UNIQUE (company_id, order_no), CONSTRAINT
fk_sales_order_company_id_quotation FOREIGN KEY(company_id, quotation_id) REFERENCES
quotation (company_id, id) ON DELETE RESTRICT, CONSTRAINT
fk_sales_order_company_id_quotation_version FOREIGN KEY(company_id, quotation_version_id)
REFERENCES quotation_version (company_id, id) ON DELETE RESTRICT, CONSTRAINT
fk_sales_order_company_id_customer_profile FOREIGN KEY(company_id, customer_id) REFERENCES
customer_profile (company_id, id) ON DELETE RESTRICT, CONSTRAINT
fk_sales_order_company_id_employee FOREIGN KEY(company_id, salesperson_id) REFERENCES
employee (company_id, id) ON DELETE RESTRICT, CONSTRAINT ck_sales_order_terms CHECK
(currency_code='CNY' AND payment_term_days>=0), CONSTRAINT ck_sales_order_balanced CHECK
(amount_excl_tax>=0 AND tax_amount>=0 AND amount_excl_tax+tax_amount=amount_incl_tax),
CONSTRAINT fk_sales_order_contact_id_customer_contact FOREIGN KEY(contact_id) REFERENCES
customer_contact (id), CONSTRAINT fk_sales_order_bank_snapshot_id_bank_account_snapshot
FOREIGN KEY(bank_snapshot_id) REFERENCES bank_account_snapshot (id), CONSTRAINT
fk_sales_order_company_id_company FOREIGN KEY(company_id) REFERENCES company (id) ON DELETE
RESTRICT )
""")
    op.execute("""
CREATE INDEX ix_sales_order_ar_status ON sales_order (ar_status)
""")
    op.execute("""
CREATE INDEX ix_sales_order_company_id ON sales_order (company_id)
""")
    op.execute("""
CREATE INDEX ix_sales_order_created_at ON sales_order (created_at)
""")
    op.execute("""
CREATE INDEX ix_sales_order_customer_id ON sales_order (customer_id)
""")
    op.execute("""
CREATE INDEX ix_sales_order_expected_delivery_date ON sales_order (expected_delivery_date)
""")
    op.execute("""
CREATE INDEX ix_sales_order_invoice_status ON sales_order (invoice_status)
""")
    op.execute("""
CREATE INDEX ix_sales_order_is_deleted ON sales_order (is_deleted)
""")
    op.execute("""
CREATE INDEX ix_sales_order_logistics_status ON sales_order (logistics_status)
""")
    op.execute("""
CREATE INDEX ix_sales_order_order_date ON sales_order (order_date)
""")
    op.execute("""
CREATE INDEX ix_sales_order_salesperson_id ON sales_order (salesperson_id)
""")
    op.execute("""
CREATE TABLE sales_order_line ( sales_order_id UUID NOT NULL, quotation_line_id UUID NOT
NULL, line_no INTEGER NOT NULL, sku_id UUID NOT NULL, warehouse_id UUID, quantity
NUMERIC(18, 4) NOT NULL, reserved_qty NUMERIC(18, 4) DEFAULT '0' NOT NULL, shipped_qty
NUMERIC(18, 4) DEFAULT '0' NOT NULL, returned_qty NUMERIC(18, 4) DEFAULT '0' NOT NULL,
unit_price NUMERIC(18, 6) NOT NULL, unit_price_incl_tax NUMERIC(18, 6) NOT NULL, tax_rate
NUMERIC(7, 4) NOT NULL, tax_version_id UUID NOT NULL, adjustment NUMERIC(18, 2) NOT NULL,
price_snapshot_id UUID NOT NULL, description_snapshot_id UUID NOT NULL, facts JSONB NOT
NULL, id UUID DEFAULT gen_random_uuid() NOT NULL, company_id UUID NOT NULL, created_at
TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, created_by UUID NOT NULL, updated_at
TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, updated_by UUID NOT NULL, version_no
INTEGER DEFAULT 1 NOT NULL, is_deleted BOOLEAN DEFAULT false NOT NULL, amount_excl_tax
NUMERIC(18, 2) NOT NULL, tax_amount NUMERIC(18, 2) NOT NULL, amount_incl_tax NUMERIC(18, 2)
NOT NULL, CONSTRAINT pk_sales_order_line PRIMARY KEY (id), CONSTRAINT
fk_sales_order_line_company_id_sales_order FOREIGN KEY(company_id, sales_order_id)
REFERENCES sales_order (company_id, id) ON DELETE RESTRICT, CONSTRAINT
fk_sales_order_line_company_id_product_sku FOREIGN KEY(company_id, sku_id) REFERENCES
product_sku (company_id, id) ON DELETE RESTRICT, CONSTRAINT
fk_sales_order_line_company_id_tax_rate_version FOREIGN KEY(company_id, tax_version_id)
REFERENCES tax_rate_version (company_id, id) ON DELETE RESTRICT, CONSTRAINT
uq_sales_order_line_company_id_sales_order_id_line_no UNIQUE (company_id, sales_order_id,
line_no), CONSTRAINT ck_sales_order_line_quantity CHECK (quantity>0 AND reserved_qty BETWEEN
0 AND quantity AND line_no>0), CONSTRAINT ck_sales_order_line_balanced CHECK
(amount_excl_tax>=0 AND tax_amount>=0 AND amount_excl_tax+tax_amount=amount_incl_tax),
CONSTRAINT fk_sales_order_line_quotation_line_id_quotation_line FOREIGN
KEY(quotation_line_id) REFERENCES quotation_line (id), CONSTRAINT
fk_sales_order_line_warehouse_id_warehouse FOREIGN KEY(warehouse_id) REFERENCES warehouse
(id), CONSTRAINT fk_sales_order_line_price_snapshot_id_price_snapshot FOREIGN
KEY(price_snapshot_id) REFERENCES price_snapshot (id), CONSTRAINT
fk_sales_order_line_description_snapshot_id_product_des_58d3 FOREIGN
KEY(description_snapshot_id) REFERENCES product_description_snapshot (id), CONSTRAINT
fk_sales_order_line_company_id_company FOREIGN KEY(company_id) REFERENCES company (id) ON
DELETE RESTRICT )
""")
    op.execute("""
CREATE INDEX ix_sales_order_line_company_id ON sales_order_line (company_id)
""")
    op.execute("""
CREATE INDEX ix_sales_order_line_created_at ON sales_order_line (created_at)
""")
    op.execute("""
CREATE INDEX ix_sales_order_line_is_deleted ON sales_order_line (is_deleted)
""")
    op.execute("""
CREATE INDEX ix_sales_order_line_sales_order_id ON sales_order_line (sales_order_id)
""")
    op.execute("""
CREATE INDEX ix_sales_order_line_sku_id ON sales_order_line (sku_id)
""")
    op.execute("""
CREATE TABLE document_relation ( quotation_id UUID NOT NULL, source_id UUID NOT NULL,
target_id UUID NOT NULL, source_type VARCHAR(32) NOT NULL, target_type VARCHAR(32) NOT NULL,
relation_type VARCHAR(32) NOT NULL, evidence JSONB NOT NULL, id UUID DEFAULT
gen_random_uuid() NOT NULL, company_id UUID NOT NULL, created_at TIMESTAMP WITH TIME ZONE
DEFAULT now() NOT NULL, created_by UUID NOT NULL, updated_at TIMESTAMP WITH TIME ZONE
DEFAULT now() NOT NULL, updated_by UUID NOT NULL, version_no INTEGER DEFAULT 1 NOT NULL,
is_deleted BOOLEAN DEFAULT false NOT NULL, CONSTRAINT pk_document_relation PRIMARY KEY (id),
CONSTRAINT uq_document_relation_company_id_source_type_source_id_t_28d0 UNIQUE (company_id,
source_type, source_id, target_type, relation_type), CONSTRAINT
fk_document_relation_company_id_quotation FOREIGN KEY(company_id, quotation_id) REFERENCES
quotation (company_id, id) ON DELETE RESTRICT, CONSTRAINT
uq_document_relation_company_id_quotation_id_target_typ_d76f UNIQUE (company_id,
quotation_id, target_type, relation_type), CONSTRAINT
fk_document_relation_company_id_company FOREIGN KEY(company_id) REFERENCES company (id) ON
DELETE RESTRICT )
""")
    op.execute("""
CREATE INDEX ix_document_relation_company_id ON document_relation (company_id)
""")
    op.execute("""
CREATE INDEX ix_document_relation_created_at ON document_relation (created_at)
""")
    op.execute("""
CREATE INDEX ix_document_relation_is_deleted ON document_relation (is_deleted)
""")
    op.execute("""
CREATE INDEX ix_document_relation_source_id ON document_relation (source_id)
""")
    op.execute("""
CREATE INDEX ix_document_relation_source_type ON document_relation (source_type)
""")
    op.execute("""
CREATE INDEX ix_document_relation_target_id ON document_relation (target_id)
""")
    op.execute("""
CREATE INDEX ix_document_relation_target_type ON document_relation (target_type)
""")

    op.execute("""CREATE FUNCTION keep_conversion() RETURNS trigger AS $$
    BEGIN RAISE EXCEPTION 'immutable conversion' USING ERRCODE='23514'; END;
    $$ LANGUAGE plpgsql""")
    op.execute("""CREATE TRIGGER keep_conversion BEFORE UPDATE OR DELETE ON document_relation
    FOR EACH ROW EXECUTE FUNCTION keep_conversion()""")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN IF EXISTS(SELECT FROM sales_order)
    OR EXISTS(SELECT FROM document_relation) THEN RAISE EXCEPTION 'orders exist';
    END IF; END $$""")
    op.drop_table("document_relation")
    op.execute("DROP FUNCTION keep_conversion()")
    op.drop_table("sales_order_line")
    op.drop_table("sales_order")
