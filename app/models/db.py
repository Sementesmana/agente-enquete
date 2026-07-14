"""
Wrapper de conexão PostgreSQL — banco-mana, schema enquete.

Pool simples via psycopg2 (sem ORM — queries específicas, ORM seria overkill).
O schema é parametrizado via CONFIG.DB_SCHEMA e injetado no search_path de cada
conexão, então o SQL das migrations e dos services não precisa qualificar schema.
"""

from __future__ import annotations

import logging
import os
from contextlib import contextmanager
from typing import Iterator

import psycopg2
import psycopg2.extras
from psycopg2.pool import SimpleConnectionPool

from app import config

log = logging.getLogger(__name__)

_pool: SimpleConnectionPool | None = None


def init_pool(minconn: int = 1, maxconn: int = 5) -> None:
    """Inicializa o pool de conexões no startup."""
    global _pool
    if _pool is not None:
        return
    cfg = config.get()
    _pool = SimpleConnectionPool(
        minconn=minconn,
        maxconn=maxconn,
        dsn=cfg.BANCO_MANA_URL,
        connect_timeout=10,
    )
    log.info("[DB] pool inicializado (min=%d, max=%d, schema=%s)", minconn, maxconn, cfg.DB_SCHEMA)


@contextmanager
def conexao() -> Iterator[psycopg2.extensions.connection]:
    """Context manager — pega conexão do pool, seta search_path e devolve sempre."""
    if _pool is None:
        init_pool()
    assert _pool is not None
    cfg = config.get()
    conn = _pool.getconn()
    try:
        with conn.cursor() as c:
            # search_path com o schema do agente + public (whitelist: schema validado abaixo)
            c.execute(f"SET search_path TO {_schema_safe(cfg.DB_SCHEMA)}, public")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        _pool.putconn(conn)


def _schema_safe(schema: str) -> str:
    """Whitelist de chars no nome do schema — evita injeção no SET search_path."""
    import re
    if not re.match(r"^[a-z_][a-z0-9_]*$", schema or ""):
        raise RuntimeError(f"[DB] DB_SCHEMA inválido: {schema!r}")
    return schema


@contextmanager
def cursor(dict_cursor: bool = True) -> Iterator[psycopg2.extensions.cursor]:
    """Atalho — pega cursor (RealDictCursor por padrão)."""
    with conexao() as conn:
        factory = psycopg2.extras.RealDictCursor if dict_cursor else None
        cur = conn.cursor(cursor_factory=factory)
        try:
            yield cur
        finally:
            cur.close()


def healthcheck() -> bool:
    """Retorna True se o banco responde."""
    try:
        with cursor(dict_cursor=False) as cur:
            cur.execute("SELECT 1")
            cur.fetchone()
        return True
    except Exception as e:
        log.error("[DB] healthcheck falhou: %s", e)
        return False


def run_migrations(sql_path_or_dir: str) -> None:
    """
    Executa os .sql de um diretório (ou 1 arquivo) EM ORDEM, cada um UMA vez, via
    tabela de controle `<schema>.schema_migrations`. O placeholder {{SCHEMA}} no SQL
    é substituído por CONFIG.DB_SCHEMA.

    Antes rodava tudo a cada boot (idempotência frágil): o 001 recriava a view
    `v_alertas_abertos` e o 002 já a evoluiu (add colunas) → "cannot drop columns
    from view" na RE-execução do 001. Com o controle, cada migration roda uma vez.

    Backfill schema-agnóstico: se a tabela de controle é criada agora (vazia) mas o
    schema já tem outras tabelas (boot anterior já migrou), marca todas as migrations
    atuais como aplicadas. DB novo roda tudo na ordem, 1x cada.
    """
    cfg = config.get()
    schema = _schema_safe(cfg.DB_SCHEMA)   # validado (regex) — seguro interpolar

    if os.path.isdir(sql_path_or_dir):
        arquivos = sorted(
            os.path.join(sql_path_or_dir, f)
            for f in os.listdir(sql_path_or_dir)
            if f.endswith(".sql")
        )
    elif os.path.exists(sql_path_or_dir):
        arquivos = [sql_path_or_dir]
    else:
        log.warning("[DB] migration path não encontrado: %s", sql_path_or_dir)
        return

    # Tabela de controle + backfill (1 transação).
    with cursor(dict_cursor=False) as cur:
        cur.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
        cur.execute(
            f"CREATE TABLE IF NOT EXISTS {schema}.schema_migrations ("
            " filename TEXT PRIMARY KEY,"
            " applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW())"
        )
        cur.execute(f"SELECT COUNT(*) FROM {schema}.schema_migrations")
        controle_vazio = cur.fetchone()[0] == 0
        cur.execute(
            "SELECT COUNT(*) FROM information_schema.tables"
            " WHERE table_schema = %s AND table_name <> 'schema_migrations'",
            (schema,),
        )
        schema_preexistente = cur.fetchone()[0] > 0
        if controle_vazio and schema_preexistente:
            for sql_file in arquivos:
                cur.execute(
                    f"INSERT INTO {schema}.schema_migrations (filename)"
                    " VALUES (%s) ON CONFLICT (filename) DO NOTHING",
                    (os.path.basename(sql_file),),
                )
            log.info(
                "[DB] backfill: %d migrations marcadas como aplicadas (schema %s preexistente)",
                len(arquivos), schema,
            )

    # Conjunto já aplicado.
    with cursor(dict_cursor=False) as cur:
        cur.execute(f"SELECT filename FROM {schema}.schema_migrations")
        aplicadas = {r[0] for r in cur.fetchall()}

    for sql_file in arquivos:
        nome = os.path.basename(sql_file)
        if nome in aplicadas:
            continue
        try:
            with open(sql_file, "r", encoding="utf-8") as f:
                sql = f.read().replace("{{SCHEMA}}", schema)
            with cursor(dict_cursor=False) as cur:
                cur.execute(sql)                       # migration + registro na MESMA
                cur.execute(                           # transação (cursor() commita no fim)
                    f"INSERT INTO {schema}.schema_migrations (filename)"
                    " VALUES (%s) ON CONFLICT (filename) DO NOTHING",
                    (nome,),
                )
            log.info("[DB] migration aplicada: %s", nome)
        except Exception as e:
            log.error("[DB] migration %s falhou: %s", nome, e)
