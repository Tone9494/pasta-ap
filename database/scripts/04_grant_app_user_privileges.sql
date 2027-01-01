-- Run as admin user (e.g. postgres), replace tracker_user if needed.

GRANT USAGE ON SCHEMA public TO tracker_user;
GRANT CREATE ON SCHEMA public TO tracker_user;

GRANT EXECUTE ON FUNCTION public.refresh_room_logic(integer, bigint[]) TO tracker_user;
GRANT EXECUTE ON FUNCTION public.refresh_room_logic(integer, bigint[], bigint[]) TO tracker_user;

GRANT SELECT, INSERT, UPDATE, DELETE, REFERENCES
ON TABLE public.discord_users, public.tracked_rooms, public.tracked_rooms_done, public.website_options, public.room_followers, public.room_options, public.fact_datapackages, public.fact_datapackage_entries, public.room_players, public.room_items, public.room_itemlink_members, public.performance_jobs, public.performance_requests
TO tracker_user;

GRANT SELECT
ON TABLE public.room_latest_player_activity, public.room_items_logic, public.room_items_view, public.tracker_hosts
TO tracker_user;

GRANT USAGE, SELECT, UPDATE
ON SEQUENCE public.tracked_rooms_id_seq, public.fact_datapackages_id_seq, public.fact_datapackage_entries_id_seq, public.room_players_id_seq, public.room_items_id_seq, public.performance_jobs_id_seq, public.performance_requests_id_seq
TO tracker_user;
