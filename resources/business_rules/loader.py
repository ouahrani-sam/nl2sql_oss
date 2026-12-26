from pathlib import Path

import yaml

import config
from database import db

RULES_DIR = Path(__file__).parent


def _load(path: Path) -> dict:
    return (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.exists() else {}


def load_business_rules(organization_id) -> dict:
    """Global rules, completed by the organization's own file when there is one."""
    rules = _load(RULES_DIR / "global_rules.yaml")
    for key, value in _load(RULES_DIR / f"org_{config.check_org_id(organization_id)}_rules.yaml").items():
        rules[key] = (rules.get(key) or []) + value if isinstance(value, list) else value
    rules["notes"] = (rules.get("notes") or []) + ((db.get_setting("database") or {}).get("notes") or [])
    return rules
