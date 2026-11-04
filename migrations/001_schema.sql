-- Every tenant-owned table carries tenant_id, a composite FK back to recordings,
-- and a forced RLS policy. tests/test_tenant_isolation.py fails if a new table
-- with a tenant_id column is added without one.
-- Runs as the owner role. The runtime role luron_app has no BYPASSRLS.

CREATE FUNCTION current_tenant() RETURNS text
    LANGUAGE sql STABLE
    AS $$ SELECT NULLIF(current_setting('app.tenant_id', true), '') $$;

CREATE TABLE tenants (
    id           text PRIMARY KEY,
    name         text NOT NULL,
    crm_base_url text,             -- NULL: this tenant has no CRM configured
    timezone     text NOT NULL DEFAULT 'Europe/Istanbul'  -- "tomorrow at 10" means 10 where the caller is
);

CREATE TYPE recording_status AS ENUM (
    'queued',       -- waiting for a worker
    'processing',   -- leased by a worker
    'retrying',     -- a step failed, waiting for next_attempt_at
    'waiting_turn', -- ready to book, an earlier call of the tenant must go first
    'done',
    'failed'        -- retries exhausted; `reprocess` resumes from current_step
);

CREATE TABLE recordings (
    tenant_id       text NOT NULL REFERENCES tenants(id),
    id              text NOT NULL,
    file_path       text NOT NULL,
    audio_sha256    text,
    language        text NOT NULL,
    channel         text,
    recorded_at     timestamptz NOT NULL,
    status          recording_status NOT NULL DEFAULT 'queued',
    current_step    text NOT NULL DEFAULT 'validate',
    last_error      text,
    duplicate_of    text,
    next_attempt_at timestamptz NOT NULL DEFAULT now(),
    lease_token     uuid,
    lease_owner     text,
    lease_expires   timestamptz,
    updated_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id),
    FOREIGN KEY (tenant_id, duplicate_of) REFERENCES recordings(tenant_id, id)
);
CREATE INDEX recordings_claimable ON recordings (recorded_at)
    WHERE status IN ('queued', 'retrying', 'waiting_turn', 'processing');

-- One row per pipeline step: what has already succeeded is never repeated.
CREATE TABLE recording_steps (
    tenant_id    text NOT NULL,
    recording_id text NOT NULL,
    step         text NOT NULL,
    status       text NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending', 'succeeded', 'failed', 'skipped')),
    attempts     int  NOT NULL DEFAULT 0,
    last_error   text,
    updated_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, recording_id, step),
    FOREIGN KEY (tenant_id, recording_id) REFERENCES recordings(tenant_id, id)
);

-- Append-only history, so "what happened to this call" stays answerable.
CREATE TABLE recording_events (
    id           bigserial PRIMARY KEY,
    tenant_id    text NOT NULL,
    recording_id text NOT NULL,
    step         text,
    event        text NOT NULL,
    detail       text,
    worker       text,
    at           timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (tenant_id, recording_id) REFERENCES recordings(tenant_id, id)
);

CREATE TABLE transcripts (
    tenant_id     text NOT NULL,
    recording_id  text NOT NULL,
    raw_encrypted bytea,          -- Fernet, key derived per tenant; never returned by the CLI
    masked_text   text,           -- the only readable form
    pii_counts    jsonb,          -- {"NAME": 2, "IBAN": 1}: types and counts, never values
    stt_provider  text NOT NULL,
    stt_model     text,
    PRIMARY KEY (tenant_id, recording_id),
    FOREIGN KEY (tenant_id, recording_id) REFERENCES recordings(tenant_id, id)
);

CREATE TABLE meetings (
    tenant_id        text NOT NULL,
    recording_id     text NOT NULL,
    requested_text   text NOT NULL,   -- what the caller asked for, masked
    requested_start  timestamptz,     -- exact time, when one was given
    window_start     timestamptz,     -- earliest acceptable moment
    window_end       timestamptz,     -- latest acceptable moment, NULL: open ended
    status           text NOT NULL DEFAULT 'pending'
                     CHECK (status IN ('pending', 'booked', 'needs_follow_up')),
    follow_up_reason text,
    booked_slot      timestamptz,
    crm_booking_id   text,
    PRIMARY KEY (tenant_id, recording_id),
    FOREIGN KEY (tenant_id, recording_id) REFERENCES recordings(tenant_id, id)
);

-- Write-ahead log of CRM booking attempts. The slot and exact body are committed
-- BEFORE the POST: a retry after a lost response re-sends the same key and body
-- instead of choosing a new slot and booking the caller twice.
CREATE TABLE booking_attempts (
    tenant_id       text NOT NULL,
    recording_id    text NOT NULL,
    slot_start      timestamptz NOT NULL,
    idempotency_key text NOT NULL,
    request_body    jsonb NOT NULL,
    outcome         text NOT NULL DEFAULT 'pending'
                    CHECK (outcome IN ('pending', 'booked', 'slot_taken', 'rejected')),
    PRIMARY KEY (tenant_id, recording_id, slot_start),
    FOREIGN KEY (tenant_id, recording_id) REFERENCES meetings(tenant_id, recording_id)
);
CREATE UNIQUE INDEX one_open_booking_attempt
    ON booking_attempts (tenant_id, recording_id) WHERE outcome = 'pending';

CREATE TABLE complaints (
    tenant_id        text NOT NULL,
    recording_id     text NOT NULL,
    summary          text NOT NULL,   -- built from the masked transcript
    idempotency_key  text NOT NULL,
    status           text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'sent')),
    crm_complaint_id text,
    PRIMARY KEY (tenant_id, recording_id),
    FOREIGN KEY (tenant_id, recording_id) REFERENCES recordings(tenant_id, id)
);

-- Tenant isolation: fail closed. With app.tenant_id unset, current_tenant() is
-- NULL and no row is visible or writable.
DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['recordings','recording_steps','recording_events',
                             'transcripts','meetings','booking_attempts','complaints']
    LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
        EXECUTE format('CREATE POLICY tenant_isolation ON %I
                        USING (tenant_id = current_tenant())
                        WITH CHECK (tenant_id = current_tenant())', t);
    END LOOP;
END $$;

ALTER TABLE tenants ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenants FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON tenants USING (id = current_tenant());

-- The one deliberate cross-tenant path: workers must find work across tenants.
-- It returns identifiers only, never content. Everything after this runs under
-- the returned tenant's RLS scope.
CREATE FUNCTION claim_job(p_worker text, p_lease_seconds int)
    RETURNS TABLE (job_tenant text, job_recording text, job_token uuid)
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE v_tenant text; v_recording text;
BEGIN
    SELECT c.tenant_id, c.id INTO v_tenant, v_recording
      FROM recordings c
     WHERE (c.status IN ('queued', 'retrying', 'waiting_turn') AND c.next_attempt_at <= now())
        OR (c.status = 'processing' AND c.lease_expires < now())
     ORDER BY c.recorded_at, c.tenant_id, c.id
     FOR UPDATE SKIP LOCKED LIMIT 1;
    IF NOT FOUND THEN
        RETURN;
    END IF;

    RETURN QUERY
    UPDATE recordings r
       SET status = 'processing', lease_token = gen_random_uuid(), lease_owner = p_worker,
           lease_expires = now() + make_interval(secs => p_lease_seconds), updated_at = now()
     WHERE r.tenant_id = v_tenant AND r.id = v_recording
    RETURNING r.tenant_id, r.id, r.lease_token;
END $$;

-- The CRM allows 2 requests/second across all workers, including rejected ones.
CREATE TABLE crm_throttle (
    id              int PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    next_allowed_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO crm_throttle DEFAULT VALUES;

CREATE FUNCTION reserve_crm_slot(p_spacing_ms int) RETURNS double precision
    LANGUAGE sql SECURITY DEFINER SET search_path = public AS $$
    WITH old AS (SELECT GREATEST(next_allowed_at, clock_timestamp()) AS t FROM crm_throttle FOR UPDATE)
    UPDATE crm_throttle
       SET next_allowed_at = (SELECT t FROM old) + make_interval(secs => p_spacing_ms / 1000.0)
    RETURNING EXTRACT(EPOCH FROM (SELECT t FROM old) - clock_timestamp())::double precision
$$;
