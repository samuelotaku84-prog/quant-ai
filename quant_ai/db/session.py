from __future__ import annotations

from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from quant_ai.config import get_settings
from quant_ai.db.models import AuditLog, Base


@lru_cache
def get_engine(url: str | None = None):
    return create_engine(url or get_settings().database_url, pool_pre_ping=True, future=True)


MIGRATIONS = [
    # (tabela, coluna, DDL) — colunas adicionadas após a v0.1; aplicadas se ainda não existirem
    ("signals", "tier", "ALTER TABLE signals ADD COLUMN tier VARCHAR(20) DEFAULT 'APROVADA'"),
    ("scanner_snapshots", None, None),
]


def init_db(url: str | None = None) -> None:
    from sqlalchemy import inspect, text
    eng = get_engine(url)
    Base.metadata.create_all(eng)
    insp = inspect(eng)
    with eng.begin() as c:
        for table, col, ddl in MIGRATIONS:
            if col and col not in {x["name"] for x in insp.get_columns(table)}:
                c.execute(text(ddl))
        if eng.dialect.name == "postgresql":
            c.execute(text("ALTER TABLE scanner_snapshots ALTER COLUMN timeframe TYPE varchar(60)"))


@contextmanager
def session_scope(url: str | None = None):
    s: Session = sessionmaker(get_engine(url), expire_on_commit=False)()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def audit(s: Session, actor: str, action: str, entity: str, **details) -> None:
    s.add(AuditLog(actor=actor, action=action, entity=entity, details=details))
