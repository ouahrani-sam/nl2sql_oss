"""Final answer: key indicators (calculated), explanation and chart proposal (written by the model)."""
import json
import logging
import re

from llm.chart_suggester import CHART_TYPES, columns_text
from llm.client import LLMError, generate
from llm.prompt_builder import fill, load_prompt

log = logging.getLogger("nl2sql")
LANGUAGES = {"fr": "French", "en": "English"}
ROWS_SHOWN = 30
NOT_ADDITIVE = re.compile(r"avg|average|mean|moyen|rate|ratio|percent|pct|taux|median|min|max|per_", re.I)


def _is_id(name):
    return name == "id" or name.endswith("_id")


def compute_indicators(columns: list[dict], rows: list[dict]) -> list[dict]:
    """Calculated in Python so that the figures are always right."""
    numbers = [c["name"] for c in columns if c["kind"] == "number" and not _is_id(c["name"])]
    if not rows or not numbers:
        return [{"kind": "rows", "value": len(rows)}]
    if len(rows) == 1:
        return [{"kind": "value", "column": n, "value": rows[0][n]} for n in numbers[:4] if rows[0][n] is not None]
    y = numbers[0]
    label = next((c["name"] for c in columns if c["kind"] != "number"), None)
    filled = [r for r in rows if r.get(y) is not None]
    if not filled:
        return [{"kind": "rows", "value": len(rows)}]
    high, low = max(filled, key=lambda r: r[y]), min(filled, key=lambda r: r[y])
    total = sum(r[y] for r in filled)
    result = []
    if not NOT_ADDITIVE.search(y):
        result.append({"kind": "total", "column": y, "value": round(total, 2)})
    result.append({"kind": "highest", "column": y, "value": high[y], "item": high.get(label) if label else None})
    result.append({"kind": "lowest", "column": y, "value": low[y], "item": low.get(label) if label else None})
    result.append({"kind": "average", "column": y, "value": round(total / len(filled), 2)})
    return result


def _facts(indicators):
    return "\n".join(f"- {i['kind']}" + (f" of {i['column']}" if i.get("column") else "") + f": {i['value']}"
                     + (f" ({i['item']})" if i.get("item") is not None else "") for i in indicators)


def _numbers(text: str) -> list[float]:
    found = []
    for token in re.findall(r"\d[\d\s\u00a0\u202f.,]*", text):
        token = re.sub(r"[\s\u00a0\u202f]", "", token).rstrip(".,")
        variants = {token.replace(",", ""), token.replace(".", "").replace(",", "."), token.replace(",", ".")}
        values = []
        for v in variants:
            try:
                values.append(float(v))
            except ValueError:
                pass
        if values:
            found.append(values)
    return found


def unsupported_numbers(summary: str, question: str, rows: list[dict], indicators: list[dict]) -> bool:
    """True when the text contains a figure that is neither in the data nor in the question."""
    allowed = {float(len(rows))}
    texts = [question]
    for source in [*rows, *indicators]:
        for value in source.values():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                allowed.add(abs(float(value)))
            elif value is not None:
                texts.append(str(value))
    for text in texts:
        for values in _numbers(re.sub(r"[-/:T]", " ; ", text)):
            allowed.update(values)
    total = next((abs(float(i["value"])) for i in indicators if i["kind"] == "total"), 0)
    if total:  # shares of the total
        allowed |= {100 * a / total for a in list(allowed)}

    def supported(value):
        if value <= 12 or any(abs(value - a) <= max(0.006 * abs(a), 0.051) for a in allowed):
            return True
        return value == int(value) and value < 1000 and any(int(a) == value or round(a) == value for a in allowed)

    return any(not any(supported(v) for v in values) for values in _numbers(summary))


CURRENCY = re.compile(r"\s?(?:US\$|[$€£]|\b(?:USD|EUR|GBP|DZD|MAD|TND|dollars?|euros?|dinars?)\b)\s?", re.I)


def remove_invented_currency(text: str, context: str) -> str:
    """The data has no currency: one that is not mentioned in the question or the column names was made up."""
    if CURRENCY.search(context):
        return text
    text = re.sub(r"(?:US\$|[$€£])\s?(?=\d)", "", text)
    return re.sub(r"\s+([.,;:])(?=\s|$)", r"\1", CURRENCY.sub(" ", text)).strip()


def _format(value, language: str) -> str:
    text = f"{value:,.2f}".rstrip("0").rstrip(".") if isinstance(value, float) else f"{value:,}"
    return text.replace(",", "\u202f").replace(".", ",") if language == "fr" else text


def plain_summary(language: str, columns, rows, indicators) -> str:
    """Used when the model is unavailable or states a figure that is not in the data."""
    fr = language == "fr"
    if not rows:
        return "Aucune donnée ne correspond à cette question." if fr else "No data matches this question."
    names = {"total": "Total", "highest": "Maximum" if fr else "Highest", "lowest": "Minimum" if fr else "Lowest",
             "average": "Moyenne" if fr else "Average"}
    colon, parts = " : " if fr else ": ", []
    for i in indicators:
        if i["kind"] == "rows":
            parts.append(f"{len(rows)} lignes trouvées" if fr else f"{len(rows)} rows found")
            continue
        label = names.get(i["kind"]) or i["column"].replace("_", " ").capitalize()
        item = f" ({str(i['item']).removesuffix('T00:00:00')})" if i.get("item") is not None else ""
        parts.append(f"{label}{colon}{_format(i['value'], language)}{item}")
    return ". ".join(parts) + "."


def explain(base: str, question: str, columns: list[dict], rows: list[dict], language: str) -> dict:
    """Returns {"summary", "source", "indicators", "chart" (proposal)}. Never fails."""
    indicators = compute_indicators(columns, rows)
    fallback = {"summary": plain_summary(language, columns, rows, indicators), "source": "calculated",
                "indicators": indicators, "chart": {}}
    if not rows:
        return fallback
    names = [c["name"] for c in columns]
    shown = [{n: r.get(n) for n in names} for r in rows[:ROWS_SHOWN]]
    prompt = base + fill(load_prompt("answer_task.txt"), language=LANGUAGES.get(language, "English"), user_query=question,
                  columns_text=columns_text(columns), facts_text=_facts(indicators),
                  rows_label=f"first {len(shown)} of {len(rows)}" if len(rows) > len(shown) else f"all {len(rows)}",
                  rows_text="\n".join(json.dumps(r, ensure_ascii=False, default=str)[:400] for r in shown))
    axis = {"anyOf": [{"type": "string", "enum": names}, {"type": "null"}]}
    schema = {"type": "object", "required": ["summary", "chart_type", "chart_name", "x_axis", "y_axis"], "properties": {
        "summary": {"type": "string"}, "chart_type": {"type": "string", "enum": list(CHART_TYPES)},
        "chart_name": {"type": "string"}, "x_axis": axis, "y_axis": axis}}
    try:
        data = json.loads(generate(prompt, max_tokens=400, json_schema=schema))
        summary = remove_invented_currency(str(data.get("summary") or "").strip(), " ".join([question, *names]))
        data["chart_name"] = remove_invented_currency(str(data.get("chart_name") or ""), " ".join([question, *names]))
    except (LLMError, ValueError) as error:
        log.warning("Explanation not generated: %s", error)
        return fallback
    result = {"summary": summary, "source": "model", "indicators": indicators, "chart": data}
    if not summary or unsupported_numbers(summary, question, rows, indicators):
        log.warning("Explanation replaced, it contained a figure absent from the data: %s", summary)
        result.update(summary=fallback["summary"], source="calculated")
    return result
