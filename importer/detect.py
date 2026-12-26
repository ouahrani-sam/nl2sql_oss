"""Guesses how a new database is organized. The administrator checks the result before it is used."""
import re

from psycopg2 import sql

from models.schemas import ForeignKey, RelationalSchema

ORG_WORD = r"(organi[sz]ation|org|tenant|company|enterprise|entreprise|societe|workspace|account|agency|agence)"
ORG_COLUMN = re.compile(rf"^(id_)?{ORG_WORD}(_?id|_uuid|_code)?$", re.I)
ORG_TABLE = re.compile(rf"^{ORG_WORD.replace('company', 'compan(y|ies)').replace('agency', 'agenc(y|ies)')}e?s?$", re.I)
NAME_COLUMNS = ("name", "nom", "title", "label", "company_name", "display_name", "raison_sociale")
SECRET_COLUMNS = ["*.*password*", "*.*passwd*", "*.*mot_de_passe*", "*.*secret*", "*.*token*", "*.*api_key*"]
SYSTEM_SCHEMAS = ("pg_catalog", "information_schema")


def user_schemas(conn) -> list[str]:
    with conn.cursor() as cur:
        cur.execute("""SELECT DISTINCT n.nspname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                       WHERE c.relkind IN ('r', 'p') AND n.nspname <> ALL(%s) AND n.nspname NOT LIKE 'pg\\_%%'
                       ORDER BY 1""", (list(SYSTEM_SCHEMAS),))
        return [r[0] for r in cur.fetchall()]


def row_counts(conn, schema: RelationalSchema) -> dict[str, int]:
    counts = {}
    with conn.cursor() as cur:
        for t in schema.tables:
            cur.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(t.schema, t.name)))
            counts[t.key] = cur.fetchone()[0]
    return counts


def _singular(name: str) -> set[str]:
    forms = {name}
    if name.endswith("ies"):
        forms.add(name[:-3] + "y")
    if name.endswith("es"):
        forms.add(name[:-2])
    if name.endswith("s"):
        forms.add(name[:-1])
    return forms


def infer_relations(conn, schema: RelationalSchema) -> list[dict]:
    """Links suggested by names (customer_id -> customers.id) and confirmed by the values."""
    targets, relations = {}, []
    for t in schema.tables:
        keys = [c for c in t.columns if c.primary_key]
        if len(keys) == 1:
            for form in _singular(t.name):
                targets.setdefault(form, []).append((t, keys[0]))
    with conn.cursor() as cur:
        for t in schema.tables:
            linked = {f.column for f in t.foreign_keys}
            for c in t.columns:
                match = re.match(r"^(?:id_(\w+)|(\w+?)_?id)$", c.name)
                if not match or c.name in linked or c.primary_key:
                    continue
                base = match.group(1) or match.group(2)
                options = [(p, k) for word in dict.fromkeys((base, base.split("_")[-1])) for p, k in targets.get(word, [])
                           if k.data_type == c.data_type]
                options.sort(key=lambda o: o[0].schema != t.schema)
                for parent, key in options[:3]:
                    cur.execute(sql.SQL("""SELECT EXISTS (SELECT 1 FROM {t} WHERE {c} IS NOT NULL),
                        EXISTS (SELECT 1 FROM {t} x WHERE x.{c} IS NOT NULL
                                AND NOT EXISTS (SELECT 1 FROM {p} y WHERE y.{k} = x.{c}))""").format(
                        t=sql.Identifier(t.schema, t.name), c=sql.Identifier(c.name),
                        p=sql.Identifier(parent.schema, parent.name), k=sql.Identifier(key.name)))
                    used, orphans = cur.fetchone()
                    if used and not orphans:
                        relations.append({"from": f"{t.key}.{c.name}", "to": f"{parent.key}.{key.name}"})
                        t.foreign_keys.append(ForeignKey(c.name, parent.key, key.name))
                        break
    return relations


def organization_columns(schema: RelationalSchema) -> list[str]:
    """Columns that may hold the organization, the most frequent first."""
    counts = {}
    for t in schema.tables:
        for c in t.columns:
            if ORG_COLUMN.match(c.name) and not (c.primary_key and len(t.columns) > 1 and c.name == "id"):
                counts[c.name] = counts.get(c.name, 0) + 1
    order = ["organi", "org", "tenant", "compan", "entreprise", "societe"]
    return sorted(counts, key=lambda n: (-counts[n], next((i for i, w in enumerate(order) if w in n), 9), n))


def organizations_table(schema: RelationalSchema, column: str) -> dict | None:
    """The table that lists the organizations, with its id and name columns."""
    tables = schema.by_key()
    votes = {}
    for t in schema.tables:
        for f in t.foreign_keys:
            if f.column == column:
                votes[(f.ref_table, f.ref_column)] = votes.get((f.ref_table, f.ref_column), 0) + 1
    if votes:
        key, id_column = max(votes, key=votes.get)
    else:
        found = [(t.key, c.name) for t in schema.tables if ORG_TABLE.match(t.name) for c in t.columns
                 if c.primary_key and t.name not in ("accounts", "account")]
        if len(found) != 1:
            return None
        key, id_column = found[0]
    names = [c.name for c in tables[key].columns]
    texts = [c.name for c in tables[key].columns if c.data_type.startswith(("text", "character"))]
    name = next((n for n in NAME_COLUMNS if n in names), texts[0] if texts else id_column)
    return {"table": key, "id_column": id_column, "name_column": name}
