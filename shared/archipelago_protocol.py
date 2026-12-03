"""Pure Archipelago client tags and Connect payload formatting."""

import re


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
