import logging

from sqlalchemy import text

from features.core import checks, performance
from database.db import session_scope


logger = logging.getLogger(__name__)


def ensure_room_update_row(room_id: int, tracker_link: str) -> bool:
    if int(room_id) < 1 or not tracker_link:
        return False

    tracker_uid = checks.extract_tracker_uid(tracker_link)
    if not tracker_uid:
        logger.warning("Could not extract tracker UID from link=%s", tracker_link)
        return False

    query = text(
        """
        INSERT INTO room_options (tracker_uid, room_id, request_update)
        VALUES (
            :tracker_uid,
            :room_id,
            FALSE
        )
        ON CONFLICT (room_id) DO NOTHING
        """
    )

    with session_scope() as db_session:
        try:
            db_session.execute(
                query,
                {
                    "tracker_uid": tracker_uid,
                    "room_id": int(room_id),
                },
            )
        except Exception:
            logger.warning(
                "Could not ensure room_options row for room_id=%s tracker_uid=%s",
                room_id,
                tracker_uid,
                exc_info=True,
            )
            return False

    return True


def request_location_sync(room_id: int, tracker_link: str) -> bool:
    if int(room_id) < 1 or not tracker_link:
        return False

    tracker_uid = checks.extract_tracker_uid(tracker_link)
    if not tracker_uid:
        logger.warning("Could not extract tracker UID from link=%s", tracker_link)
        return False

    query = text(
        """
        INSERT INTO room_options (tracker_uid, room_id, request_update)
        VALUES (
            :tracker_uid,
            :room_id,
            TRUE
        )
        ON CONFLICT (room_id) DO UPDATE
            SET tracker_uid = EXCLUDED.tracker_uid,
                request_update = TRUE
        """
    )

    with session_scope() as db_session:
        try:
            db_session.execute(
                query,
                {
                    "tracker_uid": tracker_uid,
                    "room_id": int(room_id),
                },
            )
            performance.record_job_requested(
                room_id=int(room_id),
                job_type="refresh",
                trigger_source="manual",
            )
        except Exception:
            logger.warning(
                "Could not set location update request_update flag for room_id=%s tracker_uid=%s",
                room_id,
                tracker_uid,
                exc_info=True,
            )
            return False

    return True


def request_cheesy_claim_sync(room_id: int, tracker_link: str) -> bool:
    if int(room_id) < 1 or not tracker_link:
        return False

    tracker_uid = checks.extract_tracker_uid(tracker_link)
    if not tracker_uid:
        logger.warning("Could not extract tracker UID from link=%s", tracker_link)
        return False

    query = text(
        """
        INSERT INTO room_options (tracker_uid, room_id, request_cheesy)
        VALUES (
            :tracker_uid,
            :room_id,
            TRUE
        )
        ON CONFLICT (room_id) DO UPDATE
            SET tracker_uid = EXCLUDED.tracker_uid,
                request_cheesy = TRUE
        """
    )

    with session_scope() as db_session:
        try:
            db_session.execute(
                query,
                {
                    "tracker_uid": tracker_uid,
                    "room_id": int(room_id),
                },
            )
            performance.record_job_requested(
                room_id=int(room_id),
                job_type="cheesy_sync",
                trigger_source="manual",
            )
        except Exception:
            logger.warning(
                "Could not set Cheesy claim request_cheesy flag for room_id=%s tracker_uid=%s",
                room_id,
                tracker_uid,
                exc_info=True,
            )
            return False

    return True


def get_room_update_state(room_id: int) -> dict[str, object]:
    if int(room_id) < 1:
        return {"read_ok": False, "has_row": False, "request_pending": False, "last_update": None}

    query = text(
        """
        SELECT request_update, last_update, view_revision
        FROM room_options
        WHERE room_id = :room_id
        """
    )
    with session_scope() as db_session:
        try:
            row = db_session.execute(query, {"room_id": int(room_id)}).mappings().first()
        except Exception:
            logger.warning("Could not load update state for room_id=%s", room_id, exc_info=True)
            return {"read_ok": False, "has_row": False, "request_pending": False, "last_update": None}
    if not row:
        return {"read_ok": True, "has_row": False, "request_pending": False, "last_update": None}
    return {
        "read_ok": True,
        "has_row": True,
        "request_pending": bool(row.get("request_update")),
        "last_update": row.get("last_update"),
        "view_revision": int(row.get("view_revision") or 0),
    }


def get_room_cheesy_sync_state(room_id: int) -> dict[str, object]:
    if int(room_id) < 1:
        return {"request_pending": False}

    query = text(
        """
        SELECT request_cheesy
        FROM room_options
        WHERE room_id = :room_id
        """
    )
    with session_scope() as db_session:
        try:
            row = db_session.execute(query, {"room_id": int(room_id)}).mappings().first()
        except Exception:
            logger.warning("Could not load Cheesy sync state for room_id=%s", room_id, exc_info=True)
            return {"request_pending": False}
    if not row:
        return {"request_pending": False}
    return {"request_pending": bool(row.get("request_cheesy"))}
