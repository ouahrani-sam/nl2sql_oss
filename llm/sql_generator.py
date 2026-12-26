import re

from llm.client import generate


class SQLGenerationError(Exception):
    pass


class CannotAnswer(SQLGenerationError):
    """The model says that the data model does not contain the answer."""


def generate_sql(prompt: str, temperature: float = 0) -> str:
    """Returns the SQL proposed by the model. It is NOT validated here."""
    raw = generate(prompt, max_tokens=800, temperature=temperature)
    if "NO_VALID_QUERY" in raw:
        raise CannotAnswer("This question cannot be answered with the available data")
    sql = _extract_sql(raw)
    if not sql:
        raise SQLGenerationError("The answer did not contain a SQL query")
    return sql


def _extract_sql(raw: str) -> str:
    """
    Robustly extracts a SQL query from model output that may include
    reasoning text, markdown fences, or other surrounding prose.

    Strategy, in order:
    1. If there's a ```sql ... ``` fenced block, use the LAST one
       (models that "think out loud" often put draft SQL in an earlier
       block and the final answer in a later one).
    2. If there's a generic ``` ... ``` fenced block, use the last one.
    3. If the raw text itself, stripped, starts with SELECT/WITH, use it as-is.
    4. Otherwise, take the last SELECT/WITH that starts a line, up to the
       next blank line or the end of the text.
    5. If nothing matches, return "" (caller treats this as failure).
    """
    text = raw.strip()

    if text == "NO_VALID_QUERY":
        return text

    # 1. Fenced ```sql blocks
    sql_fenced = re.findall(r"```sql\s*(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if sql_fenced:
        return sql_fenced[-1].strip().rstrip(";").strip()

    # 2. Generic fenced blocks
    generic_fenced = re.findall(r"```\s*(.*?)```", text, re.DOTALL)
    if generic_fenced:
        candidate = generic_fenced[-1].strip()
        if re.match(r"^(SELECT|WITH)\b", candidate, re.IGNORECASE):
            return candidate.rstrip(";").strip()

    # 3. Raw text is already clean SQL
    if re.match(r"^(SELECT|WITH)\b", text, re.IGNORECASE):
        return text.rstrip(";").strip()

    # 4. SQL preceded by prose: take the last statement that starts a line
    matches = list(re.finditer(r"^(SELECT|WITH)\b", text, re.IGNORECASE | re.MULTILINE))
    if matches:
        candidate = re.split(r"\n\s*\n|```", text[matches[-1].start():])[0]
        return candidate.strip().rstrip(";").strip()

    return ""
