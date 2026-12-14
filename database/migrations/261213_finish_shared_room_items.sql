-- Complete shared storage preparation with all application writers stopped.
-- Requires a verified independent backup and a successful preparation run.
-- Run as the storage owner or a database administrator.
-- Run this DO block alone in a dedicated autocommit connection.
-- Each legacy room is verified and retired in its own transaction.
-- Disconnect after errors, then resume this script; never use CASCADE.
-- Replace tracker_user below if the application uses a different database role.
DO $cutover$
DECLARE
    room RECORD;
    migration_lock INTEGER;
    source_count BIGINT;
    target_count BIGINT;
    marker_count BIGINT;
    different BOOLEAN;
    columns_sql CONSTANT TEXT :=
        'id, sphere, progression, checked_at, check_status, hinted, request_release, '
        'finder_player_id, receiver_player_id, item_entry_id, location_entry_id';
BEGIN
    COMMIT;
    migration_lock := hashtext(current_database() || ':' ||
        (SELECT relnamespace::text FROM pg_class WHERE oid = 'public.tracked_rooms'::regclass));
    IF NOT pg_try_advisory_lock(261213, migration_lock) THEN
        RAISE EXCEPTION 'Another shared room item migration is running.';
    END IF;
    SET lock_timeout = '5s';
    SET synchronous_commit = on;
    IF (SELECT count(*) FROM pg_constraint
        WHERE conrelid = 'public.room_items'::regclass AND contype = 'f' AND convalidated) <> 4 THEN
        RAISE EXCEPTION 'Prepare and validate the shared room_items foreign keys first.';
    END IF;
    IF to_regclass('public.room_items_migration_rooms') IS NOT NULL THEN
        SELECT COALESCE(sum(copied_rows), 0) INTO marker_count FROM public.room_items_migration_rooms;
        IF marker_count <> (SELECT count(*) FROM public.room_items) THEN
            RAISE EXCEPTION 'The preparation row count does not match room_items.';
        END IF;
    ELSIF EXISTS (SELECT 1 FROM pg_class
                  WHERE relnamespace = (SELECT relnamespace FROM pg_class
                                         WHERE oid = 'public.tracked_rooms'::regclass)
                    AND relkind = 'r' AND relname ~ '^room_items_[0-9]+$') THEN
        RAISE EXCEPTION 'Preparation progress is required while legacy room tables remain.';
    END IF;
    CREATE OR REPLACE VIEW public.room_items_view AS
    WITH missing_by_receiver AS NOT MATERIALIZED (
        SELECT room_id, receiver_player_id, MIN(sphere) AS minimum
        FROM public.room_items
        WHERE (progression & 1) <> 0
          AND check_status IS DISTINCT FROM 'Checked'
        GROUP BY room_id, receiver_player_id
    ),
    slot_limits AS (
        SELECT room_id, player_id, MIN(minimum) AS minimum
        FROM (
            SELECT room_id, receiver_player_id AS player_id, minimum
            FROM missing_by_receiver
            UNION ALL
            SELECT links.room_id, links.member_player_id, missing.minimum
            FROM public.room_itemlink_members links
            JOIN missing_by_receiver missing ON missing.receiver_player_id = links.group_player_id
                AND missing.room_id = links.room_id
        ) relevant_progression
        GROUP BY room_id, player_id
    )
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
        (limits.minimum IS NULL OR m.sphere <= limits.minimum) AS in_logic
    FROM public.room_items m
    JOIN public.room_players finder ON finder.id = m.finder_player_id
    JOIN public.room_players receiver ON receiver.id = m.receiver_player_id
    JOIN public.fact_datapackage_entries item_entry ON item_entry.id = m.item_entry_id
    JOIN public.fact_datapackage_entries location_entry ON location_entry.id = m.location_entry_id
    JOIN public.fact_datapackages finder_dp ON finder_dp.id = finder.datapackage_id
    LEFT JOIN slot_limits limits ON limits.player_id = m.finder_player_id AND limits.room_id = m.room_id;

    GRANT SELECT, INSERT, UPDATE, DELETE, REFERENCES
    ON TABLE public.room_items TO tracker_user;
    GRANT SELECT ON TABLE public.room_items_view TO tracker_user;
    GRANT USAGE, SELECT, UPDATE
    ON SEQUENCE public.room_items_id_seq TO tracker_user;
    COMMIT;

    FOR room IN
        SELECT relname, substring(relname FROM '^room_items_([0-9]+)$')::integer AS room_id
        FROM pg_class
        WHERE relnamespace = (SELECT relnamespace FROM pg_class
                              WHERE oid = 'public.tracked_rooms'::regclass)
          AND relkind = 'r' AND relname ~ '^room_items_[0-9]+$'
        ORDER BY room_id
    LOOP
        EXECUTE format('LOCK TABLE ONLY public.%I IN ACCESS EXCLUSIVE MODE', room.relname);
        EXECUTE format('SELECT count(*) FROM ONLY public.%I', room.relname) INTO source_count;
        SELECT count(*) INTO target_count FROM public.room_items WHERE room_id = room.room_id;
        SELECT copied_rows INTO marker_count FROM public.room_items_migration_rooms WHERE room_id = room.room_id;
        IF marker_count IS NULL OR source_count <> marker_count OR target_count <> marker_count THEN
            RAISE EXCEPTION 'Room % does not match its preparation count.', room.room_id;
        END IF;
        EXECUTE format(
            'SELECT EXISTS ((SELECT %1$s FROM ONLY public.%2$I EXCEPT ALL '
            'SELECT %1$s FROM public.room_items WHERE room_id = $1) UNION ALL '
            '(SELECT %1$s FROM public.room_items WHERE room_id = $1 EXCEPT ALL '
            'SELECT %1$s FROM ONLY public.%2$I))', columns_sql, room.relname)
            INTO different USING room.room_id;
        IF different THEN
            RAISE EXCEPTION 'Room % payload differs; its legacy table is preserved.', room.room_id;
        END IF;
        EXECUTE format('DROP VIEW IF EXISTS public.%I', 'room_items_view_' || room.room_id);
        EXECUTE format('DROP TABLE public.%I', room.relname);
        COMMIT;
        RAISE NOTICE 'Retired legacy room %.', room.room_id;
    END LOOP;
    DROP TABLE IF EXISTS public.room_items_migration_rooms;
    ANALYZE public.room_items;
    COMMIT;
    PERFORM pg_advisory_unlock(261213, migration_lock);
    RAISE NOTICE 'Shared room storage is ready. Start the matching frontend and backend together.';
END $cutover$;
