import asyncio
import json
import logging
import uuid
from dataclasses import dataclass

from sqlalchemy import text
import websockets

from shared.archipelago_protocol import build_connect_payload, matches_player_count
from shared.trackers import TrackerHostLookupError, build_ap_server_url

from features.core import checks, performance
from database.db import session_scope


logger = logging.getLogger(__name__)

RELEASE_CONNECTION_OK = "ok"
RELEASE_CONNECTION_ROOM_UNREACHABLE = "room_unreachable"
RELEASE_CONNECTION_PASSWORD_INVALID = "password_invalid"
RELEASE_CONNECTION_HOST_CHECK_FAILED = "host_check_failed"
RELEASE_CONNECTION_ROOM_SIZE_MISMATCH = "room_size_mismatch"


def get_room_release_settings(room_id: int) -> dict[str, object]:
    if int(room_id) < 1:
        return {
            "has_row": False,
            "room_port": None,
            "room_password": None,
            "only_creator_can_release": False,
        }

    query = text(
        """
        SELECT
            room_port,
            room_password,
            only_admins_can_release
        FROM room_options
        WHERE room_id = :room_id
        """
    )
    with session_scope() as db_session:
        row = db_session.execute(query, {"room_id": int(room_id)}).mappings().first()
    if not row:
        return {
            "has_row": False,
            "room_port": None,
            "room_password": None,
            "only_creator_can_release": False,
        }
    return {
        "has_row": True,
        "room_port": row.get("room_port"),
        "room_password": row.get("room_password"),
        "only_creator_can_release": bool(row.get("only_admins_can_release"))
        if row.get("only_admins_can_release") is not None
        else False,
    }


def save_room_release_settings(
    room_id: int,
    tracker_link: str,
    room_port: int | None,
    room_password: str | None,
    only_creator_can_release: bool,
) -> bool:
    if int(room_id) < 1:
        return False

    tracker_uid = checks.extract_tracker_uid(tracker_link)
    if not tracker_uid:
        logger.warning("Could not extract tracker UID from link=%s", tracker_link)
        return False

    query = text(
        """
        INSERT INTO room_options (
            room_id,
            tracker_uid,
            room_port,
            room_password,
            only_admins_can_release,
            last_update,
            request_update,
            in_logic_visibility
        )
        VALUES (
            :room_id,
            :tracker_uid,
            :room_port,
            :room_password,
            :only_admins_can_release,
            NOW(),
            FALSE,
            'disabled'
        )
        ON CONFLICT (room_id) DO UPDATE
            SET tracker_uid = EXCLUDED.tracker_uid,
                room_port = EXCLUDED.room_port,
                room_password = EXCLUDED.room_password,
                only_admins_can_release = EXCLUDED.only_admins_can_release
        """
    )
    with session_scope() as db_session:
        try:
            db_session.execute(
                query,
                {
                    "room_id": int(room_id),
                    "tracker_uid": tracker_uid,
                    "room_port": room_port,
                    "room_password": room_password,
                    "only_admins_can_release": bool(only_creator_can_release),
                },
            )
        except Exception:
            logger.warning("Could not save release settings for room_id=%s", room_id, exc_info=True)
            return False
    return True


def _get_release_probe_admin_tag_name(discord_user_id: str) -> str:
    discord_id_clean = str(discord_user_id or "").strip()
    if not discord_id_clean:
        return "admin"
    query = text(
        """
        SELECT COALESCE(NULLIF(BTRIM(global_name), ''), username, discord_id) AS display_name
        FROM discord_users
        WHERE discord_id = :discord_id
        LIMIT 1
        """
    )
    with session_scope() as db_session:
        row = db_session.execute(query, {"discord_id": discord_id_clean}).mappings().first()
    display_name = str((row or {}).get("display_name") or "").strip()
    if display_name:
        return display_name
    return f"admin_{discord_id_clean}"


def _get_release_probe_player_connection_data(room_id: int, discord_user_id: str) -> tuple[str, str, int]:
    discord_id_clean = str(discord_user_id or "").strip()
    query = text(
        """
        SELECT player_slotname, game,
               (SELECT COUNT(*) FROM room_players
                WHERE room_id = :room_id AND is_claimable = TRUE) AS player_count
        FROM room_players
        WHERE room_id = :room_id
          AND player_slotname IS NOT NULL
          AND BTRIM(player_slotname) <> ''
          AND game IS NOT NULL
          AND BTRIM(game) <> ''
          AND is_claimable = TRUE
          AND (
              :discord_id = ''
              OR claimed_by_discord_id = :discord_id
              OR NOT EXISTS (
                  SELECT 1
                  FROM room_players claimed
                  WHERE claimed.room_id = :room_id
                    AND claimed.claimed_by_discord_id = :discord_id
                    AND claimed.player_slotname IS NOT NULL
                    AND BTRIM(claimed.player_slotname) <> ''
                    AND claimed.game IS NOT NULL
                    AND BTRIM(claimed.game) <> ''
                    AND claimed.is_claimable = TRUE
              )
          )
        ORDER BY
          CASE WHEN claimed_by_discord_id = :discord_id THEN 0 ELSE 1 END,
          player_slot_id ASC,
          id ASC
        LIMIT 1
        """
    )
    with session_scope() as db_session:
        row = db_session.execute(
            query,
            {
                "room_id": int(room_id),
                "discord_id": discord_id_clean,
            },
        ).mappings().first()
    if not row:
        return "", "", 0
    return (
        str(row.get("player_slotname") or "").strip(),
        str(row.get("game") or "").strip(),
        int(row["player_count"]),
    )


def _parse_archipelago_packets(raw_message: str | bytes) -> list[dict]:
    payload = raw_message.decode("utf-8", errors="replace") if isinstance(raw_message, bytes) else str(raw_message)
    try:
        decoded = json.loads(payload)
    except json.JSONDecodeError:
        return []
    if not isinstance(decoded, list):
        return []
    return [packet for packet in decoded if isinstance(packet, dict)]


async def _probe_release_connection_async(
    server_url: str,
    player_name: str,
    player_game: str,
    tag_username: str,
    room_password: str,
    expected_player_count: int,
) -> str:
    connect_payload = build_connect_payload(
        player_name=player_name,
        player_game=player_game,
        password=room_password or None,
        tag_username=tag_username,
        client_uuid=uuid.getnode(),
    )

    opened_socket = False
    try:
        async with websockets.connect(
            uri=server_url,
            open_timeout=15,
            ping_interval=20,
            ping_timeout=20,
            close_timeout=10,
        ) as ws:
            opened_socket = True
            await ws.send(json.dumps([connect_payload]))

            for _ in range(3):
                raw_message = await asyncio.wait_for(ws.recv(), timeout=6)
                packets = _parse_archipelago_packets(raw_message)
                for packet in packets:
                    cmd = str(packet.get("cmd") or "").strip()
                    if cmd == "ConnectionRefused":
                        return RELEASE_CONNECTION_PASSWORD_INVALID
                    if cmd != "Connected":
                        continue

                    if not matches_player_count(packet, expected_player_count):
                        return RELEASE_CONNECTION_ROOM_SIZE_MISMATCH
                    return RELEASE_CONNECTION_OK
    except websockets.exceptions.ConnectionClosed:
        if opened_socket:
            return RELEASE_CONNECTION_PASSWORD_INVALID
        return RELEASE_CONNECTION_ROOM_UNREACHABLE
    except (asyncio.TimeoutError, TimeoutError):
        if opened_socket:
            return RELEASE_CONNECTION_PASSWORD_INVALID
        return RELEASE_CONNECTION_ROOM_UNREACHABLE
    except (OSError, websockets.exceptions.InvalidURI, websockets.exceptions.InvalidHandshake):
        return RELEASE_CONNECTION_ROOM_UNREACHABLE
    except Exception:
        logger.warning("Release connection probe failed unexpectedly for server_url=%s", server_url, exc_info=True)
        return RELEASE_CONNECTION_ROOM_UNREACHABLE

    return RELEASE_CONNECTION_ROOM_UNREACHABLE


def validate_release_connection(
    room_id: int,
    tracker_link: str,
    room_port: int,
    requested_by_discord_id: str,
    room_password: str,
) -> str:
    room_id_value = int(room_id)
    room_port_value = int(room_port)
    if room_id_value < 1 or room_port_value < 1:
        return RELEASE_CONNECTION_ROOM_UNREACHABLE

    try:
        server_url = build_ap_server_url(tracker_link, room_port_value)
    except TrackerHostLookupError:
        logger.exception("Could not check tracker host permissions for release connection.")
        return RELEASE_CONNECTION_HOST_CHECK_FAILED
    except (ValueError, RuntimeError):
        return RELEASE_CONNECTION_ROOM_UNREACHABLE

    requested_by_value = str(requested_by_discord_id or "").strip()
    player_name, player_game, player_count = _get_release_probe_player_connection_data(
        room_id_value, requested_by_value,
    )
    if not player_name or not player_game:
        return RELEASE_CONNECTION_ROOM_UNREACHABLE

    room_password_clean = (room_password or "").strip()
    tag_username = _get_release_probe_admin_tag_name(requested_by_value)

    return asyncio.run(
        _probe_release_connection_async(
            server_url=server_url,
            player_name=player_name,
            player_game=player_game,
            tag_username=tag_username,
            room_password=room_password_clean,
            expected_player_count=player_count,
        )
    )


@dataclass(frozen=True)
class ReleasePreview:
    sphere: int | None  # None selects marked checks across all spheres.
    total: int
    fillers: int
    bugged: int
    progression: int


def _release_predicate(sphere: int | None) -> str:
    if sphere is None:
        return "check_status IN ('Filler', 'Bugged') AND NOT request_release"
    return """
        sphere = :sphere AND check_status IN ('Open', 'Filler', 'Bugged')
        AND (NOT request_release OR check_status = 'Open')
    """


def get_release_preview(room_id: int, sphere: int | None) -> ReleasePreview:
    query = text(f"""
        SELECT COUNT(*) AS total,
               COUNT(*) FILTER (WHERE check_status = 'Filler') AS fillers,
               COUNT(*) FILTER (WHERE check_status = 'Bugged') AS bugged,
               COUNT(*) FILTER (WHERE (progression & 1) <> 0) AS progression
        FROM room_items
        WHERE room_id = :room_id AND {_release_predicate(sphere)}
    """)
    with session_scope() as db_session:
        row = db_session.execute(query, {"room_id": room_id, "sphere": sphere}).mappings().one()
    return ReleasePreview(
        sphere=sphere, total=row["total"], fillers=row["fillers"], bugged=row["bugged"],
        progression=row["progression"],
    )


def request_confirmed_release(room_id: int, requested_by_discord_id: str, sphere: int | None) -> int:
    """Queue current markings across spheres, or checks in the confirmed active sphere."""
    actor = str(requested_by_discord_id or "").strip()
    if room_id < 1 or not actor or (sphere is not None and sphere < 0):
        return 0

    # A refresh can change the active sphere during the connection probe.
    # Check it in the same statement that sets the per-item request flags.
    sphere_guard = ""
    if sphere is not None:
        sphere_guard = """
            AND :sphere = (
                SELECT MIN(sphere) FROM room_items
                WHERE room_id = :room_id AND check_status IN ('Open', 'Filler', 'Bugged')
            )
        """

    query = text(f"""
        UPDATE room_items
        SET request_release = TRUE,
            check_status = CASE WHEN check_status = 'Open' THEN 'Filler' ELSE check_status END
        WHERE room_id = :room_id AND {_release_predicate(sphere)}
          {sphere_guard}
    """)
    try:
        with session_scope() as db_session:
            result = db_session.execute(query, {"room_id": room_id, "sphere": sphere})
            if result.rowcount < 1:
                return 0

            signal = db_session.execute(text("""
                UPDATE room_options
                SET release_requested_by_discord_id = :actor, view_revision = view_revision + 1
                WHERE room_id = :room_id
            """), {"room_id": room_id, "actor": actor})
            if signal.rowcount != 1:
                raise RuntimeError(f"room_options row not found for release room_id={room_id}")

            performance.record_job_requested(room_id=room_id, job_type="release", trigger_source="manual")
            return result.rowcount
    except Exception:
        logger.warning("Could not queue release for room_id=%s", room_id, exc_info=True)
        return 0
