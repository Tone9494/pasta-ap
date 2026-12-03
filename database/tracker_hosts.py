import psycopg


class TrackerHostLookupError(Exception):
    pass


def tracker_host_exists(hostname: str, *, connection=None) -> bool:
    if connection is not None:
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT EXISTS(SELECT 1 FROM tracker_hosts WHERE hostname = %s)",
                    (hostname,),
                )
                return bool(cursor.fetchone()[0])
        except psycopg.Error as exc:
            raise TrackerHostLookupError("Tracker host permissions could not be checked.") from exc

    from sqlalchemy import text
    from sqlalchemy.exc import SQLAlchemyError

    from database.db import session_scope

    try:
        with session_scope() as session:
            return bool(session.execute(
                text("SELECT EXISTS(SELECT 1 FROM tracker_hosts WHERE hostname = :hostname)"),
                {"hostname": hostname},
            ).scalar_one())
    except SQLAlchemyError as exc:
        raise TrackerHostLookupError("Tracker host permissions could not be checked.") from exc
