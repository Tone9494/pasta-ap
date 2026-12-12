-- Run once as a database administrator with frontend and backend writers stopped.
-- Requires room_itemlink_members with group_slot_id and member_slot_id.
-- Deploy the matching backend and reinstall any availability test function.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '120s';

LOCK TABLE public.room_players, public.room_itemlink_members IN ACCESS EXCLUSIVE MODE;

ALTER TABLE public.room_itemlink_members
    DROP CONSTRAINT IF EXISTS pk_room_itemlink_members,
    DROP CONSTRAINT IF EXISTS room_itemlink_members_pkey,
    DROP CONSTRAINT IF EXISTS fk_room_itemlink_members_group,
    DROP CONSTRAINT IF EXISTS fk_room_itemlink_members_member,
    DROP CONSTRAINT IF EXISTS ck_room_itemlink_members_distinct_slots;
DROP INDEX IF EXISTS public.idx_room_itemlink_members_member;

ALTER TABLE public.room_itemlink_members
    ADD COLUMN group_player_id BIGINT,
    ADD COLUMN member_player_id BIGINT;

UPDATE public.room_itemlink_members membership
SET group_player_id = linked_group.id,
    member_player_id = member.id
FROM public.room_players linked_group, public.room_players member
WHERE linked_group.room_id = membership.room_id
  AND linked_group.player_slot_id = membership.group_slot_id
  AND member.room_id = membership.room_id
  AND member.player_slot_id = membership.member_slot_id
  AND linked_group.is_claimable = FALSE
  AND member.is_claimable = TRUE
  AND linked_group.game = member.game;

-- Missing or invalid mappings remain NULL and abort the entire transaction.
ALTER TABLE public.room_itemlink_members
    ALTER COLUMN group_player_id SET NOT NULL,
    ALTER COLUMN member_player_id SET NOT NULL;

ALTER TABLE public.room_itemlink_members
    DROP COLUMN group_slot_id,
    DROP COLUMN member_slot_id;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.room_players'::regclass
          AND conname = 'uq_room_players_room_id_id'
    ) THEN
        ALTER TABLE public.room_players
            ADD CONSTRAINT uq_room_players_room_id_id UNIQUE (room_id, id);
    END IF;
END $$;

ALTER TABLE public.room_itemlink_members
    ADD CONSTRAINT pk_room_itemlink_members PRIMARY KEY (room_id, group_player_id, member_player_id),
    ADD CONSTRAINT fk_room_itemlink_members_group FOREIGN KEY (room_id, group_player_id)
        REFERENCES public.room_players (room_id, id) ON DELETE CASCADE,
    ADD CONSTRAINT fk_room_itemlink_members_member FOREIGN KEY (room_id, member_player_id)
        REFERENCES public.room_players (room_id, id) ON DELETE CASCADE,
    ADD CONSTRAINT ck_room_itemlink_members_distinct_players CHECK (group_player_id <> member_player_id);

CREATE INDEX idx_room_itemlink_members_member
ON public.room_itemlink_members (room_id, member_player_id, group_player_id);

COMMIT;
