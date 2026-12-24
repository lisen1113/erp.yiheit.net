from alembic import op

revision = "0029_order_state"
down_revision = "0028_quote_order"


def upgrade() -> None:
    op.execute("""
CREATE TABLE sales_order_event ( sales_order_id UUID NOT NULL, event_id UUID, action
VARCHAR(20) NOT NULL, previous VARCHAR(20) NOT NULL, current VARCHAR(20) NOT NULL, approval
VARCHAR(20) NOT NULL, reason VARCHAR(500) NOT NULL, evidence JSONB NOT NULL, id UUID DEFAULT
gen_random_uuid() NOT NULL, company_id UUID NOT NULL, created_at TIMESTAMP WITH TIME ZONE
DEFAULT now() NOT NULL, created_by UUID NOT NULL, updated_at TIMESTAMP WITH TIME ZONE
DEFAULT now() NOT NULL, updated_by UUID NOT NULL, version_no INTEGER DEFAULT 1 NOT NULL,
is_deleted BOOLEAN DEFAULT false NOT NULL, CONSTRAINT pk_sales_order_event PRIMARY KEY (id),
CONSTRAINT fk_sales_order_event_company_id_sales_order FOREIGN KEY(company_id,
sales_order_id) REFERENCES sales_order (company_id, id) ON DELETE RESTRICT, CONSTRAINT
uq_sales_order_event_company_id_sales_order_id_version_no UNIQUE (company_id,
sales_order_id, version_no), CONSTRAINT
uq_sales_order_event_company_id_sales_order_id_event_id UNIQUE (company_id, sales_order_id,
event_id), CONSTRAINT ck_sales_order_event_valid CHECK (version_no > 1 AND
length(trim(reason))>0), CONSTRAINT fk_sales_order_event_company_id_company FOREIGN
KEY(company_id) REFERENCES company (id) ON DELETE RESTRICT )
""")
    op.execute("""
CREATE INDEX ix_sales_order_event_company_id ON sales_order_event (company_id)
""")
    op.execute("""
CREATE INDEX ix_sales_order_event_created_at ON sales_order_event (created_at)
""")
    op.execute("""
CREATE INDEX ix_sales_order_event_is_deleted ON sales_order_event (is_deleted)
""")

    op.execute("""CREATE FUNCTION keep_order_history() RETURNS trigger AS $$
    BEGIN RAISE EXCEPTION 'immutable order history' USING ERRCODE='23514'; END;
    $$ LANGUAGE plpgsql""")
    op.execute("""CREATE TRIGGER keep_order_history BEFORE UPDATE OR DELETE ON sales_order_event
    FOR EACH ROW EXECUTE FUNCTION keep_order_history()""")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN IF EXISTS(SELECT FROM sales_order_event)
    THEN RAISE EXCEPTION 'order history exists'; END IF; END $$""")
    op.drop_table("sales_order_event")
    op.execute("DROP FUNCTION keep_order_history()")
