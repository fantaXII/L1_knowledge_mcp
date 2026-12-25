"""SQLite 연결 (spec §3.1)."""
import sqlite3


def connect(path) -> sqlite3.Connection:
    connection = sqlite3.connect(str(path))
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout=5000")
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA foreign_keys=ON")
    return connection


def attach(connection, path, name: str):
    """두 DB를 함께 조회할 때만 쓴다. name은 cases_db 또는 search_db."""
    if name not in ("cases_db", "search_db"):
        raise ValueError(f"unknown attach name: {name}")
    connection.execute(f"ATTACH DATABASE ? AS {name}", (str(path),))
