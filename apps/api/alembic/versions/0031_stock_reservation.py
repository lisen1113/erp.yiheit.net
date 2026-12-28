from alembic import op

revision = "0031_stock_reservation"
down_revision = "0030_customer_credit"


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_order_line_sku", "sales_order_line", ["company_id", "id", "sku_id"]
    )
    op.execute("""
CREATE TABLE stock_reservation ( sales_order_line_id UUID NOT NULL, warehouse_id UUID NOT
NULL, sku_id UUID NOT NULL, serial_id UUID, quantity NUMERIC(18, 4) NOT NULL, status
VARCHAR(20) DEFAULT 'active' NOT NULL, expires_at TIMESTAMP WITH TIME ZONE, parent_id
UUID, source_id UUID NOT NULL, id UUID DEFAULT gen_random_uuid() NOT NULL, company_id UUID
NOT NULL, created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, created_by UUID NOT
NULL, updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, updated_by UUID NOT
NULL, version_no INTEGER DEFAULT 1 NOT NULL, is_deleted BOOLEAN DEFAULT false NOT NULL,
CONSTRAINT pk_stock_reservation PRIMARY KEY (id), CONSTRAINT
fk_stock_reservation_company_id_warehouse FOREIGN KEY(company_id, warehouse_id) REFERENCES
warehouse (company_id, id) ON DELETE RESTRICT, CONSTRAINT
fk_stock_reservation_company_id_product_sku FOREIGN KEY(company_id, sku_id) REFERENCES
product_sku (company_id, id) ON DELETE RESTRICT, CONSTRAINT fk_reservation_order_line
FOREIGN KEY(company_id, sales_order_line_id, sku_id) REFERENCES sales_order_line
(company_id, id, sku_id) ON DELETE RESTRICT, CONSTRAINT uq_stock_reservation_company_id_id
UNIQUE (company_id, id), CONSTRAINT fk_stock_reservation_company_id_stock_reservation
FOREIGN KEY(company_id, parent_id) REFERENCES stock_reservation (company_id, id) ON DELETE
RESTRICT, CONSTRAINT ck_stock_reservation_positive CHECK (quantity>0 AND (serial_id IS
NULL OR quantity=1)), CONSTRAINT ck_stock_reservation_status CHECK (status IN
('active','released','consumed') AND NOT is_deleted), CONSTRAINT
fk_stock_reservation_company_id_company FOREIGN KEY(company_id) REFERENCES company (id) ON
DELETE RESTRICT )
""")
    op.execute("""
CREATE INDEX ix_reservation_balance ON stock_reservation (company_id, warehouse_id,
sku_id, status)
""")
    op.execute("""
CREATE INDEX ix_stock_reservation_company_id ON stock_reservation (company_id)
""")
    op.execute("""
CREATE INDEX ix_stock_reservation_created_at ON stock_reservation (created_at)
""")
    op.execute("""
CREATE INDEX ix_stock_reservation_is_deleted ON stock_reservation (is_deleted)
""")
    op.execute("""
CREATE INDEX ix_stock_reservation_sales_order_line_id ON stock_reservation
(sales_order_line_id)
""")
    op.execute("""
CREATE UNIQUE INDEX uq_reservation_serial ON stock_reservation (company_id, serial_id)
WHERE status='active' AND serial_id IS NOT NULL
""")

    op.execute("""CREATE FUNCTION protect_reservation() RETURNS trigger AS $$
    BEGIN
      IF TG_OP='DELETE' OR OLD.status <> 'active'
         OR NEW.status NOT IN ('released','consumed')
         OR (NEW.status='consumed' AND OLD.expires_at<=clock_timestamp())
         OR (to_jsonb(NEW)-ARRAY['status','updated_by','updated_at','version_no'])
           IS DISTINCT FROM (to_jsonb(OLD)-ARRAY['status','updated_by','updated_at','version_no'])
      THEN RAISE EXCEPTION 'invalid reservation transition' USING ERRCODE='23514';
      END IF;
      RETURN NEW;
    END;
    $$ LANGUAGE plpgsql""")
    op.execute("""CREATE TRIGGER guard_reservation BEFORE UPDATE OR DELETE ON stock_reservation
    FOR EACH ROW EXECUTE FUNCTION protect_reservation()""")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN IF EXISTS(SELECT FROM stock_reservation)
    THEN RAISE EXCEPTION 'reservation history exists'; END IF; END $$""")
    op.drop_table("stock_reservation")
    op.execute("DROP FUNCTION protect_reservation()")
    op.drop_constraint("uq_order_line_sku", "sales_order_line", type_="unique")
