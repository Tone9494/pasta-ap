-- Run as a database administrator with frontend and backend stopped.
-- Requires the global player-ID ItemLink schema and complete memberships.
-- Recreates room views and preserves owners, options and table-level privileges.
-- Enable autocommit and run this entire DO block without an outer transaction.
-- If a previous attempt failed, run ROLLBACK separately before this script.
-- Each room commits separately, releasing its locks before the next room.
-- A failure rolls back only the current room; completed rooms remain migrated.
-- The script can be rerun after resolving the failure.
-- Deploy the matching generator before restarting the application.
DO $migration$
DECLARE
    target_room_id BIGINT;
    table_name TEXT;
    view_name TEXT;
    view_owner OID;
    view_acl ACLITEM[];
    view_options TEXT[];
    permission RECORD;
    grantee_sql TEXT;
BEGIN
    FOR target_room_id IN
        SELECT id FROM public.tracked_rooms
        WHERE to_regclass(format('public.room_items_view_%s', id)) IS NOT NULL
        ORDER BY id
    LOOP
        PERFORM set_config('lock_timeout', '5s', true);
        table_name := 'room_items_' || target_room_id;
        view_name := 'room_items_view_' || target_room_id;

        SELECT relowner, COALESCE(relacl, acldefault('r', relowner)), reloptions
        INTO view_owner, view_acl, view_options
        FROM pg_class WHERE oid = format('public.%I', view_name)::regclass;

        EXECUTE format(
            'CREATE INDEX IF NOT EXISTS %I ON public.%I (receiver_player_id, sphere)
             WHERE (progression & 1) <> 0 AND check_status IS DISTINCT FROM ''Checked''',
            'idx_room_items_' || target_room_id || '_missing_progression', table_name
        );

        EXECUTE format('DROP VIEW public.%I', view_name);
        EXECUTE format($view$
            CREATE VIEW public.%2$I AS
            WITH missing_by_receiver AS (
                SELECT receiver_player_id, MIN(sphere) AS minimum
                FROM public.%1$I
                WHERE (progression & 1) <> 0
                  AND check_status IS DISTINCT FROM 'Checked'
                GROUP BY receiver_player_id
            ),
            slot_limits AS (
                SELECT player_id, MIN(minimum) AS minimum
                FROM (
                    SELECT receiver_player_id AS player_id, minimum
                    FROM missing_by_receiver
                    UNION ALL
                    SELECT links.member_player_id, missing.minimum
                    FROM public.room_itemlink_members links
                    JOIN missing_by_receiver missing ON missing.receiver_player_id = links.group_player_id
                    WHERE links.room_id = %3$s
                ) relevant_progression
                GROUP BY player_id
            )
            SELECT m.id,
                   m.sphere,
                   m.progression,
                   m.finder_player_id,
                   m.receiver_player_id,
                   finder.player_slotname AS finder,
                   receiver.player_slotname AS receiver,
                   finder.slot_alias AS finder_slot_alias,
                   receiver.slot_alias AS receiver_slot_alias,
                   (CASE
                       WHEN TRIM(COALESCE(item_entry.entry_text, '')) = ''
                           THEN 'Unknown Item (ID:' || item_entry.entry_code::TEXT || ')'
                       ELSE item_entry.entry_text
                   END)::VARCHAR(512) AS item,
                   (CASE
                       WHEN TRIM(COALESCE(location_entry.entry_text, '')) = ''
                           THEN 'Unknown Location (ID:' || location_entry.entry_code::TEXT || ')'
                       ELSE location_entry.entry_text
                   END)::VARCHAR(512) AS location,
                   location_entry.entry_code AS location_entry_code,
                   finder_dp.game AS game,
                   m.checked_at,
                   m.check_status,
                   (limits.minimum IS NULL OR m.sphere <= limits.minimum) AS in_logic
            FROM public.%1$I m
            JOIN public.room_players finder ON finder.id = m.finder_player_id
            JOIN public.room_players receiver ON receiver.id = m.receiver_player_id
            JOIN public.fact_datapackage_entries item_entry ON item_entry.id = m.item_entry_id
            JOIN public.fact_datapackage_entries location_entry ON location_entry.id = m.location_entry_id
            JOIN public.fact_datapackages finder_dp ON finder_dp.id = finder.datapackage_id
            LEFT JOIN slot_limits limits ON limits.player_id = m.finder_player_id
        $view$, table_name, view_name, target_room_id);

        -- Remove privileges inherited from the administrator's defaults.
        FOR permission IN
            SELECT DISTINCT privileges.grantee
            FROM pg_class relation
            CROSS JOIN LATERAL aclexplode(COALESCE(relation.relacl, acldefault('r', relation.relowner))) privileges
            WHERE relation.oid = format('public.%I', view_name)::regclass
        LOOP
            grantee_sql := CASE WHEN permission.grantee = 0 THEN 'PUBLIC'
                                ELSE format('%I', pg_get_userbyid(permission.grantee)) END;
            EXECUTE format('REVOKE ALL ON TABLE public.%I FROM %s', view_name, grantee_sql);
        END LOOP;

        EXECUTE format('ALTER VIEW public.%I OWNER TO %I', view_name, pg_get_userbyid(view_owner));
        IF view_options IS NOT NULL THEN
            EXECUTE format('ALTER VIEW public.%I SET (%s)', view_name, array_to_string(view_options, ', '));
        END IF;
        FOR permission IN SELECT * FROM aclexplode(view_acl)
        LOOP
            grantee_sql := CASE WHEN permission.grantee = 0 THEN 'PUBLIC'
                                ELSE format('%I', pg_get_userbyid(permission.grantee)) END;
            EXECUTE format('GRANT %s ON TABLE public.%I TO %s%s',
                permission.privilege_type, view_name, grantee_sql,
                CASE WHEN permission.is_grantable THEN ' WITH GRANT OPTION' ELSE '' END);
        END LOOP;

        EXECUTE format('ANALYZE public.%I', table_name);
        COMMIT;
        RAISE NOTICE 'Updated % and its missing progression index.', view_name;
    END LOOP;
END $migration$;
