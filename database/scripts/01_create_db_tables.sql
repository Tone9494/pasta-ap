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
    in_logic_visibility VARCHAR(32) NOT NULL DEFAULT 'show_all_in_logic',
    safe_password BOOLEAN NOT NULL DEFAULT FALSE,
    safe_only_for_creator BOOLEAN NOT NULL DEFAULT FALSE,
    only_admins_can_release BOOLEAN NOT NULL DEFAULT FALSE,
    admin_password VARCHAR(64),
    room_password VARCHAR(64),
    release_requested_by_discord_id VARCHAR(64),
    room_port INTEGER,
    tracker_uid TEXT NOT NULL,
    cheesy_tracker_id TEXT,
    last_cheesy_sync_at TIMESTAMPTZ,
    cheesy_retry_after TIMESTAMPTZ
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
    in_logic_sphere INTEGER,
    in_logic_blocker_item_id BIGINT,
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

CREATE TABLE IF NOT EXISTS public.room_items (
    room_id INTEGER NOT NULL,
    id BIGINT GENERATED BY DEFAULT AS IDENTITY,
    sphere INTEGER NOT NULL,
    progression INTEGER NOT NULL,
    checked_at TIMESTAMPTZ,
    check_status TEXT DEFAULT 'Open',
    hinted BOOLEAN NOT NULL DEFAULT FALSE,
    request_release BOOLEAN NOT NULL DEFAULT FALSE,
    finder_player_id BIGINT NOT NULL,
    receiver_player_id BIGINT NOT NULL,
    item_entry_id BIGINT NOT NULL,
    location_entry_id BIGINT NOT NULL,
    CONSTRAINT pk_shared_room_items PRIMARY KEY (room_id, id)
);

CREATE OR REPLACE VIEW public.room_items_logic AS
SELECT m.room_id, m.id, m.sphere, m.progression, m.finder_player_id, m.receiver_player_id,
       m.item_entry_id, m.location_entry_id, m.checked_at, m.check_status,
       (finder.in_logic_sphere IS NULL OR m.sphere <= finder.in_logic_sphere) AS in_logic
FROM public.room_items m
LEFT JOIN public.room_players finder ON finder.room_id = m.room_id AND finder.id = m.finder_player_id;

CREATE OR REPLACE VIEW public.room_items_view AS
SELECT
    m.room_id,
    m.id,
    m.sphere,
    m.progression,
    m.finder_player_id,
    m.receiver_player_id,
    finder.player_slotname AS finder,
    receiver.player_slotname AS receiver,
    finder.slot_alias AS finder_slot_alias,
    receiver.slot_alias AS receiver_slot_alias,
    (
        CASE
            WHEN TRIM(COALESCE(item_entry.entry_text, '')) = ''
            THEN 'Unknown Item (ID:' || item_entry.entry_code::TEXT || ')'
            ELSE item_entry.entry_text
        END
    )::VARCHAR(512) AS item,
    (
        CASE
            WHEN TRIM(COALESCE(location_entry.entry_text, '')) = ''
            THEN 'Unknown Location (ID:' || location_entry.entry_code::TEXT || ')'
            ELSE location_entry.entry_text
        END
    )::VARCHAR(512) AS location,
    location_entry.entry_code AS location_entry_code,
    finder_dp.game AS game,
    m.checked_at,
    m.check_status,
    m.in_logic
FROM public.room_items_logic m
JOIN public.room_players finder ON finder.id = m.finder_player_id
JOIN public.room_players receiver ON receiver.id = m.receiver_player_id
JOIN public.fact_datapackage_entries item_entry ON item_entry.id = m.item_entry_id
JOIN public.fact_datapackage_entries location_entry ON location_entry.id = m.location_entry_id
JOIN public.fact_datapackages finder_dp ON finder_dp.id = finder.datapackage_id;

CREATE OR REPLACE FUNCTION public.refresh_room_logic(
    p_room_id INTEGER, p_receiver_ids BIGINT[], p_item_ids BIGINT[]
) RETURNS VOID
LANGUAGE SQL AS $$
    -- Each changed receipt can affect the receiver and all members of its group.
    WITH receipts AS MATERIALIZED (
        SELECT * FROM unnest(p_receiver_ids, p_item_ids) AS r(player_id, item_id)
    ),
    candidates AS (
        SELECT player_id, item_id FROM receipts
        UNION ALL
        SELECT l.member_player_id, r.item_id
        FROM receipts r
        JOIN public.room_itemlink_members l
          ON l.room_id = p_room_id AND l.group_player_id = r.player_id
    ),
    affected AS (
        SELECT id AS player_id FROM public.room_players
        WHERE room_id = p_room_id AND p_receiver_ids IS NULL
        UNION
        -- Receipts can only advance a limit if its stored blocker was received.
        SELECT c.player_id
        FROM candidates c
        JOIN public.room_players p ON p.room_id = p_room_id AND p.id = c.player_id
        WHERE p_item_ids IS NULL OR p.in_logic_blocker_item_id = c.item_id
    ),
    limits AS MATERIALIZED (
        SELECT a.player_id, blocker.boundary, blocker.item_entry_id
        FROM affected a
        LEFT JOIN LATERAL (
            SELECT boundary, item_entry_id
            FROM (
                -- Each checked copy covers one progression occurrence, earliest first.
                SELECT i.item_entry_id,
                       (array_agg(i.sphere ORDER BY i.sphere) FILTER (WHERE (i.progression & 1) <> 0))
                       [1 + count(*) FILTER (WHERE i.check_status = 'Checked')] AS boundary
                FROM (
                    SELECT a.player_id AS receiver_id
                    UNION ALL
                    SELECT group_player_id FROM public.room_itemlink_members
                    WHERE room_id = p_room_id AND member_player_id = a.player_id
                ) sources
                JOIN public.room_items i
                  ON i.room_id = p_room_id AND i.receiver_player_id = sources.receiver_id
                WHERE (i.progression & 1) <> 0 OR i.check_status = 'Checked'
                GROUP BY i.item_entry_id
            ) items
            WHERE boundary IS NOT NULL
            ORDER BY boundary, item_entry_id
            LIMIT 1
        ) blocker ON TRUE
    )
    UPDATE public.room_players p
    SET in_logic_sphere = limits.boundary, in_logic_blocker_item_id = limits.item_entry_id
    FROM limits
    WHERE p.room_id = p_room_id AND p.id = limits.player_id
      AND (p.in_logic_sphere, p.in_logic_blocker_item_id)
          IS DISTINCT FROM (limits.boundary, limits.item_entry_id);
$$;

-- Initialization and corrections always recalculate the requested slots.
CREATE OR REPLACE FUNCTION public.refresh_room_logic(
    p_room_id INTEGER, p_receiver_ids BIGINT[] DEFAULT NULL
) RETURNS VOID
LANGUAGE SQL AS $$
    SELECT public.refresh_room_logic(p_room_id, p_receiver_ids, NULL::BIGINT[]);
$$;
