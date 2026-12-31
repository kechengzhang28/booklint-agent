ALTER TABLE agent_runs DROP CONSTRAINT agent_runs_status_check;
ALTER TABLE agent_runs
    ADD CHECK (status IN ('queued','running','waiting','paused','completed','cancelled')),
    ADD COLUMN autonomy text NOT NULL DEFAULT 'standard' CHECK (autonomy IN ('writing','standard','automatic')),
    ADD COLUMN instructions jsonb NOT NULL DEFAULT '[]',
    ADD COLUMN questions jsonb NOT NULL DEFAULT '[]',
    ADD COLUMN started boolean NOT NULL DEFAULT false,
    ADD COLUMN reopen boolean NOT NULL DEFAULT false,
    ADD COLUMN request_id uuid,
    ADD UNIQUE(tenant_id,session_id,request_id);
UPDATE agent_runs SET started=true WHERE status<>'queued' OR checkpoint IS NOT NULL;
ALTER TABLE agent_sessions ADD COLUMN event_cursor bigint NOT NULL DEFAULT 0;
CREATE TABLE agent_events (
    tenant_id text NOT NULL,
    session_id uuid NOT NULL,
    seq bigint NOT NULL,
    run_id uuid NOT NULL,
    kind text NOT NULL,
    payload jsonb NOT NULL,
    PRIMARY KEY(tenant_id,session_id,seq),
    FOREIGN KEY(tenant_id,session_id) REFERENCES agent_sessions ON DELETE CASCADE
);
ALTER TABLE agent_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent_events FORCE ROW LEVEL SECURITY;
CREATE POLICY event_scope ON agent_events USING (tenant_id=current_setting('app.tenant_id',true));

-- Serialize event numbering per session. Rollbacks must not create cursor gaps.
CREATE FUNCTION agent_emit(t text,s uuid,r uuid,k text,p jsonb) RETURNS void LANGUAGE plpgsql AS $$
DECLARE n bigint;
BEGIN
    UPDATE agent_sessions SET event_cursor=event_cursor+1 WHERE tenant_id=t AND id=s RETURNING event_cursor INTO n;
    INSERT INTO agent_events VALUES(t,s,n,r,k,p);
    DELETE FROM agent_events WHERE tenant_id=t AND session_id=s AND seq<=n-512;
END $$;

CREATE FUNCTION agent_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP='INSERT' OR NEW.status<>OLD.status THEN
        PERFORM agent_emit(NEW.tenant_id,NEW.session_id,NEW.id,'status',jsonb_build_object('status',NEW.status,'error',NEW.error));
    END IF;
    IF TG_OP='UPDATE' THEN
        IF NEW.questions IS DISTINCT FROM OLD.questions THEN
            PERFORM agent_emit(NEW.tenant_id,NEW.session_id,NEW.id,'questions',NEW.questions);
        END IF;
        IF NEW.instructions IS DISTINCT FROM OLD.instructions OR NEW.prompt<>OLD.prompt THEN
            PERFORM agent_emit(NEW.tenant_id,NEW.session_id,NEW.id,'message',jsonb_build_object('count',jsonb_array_length(NEW.instructions)));
        END IF;
        IF NEW.checkpoint IS NOT NULL AND NEW.checkpoint->'context'->'plan' IS DISTINCT FROM OLD.checkpoint->'context'->'plan' THEN
            PERFORM agent_emit(NEW.tenant_id,NEW.session_id,NEW.id,'plan',NEW.checkpoint->'context'->'plan');
        END IF;
        IF NEW.checkpoint IS NOT NULL AND NEW.checkpoint->'context'->'seen' IS DISTINCT FROM OLD.checkpoint->'context'->'seen' THEN
            PERFORM agent_emit(NEW.tenant_id,NEW.session_id,NEW.id,'read',NEW.checkpoint->'context'->'seen');
        END IF;
        IF NEW.status='completed' AND OLD.status<>'completed' THEN
            PERFORM agent_emit(NEW.tenant_id,NEW.session_id,NEW.id,'usage',jsonb_build_object('calls',NEW.result->'calls','compression',NEW.result->'compression_calls'));
            PERFORM agent_emit(NEW.tenant_id,NEW.session_id,NEW.id,'text',jsonb_build_object('summary',NEW.result->'decision'->>'summary'));
        END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER agent_updates AFTER INSERT OR UPDATE OF status,prompt,instructions,questions,checkpoint
ON agent_runs FOR EACH ROW EXECUTE FUNCTION agent_change();
