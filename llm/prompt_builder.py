import re
from datetime import date
from pathlib import Path

PROMPTS = Path(__file__).parent.parent / "resources" / "prompts"


def load_prompt(name: str) -> str:
    return (PROMPTS / name).read_text(encoding="utf-8")


def fill(template: str, **values) -> str:
    """Fills {placeholders} in one pass, so that user text containing braces stays untouched."""
    return re.sub(r"\{(\w+)\}", lambda m: str(values.get(m.group(1), m.group(0))), template)


def format_business_rules(rules: dict) -> str:
    lines = [f"- {note}" for note in rules.get("notes") or []]
    if rules.get("max_row_limit"):
        lines.append(f"- Do not return more than {rules['max_row_limit']} rows.")
    return "\n".join(lines) or "- none"


def build_base(schema_text: str, rules: dict) -> str:
    """Complete data model and instructions, identical for every request of an organization.

    All prompts start with it: Ollama then reads it once and reuses it for the next requests.
    """
    return fill(load_prompt("assistant_prompt.txt"), schema_text=schema_text,
                business_rules=format_business_rules(rules))


def build_sql_prompt(base: str, user_query: str, failures: list[dict] = ()) -> str:
    prompt = base + fill(load_prompt("sql_task.txt"), user_query=user_query, today=date.today().isoformat())
    for failure in failures:
        prompt += (f"\nYour previous query was refused.\nQUERY:\n{failure.get('sql') or '(none)'}\n"
                   f"REASON: {failure['error']}\nWrite a corrected query. Output only the SQL:\n")
    return prompt
