"""T044 Append-only contract decisions and frozen version guard."""

import sqlalchemy as sa
from alembic import op

revision = "0038_contract_approval"
down_revision = "0037_contract_clauses"


def upgrade() -> None:
    op.execute("""
CREATE TABLE contract_approval (
    contract_id UUID NOT NULL,
    contract_version_id UUID NOT NULL,
    approval_type VARCHAR NOT NULL,
    approver_id UUID NOT NULL,
    status VARCHAR NOT NULL,
    comment VARCHAR NOT NULL,
    acted_at TIMESTAMP WITH TIME ZONE NOT NULL,
    risk_level VARCHAR NOT NULL,
    requirement_hash VARCHAR NOT NULL,
    evidence JSONB NOT NULL,
    trace_id VARCHAR NOT NULL,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    company_id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    created_by UUID NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_by UUID NOT NULL,
    version_no INTEGER DEFAULT 1 NOT NULL,
    CONSTRAINT pk_contract_approval PRIMARY KEY (id),
    CONSTRAINT fk_contract_approval_company_id_sales_contract FOREIGN KEY(company_id,
        contract_id) REFERENCES sales_contract (company_id, id) ON DELETE RESTRICT,
    CONSTRAINT fk_contract_approval_company_id_sales_contract_version FOREIGN KEY(company_id,
        contract_version_id) REFERENCES sales_contract_version (company_id, id) ON DELETE
        RESTRICT,
    CONSTRAINT uq_contract_decision UNIQUE (company_id, contract_version_id, version_no),
    CONSTRAINT ck_contract_approval_approval_status CHECK (status in
        ('pending','approved','rejected','withdrawn') AND version_no>0 AND
        length(trim(comment))>0),
    CONSTRAINT fk_contract_approval_company_id_company FOREIGN KEY(company_id) REFERENCES
        company (id) ON DELETE RESTRICT
)
""")
    for column in ("company_id", "created_at"):
        op.create_index("ix_contract_approval_" + column, "contract_approval", [column])
    op.execute("""
    CREATE FUNCTION enforce_contract_decision() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF TG_TABLE_NAME='sales_contract' THEN
        IF NEW.version_no<>OLD.version_no AND EXISTS(
          SELECT FROM contract_approval WHERE contract_id=OLD.id AND status='approved')
        THEN RAISE EXCEPTION 'approved version frozen'; END IF;
        RETURN NEW;
      END IF;
      IF TG_OP<>'INSERT' THEN RAISE EXCEPTION 'immutable contract decision'; END IF;
      PERFORM c.id FROM sales_contract c JOIN sales_contract_version v
        ON c.id=v.contract_id AND c.version_no=v.version_no
        WHERE c.id=NEW.contract_id AND v.id=NEW.contract_version_id
        AND c.company_id=NEW.company_id AND c.status='draft' FOR UPDATE OF c;
      IF NOT FOUND OR EXISTS (SELECT FROM contract_approval
         WHERE contract_version_id=NEW.contract_version_id AND status IN ('approved','rejected'))
      THEN RAISE EXCEPTION 'closed decision'; END IF;
      RETURN NEW;
    END $$""")
    op.execute("""CREATE TRIGGER immutable_decisions BEFORE INSERT OR UPDATE OR DELETE ON
    contract_approval FOR EACH ROW EXECUTE FUNCTION enforce_contract_decision()""")
    op.execute("""CREATE TRIGGER frozen_decisions BEFORE UPDATE ON sales_contract
    FOR EACH ROW EXECUTE FUNCTION enforce_contract_decision()""")


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT EXISTS(SELECT FROM contract_approval)")):
        raise RuntimeError("Cannot discard contract approvals")
    op.execute("DROP TRIGGER frozen_decisions ON sales_contract")
    op.drop_table("contract_approval")
    op.execute("DROP FUNCTION enforce_contract_decision()")
