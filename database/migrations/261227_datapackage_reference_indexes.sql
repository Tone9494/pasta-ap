-- Run each statement separately with autocommit enabled.

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_room_players_datapackage_id
ON public.room_players (datapackage_id);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_room_items_item_entry_id
ON public.room_items (item_entry_id);

CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_room_items_location_entry_id
ON public.room_items (location_entry_id);
