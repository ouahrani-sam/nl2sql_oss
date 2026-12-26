"""Copies a SQLite file (.db) into an empty PostgreSQL database.

SQLite does not enforce types, so the type of each column is decided from its values.
Names become lowercase_with_underscores, which language models write without mistakes.
"""
import io
import json
import re
import sqlite3
from datetime import datetime

from psycopg2 import sql

DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2}(\.\d{1,6})?)?$")
TIMESTAMP_TZ = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2}(\.\d{1,6})?)?(Z|[+-]\d{2}:?\d{2})$")
BATCH = 5000


class ImportFailed(Exception):
    """Carries a message for the administrator."""


def snake(name: str) -> str:
    name = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", name))
    name = re.sub(r"[^0-9a-zà-öø-ÿ_]+", "_", name.lower()).strip("_") or "x"
    return (f"_{name}" if name[0].isdigit() else name)[:55]


def unique_names(names) -> dict[str, str]:
    result, used = {}, set()
    for name in names:
        base = candidate = snake(name)
        number = 2
        while candidate in used:
            candidate, number = f"{base}_{number}", number + 1
        used.add(candidate)
        result[name] = candidate
    return result


def value_kind(value) -> str | None:
    """Kind of one SQLite value; used inside SQLite to scan whole columns."""
    if value is None:
        return None
    if isinstance(value, int):
        return "flag" if value in (0, 1) else "int" if -2**63 <= value < 2**63 else "text"
    if isinstance(value, float):
        return "float"
    if isinstance(value, bytes):
        return "blob"
    text = value.strip()
    if text[:1] in "{[" and text[-1:] in "}]" and text:
        try:
            json.loads(text)
            return "json"
        except ValueError:
            return "text"
    for pattern, kind in ((DATE, "date"), (TIMESTAMP, "timestamp"), (TIMESTAMP_TZ, "timestamptz")):
        if pattern.match(value):
            try:
                datetime.fromisoformat(value.replace("Z", "+00:00"))
                return kind
            except ValueError:
                return "text"
    return "text"


def column_type(kinds: set, declared: str) -> str:
    declared = declared.upper()
    if not kinds:  # empty column: only the declared type is known
        for word, pg in (("JSON", "jsonb"), ("BOOL", "boolean"), ("INT", "bigint"), ("TIMESTAMP", "timestamp"),
                         ("DATETIME", "timestamp"), ("DATE", "date"), ("DEC", "numeric"), ("NUM", "numeric"),
                         ("REAL", "double precision"), ("FLOA", "double precision"), ("DOUB", "double precision")):
            if word in declared:
                return pg
        return "text"
    if kinds == {"flag"} and "BOOL" in declared:
        return "boolean"
    if kinds <= {"flag", "int"}:
        return "bigint"
    if kinds <= {"flag", "int", "float"}:
        return "numeric" if "DEC" in declared or "NUM" in declared else "double precision"
    if kinds == {"json"}:
        return "jsonb"
    if kinds == {"date"}:
        return "date"
    if kinds <= {"date", "timestamp"}:
        return "timestamp"
    if kinds <= {"date", "timestamp", "timestamptz"}:
        return "timestamptz"
    return "bytea" if kinds == {"blob"} else "text"


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _csv(value, pg_type: str) -> str:
    if value is None:
        return ""
    if pg_type == "boolean":
        return "t" if value else "f"
    if isinstance(value, bytes):
        value = "\\x" + value.hex() if pg_type == "bytea" else value.decode("utf-8", "replace")
    text = str(value).replace("\x00", "")
    if pg_type == "jsonb":
        text = text.replace("\\u0000", "")
    return '"' + text.replace('"', '""') + '"'


def import_sqlite(path: str, conn, progress=lambda share, text: None) -> list[str]:
    """Returns the notes to show to the administrator."""
    notes = []
    try:
        source = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)
        source.execute("PRAGMA trusted_schema = OFF")
        source.text_factory = lambda b: b.decode("utf-8", "replace")
        if source.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
            raise ImportFailed("This SQLite file is damaged")
        found = source.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
                               "ORDER BY name").fetchall()
    except sqlite3.DatabaseError as error:
        raise ImportFailed(f"This SQLite file cannot be read: {error}") from None
    try:
        virtual = [n for n, s in found if (s or "").upper().startswith("CREATE VIRTUAL")]
        tables = [n for n, _ in found if not any(n == v or n.startswith(f"{v}_") for v in virtual)]
        if virtual:
            notes.append(f"Search indexes were left out: {', '.join(virtual)}")
        if not tables:
            raise ImportFailed("This file contains no table")
        source.create_function("value_kind", 1, value_kind, deterministic=True)
        names, columns = unique_names(tables), {}
        with conn.cursor() as cur:
            for number, table in enumerate(tables):
                progress(number / len(tables), f"{names[table]}")
                columns[table] = _copy_table(source, cur, table, names[table], notes)
            _add_foreign_keys(source, cur, tables, names, columns, notes)
        conn.commit()
    except sqlite3.DatabaseError as error:
        raise ImportFailed(f"This SQLite file cannot be read: {error}") from None
    finally:
        source.close()
    return notes


def _copy_table(source, cur, table, target, notes):
    info = [r for r in source.execute(f"PRAGMA table_info({_q(table)})")]
    if not info:
        return {}
    fields = unique_names([r[1] for r in info])
    types = {}
    for _, name, declared, *_ in info:
        kinds = {r[0] for r in source.execute(f"SELECT DISTINCT value_kind({_q(name)}) FROM {_q(table)}")} - {None}
        types[name] = column_type(kinds, declared or "")
        if len(kinds) > 1 and types[name] == "text" and kinds & {"int", "float", "flag"}:
            notes.append(f"{target}.{fields[name]} mixes numbers and text: it was kept as text")
    cur.execute(sql.SQL("CREATE TABLE public.{} ({})").format(sql.Identifier(target), sql.SQL(", ").join(
        sql.SQL("{} {}").format(sql.Identifier(fields[n]), sql.SQL(t)) for n, t in types.items())))
    copy = sql.SQL("COPY public.{} FROM STDIN WITH (FORMAT csv, NULL '')").format(sql.Identifier(target)).as_string(cur)
    rows = source.execute(f"SELECT {', '.join(_q(n) for n in types)} FROM {_q(table)}")
    kinds = list(types.values())
    while batch := rows.fetchmany(BATCH):
        # with a single column, an empty line would be ignored by COPY: '""' is an empty text, \N is not needed
        text = "\n".join(",".join(_csv(v, k) for v, k in zip(row, kinds)) for row in batch) + "\n"
        cur.copy_expert(copy, io.StringIO(text))
    keys = [r[1] for r in sorted((r for r in info if r[5]), key=lambda r: r[5])]
    if keys:
        _try(cur, sql.SQL("ALTER TABLE public.{} ADD PRIMARY KEY ({})").format(
            sql.Identifier(target), sql.SQL(", ").join(sql.Identifier(fields[k]) for k in keys)),
            notes, f"The primary key of {target} was not kept: some rows have the same key")
    return {"fields": fields, "types": types, "keys": keys}


def _add_foreign_keys(source, cur, tables, names, columns, notes):
    by_lower = {t.lower(): t for t in tables}
    for table in tables:
        for _, _, parent, column, ref, *_ in source.execute(f"PRAGMA foreign_key_list({_q(table)})").fetchall():
            parent = by_lower.get(parent.lower())
            if not parent or not columns.get(parent):
                continue
            own = {c.lower(): f for c, f in columns[table]["fields"].items()}
            others = {c.lower(): f for c, f in columns[parent]["fields"].items()}
            ref = ref or (columns[parent]["keys"] or [""])[0]
            if column.lower() in own and ref.lower() in others:
                _try(cur, sql.SQL("ALTER TABLE public.{} ADD FOREIGN KEY ({}) REFERENCES public.{} ({})").format(
                    sql.Identifier(names[table]), sql.Identifier(own[column.lower()]), sql.Identifier(names[parent]),
                    sql.Identifier(others[ref.lower()])), notes,
                    f"The link {names[table]}.{own[column.lower()]} was not kept: some rows point to nothing")


def _try(cur, statement, notes, note):
    import psycopg2
    cur.execute("SAVEPOINT attempt")
    try:
        cur.execute(statement)
    except psycopg2.Error:
        cur.execute("ROLLBACK TO SAVEPOINT attempt")
        notes.append(note)
