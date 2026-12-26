import json
import re
import sqlite3

import pytest

from importer.detect import organization_columns, organizations_table
from importer.postgres_file import IGNORED, OPTIONAL, CopyData, file_format, statements
from importer.sqlite_file import ImportFailed, column_type, snake, unique_names, value_kind
from models.schemas import ForeignKey, RelationalSchema
from tests.unit.factory import table


def split(text):
    return [s.strip() for s in statements(iter(text.splitlines(keepends=True)))]


@pytest.mark.parametrize("text, count", [
    ("SELECT 1; SELECT 2;", 2), ("SELECT ';';SELECT 2", 2), ("SELECT 'it''s; ok';", 1), ("SELECT E'a\\'; b'; SELECT 2;", 2),
    ("SELECT 'a\\'; SELECT 2;", 2), ('CREATE TABLE "a;b" (x int);', 1), ("-- a; b\nSELECT 1;", 1), ("/* a; */ SELECT 1;", 1),
    ("CREATE FUNCTION f() RETURNS int AS $$ BEGIN; RETURN 1; END; $$ LANGUAGE plpgsql;\nSELECT 1;", 2),
    ("CREATE FUNCTION f() RETURNS int AS $x$ SELECT $$;$$ $x$ LANGUAGE sql;", 1), ("SELECT\n'multi\n;line'\n;", 1),
    ("CREATE RULE r AS ON INSERT TO t DO (SELECT 1; SELECT 2);", 1), ("--\n-- PostgreSQL database dump\n--\n\n\\restrict abc\n\nSELECT 1;\n\\unrestrict abc\n", 1)])
def test_statements(text, count):
    assert len([s for s in split(text) if s]) == count


@pytest.mark.parametrize("text", ["\\! rm -rf /\n", "SELECT 1 \\! id\n", "\\copy t from program 'id'\n", "\\i /etc/passwd\n"])
def test_psql_commands_are_refused(text):
    with pytest.raises(ImportFailed):
        split(text)


def test_truncated_file():
    with pytest.raises(ImportFailed):
        split("INSERT INTO t VALUES ('never closed")


def test_copy_block_then_more_sql():
    lines = iter("COPY t (a) FROM stdin;\n1\nit's; \\N\n\\.\n\nSELECT 2;\n".splitlines(keepends=True))
    found = statements(lines)
    assert next(found).startswith("COPY")
    data, chunks = CopyData(lines), []
    while chunk := data.read(4):
        chunks.append(chunk)
    assert "".join(chunks) == "1\nit's; \\N\n" and next(found).strip() == "SELECT 2;"


@pytest.mark.parametrize("text", ["ALTER TABLE public.a OWNER TO bob", "GRANT ALL ON a TO bob", "CREATE POLICY p ON a", "BEGIN",
                                  "ALTER TABLE a ENABLE ROW LEVEL SECURITY", "CREATE ROLE bob", "SET ROLE bob"])
def test_rights_of_the_original_server_are_ignored(text):
    assert IGNORED.match(text)


@pytest.mark.parametrize("text", ["CREATE TABLE a (x int)", "INSERT INTO a VALUES (1)", "CREATE TYPE t AS ENUM ('a')",
                                  "INSERT INTO a VALUES ('x OWNER TO y')"])
def test_statements_that_carry_data_are_never_optional(text):
    assert not IGNORED.match(text) and not OPTIONAL.match(text)


@pytest.mark.parametrize("content, expected", [
    (b"PGDMP...", "dump"), (b"--\n-- PostgreSQL database dump\n--\nCREATE TABLE a();", "sql"),
    ("CREATE TABLE a();".encode("utf-16"), "sql"), (b"-- MySQL dump 10", None), (b"PK\x03\x04zip", None), (b"", None),
    (b"\x00\x01Standard Jet DB", None), (b"hello", None)])
def test_file_format(tmp_path, content, expected):
    path = tmp_path / "file.db"
    path.write_bytes(content)
    if expected:
        assert file_format(str(path)) == expected
    else:
        with pytest.raises(ImportFailed):
            file_format(str(path))


def test_sqlite_is_recognized_whatever_its_name(tmp_path):
    sqlite3.connect(tmp_path / "x.bin").execute("CREATE TABLE a (b)")
    assert file_format(str(tmp_path / "x.bin")) == "sqlite"


@pytest.mark.parametrize("values, declared, expected", [
    ([1, 0], "BOOLEAN", "boolean"), ([1, 0], "INTEGER", "bigint"), ([5, 2.5], "REAL", "double precision"),
    ([5, 2.5], "DECIMAL(10,2)", "numeric"), (["2026-01-01"], "TEXT", "date"), (["2026-01-01 10:00:00", "2026-01-02"], "", "timestamp"),
    (["2026-01-01T10:00:00Z"], "", "timestamptz"), (["2026-02-31"], "DATE", "text"), ([json.dumps({"a": 1}), "[]"], "TEXT", "jsonb"),
    (["{oops"], "JSON", "text"), ([1, "x"], "INTEGER", "text"), ([b"\x00"], "BLOB", "bytea"), ([None], "DATETIME", "timestamp"),
    (["2026-01-01", "soon"], "DATE", "text")])
def test_column_types_follow_the_values(values, declared, expected):
    assert column_type({value_kind(v) for v in values} - {None}, declared) == expected


def test_names():
    assert [snake(n) for n in ("CustomerId", "Order Date", "HTTPStatus", "2024 Sales", "prénom", "a-b")] == \
        ["customer_id", "order_date", "http_status", "_2024_sales", "prénom", "a_b"]
    assert unique_names(["Name", "name", "NAME"]) == {"Name": "name", "name": "name_2", "NAME": "name_3"}


def test_organization_detection():
    schema = RelationalSchema([
        table("public.companies", {"id": "bigint", "name": "text"}),
        table("public.users", {"id": "bigint", "company_id": "bigint", "account_id": "bigint"}, fks=[ForeignKey("company_id", "public.companies", "id")]),
        table("public.orders", {"id": "bigint", "company_id": "bigint"})])
    assert organization_columns(schema)[0] == "company_id"
    assert organizations_table(schema, "company_id") == {"table": "public.companies", "id_column": "id", "name_column": "name"}
    assert organization_columns(RelationalSchema([table("public.orders", {"id": "bigint", "customer_id": "bigint"})])) == []
