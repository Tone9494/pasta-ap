import logging
import random
import re
import stat
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, TypedDict

import psycopg
from psycopg import sql
import requests

MAINPATH = Path(__file__).resolve().parent.parent
if str(MAINPATH) not in sys.path:
    sys.path.insert(0, str(MAINPATH))

from backend import worker_runtime
from backend.archipelago_decoder import decode_room
from shared import sync_intervals as intervals
from shared.config import get_database_url as get_shared_database_url
from shared.performance_metrics import JobMeasurement, get_performance_metrics
from shared.trackers import build_static_tracker_api_url as _build_static_tracker_api_url_from_tracker_link

ROOM_EXTRACTED_DATA_DIR = MAINPATH / "room_extracted_data"
DONE_DIR = ROOM_EXTRACTED_DATA_DIR / "done"
FAILED_DIR = ROOM_EXTRACTED_DATA_DIR / "failed"
GENERATOR_WORKER_LOCK_NAME = "pasta:generator:worker"
DEADLOCK_MAX_RETRIES = 3
MAX_ENTRY_TEXT_LENGTH = 150
GENERATOR_BATCH_SIZE = 50


logger = logging.getLogger("backend.Generate_Room_Data")
PERFORMANCE_METRICS = get_performance_metrics()


class ApiRequestError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        method: str,
        url: str,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.method = method
        self.url = url
        self.status_code = status_code


class RoomTrackerMismatchError(RuntimeError):
    user_message = (
        "The tracker data does not match the uploaded .archipelago file. "
        "Please upload the correct file for this tracker."
    )

    def __init__(self, detail: str) -> None:
        super().__init__(self.user_message)
        self.detail = detail


class _RoomMasterRow(TypedDict):
    sphere: int
    progression: int
    finder_slot_id: int
    receiver_slot_id: int
    receiver_game: str
    item_code: int
    location_code: int
    finder_game: str


class _RoomGenerationData:
    def __init__(
        self,
        *,
        all_players_id: dict[int, dict[str, str]],
        itemlink_groups_by_slot: dict[int, dict[str, str]],
        itemlink_members_by_slot: dict[int, list[int]],
        all_items_dict: dict[str, dict[int, str]],
        all_locations_dict: dict[str, dict[int, str]],
        game_checksum_by_game: dict[str, str],
    ) -> None:
        self.all_players_id = all_players_id
        self.itemlink_groups_by_slot = itemlink_groups_by_slot
        self.itemlink_members_by_slot = itemlink_members_by_slot
        self.all_items_dict = all_items_dict
        self.all_locations_dict = all_locations_dict
        self.game_checksum_by_game = game_checksum_by_game
        self.all_games = sorted(
            {
                *all_items_dict.keys(),
                *all_locations_dict.keys(),
                *(str(meta.get("game") or "").strip() for meta in all_players_id.values()),
                *(str(meta.get("game") or "").strip() for meta in itemlink_groups_by_slot.values()),
            }
        )


def _ensure_directories() -> None:
    ROOM_EXTRACTED_DATA_DIR.mkdir(parents=True, exist_ok=True)
    DONE_DIR.mkdir(parents=True, exist_ok=True)
    FAILED_DIR.mkdir(parents=True, exist_ok=True)


def _room_master_table_identifier(room_id: int) -> sql.Identifier:
    return sql.Identifier("room_items")


def get_database_url() -> str:
    return get_shared_database_url(for_psycopg=True, project_root=MAINPATH)


def _format_generation_error(error: Exception) -> str:
    message = str(error).strip() or error.__class__.__name__
    if len(message) > 512:
        return message[:512]
    return message


def _set_room_status(
    connection: psycopg.Connection,
    room_id: int,
    status: str,
    generation_error: str | None = None,
    *,
    expected_status: str | None = None,
) -> bool:
    generation_error_clean = (generation_error or "").strip() or None
    if generation_error_clean and len(generation_error_clean) > 512:
        generation_error_clean = generation_error_clean[:512]

    with connection.cursor() as cur:
        query = """
            UPDATE tracked_rooms
            SET room_status = %s,
                generation_error = %s
            WHERE id = %s
            """
        parameters = (status, generation_error_clean, int(room_id))
        if expected_status is not None:
            query += " AND room_status = %s"
            parameters += (expected_status,)
        cur.execute(query, parameters)
        changed = cur.rowcount == 1
        if status == "ready" and changed:
            cur.execute(
                """
                UPDATE room_options
                SET next_auto_refresh_at = clock_timestamp() + %s,
                    auto_refresh_no_change_count = 0,
                    view_revision = view_revision + 1
                WHERE room_id = %s
                """,
                (intervals.REFRESH_AFTER_GENERATION, int(room_id)),
            )
    connection.commit()
    return changed


def _upload_path(room_id: int) -> Path:
    return ROOM_EXTRACTED_DATA_DIR / f"room_{room_id}.archipelago"


def _has_room_source(room_id: int) -> bool:
    try:
        return stat.S_ISREG(_upload_path(room_id).stat().st_mode)
    except FileNotFoundError:
        # Unavailable storage must not turn a pending upload into a failed one.
        ROOM_EXTRACTED_DATA_DIR.stat()
        return False


def _recover_interrupted_rooms(connection: psycopg.Connection) -> set[int]:
    """Run between jobs while holding the exclusive generator session lock."""
    interrupted = set()
    with connection.transaction():
        candidates = connection.execute(
            """
            SELECT id, room_status FROM tracked_rooms
            WHERE room_status = 'generating'
               OR (room_status = 'new' AND created_at <= NOW() - %s)
            FOR UPDATE SKIP LOCKED
            """,
            (intervals.GENERATOR_STALE_THRESHOLD,),
        ).fetchall()
        for room_id, status in candidates:
            if status == "generating":
                message = "Room generation was interrupted. Please upload the room file again."
                interrupted.add(room_id)
            else:
                try:
                    if _has_room_source(room_id):
                        continue
                except OSError:
                    logger.exception("Cannot check storage for room_id=%s.", room_id)
                    continue
                message = "Room upload was interrupted. Please upload the room file again."
            connection.execute(
                """
                UPDATE tracked_rooms SET room_status = 'failed', generation_error = %s
                WHERE id = %s AND room_status = %s
                """,
                (message, room_id, status),
            )
            logger.warning("Recovering interrupted room_id=%s from %s to failed.", room_id, status)
    return interrupted


def _archive_upload(connection: psycopg.Connection, room_id: int, pending: set[int]) -> None:
    """Retry a failed move independently of the committed generation outcome."""
    pending.add(room_id)
    try:
        with connection.transaction():
            # Publication of a replacement upload takes this same row lock.
            row = connection.execute(
                "SELECT room_status FROM tracked_rooms WHERE id = %s FOR UPDATE NOWAIT",
                (room_id,),
            ).fetchone()
            if row and row[0] in ("ready", "stale", "done", "failed") and _has_room_source(room_id):
                destination = FAILED_DIR if row[0] == "failed" else DONE_DIR
                source = _upload_path(room_id)
                source.replace(destination / source.name)
    except (OSError, psycopg.errors.LockNotAvailable):
        logger.warning("Deferring upload archive for room_id=%s.", room_id, exc_info=True)
        return
    pending.discard(room_id)


def _pending_room_ids(connection: psycopg.Connection) -> Iterator[int]:
    """Page past unavailable rooms without holding locks while another room builds."""
    after = None
    while True:
        condition = "AND (created_at, id) > (%s, %s)" if after else ""
        rows = connection.execute(
            f"""
            SELECT created_at, id FROM tracked_rooms
            WHERE room_status = 'new' {condition}
            ORDER BY created_at, id
            LIMIT %s
            """,
            (*after, GENERATOR_BATCH_SIZE) if after else (GENERATOR_BATCH_SIZE,),
        ).fetchall()
        connection.commit()
        for _, room_id in rows:
            yield room_id
        if len(rows) < GENERATOR_BATCH_SIZE:
            return
        after = rows[-1]


def _claim_room_for_generation(connection: psycopg.Connection, room_id: int) -> bool:
    with connection.transaction():
        row = connection.execute(
            """
            SELECT id FROM tracked_rooms
            WHERE id = %s AND room_status = 'new'
            FOR UPDATE SKIP LOCKED
            """,
            (room_id,),
        ).fetchone()
        if not row or not _has_room_source(room_id):
            return False
        connection.execute(
            "UPDATE tracked_rooms SET room_status = 'generating' WHERE id = %s",
            (room_id,),
        )
    return True


def _lock_generating_room(connection: psycopg.Connection, room_id: int) -> bool:
    # Recheck after external work and after each independently committed write.
    return connection.execute(
        "SELECT id FROM tracked_rooms WHERE id = %s AND room_status = 'generating' FOR UPDATE",
        (room_id,),
    ).fetchone() is not None


def _get_room_data(connection: psycopg.Connection, room_id: int) -> dict | None:
    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT id, tracker_link
            FROM tracked_rooms
            WHERE id = %s AND room_status = 'generating'
            """,
            (int(room_id),),
        )
        row = cur.fetchone()

    if not row:
        return None

    return {
        "id": int(row[0]),
        "tracker_link": row[1],
    }


def _api_get_json(url: str, session: requests.Session | None = None) -> Any:
    http = session or requests
    try:
        response = http.get(url, timeout=30)
    except requests.RequestException as exc:
        raise ApiRequestError(
            f"Failed to fetch API JSON: {url}",
            method="GET",
            url=url,
        ) from exc

    try:
        response.raise_for_status()
    except requests.RequestException as exc:
        raise ApiRequestError(
            f"Failed to fetch API JSON: {url} (status={response.status_code})",
            method="GET",
            url=url,
            status_code=int(response.status_code),
        ) from exc

    try:
        return response.json()
    except ValueError as exc:
        raise ApiRequestError(
            f"Invalid JSON response from API: {url}",
            method="GET",
            url=url,
            status_code=int(response.status_code),
        ) from exc


def _extract_player_games_and_location_totals_from_room_payload(
    payload: dict,
) -> tuple[dict[int, str], dict[int, int]]:
    slot_info_raw = payload.get("slot_info") or {}
    locations_raw = payload.get("locations") or {}
    if not isinstance(slot_info_raw, dict):
        raise RuntimeError("Generation payload contains invalid 'slot_info'.")
    if not isinstance(locations_raw, dict):
        raise RuntimeError("Generation payload contains invalid 'locations'.")

    player_game_by_slot: dict[int, str] = {}
    for raw_slot_id, slot_value in slot_info_raw.items():
        try:
            slot_id = int(raw_slot_id)
        except (TypeError, ValueError):
            continue
        if not isinstance(slot_value, list) or len(slot_value) < 3:
            continue
        try:
            slot_type = int(slot_value[2])
        except (TypeError, ValueError):
            continue
        if slot_type != 1:
            continue
        game_name = str(slot_value[1] or "").strip()
        if game_name:
            player_game_by_slot[slot_id] = game_name

    location_totals_by_slot: dict[int, int] = {}
    for raw_finder_slot_id, raw_finder_locations in locations_raw.items():
        try:
            finder_slot_id = int(raw_finder_slot_id)
        except (TypeError, ValueError):
            continue
        if not isinstance(raw_finder_locations, dict):
            continue
        location_totals_by_slot[finder_slot_id] = len(raw_finder_locations)

    for slot_id in player_game_by_slot:
        location_totals_by_slot.setdefault(slot_id, 0)

    return player_game_by_slot, location_totals_by_slot


def _extract_player_games_and_location_totals_from_static_tracker_payload(
    payload: dict,
) -> tuple[dict[int, str], dict[int, int]]:
    raw_player_game = payload.get("player_game") or []
    raw_player_locations_total = payload.get("player_locations_total") or []
    if not isinstance(raw_player_game, list):
        raise RuntimeError("Static tracker payload contains invalid 'player_game'.")
    if not isinstance(raw_player_locations_total, list):
        raise RuntimeError("Static tracker payload contains invalid 'player_locations_total'.")

    player_game_by_slot: dict[int, str] = {}
    for entry in raw_player_game:
        if not isinstance(entry, dict):
            continue
        raw_player_slot_id: object = entry.get("player")
        if raw_player_slot_id is None:
            continue
        try:
            player_slot_id = int(raw_player_slot_id)
        except (TypeError, ValueError):
            continue
        game_name = str(entry.get("game") or "").strip()
        if game_name:
            player_game_by_slot[player_slot_id] = game_name

    location_totals_by_slot: dict[int, int] = {}
    for entry in raw_player_locations_total:
        if not isinstance(entry, dict):
            continue
        raw_player_slot_id: object = entry.get("player")
        raw_total_locations: object = entry.get("total_locations")
        if raw_player_slot_id is None or raw_total_locations is None:
            continue
        try:
            player_slot_id = int(raw_player_slot_id)
            total_locations = int(raw_total_locations)
        except (TypeError, ValueError):
            continue
        if total_locations >= 0:
            location_totals_by_slot[player_slot_id] = total_locations

    return player_game_by_slot, location_totals_by_slot


def _validate_room_file_against_static_tracker(
    room_id: int,
    tracker_link: str,
    room_payload: dict,
    http_session: requests.Session | None = None,
    *,
    connection: psycopg.Connection | None = None,
) -> None:
    if int(room_id) < 1:
        raise RuntimeError("Missing room id while validating generation payload.")
    tracker_link_clean = str(tracker_link or "").strip()
    if not tracker_link_clean:
        raise RuntimeError(f"tracker_link missing for room_id={room_id}.")

    static_api_url = _build_static_tracker_api_url_from_tracker_link(tracker_link_clean, connection=connection)
    if not static_api_url:
        raise RuntimeError(f"Could not build static tracker API URL for room_id={room_id}.")

    static_payload = _api_get_json(static_api_url, session=http_session)
    if not isinstance(static_payload, dict):
        raise RuntimeError(f"Static tracker API returned invalid payload for room_id={room_id}.")

    room_player_games, room_location_totals = _extract_player_games_and_location_totals_from_room_payload(room_payload)
    static_player_games, static_location_totals = _extract_player_games_and_location_totals_from_static_tracker_payload(
        static_payload
    )

    mismatches: list[str] = []
    for slot_id in sorted(room_player_games):
        expected_game = room_player_games[slot_id]
        actual_game = str(static_player_games.get(slot_id) or "").strip()
        if not actual_game:
            mismatches.append(f"slot {slot_id}: missing in static_tracker.player_game")
            continue
        if actual_game != expected_game:
            mismatches.append(
                f"slot {slot_id}: game mismatch room_file='{expected_game}' static_tracker='{actual_game}'"
            )

        expected_locations = int(room_location_totals.get(slot_id, 0))
        if slot_id not in static_location_totals:
            mismatches.append(f"slot {slot_id}: missing in static_tracker.player_locations_total")
            continue
        actual_locations = int(static_location_totals[slot_id])
        if actual_locations != expected_locations:
            mismatches.append(
                f"slot {slot_id}: location total mismatch room_file={expected_locations} static_tracker={actual_locations}"
            )

    if not room_player_games:
        raise RuntimeError(f"Room file has no claimable players in slot_info for room_id={room_id}.")

    if mismatches:
        preview = "; ".join(mismatches[:5])
        if len(mismatches) > 5:
            preview += f"; ... and {len(mismatches) - 5} more"
        raise RoomTrackerMismatchError(
            f"Room file validation against static_tracker failed for room_id={room_id}: {preview}"
        )


def _build_room_rows_for_room(
    room_data: dict,
    payload: dict,
) -> tuple[list[_RoomMasterRow], _RoomGenerationData]:
    build_start = time.perf_counter()
    room_id = int(room_data.get("id") or 0)
    if room_id < 1:
        raise RuntimeError("Missing room id while building room data.")

    slot_info_raw = payload.get("slot_info") or {}
    locations_raw = payload.get("locations") or {}
    spheres_raw = payload.get("spheres") or []
    datapackage_raw = payload.get("datapackage") or {}

    if not isinstance(slot_info_raw, dict):
        raise RuntimeError("Generation payload contains invalid 'slot_info'.")
    if not isinstance(locations_raw, dict):
        raise RuntimeError("Generation payload contains invalid 'locations'.")
    if not isinstance(spheres_raw, list):
        raise RuntimeError("Generation payload contains invalid 'spheres'.")
    if not isinstance(datapackage_raw, dict):
        raise RuntimeError("Generation payload contains invalid 'datapackage'.")

    all_players_id: dict[int, dict[str, str]] = {}
    itemlink_groups_by_slot: dict[int, dict[str, str]] = {}
    itemlink_members_by_slot: dict[int, list[int]] = {}
    slot_to_game: dict[int, str] = {}

    for raw_slot_id, slot_value in slot_info_raw.items():
        try:
            slot_id = int(raw_slot_id)
        except (TypeError, ValueError) as exc:
            raise RuntimeError(f"Invalid slot id '{raw_slot_id}' in room_{room_id}.archipelago.") from exc
        if slot_id < 1 or isinstance(raw_slot_id, bool):
            raise RuntimeError(f"Invalid slot id '{raw_slot_id}' in room_{room_id}.archipelago.")
        if not isinstance(slot_value, list) or len(slot_value) < 4:
            raise RuntimeError(f"Invalid slot_info for slot {slot_id} in room_{room_id}.archipelago.")

        slot_name = str(slot_value[0] or "").strip()
        slot_game = str(slot_value[1] or "").strip()
        try:
            slot_type = int(slot_value[2])
        except (TypeError, ValueError) as exc:
            raise RuntimeError(f"Invalid slot type for slot {slot_id} in room_{room_id}.archipelago.") from exc

        if not slot_name or not slot_game:
            if slot_type == 2:
                raise RuntimeError(f"Missing ItemLink name/game for slot {slot_id} in room_{room_id}.archipelago.")
            logger.warning("Skipping slot id=%s due to empty slot name/game in room_%s.archipelago.", slot_id, room_id)
            continue

        slot_to_game[slot_id] = slot_game
        if slot_type == 1:
            all_players_id[slot_id] = {"name": slot_name, "game": slot_game}
        elif slot_type == 2:
            itemlink_groups_by_slot[slot_id] = {"name": slot_name, "game": slot_game}
            raw_members = slot_value[3]
            if not isinstance(raw_members, list) or any(type(member) is not int or member < 1 for member in raw_members):
                raise RuntimeError(f"Invalid group_members for ItemLink slot {slot_id} in room_{room_id}.archipelago.")
            itemlink_members_by_slot[slot_id] = sorted(set(raw_members))
        else:
            logger.warning(
                "Unknown slot type %s for slot id=%s (%s). Slot is ignored for room player generation.",
                slot_type,
                slot_id,
                slot_name,
            )

    for group_slot_id, member_slots in itemlink_members_by_slot.items():
        group_game = itemlink_groups_by_slot[group_slot_id]["game"]
        for member_slot_id in member_slots:
            member = all_players_id.get(member_slot_id)
            if member is None or member["game"] != group_game:
                raise RuntimeError(
                    f"Invalid member slot {member_slot_id} for ItemLink slot {group_slot_id} "
                    f"in room_{room_id}.archipelago: expected a player of game '{group_game}'."
                )

    all_items_dict: dict[str, dict[int, str]] = {}
    all_locations_dict: dict[str, dict[int, str]] = {}
    game_checksum_by_game: dict[str, str] = {}

    for raw_game, raw_game_payload in datapackage_raw.items():
        game_name = str(raw_game or "").strip()
        if not game_name or not isinstance(raw_game_payload, dict):
            continue

        item_name_to_id = raw_game_payload.get("item_name_to_id") or {}
        location_name_to_id = raw_game_payload.get("location_name_to_id") or {}
        checksum = str(raw_game_payload.get("checksum") or "").strip()

        item_id_to_name: dict[int, str] = {}
        if isinstance(item_name_to_id, dict):
            for item_name, item_code in item_name_to_id.items():
                try:
                    item_id_to_name[int(item_code)] = str(item_name or "").strip()
                except (TypeError, ValueError):
                    continue
        if -1 not in item_id_to_name:
            item_id_to_name[-1] = "Nothing"

        location_id_to_name: dict[int, str] = {}
        if isinstance(location_name_to_id, dict):
            for location_name, location_code in location_name_to_id.items():
                try:
                    location_id_to_name[int(location_code)] = str(location_name or "").strip()
                except (TypeError, ValueError):
                    continue

        all_items_dict[game_name] = item_id_to_name
        all_locations_dict[game_name] = location_id_to_name
        game_checksum_by_game[game_name] = checksum

    sphere_by_finder_location: dict[tuple[int, int], int] = {}
    for sphere_index, sphere_entry in enumerate(spheres_raw, start=1):
        if not isinstance(sphere_entry, dict):
            continue
        for raw_finder_slot_id, raw_location_ids in sphere_entry.items():
            try:
                finder_slot_id = int(raw_finder_slot_id)
            except (TypeError, ValueError):
                continue
            for raw_location_id in raw_location_ids:
                key = (finder_slot_id, int(raw_location_id))
                if key not in sphere_by_finder_location:
                    sphere_by_finder_location[key] = sphere_index

    rows: list[_RoomMasterRow] = []
    for raw_finder_slot_id, raw_finder_locations in locations_raw.items():
        try:
            finder_slot_id = int(raw_finder_slot_id)
        except (TypeError, ValueError):
            continue
        if not isinstance(raw_finder_locations, dict):
            continue

        finder_game = str(slot_to_game.get(finder_slot_id) or "").strip()
        if not finder_game:
            raise RuntimeError(
                f"Missing slot_info game mapping for finder slot {finder_slot_id} in room_{room_id}.archipelago."
            )

        for raw_location_id, raw_location_data in raw_finder_locations.items():
            try:
                location_id = int(raw_location_id)
            except (TypeError, ValueError):
                continue
            if not isinstance(raw_location_data, (list, tuple)) or len(raw_location_data) < 3:
                continue

            raw_item_id, raw_receiver_slot_id, raw_progression = (
                raw_location_data[0],
                raw_location_data[1],
                raw_location_data[2],
            )
            try:
                item_id = int(raw_item_id)
                receiver_slot_id = int(raw_receiver_slot_id)
                progression = int(raw_progression)
            except (TypeError, ValueError) as exc:
                raise RuntimeError(
                    f"Invalid location entry for finder={finder_slot_id}, location={location_id} in room_{room_id}.archipelago."
                ) from exc

            sphere = sphere_by_finder_location.get((finder_slot_id, location_id))
            if sphere is None:
                raise RuntimeError(
                    f"No sphere mapping found for finder={finder_slot_id}, location={location_id} in room_{room_id}.archipelago."
                )

            receiver_game = str(slot_to_game.get(receiver_slot_id) or finder_game).strip()
            location_map = all_locations_dict.get(finder_game)
            if location_map is None:
                location_map = {}
                all_locations_dict[finder_game] = location_map
            item_map = all_items_dict.get(receiver_game)
            if item_map is None:
                item_map = {}
                all_items_dict[receiver_game] = item_map
            if location_id not in location_map:
                location_map[location_id] = ""
            if item_id not in item_map:
                item_map[item_id] = ""

            rows.append(
                {
                    "sphere": sphere,
                    "progression": progression,
                    "finder_slot_id": finder_slot_id,
                    "receiver_slot_id": receiver_slot_id,
                    "receiver_game": receiver_game,
                    "item_code": item_id,
                    "location_code": location_id,
                    "finder_game": finder_game,
                }
            )

    room_generation_data = _RoomGenerationData(
        all_players_id=all_players_id,
        itemlink_groups_by_slot=itemlink_groups_by_slot,
        itemlink_members_by_slot=itemlink_members_by_slot,
        all_items_dict=all_items_dict,
        all_locations_dict=all_locations_dict,
        game_checksum_by_game=game_checksum_by_game,
    )

    logger.info(
        "Room build timing from file room_id=%s: total=%.2fs rows=%s",
        room_id,
        time.perf_counter() - build_start,
        len(rows),
    )
    return rows, room_generation_data


def _load_or_create_datapackage(
    cur: psycopg.Cursor,
    *,
    room_id: int,
    game: str,
    checksum: str,
    item_map: dict[int, str],
    location_map: dict[int, str],
) -> tuple[int, dict[int, int], dict[int, int]]:
    cur.execute(
        "SELECT id FROM fact_datapackages WHERE game = %s AND checksum = %s",
        (game, checksum),
    )
    datapackage_row = cur.fetchone()
    created = False
    if datapackage_row is None:
        cur.execute(
            """
            INSERT INTO fact_datapackages (game, checksum)
            VALUES (%s, %s)
            ON CONFLICT (game, checksum) DO NOTHING
            RETURNING id
            """,
            (game, checksum),
        )
        datapackage_row = cur.fetchone()
        created = datapackage_row is not None
        if not created:
            # A concurrent creator committed the complete package while INSERT waited.
            cur.execute(
                "SELECT id FROM fact_datapackages WHERE game = %s AND checksum = %s",
                (game, checksum),
            )
            datapackage_row = cur.fetchone()
    if datapackage_row is None:
        raise RuntimeError(f"Could not load datapackage for room={room_id}, game='{game}', checksum='{checksum}'.")
    datapackage_id = int(datapackage_row[0])

    if created:
        # The package and all entries become visible together at the caller's commit.
        with cur.copy(
            "COPY fact_datapackage_entries (datapackage_id, entry_kind, entry_code, entry_text) FROM STDIN"
        ) as copy:
            for entry_kind, entries in (("item", item_map), ("location", location_map)):
                for entry_code, entry_text in entries.items():
                    copy.write_row(
                        (
                            datapackage_id,
                            entry_kind,
                            int(entry_code),
                            str(entry_text).strip()[:MAX_ENTRY_TEXT_LENGTH],
                        )
                    )

    cur.execute(
        """
        SELECT id, entry_kind, entry_code
        FROM fact_datapackage_entries
        WHERE datapackage_id = %s
        """,
        (datapackage_id,),
    )
    item_entry_ids: dict[int, int] = {}
    location_entry_ids: dict[int, int] = {}
    for entry_id, entry_kind, entry_code in cur.fetchall():
        if entry_kind == "item":
            item_entry_ids[int(entry_code)] = int(entry_id)
        elif entry_kind == "location":
            location_entry_ids[int(entry_code)] = int(entry_id)

    for entry_kind, entries, entry_ids in (
        ("item", item_map, item_entry_ids),
        ("location", location_map, location_entry_ids),
    ):
        missing_codes = sorted(int(code) for code in entries if int(code) not in entry_ids)
        for entry_code in missing_codes:
            # Only append placeholders; existing IDs and texts remain unchanged.
            cur.execute(
                """
                INSERT INTO fact_datapackage_entries (datapackage_id, entry_kind, entry_code, entry_text)
                VALUES (%s, %s, %s, '')
                ON CONFLICT (datapackage_id, entry_kind, entry_code) DO NOTHING
                """,
                (datapackage_id, entry_kind, entry_code),
            )
            # A separate SELECT also sees an entry committed by a concurrent generator.
            cur.execute(
                """
                SELECT id FROM fact_datapackage_entries
                WHERE datapackage_id = %s AND entry_kind = %s AND entry_code = %s
                """,
                (datapackage_id, entry_kind, entry_code),
            )
            entry_row = cur.fetchone()
            if entry_row is None:
                raise RuntimeError(
                    f"Could not load datapackage entry for room={room_id}, game='{game}', checksum='{checksum}': "
                    f"{entry_kind}_code={entry_code}."
                )
            entry_ids[entry_code] = int(entry_row[0])

    return datapackage_id, item_entry_ids, location_entry_ids


def _insert_room_player(
    cur: psycopg.Cursor,
    *,
    room_id: int,
    player_slot_id: int,
    player_name: str,
    player_game: str,
    datapackage_id: int,
    is_claimable: bool,
    slot_alias: str | None,
) -> int:
    cur.execute(
        """
        INSERT INTO room_players (
            room_id,
            player_slot_id,
            player_slotname,
            slot_alias,
            game,
            datapackage_id,
            is_claimable,
            claimed_by_discord_id
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (int(room_id), player_slot_id, player_name, slot_alias, player_game, datapackage_id, is_claimable, None),
    )
    row = cur.fetchone()
    if not row:
        raise RuntimeError(
            f"Could not create player entry for room={room_id}, slot_id={player_slot_id}, name='{player_name}'."
        )
    return int(row[0])


def _refresh_room_reference_data(
    connection: psycopg.Connection,
    room_id: int,
    room_generation_data: _RoomGenerationData,
) -> tuple[dict[int, int], dict[tuple[str, int], int], dict[tuple[str, int], int]]:
    master_table = _room_master_table_identifier(room_id)
    datapackage_id_by_game: dict[str, int] = {}
    item_entry_id_by_game_code: dict[tuple[str, int], int] = {}
    location_entry_id_by_game_code: dict[tuple[str, int], int] = {}
    player_id_by_slot_id: dict[int, int] = {}

    games = sorted(
        {
            *(str(game).strip() for game in room_generation_data.all_games),
            *(str(game).strip() for game in room_generation_data.all_items_dict.keys()),
            *(str(game).strip() for game in room_generation_data.all_locations_dict.keys()),
        }
    )
    games = [game for game in games if game]

    with connection.cursor() as cur:
        cur.execute(sql.SQL("DELETE FROM {} WHERE room_id = %s").format(master_table), (int(room_id),))
        cur.execute("DELETE FROM room_players WHERE room_id = %s", (int(room_id),))

        for game in games:
            checksum = str(room_generation_data.game_checksum_by_game.get(game) or "").strip()
            datapackage_id, item_entry_ids, location_entry_ids = _load_or_create_datapackage(
                cur,
                room_id=room_id,
                game=game,
                checksum=checksum,
                item_map=room_generation_data.all_items_dict.get(game, {}),
                location_map=room_generation_data.all_locations_dict.get(game, {}),
            )
            datapackage_id_by_game[game] = datapackage_id
            item_entry_id_by_game_code.update(((game, code), entry_id) for code, entry_id in item_entry_ids.items())
            location_entry_id_by_game_code.update(
                ((game, code), entry_id) for code, entry_id in location_entry_ids.items()
            )

        for raw_slot_id, player_meta in room_generation_data.all_players_id.items():
            player_name = str((player_meta or {}).get("name") or "").strip()
            player_game = str((player_meta or {}).get("game") or "").strip()
            if not player_name or not player_game:
                continue
            datapackage_id = datapackage_id_by_game.get(player_game)
            if datapackage_id is None:
                raise RuntimeError(
                    f"Missing datapackage mapping for player '{player_name}' with game '{player_game}'."
                )
            try:
                player_slot_id = int(raw_slot_id)
            except (TypeError, ValueError) as exc:
                raise RuntimeError(f"Invalid player slot id '{raw_slot_id}'.") from exc

            player_id_by_slot_id[player_slot_id] = _insert_room_player(
                cur,
                room_id=room_id,
                player_slot_id=player_slot_id,
                player_name=player_name,
                player_game=player_game,
                datapackage_id=datapackage_id,
                is_claimable=True,
                slot_alias=None,
            )

        for group_slot_id, group_meta in room_generation_data.itemlink_groups_by_slot.items():
            group_name = str((group_meta or {}).get("name") or "").strip()
            group_game = str((group_meta or {}).get("game") or "").strip()
            if not group_name or not group_game:
                continue

            datapackage_id = datapackage_id_by_game.get(group_game)
            if datapackage_id is None:
                raise RuntimeError(
                    f"Missing datapackage mapping for itemlink group '{group_name}' with game '{group_game}'."
                )
            player_id_by_slot_id[int(group_slot_id)] = _insert_room_player(
                cur,
                room_id=room_id,
                player_slot_id=int(group_slot_id),
                player_name=group_name,
                player_game=group_game,
                datapackage_id=datapackage_id,
                is_claimable=False,
                slot_alias=group_name,
            )

        try:
            memberships = [
                (int(room_id), player_id_by_slot_id[group_slot_id], player_id_by_slot_id[member_slot_id])
                for group_slot_id, member_slots in room_generation_data.itemlink_members_by_slot.items()
                for member_slot_id in member_slots
            ]
        except KeyError as exc:
            raise RuntimeError(
                f"Missing player slot {exc.args[0]} while saving ItemLink memberships for room {room_id}."
            ) from exc
        if memberships:
            cur.executemany(
                "INSERT INTO room_itemlink_members (room_id, group_player_id, member_player_id) VALUES (%s, %s, %s)",
                memberships,
            )

    connection.commit()
    return player_id_by_slot_id, item_entry_id_by_game_code, location_entry_id_by_game_code


def _write_masterdata(
    connection: psycopg.Connection,
    room_id: int,
    room_rows: list[_RoomMasterRow],
    player_id_by_slot_id: dict[int, int],
    item_entry_id_by_game_code: dict[tuple[str, int], int],
    location_entry_id_by_game_code: dict[tuple[str, int], int],
) -> None:
    write_start = time.perf_counter()
    table = _room_master_table_identifier(room_id)
    with connection.cursor() as cur:
        cur.execute(sql.SQL("DELETE FROM {} WHERE room_id = %s").format(table), (int(room_id),))
        if not room_rows:
            connection.commit()
            logger.info("DB write timing room_id=%s: total=%.2fs rows=0", room_id, time.perf_counter() - write_start)
            return

        copy_sql = sql.SQL(
            "COPY {} (room_id, sphere, progression, finder_player_id, receiver_player_id, item_entry_id, location_entry_id) FROM STDIN"
        ).format(table)
        with cur.copy(copy_sql) as copy:
            for row in room_rows:
                finder_game = str(row["finder_game"])
                resolved_receiver_game = str(row["receiver_game"] or finder_game)

                try:
                    finder_slot_int = int(row["finder_slot_id"])
                except (TypeError, ValueError) as exc:
                    raise RuntimeError(f"Missing or invalid finder slot id '{row.get('finder_slot_id')}'.") from exc
                try:
                    receiver_slot_int = int(row["receiver_slot_id"])
                except (TypeError, ValueError) as exc:
                    raise RuntimeError(f"Missing or invalid receiver slot id '{row.get('receiver_slot_id')}'.") from exc

                finder_player_id = player_id_by_slot_id.get(finder_slot_int)
                receiver_player_id = player_id_by_slot_id.get(receiver_slot_int)
                try:
                    item_code_int = int(row["item_code"])
                except (TypeError, ValueError) as exc:
                    raise RuntimeError(f"Missing or invalid item code '{row.get('item_code')}'.") from exc
                item_entry_id = item_entry_id_by_game_code.get((resolved_receiver_game, item_code_int))
                try:
                    location_code_int = int(row["location_code"])
                except (TypeError, ValueError) as exc:
                    raise RuntimeError(f"Missing or invalid location code '{row.get('location_code')}'.") from exc
                location_entry_id = location_entry_id_by_game_code.get((finder_game, location_code_int))

                if finder_player_id is None:
                    raise RuntimeError(f"Missing finder player mapping for slot_id='{finder_slot_int}'.")
                if receiver_player_id is None:
                    raise RuntimeError(f"Missing receiver player mapping for slot_id='{receiver_slot_int}'.")
                if item_entry_id is None:
                    raise RuntimeError(
                        f"Missing item mapping for receiver_game='{resolved_receiver_game}', item_code={item_code_int}."
                    )
                if location_entry_id is None:
                    raise RuntimeError(
                        f"Missing location mapping for finder_game='{finder_game}', location_code={location_code_int}."
                    )

                copy.write_row(
                    (
                        int(room_id),
                        int(row["sphere"]),
                        int(row["progression"]),
                        int(finder_player_id),
                        int(receiver_player_id),
                        int(item_entry_id),
                        int(location_entry_id),
                    )
                )
    connection.commit()
    logger.info(
        "DB write timing room_id=%s: total=%.2fs rows=%s",
        room_id,
        time.perf_counter() - write_start,
        len(room_rows),
    )


def _build_claimed_room(
    connection: psycopg.Connection,
    http_session: requests.Session,
    room_id: int,
    payload: dict,
    measurement: JobMeasurement,
) -> bool:
    with measurement.phase("load_room_data"):
        room_data = _get_room_data(connection, room_id)
    if room_data is None:
        connection.rollback()
        return False
    with measurement.phase("static_tracker_validation"):
        _validate_room_file_against_static_tracker(
            room_id, room_data["tracker_link"], payload, http_session=http_session, connection=connection,
        )
    with measurement.phase("build_room_rows"):
        room_rows, generation_data = _build_room_rows_for_room(room_data, payload)
    with measurement.phase("refresh_reference_data"):
        if not _lock_generating_room(connection, room_id):
            connection.rollback()
            return False
        players, items, locations = _refresh_room_reference_data(connection, room_id, generation_data)
    with measurement.phase("copy_masterdata"):
        if not _lock_generating_room(connection, room_id):
            connection.rollback()
            return False
        _write_masterdata(connection, room_id, room_rows, players, items, locations)
    with measurement.phase("set_ready_status"):
        changed = _set_room_status(connection, room_id, "ready", expected_status="generating")
    if changed:
        logger.info("Wrote %s rows to room_items for room_id=%s. Status set to ready.", len(room_rows), room_id)
    return changed


def _generate_with_retries(
    connection: psycopg.Connection,
    http_session: requests.Session,
    room_id: int,
    payload: dict,
    measurement: JobMeasurement,
) -> bool:
    retries = 0
    while True:
        try:
            return _build_claimed_room(connection, http_session, room_id, payload, measurement)
        except psycopg.errors.DeadlockDetected:
            if retries >= DEADLOCK_MAX_RETRIES:
                raise
            connection.rollback()
        # Drop the failed attempt's traceback and row buffers before retrying.
        delay = (
            intervals.GENERATOR_DEADLOCK_BASE.total_seconds() * (2 ** retries)
            + random.uniform(0.0, intervals.GENERATOR_DEADLOCK_JITTER.total_seconds())
        )
        retries += 1
        logger.warning("Generation deadlock for room_id=%s. Retry %s/%s in %.2fs.",
                       room_id, retries, DEADLOCK_MAX_RETRIES, delay)
        with measurement.phase("deadlock_backoff"):
            time.sleep(delay)


def process_room_file(
    connection: psycopg.Connection,
    http_session: requests.Session,
    room_id: int,
    pending_archives: set[int],
) -> bool:
    if not _claim_room_for_generation(connection, room_id):
        return False
    measurement = PERFORMANCE_METRICS.start_job("prepare_upload", room_id=room_id, trigger_source="backend")
    try:
        with measurement.phase("unpack_archipelago"):
            payload = decode_room(_upload_path(room_id).read_bytes())
        measurement.finish("completed")
        measurement = PERFORMANCE_METRICS.start_job("generate", room_id=room_id, trigger_source="backend")
        changed = _generate_with_retries(connection, http_session, room_id, payload, measurement)
    except Exception as exc:
        connection.rollback()
        if isinstance(exc, RoomTrackerMismatchError):
            logger.warning("%s", exc.detail)
            message = exc.user_message
        else:
            logger.exception("Failed to generate room_id=%s.", room_id)
            message = _format_generation_error(exc)
        changed = _set_room_status(connection, room_id, "failed", message, expected_status="generating")
        if changed:
            with measurement.phase("move_upload"):
                _archive_upload(connection, room_id, pending_archives)
        measurement.finish("failed" if changed else "cancelled", exc)
        return True

    # The ready commit is final. A filesystem failure must never retry the build.
    if changed:
        with measurement.phase("move_upload"):
            _archive_upload(connection, room_id, pending_archives)
    measurement.finish("completed" if changed else "cancelled")
    return True


def _consume_uploads(connection: psycopg.Connection, http_session: requests.Session, stop: threading.Event) -> None:
    # Only on acquiring ownership: a previous worker may have stopped between
    # a status commit and its file move. Never discover jobs from filenames.
    pending_archives = set()
    for source in ROOM_EXTRACTED_DATA_DIR.glob("room_*.archipelago"):
        match = re.fullmatch(r"room_([1-9][0-9]{0,18})", source.stem)
        if match and int(match[1]) <= 2**63 - 1:
            pending_archives.add(int(match[1]))
    def recover() -> float:
        pending_archives.update(_recover_interrupted_rooms(connection))
        for pending_id in tuple(pending_archives):
            if stop.is_set():
                break
            _archive_upload(connection, pending_id, pending_archives)
        return time.monotonic() + intervals.GENERATOR_RECOVERY_INTERVAL.total_seconds()

    next_recovery = 0.0
    while not stop.is_set():
        if time.monotonic() >= next_recovery:
            next_recovery = recover()
        processed = False
        for room_id in _pending_room_ids(connection):
            if stop.is_set():
                return
            try:
                if process_room_file(connection, http_session, room_id, pending_archives):
                    processed = True
            except OSError:
                logger.exception("Cannot inspect upload for room_id=%s.", room_id)
            if time.monotonic() >= next_recovery:
                # Keep the page cursor even when the first candidates are unavailable.
                next_recovery = recover()
        if not processed:
            stop.wait(intervals.GENERATOR_POLL_INTERVAL.total_seconds())


def run_forever() -> None:
    stop = worker_runtime.shutdown_event()
    _ensure_directories()
    with requests.Session() as http_session:
        def consume(connection: psycopg.Connection) -> None:
            _consume_uploads(connection, http_session, stop)

        worker_runtime.run_worker(get_database_url(), GENERATOR_WORKER_LOCK_NAME, stop, consume, wait_for_owner=True)


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="[%(levelname)s] - %(message)s",
    )
    run_forever()
