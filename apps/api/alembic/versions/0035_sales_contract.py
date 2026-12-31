"""T041 Frozen contract DDL."""

import sqlalchemy as sa
from alembic import op

revision = "0035_sales_contract"
down_revision = "0034_print_catalog"
TABLES = [
    "sales_contract",
    "sales_contract_version",
    "sales_contract_line",
    "contract_party_snapshot",
    "contract_relation",
]


def upgrade() -> None:
    op.execute("""CREATE TABLE sales_contract (
    contract_no VARCHAR NOT NULL,
    quotation_id UUID NOT NULL,
    quotation_version_id UUID NOT NULL,
    customer_id UUID NOT NULL,
    language VARCHAR NOT NULL,
    contract_type VARCHAR NOT NULL,
    status VARCHAR NOT NULL,
    is_current BOOLEAN NOT NULL,
    currency_code VARCHAR NOT NULL,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    company_id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    created_by UUID NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_by UUID NOT NULL,
    version_no INTEGER DEFAULT 1 NOT NULL,
    amount_excl_tax NUMERIC(18, 2) NOT NULL,
    tax_amount NUMERIC(18, 2) NOT NULL,
    amount_incl_tax NUMERIC(18, 2) NOT NULL,
    CONSTRAINT pk_sales_contract PRIMARY KEY (id),
    CONSTRAINT uq_sales_contract_company_id_id UNIQUE (company_id, id),
    CONSTRAINT uq_sales_contract_company_id_contract_no UNIQUE (company_id, contract_no),
    CONSTRAINT fk_sales_contract_company_id_quotation FOREIGN KEY(company_id, quotation_id)
REFERENCES quotation (company_id, id) ON DELETE RESTRICT,
    CONSTRAINT fk_sales_contract_company_id_quotation_version FOREIGN KEY(company_id,
quotation_version_id) REFERENCES quotation_version (company_id, id) ON DELETE RESTRICT,
    CONSTRAINT fk_sales_contract_company_id_customer_profile FOREIGN KEY(company_id,
customer_id) REFERENCES customer_profile (company_id, id) ON DELETE RESTRICT,
    CONSTRAINT ck_sales_contract_cny CHECK (currency_code='CNY'),
    CONSTRAINT ck_sales_contract_language CHECK (language in ('zh','en','bilingual')),
    CONSTRAINT ck_sales_contract_kind CHECK (contract_type in
('main','supplement','termination')),
    CONSTRAINT ck_sales_contract_state CHECK ((status='draft' AND NOT is_current) OR
        (status IN ('issued','partially_signed','signed','effective') AND is_current)
        OR (status IN ('void','terminated','superseded') AND NOT is_current)),
    CONSTRAINT ck_sales_contract_balanced CHECK (amount_excl_tax>=0 AND tax_amount>=0 AND
amount_excl_tax+tax_amount=amount_incl_tax),
    CONSTRAINT fk_sales_contract_company_id_company FOREIGN KEY(company_id) REFERENCES company
(id) ON DELETE RESTRICT
)""")
    op.execute("""
CREATE INDEX ix_sales_contract_company_id ON sales_contract (company_id)""")
    op.execute("""
CREATE INDEX ix_sales_contract_created_at ON sales_contract (created_at)""")
    op.execute("""
CREATE UNIQUE INDEX uq_current_main_contract ON sales_contract (company_id, quotation_id)
WHERE is_current AND contract_type='main'""")
    op.execute("""CREATE TABLE sales_contract_version (
    contract_id UUID NOT NULL,
    template_code VARCHAR NOT NULL,
    template_version INTEGER NOT NULL,
    snapshot_json JSONB NOT NULL,
    reason VARCHAR NOT NULL,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    company_id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    created_by UUID NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_by UUID NOT NULL,
    version_no INTEGER DEFAULT 1 NOT NULL,
    CONSTRAINT pk_sales_contract_version PRIMARY KEY (id),
    CONSTRAINT uq_sales_contract_version_company_id_id UNIQUE (company_id, id),
    CONSTRAINT uq_sales_contract_version_company_id_contract_id_version_no UNIQUE (company_id,
contract_id, version_no),
    CONSTRAINT fk_sales_contract_version_company_id_sales_contract FOREIGN KEY(company_id,
contract_id) REFERENCES sales_contract (company_id, id) ON DELETE RESTRICT,
    CONSTRAINT ck_sales_contract_version_positive CHECK (version_no>0),
    CONSTRAINT fk_sales_contract_version_company_id_company FOREIGN KEY(company_id) REFERENCES
company (id) ON DELETE RESTRICT
)""")
    op.execute(
        """CREATE INDEX ix_sales_contract_version_company_id
ON sales_contract_version (company_id)"""
    )
    op.execute(
        """CREATE INDEX ix_sales_contract_version_created_at
ON sales_contract_version (created_at)"""
    )
    op.execute("""CREATE TABLE sales_contract_line (
    contract_version_id UUID NOT NULL,
    quotation_line_id UUID NOT NULL,
    sku_id UUID NOT NULL,
    line_no INTEGER NOT NULL,
    quantity NUMERIC(18, 4) NOT NULL,
    unit_price NUMERIC(18, 6) NOT NULL,
    unit_price_incl_tax NUMERIC(18, 6) NOT NULL,
    tax_rate NUMERIC(7, 4) NOT NULL,
    adjustment NUMERIC(18, 2) NOT NULL,
    facts JSONB NOT NULL,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    company_id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    created_by UUID NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_by UUID NOT NULL,
    version_no INTEGER DEFAULT 1 NOT NULL,
    amount_excl_tax NUMERIC(18, 2) NOT NULL,
    tax_amount NUMERIC(18, 2) NOT NULL,
    amount_incl_tax NUMERIC(18, 2) NOT NULL,
    CONSTRAINT pk_sales_contract_line PRIMARY KEY (id),
    CONSTRAINT fk_sales_contract_line_company_id_sales_contract_version FOREIGN
KEY(company_id, contract_version_id) REFERENCES sales_contract_version (company_id, id) ON
DELETE RESTRICT,
    CONSTRAINT fk_sales_contract_line_company_id_product_sku FOREIGN KEY(company_id, sku_id)
REFERENCES product_sku (company_id, id) ON DELETE RESTRICT,
    CONSTRAINT uq_sales_contract_line_company_id_contract_version_id_line_no UNIQUE
(company_id, contract_version_id, line_no),
    CONSTRAINT uq_sales_contract_line_company_id_contract_version_id_q_fb43 UNIQUE
(company_id, contract_version_id, quotation_line_id),
    CONSTRAINT ck_sales_contract_line_valid CHECK (quantity>0 AND unit_price>=0 AND tax_rate
BETWEEN 0 AND 1),
    CONSTRAINT ck_sales_contract_line_balanced CHECK (amount_excl_tax>=0 AND tax_amount>=0 AND
amount_excl_tax+tax_amount=amount_incl_tax),
    CONSTRAINT fk_sales_contract_line_quotation_line_id_quotation_line FOREIGN
KEY(quotation_line_id) REFERENCES quotation_line (id),
    CONSTRAINT fk_sales_contract_line_company_id_company FOREIGN KEY(company_id) REFERENCES
company (id) ON DELETE RESTRICT
)""")
    op.execute(
        """CREATE INDEX ix_sales_contract_line_company_id ON sales_contract_line (company_id)"""
    )
    op.execute(
        """CREATE INDEX ix_sales_contract_line_created_at ON sales_contract_line (created_at)"""
    )
    op.execute("""CREATE TABLE contract_party_snapshot (
    contract_version_id UUID NOT NULL,
    party_role VARCHAR NOT NULL,
    bank_snapshot_id UUID,
    facts JSONB NOT NULL,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    company_id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    created_by UUID NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_by UUID NOT NULL,
    version_no INTEGER DEFAULT 1 NOT NULL,
    CONSTRAINT pk_contract_party_snapshot PRIMARY KEY (id),
    CONSTRAINT fk_contract_party_snapshot_company_id_sales_contract_version FOREIGN
KEY(company_id, contract_version_id) REFERENCES sales_contract_version (company_id, id) ON
DELETE RESTRICT,
    CONSTRAINT uq_contract_party_snapshot_company_id_contract_version__3621 UNIQUE
(company_id, contract_version_id, party_role),
    CONSTRAINT ck_contract_party_snapshot_role CHECK (party_role in ('buyer','seller')),
    CONSTRAINT fk_contract_party_snapshot_bank_snapshot_id_bank_accoun_39c7 FOREIGN
KEY(bank_snapshot_id) REFERENCES bank_account_snapshot (id),
    CONSTRAINT fk_contract_party_snapshot_company_id_company FOREIGN KEY(company_id)
REFERENCES company (id) ON DELETE RESTRICT
)""")
    op.execute(
        """CREATE INDEX ix_contract_party_snapshot_company_id
ON contract_party_snapshot (company_id)"""
    )
    op.execute(
        """CREATE INDEX ix_contract_party_snapshot_created_at
ON contract_party_snapshot (created_at)"""
    )
    op.execute("""CREATE TABLE contract_relation (
    source_contract_id UUID NOT NULL,
    target_contract_id UUID NOT NULL,
    relation_type VARCHAR NOT NULL,
    reason VARCHAR NOT NULL,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    company_id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    created_by UUID NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_by UUID NOT NULL,
    version_no INTEGER DEFAULT 1 NOT NULL,
    CONSTRAINT pk_contract_relation PRIMARY KEY (id),
    CONSTRAINT fk_contract_relation_company_id_sales_contract FOREIGN KEY(company_id,
source_contract_id) REFERENCES sales_contract (company_id, id) ON DELETE RESTRICT,
    CONSTRAINT fk_contract_relation_company_id_sales_contract FOREIGN KEY(company_id,
target_contract_id) REFERENCES sales_contract (company_id, id) ON DELETE RESTRICT,
    CONSTRAINT uq_contract_relation_company_id_target_contract_id UNIQUE (company_id,
target_contract_id),
    CONSTRAINT ck_contract_relation_edge CHECK (source_contract_id<>target_contract_id AND
length(trim(reason))>0),
    CONSTRAINT ck_contract_relation_type CHECK (relation_type in
        ('supplement','replace','terminate','renew','resign','change')),
    CONSTRAINT fk_contract_relation_company_id_company FOREIGN KEY(company_id) REFERENCES
company (id) ON DELETE RESTRICT
)""")
    op.execute("""
CREATE INDEX ix_contract_relation_company_id ON contract_relation (company_id)""")
    op.execute("""
CREATE INDEX ix_contract_relation_created_at ON contract_relation (created_at)""")
    op.execute("""CREATE FUNCTION guard_contract_history() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF TG_OP='DELETE' THEN RAISE EXCEPTION 'immutable contract'; END IF;
      IF TG_TABLE_NAME='sales_contract' THEN
        IF TG_OP='INSERT' THEN
          IF NOT EXISTS (SELECT 1 FROM quotation q JOIN quotation_version v
            ON v.quotation_id=q.id AND v.company_id=q.company_id
            WHERE q.company_id=NEW.company_id AND q.id=NEW.quotation_id
            AND q.customer_id=NEW.customer_id AND v.id=NEW.quotation_version_id
            AND (v.amount_excl_tax,v.tax_amount,v.amount_incl_tax)=
            (NEW.amount_excl_tax,NEW.tax_amount,NEW.amount_incl_tax)) THEN
            RAISE EXCEPTION 'invalid quotation source';
          END IF;
          RETURN NEW;
        END IF;
        IF OLD.status='draft' AND NEW.version_no=OLD.version_no+1 AND
          (to_jsonb(OLD)-'version_no'-'updated_by'-'updated_at') =
          (to_jsonb(NEW)-'version_no'-'updated_by'-'updated_at') THEN RETURN NEW; END IF;
      END IF;
      RAISE EXCEPTION 'immutable contract evidence';
    END $$""")
    op.execute("""CREATE TRIGGER contract_identity BEFORE INSERT OR UPDATE OR DELETE
    ON sales_contract FOR EACH ROW EXECUTE FUNCTION guard_contract_history()""")
    for name in TABLES[1:]:
        op.execute(f"""CREATE TRIGGER contract_history BEFORE UPDATE OR DELETE
        ON {name} FOR EACH ROW EXECUTE FUNCTION guard_contract_history()""")
    op.execute("""CREATE FUNCTION guard_contract_edge() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      PERFORM id FROM company WHERE id=NEW.company_id FOR NO KEY UPDATE;
      IF EXISTS(WITH RECURSIVE chain(id) AS (
        SELECT NEW.source_contract_id UNION
        SELECT r.source_contract_id FROM contract_relation r JOIN chain
        ON r.target_contract_id=chain.id
        WHERE r.company_id=NEW.company_id
      ) SELECT 1 FROM chain WHERE id=NEW.target_contract_id) THEN
        RAISE EXCEPTION 'contract cycle';
      END IF;
      RETURN NEW;
    END $$""")
    op.execute("""CREATE TRIGGER contract_edge BEFORE INSERT ON contract_relation
    FOR EACH ROW EXECUTE FUNCTION guard_contract_edge()""")

    op.execute("""CREATE FUNCTION validate_contract_insert() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE head sales_contract%ROWTYPE;
    origin uuid;
    BEGIN
      IF TG_TABLE_NAME='sales_contract_version' THEN
        SELECT * INTO STRICT head FROM sales_contract WHERE id=NEW.contract_id FOR UPDATE;
        IF head.version_no<>NEW.version_no OR head.status<>'draft'
           OR NEW.snapshot_json->>'template_status' IS DISTINCT FROM 'DRAFT_ONLY' THEN
           RAISE EXCEPTION 'locked contract';
        END IF;
      ELSE
        SELECT c.* INTO STRICT head FROM sales_contract c JOIN sales_contract_version v
        ON c.id=v.contract_id AND c.version_no=v.version_no
        WHERE v.id=NEW.contract_version_id AND c.status='draft' FOR UPDATE OF c;
        IF TG_TABLE_NAME='sales_contract_line' THEN
          IF NOT EXISTS (SELECT FROM quotation_line q WHERE q.id=NEW.quotation_line_id
            AND q.quotation_version_id=head.quotation_version_id AND q.company_id=NEW.company_id
            AND (q.sku_id,q.line_no,q.quantity,q.tax_rate,q.unit_price,q.unit_price_incl_tax,
                 q.adjustment,q.amount_excl_tax,q.tax_amount,q.amount_incl_tax)
              = (NEW.sku_id,NEW.line_no,NEW.quantity,NEW.tax_rate,NEW.unit_price,
                 NEW.unit_price_incl_tax,NEW.adjustment,NEW.amount_excl_tax,
                 NEW.tax_amount,NEW.amount_incl_tax)) THEN
            RAISE EXCEPTION 'contract line mismatch';
          END IF;
        ELSE
          IF NEW.party_role='seller' THEN
            SELECT bank_snapshot_id INTO origin FROM quotation_version
            WHERE id=head.quotation_version_id;
          END IF;
          IF origin IS DISTINCT FROM NEW.bank_snapshot_id THEN
            RAISE EXCEPTION 'contract bank mismatch';
          END IF;
        END IF;
      END IF;
      RETURN NEW;
    END $$""")
    for name in TABLES[1:4]:
        op.execute(f"""CREATE TRIGGER contract_source BEFORE INSERT ON {name}
            FOR EACH ROW EXECUTE FUNCTION validate_contract_insert()""")


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT EXISTS(SELECT FROM sales_contract)")):
        raise RuntimeError("Cannot discard contract evidence")
    for name in reversed(TABLES):
        op.drop_table(name)
    op.execute("DROP FUNCTION validate_contract_insert()")
    op.execute("DROP FUNCTION guard_contract_edge()")
    op.execute("DROP FUNCTION guard_contract_history()")
