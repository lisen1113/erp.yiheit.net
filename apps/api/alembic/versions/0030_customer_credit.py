from alembic import op

revision = "0030_customer_credit"
down_revision = "0029_order_state"


def upgrade() -> None:
    op.execute("""
CREATE TABLE sales_credit_event ( sales_order_id UUID NOT NULL, customer_id UUID NOT NULL,
order_version INTEGER NOT NULL, token UUID NOT NULL, kind VARCHAR(16) NOT NULL, amount
NUMERIC(18, 2) NOT NULL, currency_code VARCHAR(3) DEFAULT 'CNY' NOT NULL, reason
VARCHAR(500) NOT NULL, evidence JSONB NOT NULL, id UUID DEFAULT gen_random_uuid() NOT
NULL, company_id UUID NOT NULL, created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT
NULL, created_by UUID NOT NULL, updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT
NULL, updated_by UUID NOT NULL, version_no INTEGER DEFAULT 1 NOT NULL, is_deleted BOOLEAN
DEFAULT false NOT NULL, CONSTRAINT pk_sales_credit_event PRIMARY KEY (id), CONSTRAINT
fk_sales_credit_event_company_id_sales_order FOREIGN KEY(company_id, sales_order_id)
REFERENCES sales_order (company_id, id) ON DELETE RESTRICT, CONSTRAINT
fk_sales_credit_event_company_id_customer_profile FOREIGN KEY(company_id, customer_id)
REFERENCES customer_profile (company_id, id) ON DELETE RESTRICT, CONSTRAINT
uq_sales_credit_event_company_id_token_kind UNIQUE (company_id, token, kind), CONSTRAINT
ck_sales_credit_event_valid CHECK (currency_code='CNY' AND kind in
('request','decision','hold','release') AND order_version>0 AND amount>=0 AND
length(trim(reason))>0), CONSTRAINT fk_sales_credit_event_company_id_company FOREIGN
KEY(company_id) REFERENCES company (id) ON DELETE RESTRICT )
""")
    op.execute("""
CREATE INDEX ix_sales_credit_event_company_id ON sales_credit_event (company_id)
""")
    op.execute("""
CREATE INDEX ix_sales_credit_event_created_at ON sales_credit_event (created_at)
""")
    op.execute("""
CREATE INDEX ix_sales_credit_event_customer_id ON sales_credit_event (customer_id)
""")
    op.execute("""
CREATE INDEX ix_sales_credit_event_is_deleted ON sales_credit_event (is_deleted)
""")
    op.execute("""
CREATE INDEX ix_sales_credit_event_sales_order_id ON sales_credit_event (sales_order_id)
""")
    op.execute("""CREATE FUNCTION keep_credit_history() RETURNS trigger AS $$
    BEGIN RAISE EXCEPTION 'immutable credit history' USING ERRCODE='23514'; END;
    $$ LANGUAGE plpgsql""")
    op.execute("""CREATE TRIGGER keep_credit_history BEFORE UPDATE OR DELETE ON sales_credit_event
    FOR EACH ROW EXECUTE FUNCTION keep_credit_history()""")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN IF EXISTS(SELECT FROM sales_credit_event)
    THEN RAISE EXCEPTION 'credit history exists'; END IF; END $$""")
    op.drop_table("sales_credit_event")
    op.execute("DROP FUNCTION keep_credit_history()")
