import logging

from sqlalchemy import text

from shared import sync_intervals as intervals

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
        INSERT INTO room_options (tracker_uid, room_id, request_update, in_logic_visibility)
        VALUES (
            :tracker_uid,
            :room_id,
            FALSE,
            'disabled'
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
        INSERT INTO room_options (tracker_uid, room_id, request_update, in_logic_visibility)
        VALUES (
            :tracker_uid,
            :room_id,
            TRUE,
            'disabled'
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
        logger.warning("Could not extract tracker UID for room_id=%s", room_id)
        return False

    query = text(
        """
        INSERT INTO room_options (tracker_uid, room_id, request_cheesy, in_logic_visibility)
        SELECT :tracker_uid, id, TRUE, 'disabled' FROM tracked_rooms
        WHERE id = :room_id AND room_status IN ('ready', 'stale')
        ON CONFLICT (room_id) DO UPDATE
            SET tracker_uid = EXCLUDED.tracker_uid, request_cheesy = TRUE
            WHERE room_options.request_cheesy = FALSE
        """
    )
    try:
        with session_scope() as db_session:
            result = db_session.execute(query, {"tracker_uid": tracker_uid, "room_id": int(room_id)})
            if result.rowcount == 0:
                # Joining an existing request is also a successful submission.
                return bool(db_session.execute(text(
                    "SELECT request_cheesy FROM room_options WHERE room_id = :room_id"
                ), {"room_id": int(room_id)}).scalar())
            performance.record_job_requested(room_id=int(room_id), job_type="cheesy_sync", trigger_source="manual")
    except Exception:
        logger.warning("Could not request Cheesy sync for room_id=%s", room_id, exc_info=True)
        return False
    return True


def request_cheesy_on_admin_open(room_id: int) -> bool:
    # Eligibility and enqueueing are one conditional write across all web workers.
    query = text(
        """
        UPDATE room_options ro SET request_cheesy = TRUE
        FROM tracked_rooms tr
        WHERE ro.room_id = :room_id AND tr.id = ro.room_id
          AND tr.room_status IN ('ready', 'stale') AND ro.request_cheesy = FALSE
          AND ro.cheesy_tracker_id ~ '[^[:space:]]'
          AND (ro.cheesy_retry_after IS NULL OR ro.cheesy_retry_after <= NOW())
          AND (ro.last_cheesy_sync_at IS NULL OR ro.last_cheesy_sync_at <= NOW() - :interval)
        """
    )
    with session_scope() as db_session:
        result = db_session.execute(query, {"room_id": int(room_id), "interval": intervals.CHEESY_ADMIN_INTERVAL})
        if result.rowcount != 1:
            return False
        performance.record_job_requested(room_id=int(room_id), job_type="cheesy_sync", trigger_source="admin_open")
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
        SELECT request_cheesy, last_cheesy_sync_at, cheesy_retry_after IS NOT NULL AS failed,
               cheesy_tracker_id ~ '[^[:space:]]' AS linked
        FROM room_options
        WHERE room_id = :room_id
        """
    )
    with session_scope() as db_session:
        try:
            row = db_session.execute(query, {"room_id": int(room_id)}).mappings().first()
        except Exception:
            logger.warning("Could not load Cheesy sync state for room_id=%s", room_id, exc_info=True)
            return {"request_pending": False, "read_ok": False}
    if not row:
        return {"request_pending": False}
    last_sync = row.get("last_cheesy_sync_at")
    return {
        "request_pending": bool(row.get("request_cheesy")),
        "last_sync": last_sync.isoformat() if last_sync else None,
        "failed": bool(row.get("failed")),
        "linked": bool(row.get("linked")),
    }
