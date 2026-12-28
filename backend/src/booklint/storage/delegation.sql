ALTER TABLE agent_runs ADD COLUMN subagent_model_id text,
    ADD COLUMN team jsonb NOT NULL DEFAULT '{}';

CREATE TABLE agent_limits (
    tenant_id text PRIMARY KEY,
    max_children integer NOT NULL CHECK (max_children BETWEEN 0 AND 8)
);
CREATE TABLE child_checkpoints (
    tenant_id text NOT NULL,
    parent_id uuid NOT NULL,
    round_id text NOT NULL,
    snapshot jsonb NOT NULL,
    PRIMARY KEY(tenant_id,parent_id,round_id),
    FOREIGN KEY(tenant_id,parent_id) REFERENCES agent_runs ON DELETE CASCADE
);
ALTER TABLE child_checkpoints ENABLE ROW LEVEL SECURITY;
ALTER TABLE child_checkpoints FORCE ROW LEVEL SECURITY;
ALTER TABLE agent_limits ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent_limits FORCE ROW LEVEL SECURITY;
CREATE POLICY child_scope ON child_checkpoints USING (tenant_id=current_setting('app.tenant_id',true));
CREATE POLICY limit_scope ON agent_limits USING (tenant_id=current_setting('app.tenant_id',true));
