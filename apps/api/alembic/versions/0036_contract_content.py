"""T042 Contract content review and frozen bindings."""

import sqlalchemy as sa
from alembic import op

revision = "0036_contract_content"
down_revision = "0035_sales_contract"
TABLES = ["contract_content_template", "contract_translation"]


def upgrade() -> None:
    op.execute("""
CREATE TABLE contract_content_template (
    code VARCHAR NOT NULL,
    contract_type VARCHAR NOT NULL,
    language VARCHAR NOT NULL,
    edition INTEGER NOT NULL,
    state VARCHAR NOT NULL,
    synthetic BOOLEAN NOT NULL,
    content JSONB NOT NULL,
    sha256 VARCHAR NOT NULL,
    reviewer UUID,
    publisher UUID,
    review_evidence VARCHAR,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    company_id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    created_by UUID NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_by UUID NOT NULL,
    version_no INTEGER DEFAULT 1 NOT NULL,
    CONSTRAINT pk_contract_content_template PRIMARY KEY (id),
    CONSTRAINT uq_contract_content_template_company_id_id UNIQUE (company_id, id),
    CONSTRAINT uq_content_version UNIQUE (company_id, contract_type, code, language,
edition),
    CONSTRAINT ck_contract_content_template_lang CHECK (language in ('zh','en','bilingual')
AND edition>0),
    CONSTRAINT ck_contract_content_template_kind CHECK (contract_type in
('main','supplement','termination')),
    CONSTRAINT ck_contract_content_template_states CHECK ((state in ('draft','pending') AND
reviewer IS NULL AND publisher IS NULL)
        OR (state='approved' AND reviewer IS NOT NULL AND publisher IS NULL)
        OR (state in ('active','disabled') AND reviewer IS NOT NULL AND publisher IS NOT NULL
        AND NOT synthetic)),
    CONSTRAINT ck_contract_content_template_separate CHECK (created_by<>reviewer AND
created_by<>publisher
            AND reviewer<>publisher),
    CONSTRAINT fk_contract_content_template_company_id_company FOREIGN KEY(company_id)
REFERENCES company (id) ON DELETE RESTRICT
)
""")
    op.execute("""
CREATE INDEX ix_contract_content_template_company_id ON contract_content_template
(company_id)
""")
    op.execute("""
CREATE INDEX ix_contract_content_template_created_at ON contract_content_template
(created_at)
""")
    op.execute("""
CREATE UNIQUE INDEX uq_content_active ON contract_content_template (company_id,
contract_type, code, language) WHERE state='active'
""")
    op.execute("""
CREATE TABLE contract_translation (
    contract_version_id UUID NOT NULL,
    fields JSONB NOT NULL,
    evidence VARCHAR NOT NULL,
    sha256 VARCHAR NOT NULL,
    reviewer UUID,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    company_id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    created_by UUID NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_by UUID NOT NULL,
    version_no INTEGER DEFAULT 1 NOT NULL,
    CONSTRAINT pk_contract_translation PRIMARY KEY (id),
    CONSTRAINT fk_contract_translation_company_id_sales_contract_version FOREIGN
KEY(company_id, contract_version_id) REFERENCES sales_contract_version (company_id, id) ON
DELETE RESTRICT,
    CONSTRAINT ck_contract_translation_separate CHECK (reviewer<>created_by),
    CONSTRAINT fk_contract_translation_company_id_company FOREIGN KEY(company_id) REFERENCES
company (id) ON DELETE RESTRICT
)
""")
    op.execute("""
CREATE INDEX ix_contract_translation_company_id ON contract_translation (company_id)
""")
    op.execute("""
CREATE INDEX ix_contract_translation_created_at ON contract_translation (created_at)
""")
    op.execute("""
CREATE UNIQUE INDEX uq_translation_verified ON contract_translation (company_id,
contract_version_id) WHERE reviewer IS NOT NULL
""")
    op.execute("""CREATE FUNCTION protect_content() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF TG_OP='DELETE' THEN RAISE EXCEPTION 'immutable template evidence'; END IF;
      IF TG_OP='INSERT' THEN
        IF NEW.version_no<>1 OR NEW.reviewer IS NOT NULL THEN
          RAISE EXCEPTION 'invalid initial record';
        END IF;
        IF TG_TABLE_NAME='contract_content_template' THEN
          IF NEW.state<>'draft' THEN RAISE EXCEPTION 'not draft'; END IF;
        END IF;
        RETURN NEW;
      END IF;
      IF NEW.version_no<>OLD.version_no+1 THEN RAISE EXCEPTION 'invalid version'; END IF;
      IF TG_TABLE_NAME='contract_translation' THEN
        IF OLD.reviewer IS NULL AND NEW.reviewer=NEW.updated_by AND
         to_jsonb(NEW)-ARRAY['reviewer','updated_at','updated_by','version_no'] =
         to_jsonb(OLD)-ARRAY['reviewer','updated_at','updated_by','version_no']
        THEN RETURN NEW; END IF;
      ELSE
        IF to_jsonb(NEW)-ARRAY['reviewer','publisher','state','review_evidence',
          'updated_at','updated_by','version_no'] IS DISTINCT FROM
          to_jsonb(OLD)-ARRAY['reviewer','publisher','state','review_evidence',
          'updated_at','updated_by','version_no'] THEN RAISE EXCEPTION 'sealed content'; END IF;
        IF OLD.state='draft' AND NEW.state='pending' AND NEW.updated_by=OLD.created_by
        THEN RETURN NEW; END IF;
        IF OLD.state='pending' AND NEW.state='approved' AND NEW.reviewer=NEW.updated_by
          AND length(trim(NEW.review_evidence))>0 THEN RETURN NEW; END IF;
        IF OLD.reviewer=NEW.reviewer AND OLD.review_evidence=NEW.review_evidence THEN
          IF OLD.state='approved' AND NEW.state='active' AND NEW.publisher=NEW.updated_by
          THEN RETURN NEW; END IF;
          IF OLD.state='active' AND NEW.state='disabled' AND OLD.publisher=NEW.publisher
          THEN RETURN NEW; END IF;
        END IF;
      END IF;
      RAISE EXCEPTION 'immutable template evidence';
    END $$""")
    for table in TABLES:
        op.execute(f"""CREATE TRIGGER content_guard BEFORE INSERT OR UPDATE OR DELETE ON {table}
        FOR EACH ROW EXECUTE FUNCTION protect_content()""")
    op.execute("""CREATE FUNCTION enforce_contract_binding() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF NEW.template_version=0 AND NOT (NEW.snapshot_json ? 'binding') THEN RETURN NEW; END IF;
      IF NOT EXISTS(SELECT FROM contract_content_template t JOIN sales_contract c
        ON t.company_id=c.company_id AND c.language=t.language AND c.contract_type=t.contract_type
        WHERE c.id=NEW.contract_id AND t.company_id=NEW.company_id AND t.state='active'
        AND t.edition=NEW.template_version AND t.id::text=NEW.snapshot_json#>>'{binding,id}'
        AND t.sha256=NEW.snapshot_json#>>'{binding,sha256}'
        AND t.content=NEW.snapshot_json#>'{binding,content}'
        AND NEW.template_code='SALES.CONTRACT.CUSTOMER.A4')
      THEN RAISE EXCEPTION 'invalid contract binding'; END IF;
      RETURN NEW;
    END $$""")
    op.execute("""CREATE TRIGGER binding_guard BEFORE INSERT ON sales_contract_version
    FOR EACH ROW EXECUTE FUNCTION enforce_contract_binding()""")


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text("""SELECT EXISTS(SELECT FROM contract_content_template)
        OR EXISTS(SELECT FROM contract_translation)
        OR EXISTS(SELECT FROM sales_contract_version WHERE template_version<>0)""")
    ):
        raise RuntimeError("Cannot discard reviewed contract data")
    op.execute("DROP TRIGGER binding_guard ON sales_contract_version")
    op.execute("DROP FUNCTION enforce_contract_binding()")
    for table in reversed(TABLES):
        op.drop_table(table)
    op.execute("DROP FUNCTION protect_content()")
