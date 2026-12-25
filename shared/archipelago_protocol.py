"""Shared Archipelago connection and slot checks."""

import re


def matches_player_count(connected: dict, expected_player_count: int) -> bool:
    """Count player slots across the room, including offline players."""
    slots = connected.get("slot_info")
    if not isinstance(slots, dict) or expected_player_count < 1:
        return False
    players = 0
    for slot in slots.values():
        slot_type = slot.get("type") if isinstance(slot, dict) else None
        # NetworkSlot types are spectator (0), player (1) and group (2).
        if type(slot_type) is not int or slot_type not in (0, 1, 2):
            return False
        if slot_type == 1:
            players += 1
    return players == expected_player_count


def normalize_tag_username(username: str) -> str:
    normalized = re.sub(r"[^a-zA-Z0-9_]+", "_", str(username or "").strip().lower())
    normalized = normalized.strip("_")
    return normalized[:48] or "slot"


def build_connect_payload(
    *,
    player_name: str,
    player_game: str,
    password: str | None,
    tag_username: str,
    client_uuid: int,
) -> dict[str, object]:
    return {
        "cmd": "Connect",
        "password": password,
        "name": player_name,
        "version": {"major": 0, "minor": 7, "build": 6, "class": "Version"},
        "tags": [f"pasta_{normalize_tag_username(tag_username or player_name)}"],
        "items_handling": 0b111,
        "uuid": client_uuid,
        "game": player_game,
        "slot_data": True,
    }
