import sqlalchemy as sa
from alembic import op

revision = "0032_quotation_print"
down_revision = "0031_stock_reservation"
TABLES = ("print_template", "print_job", "document_render")


def upgrade() -> None:
    # frozen DDL
    op.execute("""CREATE TABLE print_template (
    language VARCHAR NOT NULL,
    edition INTEGER NOT NULL,
    show_sku BOOLEAN NOT NULL,
    published BOOLEAN NOT NULL,
    logo JSONB NOT NULL,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    company_id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    created_by UUID NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_by UUID NOT NULL,
    version_no INTEGER DEFAULT 1 NOT NULL,
    CONSTRAINT pk_print_template PRIMARY KEY (id),
        CONSTRAINT uq_print_template_company_id_language_edition UNIQUE (company_id,
language, edition),
    CONSTRAINT ck_print_template_layout CHECK (language in ('zh','en') AND edition>0),
        CONSTRAINT fk_print_template_company_id_company FOREIGN KEY(company_id) REFERENCES
company (id) ON DELETE RESTRICT
)""")
    op.execute("""CREATE INDEX ix_print_template_company_id ON print_template (company_id)""")
    op.execute("""CREATE INDEX ix_print_template_created_at ON print_template (created_at)""")
    op.execute("""CREATE TABLE print_job (
    revision_id UUID NOT NULL,
    kind VARCHAR NOT NULL,
    code VARCHAR NOT NULL,
    trace_id VARCHAR NOT NULL,
    status VARCHAR NOT NULL,
    attempts INTEGER NOT NULL,
    error VARCHAR,
    source_id UUID,
    invalid_reason VARCHAR,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    company_id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    created_by UUID NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_by UUID NOT NULL,
    version_no INTEGER DEFAULT 1 NOT NULL,
    CONSTRAINT pk_print_job PRIMARY KEY (id),
        CONSTRAINT fk_print_job_company_id_quotation_version FOREIGN KEY(company_id,
revision_id) REFERENCES quotation_version (company_id, id) ON DELETE RESTRICT,
    CONSTRAINT uq_print_job_company_id_id UNIQUE (company_id, id),
        CONSTRAINT ck_print_job_print_state CHECK (kind in ('preview','original','copy') and
status in ('queued','ready','failed')),
    CONSTRAINT uq_print_job_code UNIQUE (code),
        CONSTRAINT fk_print_job_source_id_print_job FOREIGN KEY(source_id) REFERENCES
print_job (id),
        CONSTRAINT fk_print_job_company_id_company FOREIGN KEY(company_id) REFERENCES company
(id) ON DELETE RESTRICT
)""")
    op.execute(
        """CREATE UNIQUE INDEX uq_quote_original ON print_job (revision_id) WHERE
kind='original'"""
    )
    op.execute("""CREATE INDEX ix_print_job_created_at ON print_job (created_at)""")
    op.execute("""CREATE INDEX ix_print_job_company_id ON print_job (company_id)""")
    op.execute("""CREATE TABLE document_render (
    job_id UUID NOT NULL,
    sha256 VARCHAR NOT NULL,
    file_key VARCHAR NOT NULL,
    pdf BYTEA NOT NULL,
    snapshot JSONB NOT NULL,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    company_id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    created_by UUID NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_by UUID NOT NULL,
    version_no INTEGER DEFAULT 1 NOT NULL,
    CONSTRAINT pk_document_render PRIMARY KEY (id),
        CONSTRAINT fk_document_render_company_id_print_job FOREIGN KEY(company_id, job_id)
REFERENCES print_job (company_id, id) ON DELETE RESTRICT,
    CONSTRAINT uq_document_render_job_id UNIQUE (job_id),
    CONSTRAINT uq_document_render_file_key UNIQUE (file_key),
        CONSTRAINT fk_document_render_company_id_company FOREIGN KEY(company_id) REFERENCES
company (id) ON DELETE RESTRICT
)""")
    op.execute("""CREATE INDEX ix_document_render_created_at ON document_render (created_at)""")
    op.execute("""CREATE INDEX ix_document_render_company_id ON document_render (company_id)""")
    op.execute("""
CREATE FUNCTION protect_quote_print() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_TABLE_NAME='print_template' THEN
   IF NOT OLD.published AND TG_OP='UPDATE' THEN RETURN NEW; END IF;
 ELSIF TG_TABLE_NAME='print_job' AND TG_OP='UPDATE' THEN
   IF
(NEW.id,NEW.company_id,NEW.revision_id,NEW.kind,NEW.code,NEW.source_id,NEW.created_by,NEW.created_at)
     IS NOT DISTINCT FROM
(OLD.id,OLD.company_id,OLD.revision_id,OLD.kind,OLD.code,OLD.source_id,OLD.created_by,OLD.created_at)
     AND OLD.invalid_reason IS NULL AND (OLD.status='queued' OR (OLD.status=NEW.status AND
NEW.invalid_reason IS NOT NULL))
   THEN RETURN NEW; END IF;
 END IF;
 RAISE EXCEPTION 'immutable quotation print evidence';
END $$;
""")
    for name in TABLES:
        op.execute(
            f"CREATE TRIGGER protect_{name} BEFORE UPDATE OR DELETE ON {name} "
            "FOR EACH ROW EXECUTE FUNCTION protect_quote_print()"
        )


def downgrade() -> None:
    for name in TABLES:
        if op.get_bind().scalar(sa.text(f"SELECT EXISTS(SELECT FROM {name})")):
            raise RuntimeError("Quotation print evidence exists")
    for name in reversed(TABLES):
        op.drop_table(name)
    op.execute("DROP FUNCTION protect_quote_print()")
