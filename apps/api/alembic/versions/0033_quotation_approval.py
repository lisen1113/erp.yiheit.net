"""T038 immutable quotation decision streams."""

import sqlalchemy as sa
from alembic import op

revision = "0033_quotation_approval"
down_revision = "0032_quotation_print"


def upgrade() -> None:
    op.execute("""
CREATE TABLE quotation_approval_event (
id uuid DEFAULT gen_random_uuid() PRIMARY KEY,
company_id uuid NOT NULL REFERENCES company(id) ON DELETE RESTRICT,
created_by uuid NOT NULL,updated_by uuid NOT NULL,
created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
version_no integer NOT NULL DEFAULT 1,
stream_id uuid NOT NULL, kind varchar NOT NULL, action varchar NOT NULL,
reason varchar NOT NULL, trace_id varchar NOT NULL, snapshot jsonb NOT NULL,
CONSTRAINT uq_approval_event_sequence UNIQUE(company_id,stream_id,kind,version_no),
CONSTRAINT ck_quotation_approval_event_approval_event_kind CHECK
(version_no>0 AND kind IN ('low','joint') AND length(trim(reason))>0))
""")
    for field in ("company_id", "created_at"):
        op.create_index(f"ix_quotation_approval_event_{field}", "quotation_approval_event", [field])
    op.execute("""
CREATE FUNCTION protect_quote_approval() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'immutable quotation approval' USING ERRCODE='23514'; END $$;
""")
    op.execute("""CREATE TRIGGER immutable_approval BEFORE UPDATE OR DELETE
ON quotation_approval_event FOR EACH ROW EXECUTE FUNCTION protect_quote_approval()""")


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT EXISTS(SELECT FROM quotation_approval_event)")):
        raise RuntimeError("Quotation approval evidence exists")
    op.drop_table("quotation_approval_event")
    op.execute("DROP FUNCTION protect_quote_approval()")
