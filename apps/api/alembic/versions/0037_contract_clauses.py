"""T043 Frozen clause standards and contract evidence."""

import sqlalchemy as sa
from alembic import op

revision = "0037_contract_clauses"
down_revision = "0036_contract_content"


def upgrade() -> None:
    op.execute("""
CREATE TABLE contract_clause_template (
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
    CONSTRAINT pk_contract_clause_template PRIMARY KEY (id),
    CONSTRAINT uq_contract_clause_template_company_id_id UNIQUE (company_id, id),
    CONSTRAINT uq_clause_version UNIQUE (company_id, contract_type, code, language, edition),
    CONSTRAINT ck_contract_clause_template_lang CHECK (language in ('zh','en','bilingual') AND
edition>0),
    CONSTRAINT ck_contract_clause_template_kind CHECK (contract_type in
('main','supplement','termination')),
    CONSTRAINT ck_contract_clause_template_states CHECK ((state in ('draft','pending') AND
reviewer IS NULL AND publisher IS NULL)
        OR (state='approved' AND reviewer IS NOT NULL AND publisher IS NULL)
        OR (state in ('active','disabled') AND reviewer IS NOT NULL AND publisher IS NOT NULL
        AND NOT synthetic)),
    CONSTRAINT ck_contract_clause_template_separate CHECK (created_by<>reviewer AND
created_by<>publisher
            AND reviewer<>publisher),
    CONSTRAINT fk_contract_clause_template_company_id_company FOREIGN KEY(company_id)
REFERENCES company (id) ON DELETE RESTRICT
)

""")
    op.execute("""
CREATE INDEX ix_contract_clause_template_company_id ON contract_clause_template (company_id)
""")
    op.execute("""
CREATE INDEX ix_contract_clause_template_created_at ON contract_clause_template (created_at)
""")
    op.execute("""
CREATE UNIQUE INDEX uq_clause_active ON contract_clause_template (company_id, contract_type,
code, language) WHERE state='active'
""")
    op.execute("""
CREATE TABLE contract_clause_instance (
    contract_version_id UUID NOT NULL,
    source_template_id UUID NOT NULL,
    clause_code VARCHAR NOT NULL,
    sequence_no INTEGER NOT NULL,
    is_modified BOOLEAN NOT NULL,
    modification_reason VARCHAR,
    snapshot JSONB NOT NULL,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    company_id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    created_by UUID NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_by UUID NOT NULL,
    version_no INTEGER DEFAULT 1 NOT NULL,
    CONSTRAINT pk_contract_clause_instance PRIMARY KEY (id),
    CONSTRAINT fk_contract_clause_instance_company_id_sales_contract_version FOREIGN
KEY(company_id, contract_version_id) REFERENCES sales_contract_version (company_id, id) ON
DELETE RESTRICT,
    CONSTRAINT fk_contract_clause_instance_company_id_contract_clause_template FOREIGN
KEY(company_id, source_template_id) REFERENCES contract_clause_template (company_id, id) ON
DELETE RESTRICT,
    CONSTRAINT uq_contract_clause_instance_company_id_contract_version_dacc UNIQUE (company_id,
contract_version_id, clause_code),
    CONSTRAINT ck_contract_clause_instance_evidence CHECK (sequence_no>0 AND (NOT is_modified
OR length(trim(modification_reason))>0 AND modification_reason IS NOT NULL)),
    CONSTRAINT fk_contract_clause_instance_company_id_company FOREIGN KEY(company_id)
REFERENCES company (id) ON DELETE RESTRICT
)

""")
    op.execute("""
CREATE INDEX ix_contract_clause_instance_company_id ON contract_clause_instance (company_id)
""")
    op.execute("""
CREATE INDEX ix_contract_clause_instance_created_at ON contract_clause_instance (created_at)
""")
    op.execute("""
CREATE FUNCTION protect_standard_clause() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF TG_OP='DELETE' THEN RAISE EXCEPTION 'immutable template evidence'; END IF;
      IF TG_OP='INSERT' THEN
        IF NEW.version_no<>1 OR NEW.reviewer IS NOT NULL THEN
          RAISE EXCEPTION 'invalid initial record';
        END IF;
        IF TG_TABLE_NAME='contract_clause_template' THEN
          IF NEW.state<>'draft' THEN RAISE EXCEPTION 'not draft'; END IF;
        END IF;
        RETURN NEW;
      END IF;
      IF NEW.version_no<>OLD.version_no+1 THEN RAISE EXCEPTION 'invalid version'; END IF;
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
      RAISE EXCEPTION 'immutable template evidence';
    END $$""")

    op.execute("""
CREATE TRIGGER clause_guard BEFORE INSERT OR UPDATE OR DELETE
    ON contract_clause_template FOR EACH ROW EXECUTE FUNCTION protect_standard_clause()""")
    op.execute("""
CREATE FUNCTION verify_clause_instance() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF TG_OP<>'INSERT' THEN RAISE EXCEPTION 'immutable clause'; END IF;
      IF NOT EXISTS(SELECT FROM sales_contract_version v
        JOIN contract_clause_template t ON t.company_id=v.company_id
        WHERE v.company_id=NEW.company_id AND v.id=NEW.contract_version_id
        AND t.id=NEW.source_template_id AND t.state='active' AND t.code=NEW.clause_code
        AND t.sha256=NEW.snapshot->>'sha256'
        AND NEW.is_modified=(NEW.snapshot->>'modified')::boolean
        AND NEW.modification_reason IS NOT DISTINCT FROM (NEW.snapshot->>'reason')
        AND NEW.snapshot=v.snapshot_json#>'{binding,governance,instances}'->(NEW.sequence_no-1))
      THEN RAISE EXCEPTION 'clause snapshot mismatch'; END IF;
      RETURN NEW;
    END $$""")
    op.execute("""
CREATE TRIGGER instance_guard BEFORE INSERT OR UPDATE OR DELETE
    ON contract_clause_instance FOR EACH ROW EXECUTE FUNCTION verify_clause_instance()""")


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text("""SELECT EXISTS(SELECT FROM contract_clause_template)
        OR EXISTS(SELECT FROM contract_clause_instance)""")
    ):
        raise RuntimeError("Cannot discard contract clause evidence")
    op.drop_table("contract_clause_instance")
    op.drop_table("contract_clause_template")
    op.execute("DROP FUNCTION verify_clause_instance()")
    op.execute("DROP FUNCTION protect_standard_clause()")
