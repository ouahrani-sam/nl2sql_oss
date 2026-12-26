"""Loads resources/data_model.yaml: which schemas are exposed and how tables map to organizations."""
from fnmatch import fnmatch
from pathlib import Path

import yaml

import config
from database import db

DEFAULTS = {
    "schemas": ["public"],
    "organization_column": "organization_id",
    "organizations": None,
    "excluded_tables": [],
    "excluded_columns": [],
    "tables": {},
    "relations": [],
    "json": {},
    "single_organization": None,  # {"id", "name"}: the whole database belongs to one organization
    "auto_parents": False,        # link tables to an organization through their foreign keys
}


def load_data_model(path=None) -> dict:
    with open(Path(path or config.DATA_MODEL_PATH), encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return complete_data_model(data)


def complete_data_model(data: dict) -> dict:
    unknown = set(data) - set(DEFAULTS)
    if unknown:
        raise ValueError(f"Unknown setting(s) in data model: {', '.join(sorted(unknown))}")
    model = {k: (data[k] if data.get(k) is not None else v) for k, v in DEFAULTS.items()}
    model["json"] = {"sample_size": 500, "item_key_fields": ["key", "code", "name", "type"], **model["json"]}
    return model


def current_data_model() -> dict:
    """The model checked by the administrator, or the file when an external database is used."""
    return complete_data_model(db.active_database()["model"])


def is_excluded(name: str, patterns) -> bool:
    """`name` is "schema.table" or "schema.table.column"; patterns accept * wildcards."""
    return any(fnmatch(name.lower(), str(p).lower()) for p in patterns)
