-- Run as a database administrator before starting the application.
-- Replace tracker_user with the application role if needed.
BEGIN;

CREATE TABLE IF NOT EXISTS public.room_itemlink_members (
    room_id INTEGER NOT NULL,
    group_slot_id INTEGER NOT NULL,
    member_slot_id INTEGER NOT NULL,
    CONSTRAINT pk_room_itemlink_members PRIMARY KEY (room_id, group_slot_id, member_slot_id),
    CONSTRAINT fk_room_itemlink_members_group FOREIGN KEY (room_id, group_slot_id)
        REFERENCES public.room_players (room_id, player_slot_id) ON DELETE CASCADE,
    CONSTRAINT fk_room_itemlink_members_member FOREIGN KEY (room_id, member_slot_id)
        REFERENCES public.room_players (room_id, player_slot_id) ON DELETE CASCADE,
    CONSTRAINT ck_room_itemlink_members_distinct_slots CHECK (group_slot_id <> member_slot_id)
);

CREATE INDEX IF NOT EXISTS idx_room_itemlink_members_member
ON public.room_itemlink_members (room_id, member_slot_id, group_slot_id);

GRANT SELECT, INSERT, UPDATE, DELETE, REFERENCES
ON TABLE public.room_itemlink_members
TO tracker_user;

COMMIT;
