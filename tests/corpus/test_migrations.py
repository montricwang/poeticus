"""版本化 migration runner 只执行未应用版本，绝不重复执行既有 DDL。"""
from contextlib import nullcontext
from types import SimpleNamespace

from scripts.corpus import db_import


class FakeMigrationConnection:
    def __init__(self, versions):
        self.versions = set(versions)
        self.executed = []

    def transaction(self):
        return nullcontext()

    def execute(self, statement, args=()):
        self.executed.append((statement, args))
        if statement == "SELECT version FROM schema_migrations":
            return SimpleNamespace(fetchall=lambda: [(v,) for v in self.versions])
        if statement.startswith("INSERT INTO schema_migrations"):
            self.versions.add(args[0])
        return SimpleNamespace(fetchall=lambda: [])


ALL = {"0001_corpus", "0002_cipai", "0003_yusheng_title", "0004_ai_daily_quotas", "0005_ai_ip_daily_quotas", "0006_app_users", "0007_private_conversations", "0008_memory_cutoff", "0009_reader_memory", "0010_memory_jobs"}


def _ddl(conn):
    return [sql for sql, _ in conn.executed if "ALTER TABLE poems" in sql]


def test_existing_0001_database_applies_two_renames_and_ai_quota_once():
    conn = FakeMigrationConnection(["0001_corpus"])
    db_import.migrate(conn)
    assert conn.versions == ALL
    applied_sql = _ddl(conn)
    assert len(applied_sql) == 2
    assert "RENAME COLUMN tune TO cipai" in applied_sql[0]
    assert "ALTER INDEX idx_poems_tune_order" in applied_sql[0]
    assert "RENAME COLUMN yusheng TO yusheng_title" in applied_sql[1]
    before = len(conn.executed)
    db_import.migrate(conn)
    assert not any("ALTER TABLE poems" in sql for sql, _ in conn.executed[before:])


def test_existing_0002_database_applies_yusheng_and_ai_quota():
    conn = FakeMigrationConnection(["0001_corpus", "0002_cipai"])
    db_import.migrate(conn)
    assert conn.versions == ALL
    assert len(_ddl(conn)) == 1
    assert "RENAME COLUMN yusheng TO yusheng_title" in _ddl(conn)[0]


def test_fresh_database_applies_all_migrations_in_sequence():
    conn = FakeMigrationConnection([])
    db_import.migrate(conn)
    assert conn.versions == ALL
    ddl = [sql for sql, _ in conn.executed if "CREATE TABLE poems" in sql]
    assert len(ddl) == 1
    assert [sql for sql, _ in conn.executed if "ALTER TABLE poems" in sql] == [
        next(sql for sql, _ in conn.executed if "RENAME COLUMN tune TO cipai" in sql),
        next(sql for sql, _ in conn.executed if "RENAME COLUMN yusheng TO yusheng_title" in sql),
    ]



def test_existing_0003_database_adds_quota_and_user_tables():
    conn = FakeMigrationConnection(["0001_corpus", "0002_cipai", "0003_yusheng_title"])
    db_import.migrate(conn)
    assert conn.versions == ALL
    assert len(_ddl(conn)) == 0
    assert any("CREATE TABLE ai_daily_quotas" in sql for sql, _ in conn.executed)
    assert any("CREATE TABLE app_users" in sql for sql, _ in conn.executed)


def test_existing_0004_database_adds_only_ip_quota_table():
    conn = FakeMigrationConnection(["0001_corpus", "0002_cipai", "0003_yusheng_title", "0004_ai_daily_quotas"])
    db_import.migrate(conn)
    assert conn.versions == ALL
    assert len(_ddl(conn)) == 0
    assert any("CREATE TABLE ai_ip_daily_quotas" in sql for sql, _ in conn.executed)


def test_existing_0005_database_only_adds_user_identity():
    conn = FakeMigrationConnection(ALL - {"0006_app_users", "0007_private_conversations", "0008_memory_cutoff", "0009_reader_memory", "0010_memory_jobs"})
    db_import.migrate(conn)
    assert conn.versions == ALL
    ddl = [sql for sql, _ in conn.executed if sql.startswith("-- 迁移") or "CREATE TABLE app_users" in sql]
    assert len(ddl) == 1
    assert "CREATE TABLE app_users" in ddl[0]
    assert len(_ddl(conn)) == 0


def test_existing_0006_database_only_adds_private_conversations():
    conn = FakeMigrationConnection(ALL - {"0007_private_conversations", "0008_memory_cutoff", "0009_reader_memory", "0010_memory_jobs"})
    db_import.migrate(conn)
    assert conn.versions == ALL
    ddl = [sql for sql, _ in conn.executed if "CREATE TABLE app_conversations" in sql]
    assert len(ddl) == 1
    assert "CREATE TABLE app_messages" in ddl[0]
    assert "ALTER TABLE app_users" in ddl[0]


def test_existing_0007_database_adds_memory_cutoff():
    conn = FakeMigrationConnection(ALL - {"0008_memory_cutoff", "0009_reader_memory", "0010_memory_jobs"})
    db_import.migrate(conn)
    assert conn.versions == ALL
    ddl = [sql for sql, _ in conn.executed if "ADD COLUMN memory_reset_at" in sql]
    assert len(ddl) == 1
    assert "ALTER TABLE app_users" in ddl[0]
