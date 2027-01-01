DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.tracker_hosts'::regclass
          AND contype = 'p'
    ) THEN
        ALTER TABLE public.tracker_hosts
            ADD CONSTRAINT pk_tracker_hosts PRIMARY KEY (hostname);
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_tracker_hosts_hostname') THEN
        ALTER TABLE public.tracker_hosts
            ADD CONSTRAINT ck_tracker_hosts_hostname
            CHECK (hostname = lower(hostname) AND hostname ~ '^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$');
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.discord_users'::regclass
          AND contype = 'p'
    ) THEN
        ALTER TABLE public.discord_users
            ADD CONSTRAINT pk_discord_users PRIMARY KEY (discord_id);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.tracked_rooms'::regclass
          AND contype = 'p'
    ) THEN
        ALTER TABLE public.tracked_rooms
            ADD CONSTRAINT pk_tracked_rooms PRIMARY KEY (id);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.tracked_rooms'::regclass
          AND contype = 'u'
          AND conkey = ARRAY[
              (SELECT attnum FROM pg_attribute WHERE attrelid = 'public.tracked_rooms'::regclass AND attname = 'seed')
          ]::smallint[]
    ) THEN
        ALTER TABLE public.tracked_rooms
            ADD CONSTRAINT uq_tracked_rooms_seed UNIQUE (seed);
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_tracked_rooms_room_status') THEN
        ALTER TABLE public.tracked_rooms
            ADD CONSTRAINT ck_tracked_rooms_room_status
            CHECK (room_status IN ('new', 'generating', 'ready', 'done', 'failed', 'delete', 'stale'));
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_tracked_rooms_creator') THEN
        ALTER TABLE public.tracked_rooms
            ADD CONSTRAINT fk_tracked_rooms_creator
            FOREIGN KEY (created_by_discord_id)
            REFERENCES public.discord_users (discord_id)
            ON DELETE CASCADE;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.room_followers'::regclass
          AND contype = 'p'
    ) THEN
        ALTER TABLE public.room_followers
            ADD CONSTRAINT pk_room_followers PRIMARY KEY (room_id, discord_user);
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_room_followers_room') THEN
        ALTER TABLE public.room_followers
            ADD CONSTRAINT fk_room_followers_room
            FOREIGN KEY (room_id)
            REFERENCES public.tracked_rooms (id)
            ON DELETE CASCADE;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_room_followers_discord_user') THEN
        ALTER TABLE public.room_followers
            ADD CONSTRAINT fk_room_followers_discord_user
            FOREIGN KEY (discord_user)
            REFERENCES public.discord_users (discord_id)
            ON DELETE CASCADE;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.room_options'::regclass
          AND contype = 'p'
    ) THEN
        ALTER TABLE public.room_options
            ADD CONSTRAINT pk_room_options PRIMARY KEY (room_id);
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_room_options_room') THEN
        ALTER TABLE public.room_options
            ADD CONSTRAINT fk_room_options_room
            FOREIGN KEY (room_id)
            REFERENCES public.tracked_rooms (id)
            ON DELETE CASCADE;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_room_options_collected_locations') THEN
        ALTER TABLE public.room_options
            ADD CONSTRAINT ck_room_options_collected_locations
            CHECK (collected_locations >= 0);
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_room_options_auto_refresh_no_change_count') THEN
        ALTER TABLE public.room_options
            ADD CONSTRAINT ck_room_options_auto_refresh_no_change_count
            CHECK (auto_refresh_no_change_count BETWEEN 0 AND 5);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.room_options'::regclass AND conname = 'ck_room_options_in_logic_visibility'
    ) THEN
        ALTER TABLE public.room_options
            ADD CONSTRAINT ck_room_options_in_logic_visibility
            CHECK (in_logic_visibility IN ('disabled', 'highlight_only', 'show_all_in_logic'));
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_room_options_user_summary_mode') THEN
        ALTER TABLE public.room_options
            ADD CONSTRAINT ck_room_options_user_summary_mode
            CHECK (user_summary_mode IN ('standard', 'group_spheres', 'hidden'));
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.room_options'::regclass AND conname = 'ck_room_options_visibility'
    ) THEN
        ALTER TABLE public.room_options
            ADD CONSTRAINT ck_room_options_visibility CHECK (NOT (is_private AND is_link_only));
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.fact_datapackages'::regclass
          AND contype = 'p'
    ) THEN
        ALTER TABLE public.fact_datapackages
            ADD CONSTRAINT pk_fact_datapackages PRIMARY KEY (id);
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'uq_fact_datapackages_game_checksum') THEN
        ALTER TABLE public.fact_datapackages
            ADD CONSTRAINT uq_fact_datapackages_game_checksum UNIQUE (game, checksum);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.fact_datapackage_entries'::regclass
          AND contype = 'p'
    ) THEN
        ALTER TABLE public.fact_datapackage_entries
            ADD CONSTRAINT pk_fact_datapackage_entries PRIMARY KEY (id);
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_fact_datapackage_entries_kind') THEN
        ALTER TABLE public.fact_datapackage_entries
            ADD CONSTRAINT ck_fact_datapackage_entries_kind
            CHECK (entry_kind IN ('item', 'location'));
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_fact_datapackage_entries_datapackage') THEN
        ALTER TABLE public.fact_datapackage_entries
            ADD CONSTRAINT fk_fact_datapackage_entries_datapackage
            FOREIGN KEY (datapackage_id)
            REFERENCES public.fact_datapackages (id)
            ON DELETE CASCADE;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'uq_fact_datapackage_entries_key') THEN
        ALTER TABLE public.fact_datapackage_entries
            ADD CONSTRAINT uq_fact_datapackage_entries_key UNIQUE (datapackage_id, entry_kind, entry_code);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.room_players'::regclass
          AND contype = 'p'
    ) THEN
        ALTER TABLE public.room_players
            ADD CONSTRAINT pk_room_players PRIMARY KEY (id);
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_room_players_room') THEN
        ALTER TABLE public.room_players
            ADD CONSTRAINT fk_room_players_room
            FOREIGN KEY (room_id)
            REFERENCES public.tracked_rooms (id)
            ON DELETE CASCADE;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_room_players_datapackage') THEN
        ALTER TABLE public.room_players
            ADD CONSTRAINT fk_room_players_datapackage
            FOREIGN KEY (datapackage_id)
            REFERENCES public.fact_datapackages (id)
            ON DELETE RESTRICT;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_room_players_claimed_by') THEN
        ALTER TABLE public.room_players
            ADD CONSTRAINT fk_room_players_claimed_by
            FOREIGN KEY (claimed_by_discord_id)
            REFERENCES public.discord_users (discord_id)
            ON DELETE SET NULL;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_room_players_tracker_collected_locations') THEN
        ALTER TABLE public.room_players
            ADD CONSTRAINT ck_room_players_tracker_collected_locations
            CHECK (tracker_collected_locations >= 0);
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'uq_room_players_room_slot_id') THEN
        ALTER TABLE public.room_players
            ADD CONSTRAINT uq_room_players_room_slot_id UNIQUE (room_id, player_slot_id);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.room_players'::regclass AND conname = 'uq_room_players_room_id_id'
    ) THEN
        ALTER TABLE public.room_players
            ADD CONSTRAINT uq_room_players_room_id_id UNIQUE (room_id, id);
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'public.room_itemlink_members'::regclass AND contype = 'p') THEN
        ALTER TABLE public.room_itemlink_members
            ADD CONSTRAINT pk_room_itemlink_members PRIMARY KEY (room_id, group_player_id, member_player_id);
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'public.room_itemlink_members'::regclass AND conname = 'fk_room_itemlink_members_group') THEN
        ALTER TABLE public.room_itemlink_members
            ADD CONSTRAINT fk_room_itemlink_members_group FOREIGN KEY (room_id, group_player_id)
            REFERENCES public.room_players (room_id, id) ON DELETE CASCADE;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'public.room_itemlink_members'::regclass AND conname = 'fk_room_itemlink_members_member') THEN
        ALTER TABLE public.room_itemlink_members
            ADD CONSTRAINT fk_room_itemlink_members_member FOREIGN KEY (room_id, member_player_id)
            REFERENCES public.room_players (room_id, id) ON DELETE CASCADE;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'public.room_itemlink_members'::regclass AND conname = 'ck_room_itemlink_members_distinct_players') THEN
        ALTER TABLE public.room_itemlink_members
            ADD CONSTRAINT ck_room_itemlink_members_distinct_players CHECK (group_player_id <> member_player_id);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.performance_jobs'::regclass
          AND contype = 'p'
    ) THEN
        ALTER TABLE public.performance_jobs
            ADD CONSTRAINT pk_performance_jobs PRIMARY KEY (id);
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_performance_jobs_status') THEN
        ALTER TABLE public.performance_jobs
            ADD CONSTRAINT ck_performance_jobs_status
            CHECK (status IN ('queued', 'running', 'completed', 'failed', 'cancelled'));
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_performance_jobs_counts') THEN
        ALTER TABLE public.performance_jobs
            ADD CONSTRAINT ck_performance_jobs_counts
            CHECK (attempt_count >= 0 AND request_count >= 0);
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_performance_jobs_durations') THEN
        ALTER TABLE public.performance_jobs
            ADD CONSTRAINT ck_performance_jobs_durations
            CHECK (
                (queue_wait_ms IS NULL OR queue_wait_ms >= 0)
                AND (execution_ms IS NULL OR execution_ms >= 0)
                AND (total_ms IS NULL OR total_ms >= 0)
            );
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.performance_requests'::regclass
          AND contype = 'p'
    ) THEN
        ALTER TABLE public.performance_requests
            ADD CONSTRAINT pk_performance_requests PRIMARY KEY (id);
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_performance_requests_values') THEN
        ALTER TABLE public.performance_requests
            ADD CONSTRAINT ck_performance_requests_values
            CHECK (status_code BETWEEN 100 AND 599 AND duration_ms >= 0);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_room_options_view_revision') THEN
        ALTER TABLE public.room_options
            ADD CONSTRAINT ck_room_options_view_revision CHECK (view_revision >= 0);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'public.room_items'::regclass AND conname = 'fk_shared_room_items_finder') THEN
        ALTER TABLE public.room_items ADD CONSTRAINT fk_shared_room_items_finder
            FOREIGN KEY (room_id, finder_player_id) REFERENCES public.room_players (room_id, id) ON DELETE CASCADE;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'public.room_items'::regclass AND conname = 'fk_shared_room_items_receiver') THEN
        ALTER TABLE public.room_items ADD CONSTRAINT fk_shared_room_items_receiver
            FOREIGN KEY (room_id, receiver_player_id) REFERENCES public.room_players (room_id, id) ON DELETE CASCADE;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'public.room_items'::regclass AND conname = 'fk_shared_room_items_item') THEN
        ALTER TABLE public.room_items ADD CONSTRAINT fk_shared_room_items_item
            FOREIGN KEY (item_entry_id) REFERENCES public.fact_datapackage_entries (id) ON DELETE RESTRICT;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'public.room_items'::regclass AND conname = 'fk_shared_room_items_location') THEN
        ALTER TABLE public.room_items ADD CONSTRAINT fk_shared_room_items_location
            FOREIGN KEY (location_entry_id) REFERENCES public.fact_datapackage_entries (id) ON DELETE RESTRICT;
    END IF;

END $$;
