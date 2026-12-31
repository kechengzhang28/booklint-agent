CREATE TABLE agent_sessions (
    tenant_id text NOT NULL,
    id uuid NOT NULL,
    title text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id,id)
);
CREATE TABLE agent_runs (
    tenant_id text NOT NULL,
    id uuid NOT NULL,
    session_id uuid NOT NULL,
    ordinal bigint GENERATED ALWAYS AS IDENTITY,
    book_id text NOT NULL,
    prompt text NOT NULL,
    mode text NOT NULL CHECK (mode IN ('report','repair')),
    model_id text NOT NULL,
    status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','running','paused','completed','cancelled')),
    lease uuid,
    expires timestamptz,
    attempts integer NOT NULL DEFAULT 0,
    checkpoint jsonb,
    result jsonb,
    error text,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id,id),
    FOREIGN KEY (tenant_id,session_id) REFERENCES agent_sessions ON DELETE CASCADE,
    FOREIGN KEY (tenant_id,book_id) REFERENCES books
);
CREATE INDEX agent_history ON agent_runs (tenant_id,session_id,ordinal);
CREATE INDEX agent_pending ON agent_runs (tenant_id,ordinal) WHERE status IN ('queued','running','paused');
ALTER TABLE agent_sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent_sessions FORCE ROW LEVEL SECURITY;
ALTER TABLE agent_runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent_runs FORCE ROW LEVEL SECURITY;
CREATE POLICY session_scope ON agent_sessions USING (tenant_id=current_setting('app.tenant_id',true));
CREATE POLICY run_scope ON agent_runs USING (tenant_id=current_setting('app.tenant_id',true));
