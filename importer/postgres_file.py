"""Loads a PostgreSQL export (.sql, .dump) into an empty database.

The file is executed statement by statement by an account without privileges, never by psql, whose
commands can start programs. Accounts, rights and policies of the original server are ignored.
"""
import os
import re
import subprocess

import psycopg2

from importer.sqlite_file import ImportFailed

TOKEN = re.compile(r"'|\"|--|/\*|\$(?:[A-Za-z_]\w*)?\$|;|\\|\(|\)")
IGNORED = re.compile(r"""^(BEGIN|COMMIT|ROLLBACK|END\b|START\s+TRANSACTION|GRANT|REVOKE|SECURITY\s+LABEL|REASSIGN|LOCK
    |SET\s+(ROLE|SESSION\s+AUTHORIZATION|client_encoding)|RESET|VACUUM|ANALYZE
    |CREATE\s+(POLICY|PUBLICATION|SUBSCRIPTION|EVENT\s+TRIGGER|SERVER|USER|ROLE|GROUP|DATABASE|TABLESPACE|FOREIGN\s+DATA)
    |ALTER\s+(DATABASE|ROLE|USER|GROUP|PUBLICATION|SUBSCRIPTION|DEFAULT\s+PRIVILEGES|EVENT|POLICY|SYSTEM)
    |DROP\s+(DATABASE|ROLE|USER|POLICY)|COMMENT\s+ON\s+(EXTENSION|DATABASE|ROLE|POLICY)
    |ALTER\s+[^;']*\sOWNER\s+TO\s
    |ALTER\s+TABLE\s+[^;']*\s(ENABLE|FORCE|DISABLE|NO\s+FORCE)\s+ROW\s+LEVEL\s+SECURITY)""", re.I | re.X)
# These may fail without losing any data
OPTIONAL = re.compile(r"""^(SET|SELECT|COMMENT|DROP|REFRESH|DO|CLUSTER|CREATE\s+(OR\s+REPLACE\s+)?(EXTENSION|SCHEMA|(UNIQUE\s+)?INDEX
    |(CONSTRAINT\s+)?TRIGGER|FUNCTION|PROCEDURE|AGGREGATE|OPERATOR|RULE|STATISTICS|CAST|COLLATION|TEXT\s+SEARCH|FOREIGN
    |(RECURSIVE\s+)?VIEW|MATERIALIZED\s+VIEW)|ALTER\s+(INDEX|FUNCTION|SEQUENCE|VIEW|MATERIALIZED|EXTENSION|TYPE)
    |ALTER\s+TABLE\s+[^;']*\s(ADD\s+CONSTRAINT|CLUSTER|REPLICA|ENABLE|DISABLE|ATTACH|SET\s+STATISTICS))""", re.I | re.X)
COPY = re.compile(r"^COPY\s.+\sFROM\s+stdin\b", re.I | re.S)
LEADING_COMMENTS = re.compile(r"^(?:\s+|--[^\n]*(?:\n|$)|/\*.*?\*/)+", re.S)


class CopyData:
    """The lines that follow COPY ... FROM stdin, up to the line \\."""

    def __init__(self, lines):
        self.lines, self.done, self.rest = lines, False, ""

    def read(self, size=-1):
        parts, length = [self.rest], len(self.rest)
        while not self.done and length < max(size, 1):
            line = next(self.lines, None)
            if line is None:
                raise ImportFailed("The file is incomplete: it stops in the middle of a table")
            if line.rstrip("\n") == "\\.":
                self.done = True
            else:
                parts.append(line)
                length += len(line)
        text = "".join(parts)
        self.rest = text[size:] if size >= 0 else ""
        return text[:size] if size >= 0 else text


def statements(lines):
    """Yields complete SQL statements from an iterator of lines."""
    buffer, mode, closing, escapes, depth = [], None, "", False, 0
    for line in lines:
        if mode is None and line.startswith(("\\restrict", "\\unrestrict")) \
                and not LEADING_COMMENTS.sub("", "".join(buffer)).strip():
            continue  # written by recent versions of pg_dump
        position = start = 0
        while True:
            if mode == "text":  # inside '...', "..." or $tag$...$tag$
                end = line.find(closing, position)
                if escapes:
                    slash = line.find("\\", position)
                    if slash != -1 and (end == -1 or slash < end):
                        position = slash + 2
                        continue
                if end == -1:
                    break
                position, mode = end + len(closing), None
            elif mode == "comment":
                end = line.find("*/", position)
                if end == -1:
                    break
                position, mode = end + 2, None
            else:
                token = TOKEN.search(line, position)
                if not token:
                    break
                position, text = token.end(), token.group()
                before = line[:token.start()]
                if text == "--":
                    break
                if text == "/*":
                    mode = "comment"
                elif text == "(":
                    depth += 1
                elif text == ")":
                    depth = max(depth - 1, 0)
                elif text == "\\":
                    raise ImportFailed("This file contains psql commands, which are not accepted. Export it with pg_dump")
                elif text == ";":
                    if depth == 0:
                        buffer.append(line[start:position])
                        yield "".join(buffer)
                        buffer, start = [], position
                elif text[0] != "$" or not re.search(r"[\w$]$", before):
                    mode, closing = "text", text
                    escapes = text == "'" and bool(re.search(r"(^|[^\w])[eE]$", before))
        buffer.append(line[start:])
    rest = "".join(buffer)
    if LEADING_COMMENTS.sub("", rest).strip():
        if mode is not None:
            raise ImportFailed("The file is incomplete or is not a PostgreSQL export")
        yield rest


def _encoding(path):
    with open(path, "rb") as f:
        start = f.read(4)
    if start[:2] in (b"\xff\xfe", b"\xfe\xff"):  # PowerShell redirection
        return "utf-16"
    return "utf-8-sig"


def import_sql(path: str, conn, progress=lambda share, text: None) -> list[str]:
    notes, size = [], max(os.path.getsize(path), 1)
    conn.autocommit = True  # the whole database is dropped when the import fails
    try:
        with open(path, encoding=_encoding(path)) as file, conn.cursor() as cur:
            lines = iter(file.readline, "")
            for statement in statements(lines):
                text = LEADING_COMMENTS.sub("", statement)
                if not text.strip(" \n\t;") or IGNORED.match(text):
                    if COPY.match(text):
                        raise ImportFailed("Unexpected COPY in the file")
                    continue
                try:
                    if COPY.match(text):
                        progress(file.buffer.tell() / size, re.split(r"[\s(]", text[4:].strip())[0].replace('"', ""))
                        data = CopyData(lines)
                        cur.copy_expert(text.rstrip().rstrip(";"), data)
                    else:
                        cur.execute(text)
                except psycopg2.Error as error:
                    message = (error.diag.message_primary or str(error)).strip()
                    if not OPTIONAL.match(text):
                        raise ImportFailed(f"The database refused part of the file: {message} "
                                           f"(near: {' '.join(text.split())[:120]})") from None
                    if not re.match(r"SET|SELECT|COMMENT|DROP|CREATE\s+SCHEMA", text, re.I):
                        notes.append(f"Left out ({message}): {' '.join(text.split())[:90]}")
    except UnicodeDecodeError:
        raise ImportFailed("The file is not encoded in UTF-8. Export it again with: pg_dump --encoding=UTF8") from None
    finally:
        if not conn.closed:
            conn.autocommit = False
    return notes


def import_dump(path: str, conn, progress=lambda share, text: None) -> list[str]:
    """Custom format of pg_dump: converted to SQL, then loaded like any SQL file."""
    target = path + ".sql"
    try:
        result = subprocess.run(["pg_restore", "--no-owner", "--no-acl", "--no-publications", "--no-subscriptions",
                                 "--no-security-labels", "-f", target, path], capture_output=True, text=True, timeout=3600)
        if result.returncode:
            raise ImportFailed(f"This export cannot be read: {result.stderr.strip()[:300]}")
        return import_sql(target, conn, progress)
    finally:
        if os.path.exists(target):
            os.unlink(target)


def file_format(path: str) -> str:
    """sqlite, dump or sql, judged on the content and not on the extension."""
    with open(path, "rb") as f:
        start = f.read(65536)
    if start.startswith(b"SQLite format 3\x00"):
        return "sqlite"
    if start.startswith(b"PGDMP"):
        return "dump"
    if not start:
        raise ImportFailed("The file is empty")
    if start[:2] in (b"\xff\xfe", b"\xfe\xff"):
        start = start.decode("utf-16", "ignore").encode()
    if b"MySQL dump" in start or b"MariaDB dump" in start or b"ENGINE=InnoDB" in start:
        raise ImportFailed("This is a MySQL export. Only SQLite and PostgreSQL files are accepted")
    if start.startswith((b"PK\x03\x04", b"\x1f\x8b", b"7z", b"Rar!")):
        raise ImportFailed("This file is compressed. Extract it first")
    if b"\x00" not in start and re.search(rb"\b(CREATE|INSERT|COPY|SET|PostgreSQL)\b", start, re.I):
        return "sql"
    raise ImportFailed("This file is not recognized. Use a SQLite file (.db, .sqlite) or a PostgreSQL export (.sql, .dump)")
