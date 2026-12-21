import logging
import os
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, event, inspect

from .. import DATABASE_PATH

# import here, because create_all/alembic then creates all models that were imported.
from . import models

logger = logging.getLogger(f"{__name__}")

_ = models.Base.metadata  # touch Base so linters see usage

SQLALCHEMY_DATABASE_FILE = f"{DATABASE_PATH}/database.sqlite"
SQLALCHEMY_DATABASE_URL = f"sqlite:///{SQLALCHEMY_DATABASE_FILE}"

connect_args = {"check_same_thread": False}
engine = create_engine(SQLALCHEMY_DATABASE_URL, connect_args=connect_args)  # , echo=True)


@event.listens_for(engine, "connect")
def _set_sqlite_pragmas(dbapi_connection, _connection_record):
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA busy_timeout=5000")
    cursor.close()


def create_db_and_tables():
    db_exists = os.path.exists(SQLALCHEMY_DATABASE_FILE)
    inspector = inspect(engine)  # creates empty db, so db file check needs to be before!

    cfg_path = Path(__file__).parent / "alembic" / "alembic.ini"
    alembic_cfg = Config(cfg_path)
    alembic_cfg.set_main_option("sqlalchemy.url", SQLALCHEMY_DATABASE_URL)
    alembic_cfg.set_main_option("script_location", str(Path(Path(__file__).parent.absolute(), "alembic")))

    # Check if Alembic has already stamped the DB
    if not db_exists:
        logger.info("Initialize empty SQLite database.")
        command.upgrade(alembic_cfg, "head")
    elif not inspector.has_table("alembic_version"):
        logger.info("Existing database found. Stamping it and initialize the alembic version table.")
        # we can stamp because there has been only 1 database out in production until today.
        command.stamp(alembic_cfg, "7e0d6dfb1b1d")
        command.upgrade(alembic_cfg, "head")
    else:
        logger.info("Existing database found. Checking for migrations.")
        command.upgrade(alembic_cfg, "head")
