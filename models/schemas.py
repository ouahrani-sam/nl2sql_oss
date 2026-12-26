"""Typed description of the data model that is injected into the prompt and used by the validators."""
from dataclasses import dataclass, field


@dataclass
class ColumnSchema:
    name: str
    data_type: str
    nullable: bool = True
    primary_key: bool = False
    allowed_values: list[str] = field(default_factory=list)  # from CHECK constraints and enums
    comment: str | None = None


@dataclass
class ForeignKey:
    column: str
    ref_table: str  # "schema.table"
    ref_column: str


@dataclass
class TenantRule:
    """How the rows of a table are tied to an organization.

    column: the table has its own organization column
    parent: the table points to a parent table that belongs to an organization
    shared: reference data, identical for every organization
    """
    kind: str
    column: str | None = None
    parent: str | None = None
    parent_column: str | None = None


@dataclass
class TableSchema:
    schema: str
    name: str
    columns: list[ColumnSchema] = field(default_factory=list)
    foreign_keys: list[ForeignKey] = field(default_factory=list)
    comment: str | None = None
    tenant: TenantRule | None = None
    hidden_columns: list[str] = field(default_factory=list)  # never exposed, never granted

    @property
    def key(self) -> str:
        return f"{self.schema}.{self.name}"

    def column(self, name: str) -> ColumnSchema | None:
        return next((c for c in self.columns if c.name == name), None)


@dataclass
class RelationalSchema:
    tables: list[TableSchema] = field(default_factory=list)

    def by_key(self) -> dict[str, TableSchema]:
        return {t.key: t for t in self.tables}


@dataclass
class JsonKeyPath:
    path: str        # "specs.weight_kg", or "items[].label" for a field inside a list
    value_type: str  # "string", "number", "boolean", "array", "object", or "number|string"
    values: list[str] = field(default_factory=list)  # known item keys, e.g. temperature, photo


@dataclass
class JsonbColumnSchema:
    table: str  # "schema.table"
    column: str
    key_paths: list[JsonKeyPath] = field(default_factory=list)


@dataclass
class JsonbSchema:
    columns: list[JsonbColumnSchema] = field(default_factory=list)
