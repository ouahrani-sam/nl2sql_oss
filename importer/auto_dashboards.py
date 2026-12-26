"""Builds a first dashboard and example questions for any database, from its structure and statistics."""
import re

from psycopg2 import sql

from models.schemas import RelationalSchema, TableSchema
from schema.schema_formatter import _identifier

DATE_NAMES = ("issued", "invoice", "order", "sale", "paid", "start", "date", "created", "occurred", "opened")
AMOUNT = re.compile(r"(amount|total|price|revenue|cost|montant|prix|salary|budget|turnover|chiffre)", re.I)
CATEGORY = re.compile(r"(status|state|statut|etat|type|category|categorie|priority|priorite|level|kind|channel|method|"
                      r"plan|stage|severity|role|gender|industry|sector|region|country|city|department|zone)", re.I)
NUMBERS = ("integer", "bigint", "smallint", "numeric", "double precision", "real")


def _words(name: str) -> str:
    return name.replace("_", " ").strip()


def _name(table: TableSchema) -> str:
    return f"{_identifier(table.schema)}.{_identifier(table.name)}"


def _date_column(table):
    dates = [c.name for c in table.columns if c.data_type.startswith(("date", "timestamp"))]
    return min(dates, key=lambda n: next((i for i, w in enumerate(DATE_NAMES) if w in n), 99), default=None)


def _amount_column(table):
    return next((c.name for c in table.columns if AMOUNT.search(c.name) and c.data_type.startswith(NUMBERS)
                 and not c.name.endswith("_id")), None)


def _few_values(conn, table, column) -> bool:
    with conn.cursor() as cur:
        cur.execute(sql.SQL("SELECT count(*) FROM (SELECT DISTINCT {c} FROM {t} WHERE {c} IS NOT NULL LIMIT 14) x").format(
            c=sql.Identifier(column), t=sql.Identifier(table.schema, table.name)))
        return 2 <= cur.fetchone()[0] <= 12


def _months(conn, table, column) -> int:
    with conn.cursor() as cur:
        cur.execute(sql.SQL("SELECT count(DISTINCT date_trunc('month', {})) FROM {}").format(
            sql.Identifier(column), sql.Identifier(table.schema, table.name)))
        return cur.fetchone()[0]


def build(conn, schema: RelationalSchema, counts: dict[str, int], organizations: str | None):
    """Returns (dashboard templates, {"en": [...], "fr": [...]} example questions)."""
    tables = sorted((t for t in schema.tables if t.key != organizations and counts.get(t.key) and t.tenant),
                    key=lambda t: (t.tenant.kind == "shared", -len(t.columns) - 3 * sum(
                        f.ref_table == t.key for o in schema.tables for f in o.foreign_keys), t.key))
    figures, trends, shares = [], [], []
    questions = {"en": [], "fr": []}
    for t in tables[:4]:
        name = _words(t.name)
        figures.append({"title": name.capitalize(), "type": "big_number", "y": "number", "width": 12 // min(len(tables), 4),
                        "height": 22, "sql": f"SELECT count(*) AS number FROM {_name(t)}"})
    for t in tables:
        name, date = _words(t.name), _date_column(t)
        if len(trends) < 3 and date and _months(conn, t, date) >= 2:
            amount = _amount_column(t)
            month = f"date_trunc('month', {_identifier(date)})::date"
            if amount:
                cents, label = amount.endswith("_cents"), _words(amount.removesuffix("_cents"))
                value = f"sum({_identifier(amount)}){' / 100.0' if cents else ''}"
                title = f"{label.capitalize()} per month ({name})"
                questions["en"].append(f"{label if label.startswith('total') else 'total ' + label} of {name} per month".capitalize())
                questions["fr"].append(f"{label if label.startswith('total') else 'total ' + label} par mois ({name})".capitalize())
            else:
                value, title = "count(*)", f"{name.capitalize()} per month"
                questions["en"].append(f"Number of {name} per month")
                questions["fr"].append(f"Nombre de {name} par mois")
            trends.append({"title": title[:60], "type": "line", "x": "month", "y": "value", "width": 8, "sql":
                           f"SELECT {month} AS month, {value} AS value FROM {_name(t)} "
                           f"WHERE {_identifier(date)} IS NOT NULL GROUP BY 1 ORDER BY 1"})
        if len(shares) < 4:
            for c in t.columns:
                if CATEGORY.search(c.name) and c.data_type.startswith(("text", "character", "boolean")) \
                        and _few_values(conn, t, c.name):
                    category = _words(c.name)
                    shares.append({"title": f"{name.capitalize()} by {category}"[:60], "type": "pie" if len(shares) % 2 == 0 else "bar",
                                   "x": "category", "y": "number", "width": 4, "sql":
                                   f"SELECT {_identifier(c.name)}::text AS category, count(*) AS number FROM {_name(t)} "
                                   f"WHERE {_identifier(c.name)} IS NOT NULL GROUP BY 1"})
                    questions["en"].append(f"Number of {name} by {category}")
                    questions["fr"].append(f"Nombre de {name} par {category}")
                    break
    charts = list(figures)
    while trends or shares:  # a wide trend next to a narrow share, then the shares left three by three
        if trends:
            charts.append(trends.pop(0))
            if shares:
                charts.append(shares.pop(0))
            else:
                charts[-1]["width"] = 12
        else:
            charts.extend({**c, "width": 12 // len(shares)} for c in shares)
            shares = []
    templates = [{"key": "overview", "title": "Overview", "description": "Created automatically from the database",
                  "charts": charts}] if charts else []
    return templates, {k: v[:4] for k, v in questions.items()}
