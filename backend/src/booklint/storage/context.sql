ALTER TABLE agent_runs ADD COLUMN compression_model_id text;
CREATE TABLE book_notes (
    tenant_id text NOT NULL,
    book_id text NOT NULL,
    content text NOT NULL DEFAULT '',
    revision bigint NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id,book_id),
    FOREIGN KEY (tenant_id,book_id) REFERENCES books ON DELETE CASCADE
);
CREATE TABLE note_operations (
    tenant_id text NOT NULL,
    run_id uuid NOT NULL,
    operation text NOT NULL,
    revision bigint NOT NULL,
    PRIMARY KEY (tenant_id,run_id,operation),
    FOREIGN KEY (tenant_id,run_id) REFERENCES agent_runs ON DELETE CASCADE
);
ALTER TABLE book_notes ENABLE ROW LEVEL SECURITY;
ALTER TABLE book_notes FORCE ROW LEVEL SECURITY;
ALTER TABLE note_operations ENABLE ROW LEVEL SECURITY;
ALTER TABLE note_operations FORCE ROW LEVEL SECURITY;
CREATE POLICY notes_scope ON book_notes USING (tenant_id=current_setting('app.tenant_id',true));
CREATE POLICY operations_scope ON note_operations USING (tenant_id=current_setting('app.tenant_id',true));
