BEGIN;

ALTER TABLE public.room_options
    ADD COLUMN IF NOT EXISTS last_cheesy_sync_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS cheesy_retry_after TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_room_options_cheesy_schedule
ON public.room_options (last_cheesy_sync_at ASC NULLS FIRST, room_id)
WHERE request_cheesy = FALSE AND cheesy_tracker_id ~ '[^[:space:]]';

COMMIT;
