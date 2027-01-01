"""Shared check storage names; every caller must filter by room_id."""


def master_table_name(room_id: int) -> str:
    return "room_items"


def master_view_name(room_id: int) -> str:
    return "room_items_view"


def require_shared_storage(execute) -> None:
    """Reject an incomplete database switch before application work starts."""
    ready = execute("""
        SELECT to_regclass('room_items') IS NOT NULL
           AND to_regclass('room_items_view') IS NOT NULL
           AND to_regprocedure('refresh_room_logic(integer,bigint[])') IS NOT NULL
           AND to_regprocedure('refresh_room_logic(integer,bigint[],bigint[])') IS NOT NULL
           AND NOT EXISTS (
               SELECT 1 FROM pg_class
               WHERE relnamespace = (SELECT relnamespace FROM pg_class
                                      WHERE oid = to_regclass('tracked_rooms'))
                 AND relkind = 'r' AND relname ~ '^room_items_[0-9]+$'
           )
    """).fetchone()[0]
    if not ready:
        raise RuntimeError("Shared room storage with player sphere limits is required. Check the database setup before starting PASTA.")
