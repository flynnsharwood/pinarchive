from sqlalchemy import URL, create_engine
from sqlalchemy.orm import sessionmaker

from .models import Base


def build_url(cfg):
    pg = cfg["postgres"]
    return URL.create(
        "postgresql+psycopg",
        username=pg["user"],
        password=pg.get("password"),
        host=pg["host"],
        port=pg["port"],
        database=pg["database"],
    )


def get_engine(cfg):
    return create_engine(build_url(cfg))


def get_session_factory(cfg):
    return sessionmaker(bind=get_engine(cfg))


def init_db(engine):
    """Create missing tables. Existing tables are left as they are."""
    Base.metadata.create_all(engine)
