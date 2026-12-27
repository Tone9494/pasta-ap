CREATE INDEX IF NOT EXISTS idx_tracked_rooms_creator_created_at
ON public.tracked_rooms (created_by_discord_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_tracked_rooms_seed
ON public.tracked_rooms (seed);

CREATE INDEX IF NOT EXISTS idx_tracked_rooms_room_status
ON public.tracked_rooms (room_status);

CREATE INDEX IF NOT EXISTS idx_tracked_rooms_done_id
ON public.tracked_rooms_done (id);

CREATE INDEX IF NOT EXISTS idx_tracked_rooms_done_seed
ON public.tracked_rooms_done (seed);

CREATE INDEX IF NOT EXISTS idx_tracked_rooms_done_room_status
ON public.tracked_rooms_done (room_status);

CREATE INDEX IF NOT EXISTS idx_tracked_rooms_done_done_at
ON public.tracked_rooms_done (done_at DESC);

CREATE INDEX IF NOT EXISTS idx_tracked_rooms_done_creator_done_at
ON public.tracked_rooms_done (created_by_discord_id, done_at DESC);

CREATE INDEX IF NOT EXISTS idx_room_followers_discord_user
ON public.room_followers (discord_user);

CREATE INDEX IF NOT EXISTS idx_fact_datapackages_game_checksum
ON public.fact_datapackages (game, checksum);

CREATE INDEX IF NOT EXISTS idx_fact_datapackage_entries_datapackage_id
ON public.fact_datapackage_entries (datapackage_id);

CREATE INDEX IF NOT EXISTS idx_fact_datapackage_entries_entry_text
ON public.fact_datapackage_entries (entry_kind, entry_text);

CREATE INDEX IF NOT EXISTS idx_room_players_room_id
ON public.room_players (room_id);

CREATE INDEX IF NOT EXISTS idx_room_players_datapackage_id
ON public.room_players (datapackage_id);

CREATE INDEX IF NOT EXISTS idx_room_players_room_activity
ON public.room_players (room_id, last_tracker_activity_at DESC);

CREATE INDEX IF NOT EXISTS idx_room_players_claimed_by_discord_id
ON public.room_players (claimed_by_discord_id);

CREATE INDEX IF NOT EXISTS idx_room_itemlink_members_member
ON public.room_itemlink_members (room_id, member_player_id, group_player_id);

CREATE INDEX IF NOT EXISTS idx_room_options_last_update
ON public.room_options (last_update DESC);

CREATE INDEX IF NOT EXISTS idx_room_options_pending_last_update
ON public.room_options (last_update ASC)
WHERE request_update = TRUE;

CREATE INDEX IF NOT EXISTS idx_room_options_pending_cheesy
ON public.room_options (last_update ASC)
WHERE request_cheesy = TRUE;

CREATE INDEX IF NOT EXISTS idx_room_options_cheesy_schedule
ON public.room_options (last_cheesy_sync_at ASC NULLS FIRST, room_id)
WHERE request_cheesy = FALSE AND cheesy_tracker_id ~ '[^[:space:]]';

CREATE INDEX IF NOT EXISTS idx_room_options_next_auto_refresh
ON public.room_options (next_auto_refresh_at ASC, room_id ASC)
WHERE request_update = FALSE AND next_auto_refresh_at IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_performance_jobs_run_token
ON public.performance_jobs (run_token)
WHERE run_token IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_performance_jobs_queued_room_type
ON public.performance_jobs (room_id, job_type)
WHERE room_id IS NOT NULL AND status = 'queued';

DROP INDEX IF EXISTS public.uq_performance_jobs_active_room_type;

CREATE INDEX IF NOT EXISTS idx_performance_jobs_type_requested
ON public.performance_jobs (job_type, requested_at DESC);

CREATE INDEX IF NOT EXISTS idx_performance_jobs_requested
ON public.performance_jobs (requested_at DESC);

CREATE INDEX IF NOT EXISTS idx_performance_jobs_status_requested
ON public.performance_jobs (status, requested_at ASC);

CREATE INDEX IF NOT EXISTS idx_performance_jobs_room_requested
ON public.performance_jobs (room_id, requested_at DESC)
WHERE room_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_performance_requests_endpoint_started
ON public.performance_requests (endpoint, request_started_at DESC);

CREATE INDEX IF NOT EXISTS idx_performance_requests_started
ON public.performance_requests (request_started_at DESC);

CREATE INDEX IF NOT EXISTS idx_performance_requests_slow_started
ON public.performance_requests (request_started_at DESC)
WHERE is_slow = TRUE;

CREATE INDEX IF NOT EXISTS idx_performance_requests_room_endpoint_started
ON public.performance_requests (room_id, endpoint, request_started_at DESC)
WHERE room_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_shared_room_items_status ON public.room_items (room_id, check_status);
CREATE INDEX IF NOT EXISTS idx_shared_room_items_sphere ON public.room_items (room_id, sphere);
CREATE INDEX IF NOT EXISTS idx_shared_room_items_metadata
    ON public.room_items (room_id, sphere, check_status, progression)
    INCLUDE (finder_player_id, receiver_player_id);
CREATE INDEX IF NOT EXISTS idx_shared_room_items_finder ON public.room_items (room_id, finder_player_id);
CREATE INDEX IF NOT EXISTS idx_shared_room_items_receiver ON public.room_items (room_id, receiver_player_id);
CREATE INDEX IF NOT EXISTS idx_shared_room_items_item ON public.room_items (room_id, item_entry_id);
CREATE INDEX IF NOT EXISTS idx_shared_room_items_location ON public.room_items (room_id, location_entry_id);
CREATE INDEX IF NOT EXISTS idx_room_items_item_entry_id ON public.room_items (item_entry_id);
CREATE INDEX IF NOT EXISTS idx_room_items_location_entry_id ON public.room_items (location_entry_id);
CREATE INDEX IF NOT EXISTS idx_shared_room_items_pending
    ON public.room_items (room_id, location_entry_id, finder_player_id)
    WHERE check_status IS DISTINCT FROM 'Checked';
CREATE INDEX IF NOT EXISTS idx_shared_room_items_missing_progression
    ON public.room_items (room_id, receiver_player_id, sphere)
    WHERE (progression & 1) <> 0 AND check_status IS DISTINCT FROM 'Checked';
