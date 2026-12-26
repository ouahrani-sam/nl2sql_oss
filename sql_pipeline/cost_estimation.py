import psycopg2


class CostEstimationError(Exception):
    pass


class QueryTooExpensiveError(Exception):
    pass


def estimate_query_cost(conn, sql: str) -> float:
    """
    Runs EXPLAIN (not EXPLAIN ANALYZE) on the given SQL to get Postgres's
    planner cost estimate WITHOUT actually executing the query.
    Returns the top-level estimated total cost.
    """
    cur = conn.cursor()
    try:
        cur.execute(f"EXPLAIN (FORMAT JSON) {sql}")
        result = cur.fetchone()
    except psycopg2.Error as e:
        conn.rollback()  # clear the failed transaction so the connection stays usable
        hint = f" ({e.diag.message_hint})" if e.diag.message_hint else ""
        raise CostEstimationError(f"{e.diag.message_primary or e}{hint}".strip()) from None
    finally:
        cur.close()

    if not result:
        raise CostEstimationError("EXPLAIN returned no result")

    plan_json = result[0]
    try:
        total_cost = plan_json[0]["Plan"]["Total Cost"]
    except (KeyError, IndexError, TypeError) as e:
        raise CostEstimationError(f"Unexpected EXPLAIN output shape: {e}")

    return total_cost


def check_query_cost(conn, sql: str, max_cost: float) -> float:
    """
    Estimates cost and raises QueryTooExpensiveError if it exceeds max_cost.
    Returns the estimated cost if within bounds.
    """
    cost = estimate_query_cost(conn, sql)
    if cost > max_cost:
        raise QueryTooExpensiveError(
            f"Estimated query cost ({cost:.2f}) exceeds allowed maximum ({max_cost:.2f})"
        )
    return cost