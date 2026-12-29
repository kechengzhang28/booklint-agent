CREATE TABLE agent_model_calls (
    tenant_id text NOT NULL,
    run_id uuid NOT NULL,
    call_id uuid NOT NULL,
    child_id text,
    role text NOT NULL CHECK (role IN ('main','subagent','compression')),
    model_id text NOT NULL,
    started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    ended_at timestamptz,
    status text NOT NULL DEFAULT 'started',
    input_tokens bigint,
    output_tokens bigint,
    cache_read bigint,
    cache_creation bigint,
    reasoning bigint,
    requested_tools text[] NOT NULL DEFAULT '{}',
    PRIMARY KEY (tenant_id,run_id,call_id),
    FOREIGN KEY (tenant_id,run_id) REFERENCES agent_runs ON DELETE CASCADE
);
ALTER TABLE agent_model_calls ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent_model_calls FORCE ROW LEVEL SECURITY;
CREATE POLICY model_call_scope ON agent_model_calls USING (tenant_id=current_setting('app.tenant_id', true));
