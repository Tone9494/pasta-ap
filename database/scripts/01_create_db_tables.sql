CREATE TABLE IF NOT EXISTS public.tracker_hosts (
    hostname VARCHAR(253) NOT NULL
);

CREATE TABLE IF NOT EXISTS public.discord_users (
    discord_id VARCHAR(64) NOT NULL,
    global_name VARCHAR(255),
    username VARCHAR(255) NOT NULL,
    can_create_room BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE IF NOT EXISTS public.tracked_rooms (
    id BIGSERIAL NOT NULL,
    seed VARCHAR(512) NOT NULL,
    room_status VARCHAR(32) NOT NULL DEFAULT 'new',
    generation_error VARCHAR(512),
    room_name VARCHAR(64),
    tracker_link VARCHAR(512) NOT NULL,
    created_by_discord_id VARCHAR(64) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS public.tracked_rooms_done (
    id BIGINT NOT NULL,
    seed VARCHAR(512) NOT NULL,
    room_status VARCHAR(32) NOT NULL DEFAULT 'done',
    generation_error VARCHAR(512),
    room_name VARCHAR(64),
    tracker_link VARCHAR(512) NOT NULL,
    created_by_discord_id VARCHAR(64) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    done_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    total_checks BIGINT DEFAULT NULL
);

CREATE TABLE IF NOT EXISTS public.website_options (
    superuser VARCHAR(64),
    maintenance BOOLEAN NOT NULL DEFAULT FALSE,
    maintenance_finish_time TIMESTAMPTZ,
    maintenance_reason TEXT
);

CREATE TABLE IF NOT EXISTS public.room_followers (
    room_id INTEGER NOT NULL,
    discord_user VARCHAR(64) NOT NULL,
    is_admin BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE IF NOT EXISTS public.room_options (
    room_id INTEGER NOT NULL,
    view_revision BIGINT NOT NULL DEFAULT 0,
    last_update TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    next_auto_refresh_at TIMESTAMPTZ,
    auto_refresh_no_change_count INTEGER NOT NULL DEFAULT 0,
    request_update BOOLEAN NOT NULL DEFAULT FALSE,
    request_cheesy BOOLEAN NOT NULL DEFAULT FALSE,
    collected_locations INTEGER NOT NULL DEFAULT 0,
    minimal_sphere_shown INTEGER DEFAULT 1,
    show_column_progression BOOLEAN NOT NULL DEFAULT FALSE,
    show_column_receiver BOOLEAN NOT NULL DEFAULT FALSE,
    show_column_item BOOLEAN NOT NULL DEFAULT FALSE,
    is_private BOOLEAN NOT NULL DEFAULT FALSE,
    is_link_only BOOLEAN NOT NULL DEFAULT FALSE,
    user_summary_mode VARCHAR(32) NOT NULL DEFAULT 'standard',
    safe_password BOOLEAN NOT NULL DEFAULT FALSE,
    safe_only_for_creator BOOLEAN NOT NULL DEFAULT FALSE,
    only_admins_can_release BOOLEAN NOT NULL DEFAULT FALSE,
    admin_password VARCHAR(64),
    room_password VARCHAR(64),
    release_requested_by_discord_id VARCHAR(64),
    room_port INTEGER,
    tracker_uid TEXT NOT NULL,
    cheesy_tracker_id TEXT
);

CREATE TABLE IF NOT EXISTS public.fact_datapackages (
    id BIGSERIAL NOT NULL,
    game VARCHAR(255) NOT NULL,
    checksum VARCHAR(128) NOT NULL
);

CREATE TABLE IF NOT EXISTS public.fact_datapackage_entries (
    id BIGSERIAL NOT NULL,
    datapackage_id INTEGER NOT NULL,
    entry_kind VARCHAR(16) NOT NULL,
    entry_code BIGINT NOT NULL,
    entry_text VARCHAR(512) NOT NULL
);

CREATE TABLE IF NOT EXISTS public.room_players (
    id BIGSERIAL NOT NULL,
    room_id INTEGER NOT NULL,
    player_slot_id INTEGER NOT NULL,
    player_slotname VARCHAR(255) NOT NULL,
    slot_alias VARCHAR(255),
    game VARCHAR(255) NOT NULL,
    datapackage_id INTEGER NOT NULL,
    is_claimable BOOLEAN NOT NULL DEFAULT TRUE,
    claimed_by_discord_id VARCHAR(64),
    last_tracker_activity_at TIMESTAMPTZ,
    tracker_collected_locations INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS public.room_itemlink_members (
    room_id INTEGER NOT NULL,
    group_player_id BIGINT NOT NULL,
    member_player_id BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS public.performance_jobs (
    id BIGSERIAL NOT NULL,
    room_id BIGINT,
    job_type VARCHAR(32) NOT NULL,
    trigger_source VARCHAR(32) NOT NULL DEFAULT 'backend',
    status VARCHAR(16) NOT NULL DEFAULT 'queued',
    requested_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_requested_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    queue_wait_ms BIGINT,
    execution_ms BIGINT,
    total_ms BIGINT,
    worker_id VARCHAR(128),
    run_token UUID,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    request_count INTEGER NOT NULL DEFAULT 1,
    phase_timings JSONB NOT NULL DEFAULT '{}'::JSONB,
    error_type VARCHAR(128)
);

CREATE TABLE IF NOT EXISTS public.performance_requests (
    id BIGSERIAL NOT NULL,
    request_started_at TIMESTAMPTZ NOT NULL,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    endpoint VARCHAR(128) NOT NULL,
    method VARCHAR(8) NOT NULL,
    status_code INTEGER NOT NULL,
    duration_ms BIGINT NOT NULL,
    is_slow BOOLEAN NOT NULL DEFAULT FALSE,
    is_sampled BOOLEAN NOT NULL DEFAULT FALSE,
    worker_id VARCHAR(128),
    room_id BIGINT,
    phase_timings JSONB,
    db_query_count INTEGER,
    db_time_ms BIGINT,
    db_max_query_ms BIGINT,
    workload_metrics JSONB
);

CREATE OR REPLACE VIEW public.room_latest_player_activity AS
SELECT
    room_id,
    MAX(last_tracker_activity_at) AS latest_tracker_activity_at
FROM public.room_players
GROUP BY room_id;
