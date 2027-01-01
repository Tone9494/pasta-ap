from datetime import datetime, timezone

from sqlalchemy import BIGINT, Boolean, CheckConstraint, Column, DateTime, ForeignKey, ForeignKeyConstraint, Identity, Index, Integer, PrimaryKeyConstraint, String, Table, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from database.db import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class TrackerHost(Base):
    __tablename__ = "tracker_hosts"
    __table_args__ = (
        CheckConstraint(
            r"hostname = lower(hostname) AND hostname ~ '^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$'",
            name="ck_tracker_hosts_hostname",
        ),
    )

    hostname: Mapped[str] = mapped_column(String(253), primary_key=True)


class DiscordUser(Base):
    __tablename__ = "discord_users"

    discord_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    global_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    username: Mapped[str] = mapped_column(String(255))
    can_create_room: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class TrackerLink(Base):
    __tablename__ = "tracked_rooms"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    seed: Mapped[str] = mapped_column(String(512), nullable=False, unique=True, index=True)
    tracker_link: Mapped[str] = mapped_column(String(512), nullable=False)
    created_by_discord_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("discord_users.discord_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, index=True)
    room_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    room_status: Mapped[str] = mapped_column(String(32), nullable=False, default="new", index=True)
    generation_error: Mapped[str | None] = mapped_column(String(512), nullable=True)


tracked_rooms_done = Table(
    "tracked_rooms_done",
    Base.metadata,
    Column("id", BIGINT, nullable=False),
    Column("seed", String(512), nullable=False),
    Column("room_status", String(32), nullable=False, server_default="done"),
    Column("generation_error", String(512), nullable=True),
    Column("room_name", String(64), nullable=True),
    Column("tracker_link", String(512), nullable=False),
    Column("created_by_discord_id", String(64), nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=text("NOW()"), nullable=False),
    Column("done_at", DateTime(timezone=True), server_default=text("NOW()"), nullable=False),
    Column("total_checks", BIGINT, nullable=True),
)


website_options = Table(
    "website_options",
    Base.metadata,
    Column("superuser", String(64), nullable=True),
    Column("maintenance", Boolean, nullable=False, server_default=text("FALSE")),
    Column("maintenance_finish_time", DateTime(timezone=True), nullable=True),
    Column("maintenance_reason", Text, nullable=True),
)


class TrackerRoomFollower(Base):
    __tablename__ = "room_followers"

    room_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("tracked_rooms.id", ondelete="CASCADE"),
        primary_key=True,
    )
    discord_user: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("discord_users.discord_id", ondelete="CASCADE"),
        primary_key=True,
    )
    is_admin: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)


class TrackerRoomOptions(Base):
    __tablename__ = "room_options"
    __table_args__ = (
        CheckConstraint("view_revision >= 0", name="ck_room_options_view_revision"),
        CheckConstraint("NOT (is_private AND is_link_only)", name="ck_room_options_visibility"),
        CheckConstraint(
            "in_logic_visibility IN ('disabled', 'highlight_only', 'show_all_in_logic')",
            name="ck_room_options_in_logic_visibility",
        ),
        CheckConstraint(
            "user_summary_mode IN ('standard', 'group_spheres', 'hidden')",
            name="ck_room_options_user_summary_mode",
        ),
        CheckConstraint(
            "auto_refresh_no_change_count BETWEEN 0 AND 5",
            name="ck_room_options_auto_refresh_no_change_count",
        ),
    )

    room_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("tracked_rooms.id", ondelete="CASCADE"),
        primary_key=True,
    )
    tracker_uid: Mapped[str] = mapped_column(Text, nullable=False)
    view_revision: Mapped[int] = mapped_column(BIGINT, nullable=False, default=0, server_default="0")
    minimal_sphere_shown: Mapped[int | None] = mapped_column(Integer, nullable=True, default=1)
    show_column_progression: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    show_column_receiver: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    show_column_item: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_private: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_link_only: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    user_summary_mode: Mapped[str] = mapped_column(
        String(32), nullable=False, default="standard", server_default="standard",
    )
    in_logic_visibility: Mapped[str] = mapped_column(
        String(32), nullable=False, default="show_all_in_logic", server_default="show_all_in_logic",
    )
    room_port: Mapped[int | None] = mapped_column(Integer, nullable=True)
    admin_password: Mapped[str | None] = mapped_column(String(64), nullable=True)
    room_password: Mapped[str | None] = mapped_column(String(64), nullable=True)
    safe_password: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    safe_only_for_creator: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    only_admins_can_release: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    release_requested_by_discord_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_update: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, index=True)
    next_auto_refresh_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    auto_refresh_no_change_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    request_update: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    request_cheesy: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    last_cheesy_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cheesy_retry_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cheesy_tracker_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    collected_locations: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class TrackerFactDatapackage(Base):
    __tablename__ = "fact_datapackages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    game: Mapped[str] = mapped_column(String(255), nullable=False)
    checksum: Mapped[str] = mapped_column(String(128), nullable=False)


class TrackerFactDatapackageEntry(Base):
    __tablename__ = "fact_datapackage_entries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    datapackage_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("fact_datapackages.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    entry_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    entry_code: Mapped[int] = mapped_column(BIGINT, nullable=False)
    entry_text: Mapped[str] = mapped_column(String(512), nullable=False)


class TrackerRoomPlayer(Base):
    __tablename__ = "room_players"
    __table_args__ = (
        UniqueConstraint("room_id", "player_slot_id", name="uq_room_players_room_slot_id"),
        UniqueConstraint("room_id", "id", name="uq_room_players_room_id_id"),
        Index("idx_room_players_datapackage_id", "datapackage_id"),
    )

    id: Mapped[int] = mapped_column(BIGINT, primary_key=True, autoincrement=True)
    room_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("tracked_rooms.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    player_slot_id: Mapped[int] = mapped_column(Integer, nullable=False)
    tracker_collected_locations: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    in_logic_sphere: Mapped[int | None] = mapped_column(Integer, nullable=True)
    in_logic_blocker_item_id: Mapped[int | None] = mapped_column(BIGINT, nullable=True)
    player_slotname: Mapped[str] = mapped_column(String(255), nullable=False)
    slot_alias: Mapped[str | None] = mapped_column(String(255), nullable=True)
    game: Mapped[str] = mapped_column(String(255), nullable=False)
    datapackage_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("fact_datapackages.id", ondelete="RESTRICT"),
        nullable=False,
    )
    is_claimable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    claimed_by_discord_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("discord_users.discord_id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )


class RoomItem(Base):
    __tablename__ = "room_items"
    __table_args__ = (
        PrimaryKeyConstraint("room_id", "id", name="pk_shared_room_items"),
        ForeignKeyConstraint(["room_id", "finder_player_id"], ["room_players.room_id", "room_players.id"],
                             name="fk_shared_room_items_finder", ondelete="CASCADE"),
        ForeignKeyConstraint(["room_id", "receiver_player_id"], ["room_players.room_id", "room_players.id"],
                             name="fk_shared_room_items_receiver", ondelete="CASCADE"),
        ForeignKeyConstraint(["item_entry_id"], ["fact_datapackage_entries.id"],
                             name="fk_shared_room_items_item", ondelete="RESTRICT"),
        ForeignKeyConstraint(["location_entry_id"], ["fact_datapackage_entries.id"],
                             name="fk_shared_room_items_location", ondelete="RESTRICT"),
        Index("idx_shared_room_items_status", "room_id", "check_status"),
        Index("idx_shared_room_items_sphere", "room_id", "sphere"),
        Index("idx_shared_room_items_metadata", "room_id", "sphere", "check_status", "progression",
              postgresql_include=["finder_player_id", "receiver_player_id"]),
        Index("idx_shared_room_items_finder", "room_id", "finder_player_id"),
        Index("idx_shared_room_items_receiver", "room_id", "receiver_player_id"),
        Index("idx_shared_room_items_item", "room_id", "item_entry_id"),
        Index("idx_shared_room_items_location", "room_id", "location_entry_id"),
        Index("idx_room_items_item_entry_id", "item_entry_id"),
        Index("idx_room_items_location_entry_id", "location_entry_id"),
        Index("idx_shared_room_items_pending", "room_id", "location_entry_id", "finder_player_id",
              postgresql_where=text("check_status IS DISTINCT FROM 'Checked'")),
        Index("idx_shared_room_items_missing_progression", "room_id", "receiver_player_id", "sphere",
              postgresql_where=text("(progression & 1) <> 0 AND check_status IS DISTINCT FROM 'Checked'")),
    )

    room_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    id: Mapped[int] = mapped_column(BIGINT, Identity(), primary_key=True)
    sphere: Mapped[int] = mapped_column(Integer, nullable=False)
    progression: Mapped[int] = mapped_column(Integer, nullable=False)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    check_status: Mapped[str | None] = mapped_column(Text, nullable=True, server_default="Open")
    hinted: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    request_release: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    finder_player_id: Mapped[int] = mapped_column(BIGINT, nullable=False)
    receiver_player_id: Mapped[int] = mapped_column(BIGINT, nullable=False)
    item_entry_id: Mapped[int] = mapped_column(BIGINT, nullable=False)
    location_entry_id: Mapped[int] = mapped_column(BIGINT, nullable=False)


class TrackerRoomItemlinkMember(Base):
    __tablename__ = "room_itemlink_members"
    __table_args__ = (
        ForeignKeyConstraint(
            ["room_id", "group_player_id"], ["room_players.room_id", "room_players.id"],
            name="fk_room_itemlink_members_group", ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["room_id", "member_player_id"], ["room_players.room_id", "room_players.id"],
            name="fk_room_itemlink_members_member", ondelete="CASCADE",
        ),
        CheckConstraint("group_player_id <> member_player_id", name="ck_room_itemlink_members_distinct_players"),
        Index("idx_room_itemlink_members_member", "room_id", "member_player_id", "group_player_id"),
    )

    room_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    group_player_id: Mapped[int] = mapped_column(BIGINT, primary_key=True)
    member_player_id: Mapped[int] = mapped_column(BIGINT, primary_key=True)


class PerformanceJob(Base):
    __tablename__ = "performance_jobs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'failed', 'cancelled')",
            name="ck_performance_jobs_status",
        ),
        CheckConstraint(
            "attempt_count >= 0 AND request_count >= 0",
            name="ck_performance_jobs_counts",
        ),
        CheckConstraint(
            "(queue_wait_ms IS NULL OR queue_wait_ms >= 0) "
            "AND (execution_ms IS NULL OR execution_ms >= 0) "
            "AND (total_ms IS NULL OR total_ms >= 0)",
            name="ck_performance_jobs_durations",
        ),
        Index(
            "uq_performance_jobs_run_token",
            "run_token",
            unique=True,
            postgresql_where=text("run_token IS NOT NULL"),
        ),
        Index(
            "uq_performance_jobs_queued_room_type",
            "room_id",
            "job_type",
            unique=True,
            postgresql_where=text("room_id IS NOT NULL AND status = 'queued'"),
        ),
        Index("idx_performance_jobs_type_requested", "job_type", "requested_at"),
        Index("idx_performance_jobs_requested", "requested_at"),
        Index("idx_performance_jobs_status_requested", "status", "requested_at"),
        Index(
            "idx_performance_jobs_room_requested",
            "room_id",
            "requested_at",
            postgresql_where=text("room_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BIGINT, primary_key=True, autoincrement=True)
    room_id: Mapped[int | None] = mapped_column(BIGINT, nullable=True)
    job_type: Mapped[str] = mapped_column(String(32), nullable=False)
    trigger_source: Mapped[str] = mapped_column(String(32), nullable=False, default="backend")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued")
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    last_requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    queue_wait_ms: Mapped[int | None] = mapped_column(BIGINT, nullable=True)
    execution_ms: Mapped[int | None] = mapped_column(BIGINT, nullable=True)
    total_ms: Mapped[int | None] = mapped_column(BIGINT, nullable=True)
    worker_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    run_token = mapped_column(UUID(as_uuid=True), nullable=True)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    request_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    phase_timings: Mapped[dict] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    error_type: Mapped[str | None] = mapped_column(String(128), nullable=True)


class PerformanceRequest(Base):
    __tablename__ = "performance_requests"
    __table_args__ = (
        CheckConstraint(
            "status_code BETWEEN 100 AND 599 AND duration_ms >= 0",
            name="ck_performance_requests_values",
        ),
        Index("idx_performance_requests_endpoint_started", "endpoint", "request_started_at"),
        Index("idx_performance_requests_started", "request_started_at"),
        Index(
            "idx_performance_requests_slow_started",
            "request_started_at",
            postgresql_where=text("is_slow = TRUE"),
        ),
        Index(
            "idx_performance_requests_room_endpoint_started",
            "room_id",
            "endpoint",
            "request_started_at",
            postgresql_where=text("room_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BIGINT, primary_key=True, autoincrement=True)
    request_started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    endpoint: Mapped[str] = mapped_column(String(128), nullable=False)
    method: Mapped[str] = mapped_column(String(8), nullable=False)
    status_code: Mapped[int] = mapped_column(Integer, nullable=False)
    duration_ms: Mapped[int] = mapped_column(BIGINT, nullable=False)
    is_slow: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_sampled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    worker_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    room_id: Mapped[int | None] = mapped_column(BIGINT, nullable=True)
    phase_timings: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    db_query_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    db_time_ms: Mapped[int | None] = mapped_column(BIGINT, nullable=True)
    db_max_query_ms: Mapped[int | None] = mapped_column(BIGINT, nullable=True)
    workload_metrics: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
