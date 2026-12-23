"""T032 append-only margin policy and review history."""

from alembic import op

revision = "0027_margin"
down_revision = "0026_quotation"


def upgrade() -> None:
    op.execute("""CREATE FUNCTION protect_margin_history() RETURNS trigger AS $$
    BEGIN
        RAISE EXCEPTION 'immutable margin history' USING ERRCODE='23514';
    END; $$ LANGUAGE plpgsql""")
    op.execute("""CREATE TABLE margin_rule (
    proposal_id UUID,
    status VARCHAR(16) NOT NULL,
    effective_from DATE NOT NULL,
    minimum_rate NUMERIC(9, 6) NOT NULL,
    escalation_amount NUMERIC(18, 2) NOT NULL,
    reason VARCHAR(500) NOT NULL,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    company_id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    created_by UUID NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_by UUID NOT NULL,
    version_no INTEGER DEFAULT 1 NOT NULL,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    CONSTRAINT pk_margin_rule PRIMARY KEY (id),
    CONSTRAINT uq_margin_rule_company_id_id UNIQUE (company_id, id),
    CONSTRAINT uq_margin_rule_company_id_proposal_id UNIQUE (company_id, proposal_id),
    CONSTRAINT fk_margin_rule_company_id_margin_rule FOREIGN KEY(company_id, proposal_id)
        REFERENCES margin_rule (company_id, id) ON DELETE RESTRICT,
    CONSTRAINT ck_margin_rule_thresholds CHECK (minimum_rate BETWEEN 0 AND 1 AND
        escalation_amount>=0),
    CONSTRAINT ck_margin_rule_phase CHECK ((status='PROPOSED' AND proposal_id IS NULL) OR
        (status IN ('APPROVED','REJECTED') AND proposal_id IS NOT NULL)),
    CONSTRAINT fk_margin_rule_company_id_company FOREIGN KEY(company_id) REFERENCES company (id)
        ON DELETE RESTRICT
)""")
    op.execute("""CREATE INDEX ix_margin_rule_company_id ON margin_rule (company_id)""")
    op.execute("""CREATE INDEX ix_margin_rule_created_at ON margin_rule (created_at)""")
    op.execute("""CREATE INDEX ix_margin_rule_is_deleted ON margin_rule (is_deleted)""")
    op.execute(
        """CREATE UNIQUE INDEX uq_margin_effective ON margin_rule (company_id, effective_from)
        WHERE status='APPROVED'"""
    )
    op.execute("""CREATE TRIGGER protect_margin_rule BEFORE UPDATE OR DELETE ON margin_rule
        FOR EACH ROW EXECUTE FUNCTION protect_margin_history()""")
    op.execute("""CREATE TABLE margin_event (
    quotation_version_id UUID NOT NULL,
    rule_id UUID,
    status VARCHAR(16) NOT NULL,
    input_hash VARCHAR(64) NOT NULL,
    snapshot JSONB NOT NULL,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    company_id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    created_by UUID NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_by UUID NOT NULL,
    version_no INTEGER DEFAULT 1 NOT NULL,
    is_deleted BOOLEAN DEFAULT false NOT NULL,
    CONSTRAINT pk_margin_event PRIMARY KEY (id),
    CONSTRAINT fk_margin_event_company_id_quotation_version FOREIGN KEY(company_id,
        quotation_version_id) REFERENCES quotation_version (company_id, id) ON DELETE RESTRICT,
    CONSTRAINT fk_margin_event_company_id_margin_rule FOREIGN KEY(company_id, rule_id)
        REFERENCES margin_rule (company_id, id) ON DELETE RESTRICT,
    CONSTRAINT uq_margin_event_company_id_quotation_version_id_version_no UNIQUE (company_id,
        quotation_version_id, version_no),
    CONSTRAINT ck_margin_event_positive_version CHECK (version_no>0),
    CONSTRAINT ck_margin_event_phase CHECK (status IN
        ('ESTIMATED','PENDING','HELD','CLEARED','APPROVED','REJECTED')),
    CONSTRAINT fk_margin_event_company_id_company FOREIGN KEY(company_id) REFERENCES company
        (id) ON DELETE RESTRICT
)""")
    op.execute("""CREATE INDEX ix_margin_event_company_id ON margin_event (company_id)""")
    op.execute("""CREATE INDEX ix_margin_event_created_at ON margin_event (created_at)""")
    op.execute("""CREATE INDEX ix_margin_event_is_deleted ON margin_event (is_deleted)""")
    op.execute("""CREATE TRIGGER protect_margin_event BEFORE UPDATE OR DELETE ON margin_event
        FOR EACH ROW EXECUTE FUNCTION protect_margin_history()""")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT FROM margin_event) OR EXISTS (SELECT FROM margin_rule) THEN
            RAISE EXCEPTION 'refusing to discard margin history';
        END IF;
    END $$""")
    op.drop_table("margin_event")
    op.drop_table("margin_rule")
    op.execute("DROP FUNCTION protect_margin_history()")
