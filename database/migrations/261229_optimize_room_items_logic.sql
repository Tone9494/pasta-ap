-- Stop the backend, including its generator, until the updated worker is deployed.
BEGIN;

-- Existing rows retain their current Open visibility. Repeated runs preserve admin choices.
ALTER TABLE public.room_options
    ADD COLUMN IF NOT EXISTS in_logic_visibility VARCHAR(32) NOT NULL DEFAULT 'disabled';
ALTER TABLE public.room_options
    ALTER COLUMN in_logic_visibility SET DEFAULT 'show_all_in_logic';

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.room_options'::regclass AND conname = 'ck_room_options_in_logic_visibility'
    ) THEN
        ALTER TABLE public.room_options
            ADD CONSTRAINT ck_room_options_in_logic_visibility
            CHECK (in_logic_visibility IN ('disabled', 'highlight_only', 'show_all_in_logic'));
    END IF;
END $$;

ALTER TABLE public.room_players ADD COLUMN IF NOT EXISTS in_logic_sphere INTEGER,
    ADD COLUMN IF NOT EXISTS in_logic_blocker_item_id BIGINT;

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

DO $$
DECLARE
    target_room INTEGER;
    writer NAME;
BEGIN
    FOR target_room IN SELECT DISTINCT room_id FROM public.room_players LOOP
        PERFORM public.refresh_room_logic(target_room);
    END LOOP;

    FOR writer IN
        SELECT DISTINCT r.rolname
        FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) acl
        JOIN pg_roles r ON r.oid = acl.grantee
        WHERE c.oid = 'public.room_players'::regclass AND acl.privilege_type = 'UPDATE'
    LOOP
        EXECUTE format('GRANT EXECUTE ON FUNCTION public.refresh_room_logic(integer, bigint[]) TO %I', writer);
        EXECUTE format('GRANT EXECUTE ON FUNCTION public.refresh_room_logic(integer, bigint[], bigint[]) TO %I', writer);
    END LOOP;
END $$;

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

-- Keep the existing view owner and application readers able to use the shared calculation.
DO $$
DECLARE
    reader NAME;
BEGIN
    FOR reader IN
        SELECT rolname FROM pg_roles
        WHERE oid = (SELECT relowner FROM pg_class WHERE oid = 'public.room_items_view'::regclass)
           OR oid IN (
               SELECT acl.grantee
               FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) acl
               WHERE c.oid = 'public.room_items'::regclass AND acl.privilege_type = 'SELECT'
           )
    LOOP
        EXECUTE format('GRANT SELECT ON public.room_items_logic TO %I', reader);
    END LOOP;
END $$;

COMMIT;
