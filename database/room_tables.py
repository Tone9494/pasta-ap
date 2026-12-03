"""Names of the per-room item tables and resolved views."""


def master_table_name(room_id: int) -> str:
    return f"room_items_{int(room_id)}"


def master_view_name(room_id: int) -> str:
    return f"room_items_view_{int(room_id)}"
