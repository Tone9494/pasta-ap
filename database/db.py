from contextlib import contextmanager
from pathlib import Path
import sys

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from shared.config import get_database_url as get_shared_database_url


class Base(DeclarativeBase):
    pass


def create_db_engine():
    database_url = get_shared_database_url(project_root=PROJECT_ROOT)
    return create_engine(database_url, future=True, pool_pre_ping=True)


engine = create_db_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


@contextmanager
def session_scope():
    session: Session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def init_db() -> None:
    import database.models  # noqa: F401

    from database.room_tables import require_shared_storage

    with engine.connect() as connection:
        require_shared_storage(connection.exec_driver_sql)
    Base.metadata.create_all(bind=engine)
