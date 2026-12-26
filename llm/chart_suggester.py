"""Chart choice. The model proposes; Python guarantees that the chart fits the data."""
import json
import re

from llm.client import LLMError, generate
from llm.prompt_builder import fill, load_prompt

CHART_TYPES = ("table", "bar", "line", "pie", "big_number", "area")
ORDERED = re.compile(r"^\d{4}([-/ ]?(Q[1-4]|W?\d{1,2}))?([-/]\d{1,2})?([T ].*)?$")


def _time_format(values: list) -> str:
    """Label format that suits the dates: years, months, days or times."""
    texts = [str(v) for v in values]
    if any(re.search(r"[T ](?!00:00(:00)?)\d", t) for t in texts):
        return "%Y-%m-%d %H:%M"
    if all(t[8:10] == "01" for t in texts):
        return "%Y" if len(texts) > 1 and all(t[5:7] == "01" for t in texts) else "%Y-%m"
    return "%Y-%m-%d"


def describe_columns(columns: list[dict], rows: list[dict]) -> list[dict]:
    """Adds "kind": number, date, or text, judged on the values as well as on the type."""
    described = []
    for c in columns:
        values = [r.get(c["name"]) for r in rows if r.get(c["name"]) is not None]
        if values and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values):
            kind = "number"
        elif c.get("is_date") or (values and all(isinstance(v, str) and ORDERED.match(v) for v in values)):
            kind = "date"
        else:
            kind = "text"
        described.append({**c, "kind": kind})
        if c.get("is_date"):
            described[-1]["time_format"] = _time_format(values)
    return described


def _is_id(name: str) -> bool:
    return name == "id" or name.endswith("_id")


def fit_chart(proposal: dict, columns: list[dict], rows: list[dict], fallback_name="Result") -> dict:
    """Turns any proposal, even a wrong or empty one, into a chart that represents the rows correctly."""
    kinds = {c["name"]: c["kind"] for c in columns}
    name = str(proposal.get("chart_name") or fallback_name).strip()[:60] or "Result"
    table = {"chart_type": "table", "chart_name": name, "x_axis": None, "y_axis": None, "series": None}
    kind = proposal.get("chart_type")
    numbers = sorted((c for c in kinds if kinds[c] == "number"), key=_is_id)
    if kind == "table" or not rows or not numbers or _is_id(numbers[0]):
        return table
    y = proposal.get("y_axis") if kinds.get(proposal.get("y_axis")) == "number" else numbers[0]
    if len(rows) == 1 and (kind == "big_number" or len(columns) <= 2):
        return {**table, "chart_type": "big_number", "y_axis": y}

    x = proposal.get("x_axis") if proposal.get("x_axis") in kinds else None
    if x is None or x == y:
        others = [c for c in kinds if c != y]
        others.sort(key=lambda c: (kinds[c] == "number", _is_id(c), kinds[c] != "date"))
        if not others:
            return table
        x = others[0]
    if kind not in CHART_TYPES or kind == "big_number":
        kind = "line" if kinds[x] == "date" else "bar"
    if kind in ("line", "area") and kinds[x] == "text":
        kind = "bar"
    values = [r.get(x) for r in rows]
    series = None
    if len(set(map(str, values))) < len(rows):  # several rows per x: a second dimension is needed
        series = next((c for c in kinds if c not in (x, y) and kinds[c] != "number"
                       and len({(str(r.get(x)), str(r.get(c))) for r in rows}) == len(rows)
                       and len({str(r.get(c)) for r in rows}) <= 12), None)
        if series is None:
            return table  # adding the rows up would show wrong values
    if kind == "pie" and (series or len(rows) > 8 or any((r.get(y) or 0) < 0 for r in rows)):
        kind = "bar"
    if kind == "bar" and len(set(map(str, values))) > 60:
        return table
    return {"chart_type": kind, "chart_name": name, "x_axis": x, "y_axis": y, "series": series}


def columns_text(columns: list[dict]) -> str:
    return "\n".join(f"- {c['name']}: {c['kind']}" for c in columns)


def interpret_custom_chart_request(user_request: str, columns: list[dict]) -> dict:
    """Free-text request such as "make it a pie". Returns a proposal, or raises LLMError with the reason."""
    prompt = fill(load_prompt("custom_chart_prompt.txt"), user_request=user_request, columns_text=columns_text(columns))
    match = re.search(r"\{.*\}", generate(prompt, max_tokens=200), re.DOTALL)
    try:
        proposal = json.loads(match.group(0)) if match else {}
    except json.JSONDecodeError:
        proposal = {}
    if proposal.get("error") or proposal.get("chart_type") not in CHART_TYPES:
        raise LLMError(str(proposal.get("error") or "This chart request was not understood"))
    return proposal
