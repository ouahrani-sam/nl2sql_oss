import json

import pytest

import config
from llm import answer_generator, client
from llm.answer_generator import (compute_indicators, explain, plain_summary, remove_invented_currency,
                                  unsupported_numbers)
from llm.chart_suggester import describe_columns, fit_chart
from llm.sql_generator import CannotAnswer, _extract_sql, generate_sql


def data(*rows, dates=()):
    return describe_columns([{"name": n, "type": "?", "is_date": n in dates} for n in rows[0]], list(rows)), list(rows)


MONTHS = data({"month": "2026-01-01", "amount": 10.0}, {"month": "2026-02-01", "amount": 30.0})
PLANS = data({"plan": "Basic", "n": 3}, {"plan": "Pro", "n": 9})


def fit(kind, dataset, **extra):
    return fit_chart({"chart_type": kind, **extra}, *dataset)


def test_kinds():
    assert [c["kind"] for c in MONTHS[0]] == ["date", "number"] and PLANS[0][0]["kind"] == "text"
    assert data({"flag": True})[0][0]["kind"] == "text"


@pytest.mark.parametrize("kind, dataset, expected", [
    ("line", MONTHS, "line"), ("line", PLANS, "bar"), ("pie", PLANS, "pie"), (None, MONTHS, "line"), (None, PLANS, "bar"),
    ("big_number", PLANS, "bar"), ("bar", data({"n": 4}), "big_number"), ("bar", data({"name": "a"}, {"name": "b"}), "table"),
    ("pie", data(*({"p": f"c{i}", "n": i} for i in range(20))), "bar"), ("table", PLANS, "table"),
    ("bar", data(*({"p": f"c{i}", "n": i} for i in range(200))), "table")])
def test_chart_fits_the_data(kind, dataset, expected):
    assert fit(kind, dataset)["chart_type"] == expected


@pytest.mark.parametrize("values, expected", [
    (["2026-01-01", "2026-02-01"], "%Y-%m"), (["2025-01-01T00:00:00", "2026-01-01T00:00:00"], "%Y"),
    (["2026-01-01", "2026-01-15"], "%Y-%m-%d"), (["2026-01-01T08:30:00"], "%Y-%m-%d %H:%M")])
def test_date_labels(values, expected):
    assert data(*({"d": v, "n": 1} for v in values), dates=("d",))[0][0]["time_format"] == expected


def test_wrong_axes_are_corrected():
    chart = fit("bar", PLANS, x_axis="n", y_axis="invented")
    assert (chart["x_axis"], chart["y_axis"]) == ("plan", "n")


def test_second_dimension_becomes_a_series_and_is_never_added_up():
    two = data(*({"month": m, "status": s, "n": 1} for m in ("2026-01-01", "2026-02-01") for s in ("a", "b")))
    assert fit("line", two)["series"] == "status"
    assert fit("bar", data({"p": "a", "n": 1}, {"p": "a", "n": 2}))["chart_type"] == "table"


def test_indicators_are_calculated():
    values = {i["kind"]: i for i in compute_indicators(*MONTHS)}
    assert values["total"]["value"] == 40 and values["highest"]["item"] == "2026-02-01" and values["average"]["value"] == 20
    kinds = {i["kind"] for i in compute_indicators(*data({"m": "a", "avg_hours": 2}, {"m": "b", "avg_hours": 4}))}
    assert "total" not in kinds  # adding averages up means nothing


@pytest.mark.parametrize("text, wrong", [
    ("The total is 40, with a peak of 30.0 in February 2026.", False), ("Le total est de 40,00 €.", False),
    ("The total is 45.", True), ("February accounts for 75% of the total.", False), ("Sales grew by 480%.", True)])
def test_figures_absent_from_the_data_are_detected(text, wrong):
    assert unsupported_numbers(text, "amount in 2026", MONTHS[1], compute_indicators(*MONTHS)) is wrong


def test_rounded_figures_are_accepted_but_not_wrong_ones():
    rows = [{"a": 22.34375}, {"a": 24368.56}]
    assert not unsupported_numbers("22 minutes", "", rows, []) and not unsupported_numbers("24,369", "", rows, [])
    assert unsupported_numbers("243,685.60", "", rows, []) and unsupported_numbers("23 minutes", "", rows[:1], [])


@pytest.mark.parametrize("text, clean", [
    ("The total is $24,368.56.", "The total is 24,368.56."), ("Le total est de 675.51 USD.", "Le total est de 675.51."),
    ("Entre 5 € et 10 € par mois.", "Entre 5 et 10 par mois.")])
def test_invented_currency_is_removed(text, clean):
    assert remove_invented_currency(text, "total amount") == clean
    assert remove_invented_currency(text, "total amount in EUR") == text


def test_plain_summary_is_readable():
    assert plain_summary("en", *MONTHS, compute_indicators(*MONTHS)).startswith("Total: 40. Highest: 30 (2026-02-01).")
    one = data({"average_delay": 1234.5})
    assert plain_summary("fr", *one, compute_indicators(*one)) == "Average delay : 1\u202f234,5."


def test_thousands_separators():
    rows = [{"a": 1234567.5}]
    for text in ("1,234,567.5", "1 234 567,5", "1\u202f234\u202f567,50", "1.234.567,5"):
        assert not unsupported_numbers(text, "", rows, [])


def test_invented_figure_is_replaced(monkeypatch):
    monkeypatch.setattr(answer_generator, "generate", lambda *a, **k: json.dumps(
        {"summary": "Total 999.", "chart_type": "line", "chart_name": "x", "x_axis": "month", "y_axis": "amount"}))
    result = explain("base", "q", *MONTHS, "en")
    assert result["source"] == "calculated" and "999" not in result["summary"] and result["chart"]["chart_type"] == "line"


def test_answer_without_model_or_rows(monkeypatch):
    def down(*_, **__):
        raise client.LLMError("down")
    monkeypatch.setattr(answer_generator, "generate", down)
    assert "40" in explain("base", "q", *MONTHS, "fr")["summary"]
    assert explain("base", "q", [], [], "fr")["summary"].startswith("Aucune")


def test_prompt_is_never_cut(monkeypatch):
    monkeypatch.setattr(client.requests, "post", lambda *a, **k: pytest.fail("must not be sent"))
    with pytest.raises(client.ContextTooSmall):
        client.generate("x" * config.OLLAMA_NUM_CTX * 3)


@pytest.mark.parametrize("raw", [
    "SELECT a FROM t", "```sql\nSELECT a FROM t;\n```", "Here it is:\nSELECT a FROM t\n\nIt works.", "```\nSELECT a FROM t\n```"])
def test_sql_extraction(raw):
    assert _extract_sql(raw) == "SELECT a FROM t"


def test_extraction_keeps_the_whole_query():
    sql = "WITH x AS (\n  SELECT a FROM t\n)\nSELECT * FROM x"
    assert _extract_sql(sql) == sql


def test_no_valid_query(monkeypatch):
    monkeypatch.setattr("llm.sql_generator.generate", lambda *a, **k: "NO_VALID_QUERY")
    with pytest.raises(CannotAnswer):
        generate_sql("x")
