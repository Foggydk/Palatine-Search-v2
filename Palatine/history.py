"""Переносим между запусками только идентификаторы публикаций и даты."""
import json
import sqlite3
from contextlib import closing
from datetime import datetime

SCHEMA = """CREATE TABLE IF NOT EXISTS signals(
    source TEXT, key TEXT, first TEXT, last TEXT, data TEXT, PRIMARY KEY(source,key))"""


def restore(path, database):
    records = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(records, list) or not records:
        raise ValueError("Пустая или повреждённая история")
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(SCHEMA)
        for source, key, first, last in records:
            if not source or not key or datetime.fromisoformat(first) > datetime.fromisoformat(last):
                raise ValueError("Некорректная запись истории")
            db.execute("INSERT INTO signals VALUES (?,?,?,?,NULL)", (source,key,first,last))


def save(database, path):
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute("SELECT source,key,first,last FROM signals ORDER BY source,key").fetchall()
    if not rows:
        raise ValueError("Отказ от записи пустой истории")
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)
