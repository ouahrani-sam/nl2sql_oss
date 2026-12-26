"""From a question to an answer: SQL, checks, execution in Superset, explanation, embedded chart."""
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import config
from auth.security import Forbidden
from database import db
from execution import superset_admin, superset_content
from execution.superset_client import SupersetError, SupersetExecutionError, admin_session, execute_query
from llm.answer_generator import explain
from llm.chart_suggester import CHART_TYPES, describe_columns, fit_chart, interpret_custom_chart_request
from llm.client import ContextTooSmall, LLMError, generate
from llm.sql_generator import CannotAnswer, SQLGenerationError, generate_sql
from services import assistant, catalog, organizations

log = logging.getLogger("nl2sql")
ROWS_KEPT = 500  # rows shown in the page; the embedded chart reads everything
MAX_PENDING_PER_USER = 3
_pool = ThreadPoolExecutor(max_workers=config.WORKERS, thread_name_prefix="question")


class ServiceError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class QuestionFailed(Exception):
    """Carries a message that can be shown to the user."""


def _set(question_id, **values):
    names = ", ".join(f"{k} = %s" for k in values)
    db.run(f"UPDATE questions SET {names} WHERE id = %s",
           (*[db.as_json(v) if isinstance(v, (dict, list)) else v for v in values.values()], question_id))


def submit(user, question: str, language: str) -> dict:
    if not user["can_ask"]:
        raise Forbidden("Questions are not enabled for your account")
    if reason := assistant.unavailable_reason():
        raise ServiceError(reason, 503)
    pending = db.one("""SELECT count(*) AS n FROM questions WHERE organization_id = %s AND user_key = %s
                        AND status IN ('queued', 'running')""", (user["organization_id"], user["user_key"]))["n"]
    if pending >= MAX_PENDING_PER_USER:
        raise ServiceError("Please wait for your previous questions to finish", 429)
    row = db.one("INSERT INTO questions(organization_id, user_key, question) VALUES (%s, %s, %s) RETURNING id",
                 (user["organization_id"], user["user_key"], question.strip()))
    _pool.submit(_run, row["id"], dict(user), question.strip(), language)
    return {"id": row["id"]}


_warm_lock = threading.Lock()
_last_read = {"organization": None, "at": 0.0}  # data model that Ollama currently holds in its cache


def warm_up(organization_id):
    """Lets the model read the organization's data model while the user looks at the dashboards.

    Only an optimisation: one at a time, and never when somebody is waiting for an answer.
    """
    if _last_read["organization"] == organization_id and time.time() - _last_read["at"] < 1500:
        return
    if db.one("SELECT 1 AS busy FROM questions WHERE status IN ('queued', 'running') LIMIT 1"):
        return
    if not _warm_lock.acquire(blocking=False):
        return

    def run():
        try:
            generate(catalog.org_context(organization_id).prompt_base, max_tokens=1)
            _last_read.update(organization=organization_id, at=time.time())
        except Exception as error:
            log.info("Warm-up skipped: %s", error)
        finally:
            _warm_lock.release()
    threading.Thread(target=run, daemon=True, name="warm-up").start()


def forget_warm_up() -> None:
    """Another model has to read the data model again."""
    _last_read.update(organization=None, at=0.0)


def fail_interrupted():
    """Questions that were running when the server stopped."""
    db.run("""UPDATE questions SET status = 'failed', error = 'The server restarted. Please ask again.'
              WHERE status IN ('queued', 'running')""")


def _run(question_id, user, question, language):
    org_id, timings, clock = user["organization_id"], {}, time.time()

    def step(name):
        nonlocal clock
        previous, now = timings.get("_step"), time.time()
        if previous:
            timings[previous] = round(timings.get(previous, 0) + now - clock, 1)
        clock, timings["_step"] = now, name
        _set(question_id, status="running", step=name, timings={k: v for k, v in timings.items() if k != "_step"})

    try:
        step("generate")
        org = organizations.ensure_ready(org_id)
        context = catalog.org_context(org_id)
        _last_read.update(organization=org_id, at=time.time())
        sql, result = _generate_and_execute(question_id, org, context, question, step)
        columns = describe_columns(result["columns"], result["rows"])
        rows = result["rows"]
        _set(question_id, sql=sql["raw"], columns=columns, rows=rows[:ROWS_KEPT], row_count=len(rows),
             truncated=len(rows) >= context.max_rows)
        step("explain")
        answer = explain(context.prompt_base, question, columns, rows, language)
        chart = fit_chart(answer["chart"], columns, rows, question)
        _set(question_id, summary=answer["summary"], indicators=answer["indicators"], chart=chart)
        step("publish")
        _publish(question_id, org, user["user_key"], sql["scoped"], chart, columns)
        step("done")
        _set(question_id, status="done")
        db.audit("question_answered", org_id, user["user_key"], question_id=question_id, sql=sql["raw"],
                 rows=len(rows), explanation=answer["source"])
    except Exception as error:
        if isinstance(error, QuestionFailed):
            message = str(error)
        elif isinstance(error, (LLMError, SupersetError)):
            log.error("question %s: %s", question_id, error)
            message = ("The assistant is unavailable. Please try again later." if isinstance(error, LLMError)
                       else "The analytics server is unavailable. Please try again later.")
        else:
            log.exception("question %s failed", question_id)
            message = "An unexpected error occurred."
        _set(question_id, status="failed", error=message)
        db.audit("question_failed", org_id, user["user_key"], question_id=question_id,
                 reason=f"{type(error).__name__}: {error}"[:500])


def _generate_and_execute(question_id, org, context, question, step):
    """Asks the model again, with the reason, when a query is refused."""
    failures, repeated = [], False
    for attempt in range(config.SQL_ATTEMPTS):
        if attempt:
            step("generate")
        raw = None
        try:
            raw = generate_sql(context.prompt(question, failures[-1:]), temperature=0.4 if repeated else 0)
            step("validate")
            scoped = context.check(raw)
            step("execute")
            result = execute_query(org["id"], org["superset_database_id"], scoped, context.max_rows)
            return {"raw": raw, "scoped": scoped}, result
        except ContextTooSmall as error:
            log.error("%s", error)
            raise QuestionFailed("The data model is too large for the current model settings.") from None
        except CannotAnswer as error:
            if failures:
                raise QuestionFailed(str(error)) from None
            failures.append({"sql": None, "error": "Look again at every table, column, code and JSON item in the schema. "
                                                   "If one is related to the question, use it. If none is, output NO_VALID_QUERY"})
        except (SQLGenerationError, SupersetExecutionError, *catalog.VALIDATION_ERRORS) as error:
            log.info("question %s, attempt %s refused: %s", question_id, attempt + 1, error)
            failures.append({"sql": raw, "error": str(error)})
            _set(question_id, attempts=failures)
            repeated = len(failures) > 1 and failures[-1]["sql"] == failures[-2]["sql"]  # then allow some variety
    raise QuestionFailed("I could not write a reliable query for this question. Try to rephrase it.")


def _publish(question_id, org, user_key, scoped_sql, chart, columns):
    """One dataset, one chart and one embedded dashboard for the answer."""
    session = admin_session()
    dataset_id = superset_content.create_dataset(
        session, org["superset_database_id"], superset_content.scoped_dataset_sql(scoped_sql, org["id"]),
        f"question {question_id}", columns)
    with organizations.lock(org["id"]):
        superset_admin.protect_dataset(session, org["id"], org["superset_role_id"], [dataset_id])
    chart_id = superset_content.create_chart(session, dataset_id, chart, columns)
    superset_id, embedded = superset_content.create_dashboard(session, chart["chart_name"], org["superset_role_id"])
    superset_content.set_layout(session, superset_id, chart["chart_name"],
                                [{"id": chart_id, "name": chart["chart_name"], "width": 12, "height": 50}])
    row = db.one("""INSERT INTO dashboards(organization_id, kind, user_key, title, superset_id, embedded_uuid)
                    VALUES (%s, 'answer', %s, %s, %s, %s) RETURNING id""",
                 (org["id"], user_key, chart["chart_name"], superset_id, embedded))
    _set(question_id, dataset_id=dataset_id, chart_id=chart_id, dashboard_id=row["id"], chart=chart)


def get(user, question_id: int) -> dict:
    row = db.one("SELECT * FROM questions WHERE id = %s AND organization_id = %s AND user_key = %s",
                 (question_id, user["organization_id"], user["user_key"]))
    if not row:
        raise ServiceError("Question not found", 404)
    return row


def history(user, limit=30) -> list[dict]:
    return db.all_rows("""SELECT id, question, status, saved, created_at FROM questions
                          WHERE organization_id = %s AND user_key = %s ORDER BY id DESC LIMIT %s""",
                       (user["organization_id"], user["user_key"], min(max(limit, 1), 100)))


def _finished(user, question_id):
    row = get(user, question_id)
    if row["status"] != "done" or not row["chart_id"]:
        raise ServiceError("This answer has no chart", 409)
    return row


def change_chart(user, question_id: int, chart_type=None, request=None) -> dict:
    """Changes the chart of an answer, by type or with a sentence."""
    row = _finished(user, question_id)
    if request:
        if not user["can_ask"]:
            raise Forbidden("Questions are not enabled for your account")
        try:
            proposal = interpret_custom_chart_request(request, row["columns"])
        except LLMError as error:
            raise ServiceError(str(error), 422) from None
    elif chart_type in CHART_TYPES:
        proposal = {**row["chart"], "chart_type": chart_type}
    else:
        raise ServiceError("Unknown chart type", 422)
    proposal["chart_name"] = proposal.get("chart_name") or row["chart"]["chart_name"]
    chart = fit_chart(proposal, row["columns"], row["rows"], row["chart"]["chart_name"])
    if chart["chart_type"] != proposal["chart_type"]:
        raise ServiceError("This chart type does not suit the result", 422)
    params = superset_content.build_chart_params(chart, row["columns"], row["dataset_id"])
    admin_session().call("PUT", f"/api/v1/chart/{row['chart_id']}", {
        "slice_name": chart["chart_name"], "viz_type": params["viz_type"], "params": json.dumps(params)})
    _set(question_id, chart=chart)
    return get(user, question_id)


def save(user, question_id: int) -> dict:
    """Adds the chart to the user's own dashboard."""
    row = _finished(user, question_id)
    if row["saved"]:
        return row
    org = organizations.ensure_ready(user["organization_id"])
    session = admin_session()
    with organizations.lock(org["id"]):
        saved = db.one("SELECT * FROM dashboards WHERE organization_id = %s AND user_key = %s AND kind = 'saved'",
                       (org["id"], user["user_key"]))
        title = saved["title"] if saved else "My analyses"
        if not saved:
            superset_id, embedded = superset_content.create_dashboard(session, title, org["superset_role_id"])
            saved = db.one("""INSERT INTO dashboards(organization_id, kind, user_key, title, superset_id, embedded_uuid)
                              VALUES (%s, 'saved', %s, %s, %s, %s) RETURNING *""",
                           (org["id"], user["user_key"], title, superset_id, embedded))
        charts = superset_content.dashboard_charts(session, saved["superset_id"])
        charts.append({"id": row["chart_id"], "name": row["chart"]["chart_name"], "width": 6, "height": 50})
        superset_content.set_layout(session, saved["superset_id"], title, charts)
        _set(question_id, saved=True)
    return get(user, question_id)


def _saved_dashboard(user):
    return db.one("SELECT * FROM dashboards WHERE organization_id = %s AND user_key = %s AND kind = 'saved'",
                  (user["organization_id"], user["user_key"]))


def saved_charts(user) -> list[dict]:
    rows = db.all_rows("""SELECT id, question, chart FROM questions WHERE organization_id = %s AND user_key = %s AND saved
                          ORDER BY id""", (user["organization_id"], user["user_key"]))
    return [{"question_id": r["id"], "title": (r["chart"] or {}).get("chart_name") or r["question"]} for r in rows]


def unsave(user, question_id: int) -> None:
    """Takes a chart out of the user's own dashboard. The question stays in the history."""
    row = get(user, question_id)
    if not row["saved"]:
        raise ServiceError("This chart is not in your analyses", 404)
    session = admin_session()
    with organizations.lock(user["organization_id"]):
        dashboard = _saved_dashboard(user)
        if dashboard:
            charts = [c for c in superset_content.dashboard_charts(session, dashboard["superset_id"]) if c["id"] != row["chart_id"]]
            if charts:
                superset_content.set_layout(session, dashboard["superset_id"], dashboard["title"], charts)
            else:
                _delete_saved_dashboard(session, dashboard)
        _release(session, row)


def _release(session, row) -> None:
    """The chart is still used by the answer in the history, unless that answer is too old and was cleaned up."""
    if row["dashboard_id"]:
        _set(row["id"], saved=False)
    else:
        superset_content.delete_quietly(session, "chart", row["chart_id"])
        superset_content.delete_quietly(session, "dataset", row["dataset_id"])
        _set(row["id"], saved=False, chart_id=None, dataset_id=None)


def _delete_saved_dashboard(session, dashboard) -> None:
    superset_content.delete_quietly(session, "dashboard", dashboard["superset_id"])
    db.run("DELETE FROM dashboards WHERE id = %s", (dashboard["id"],))


def delete_dashboard(user, dashboard_id: int) -> None:
    """Only the user's own dashboard can be deleted. Ready-made ones belong to the whole organization."""
    row = db.one("SELECT * FROM dashboards WHERE id = %s AND organization_id = %s AND (kind = 'ready' OR user_key = %s)",
                 (dashboard_id, user["organization_id"], user["user_key"]))
    if not row or row["kind"] == "answer":
        raise ServiceError("Dashboard not found", 404)
    if row["kind"] == "ready":
        raise Forbidden("Ready-made dashboards cannot be deleted")
    session = admin_session()
    with organizations.lock(user["organization_id"]):
        _delete_saved_dashboard(session, row)
        for question in db.all_rows("SELECT * FROM questions WHERE organization_id = %s AND user_key = %s AND saved",
                                    (user["organization_id"], user["user_key"])):
            _release(session, question)
    db.audit("dashboard_deleted", user["organization_id"], user["user_key"], title=row["title"])


# ---------------------------------------------------------------- dashboards
def list_dashboards(user) -> list[dict]:
    return db.all_rows("""SELECT id, kind, title, description FROM dashboards WHERE organization_id = %s
                          AND (kind = 'ready' OR (kind = 'saved' AND user_key = %s))
                          ORDER BY kind, id""", (user["organization_id"], user["user_key"]))


def dashboard_access(user, dashboard_id: int) -> dict:
    """What the page needs to display one embedded dashboard."""
    row = db.one("""SELECT * FROM dashboards WHERE id = %s AND organization_id = %s
                    AND (kind = 'ready' OR user_key = %s)""", (dashboard_id, user["organization_id"], user["user_key"]))
    if not row:
        raise ServiceError("Dashboard not found", 404)
    token = superset_content.guest_token(admin_session(), row["embedded_uuid"], user["organization_id"], user["user_key"])
    return {"token": token, "embedded_uuid": row["embedded_uuid"], "superset_url": config.SUPERSET_BROWSER_URL}


def forget_everything() -> None:
    """Removes the answers and saved analyses made on a database that was replaced by a different one."""
    session = admin_session()
    for row in db.all_rows("SELECT dashboard_id, chart_id, dataset_id FROM questions WHERE dataset_id IS NOT NULL"):
        superset_content.delete_quietly(session, "chart", row["chart_id"])
        superset_content.delete_quietly(session, "dataset", row["dataset_id"])
    for row in db.all_rows("SELECT superset_id FROM dashboards WHERE kind <> 'ready'"):
        superset_content.delete_quietly(session, "dashboard", row["superset_id"])
    db.run("DELETE FROM questions")
    db.run("DELETE FROM dashboards WHERE kind <> 'ready'")


def purge_old_answers() -> int:
    """Removes the Superset content of old answers that were not saved."""
    rows = db.all_rows("""SELECT d.*, q.chart_id, q.dataset_id, q.id AS question_id, q.saved
                          FROM dashboards d LEFT JOIN questions q ON q.dashboard_id = d.id WHERE d.kind = 'answer'
                          AND d.created_at < now() - make_interval(days => %s)""", (config.ANSWER_RETENTION_DAYS,))
    session = admin_session() if rows else None
    for row in rows:
        superset_content.delete_quietly(session, "dashboard", row["superset_id"])
        if not row["saved"]:
            superset_content.delete_quietly(session, "chart", row["chart_id"])
            superset_content.delete_quietly(session, "dataset", row["dataset_id"])
            if row["question_id"]:
                _set(row["question_id"], chart_id=None, dataset_id=None)
        db.run("DELETE FROM dashboards WHERE id = %s", (row["id"],))
    return len(rows)
