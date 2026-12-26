"""Creates datasets, charts and embedded dashboards in Superset."""
import json
import uuid

import config
from execution.superset_admin import rls_clause
from execution.superset_client import SupersetError, SupersetSession

VIZ_TYPES = {"table": "table", "big_number": "big_number_total", "bar": "echarts_timeseries_bar",
             "line": "echarts_timeseries_line", "area": "echarts_area", "pie": "pie"}


def scoped_dataset_sql(scoped_sql: str, organization_id) -> str:
    """Adds the organization as a column, so that Superset RLS and guest tokens can filter on it."""
    return (f"SELECT q.*, CAST('{config.check_org_id(organization_id)}' AS TEXT) AS tenant_org_id "
            f"FROM ({scoped_sql}) AS q")


def create_dataset(s: SupersetSession, database_id: int, sql: str, name: str, columns: list[dict]) -> int:
    dataset_id = s.call("POST", "/api/v1/dataset/", {
        "database": database_id, "schema": None, "table_name": name, "sql": sql})["id"]
    detected = s.call("GET", f"/api/v1/dataset/{dataset_id}")["result"].get("columns", [])
    if not detected:  # Superset finds no column when the result is empty
        s.call("PUT", f"/api/v1/dataset/{dataset_id}", {"columns": [
            {"column_name": c["name"], "type": c["type"], "filterable": True, "groupby": True,
             "is_dttm": c.get("is_date", False)}
            for c in [*columns, {"name": "tenant_org_id", "type": "STRING"}]]})
    return dataset_id


def _metric(column: str, aggregate="SUM") -> dict:
    return {"expressionType": "SIMPLE", "column": {"column_name": column}, "aggregate": aggregate,
            "label": column, "hasCustomLabel": True, "optionName": f"metric_{uuid.uuid5(uuid.NAMESPACE_OID, column).hex[:12]}"}


def build_chart_params(chart: dict, columns: list[dict], dataset_id: int) -> dict:
    kind, x, y = chart["chart_type"], chart.get("x_axis"), chart.get("y_axis")
    params = {"datasource": f"{dataset_id}__table", "viz_type": VIZ_TYPES[kind], "adhoc_filters": [], "time_range": "No filter"}
    if kind == "table":
        return {**params, "query_mode": "raw", "all_columns": [c["name"] for c in columns], "order_by_cols": [],
                "server_pagination": False, "page_length": 20, "row_limit": 1000, "table_timestamp_format": "smart_date"}
    if kind == "big_number":
        return {**params, "metric": _metric(y), "y_axis_format": "SMART_NUMBER", "header_font_size": 0.4}
    if kind == "pie":
        return {**params, "groupby": [x], "metric": _metric(y), "row_limit": 100, "sort_by_metric": True,
                "show_labels": True, "label_type": "percent", "labels_outside": True, "label_line": True, "show_legend": True,
                "legendType": "scroll", "legendOrientation": "bottom", "donut": True,
                "innerRadius": 45, "outerRadius": 70, "color_scheme": "supersetColors"}
    axis = next((c for c in columns if c["name"] == x), {})
    is_date = bool(axis.get("is_date"))
    params.update({"x_axis": x, "groupby": [chart["series"]] if chart.get("series") else [], "metrics": [_metric(y)], "row_limit": 1000, "time_grain_sqla": None,
                   "show_legend": bool(chart.get("series")), "rich_tooltip": True, "color_scheme": "supersetColors",
                   "x_axis_time_format": "smart_date", "y_axis_format": "SMART_NUMBER", "truncateYAxis": False,
                   "xAxisForceCategorical": not is_date})
    if kind == "bar" and is_date:  # "smart" labels show milliseconds on the last bar
        params["x_axis_time_format"] = axis.get("time_format", "%Y-%m-%d")
    if kind == "bar" and axis.get("kind") != "date":  # biggest first; trends keep their natural order
        params.update({"x_axis_sort": y, "x_axis_sort_asc": False, "orientation": "vertical"})
    return params


def create_chart(s: SupersetSession, dataset_id: int, chart: dict, columns: list[dict]) -> int:
    params = build_chart_params(chart, columns, dataset_id)
    return s.call("POST", "/api/v1/chart/", {
        "slice_name": chart["chart_name"], "datasource_id": dataset_id, "datasource_type": "table",
        "viz_type": params["viz_type"], "params": json.dumps(params)})["id"]


def create_dashboard(s: SupersetSession, title: str, role_id: int) -> tuple[int, str]:
    """Returns (dashboard id, embedded uuid)."""
    dashboard_id = s.call("POST", "/api/v1/dashboard/", {
        "dashboard_title": title, "published": True, "roles": [role_id]})["id"]
    embedded = s.call("POST", f"/api/v1/dashboard/{dashboard_id}/embedded", {"allowed_domains": [config.PUBLIC_URL]})
    return dashboard_id, embedded["result"]["uuid"]


def set_layout(s: SupersetSession, dashboard_id: int, title: str, charts: list[dict]) -> None:
    """charts: [{"id", "name", "width" (of 12), "height"}]; they fill rows from left to right."""
    position = {"DASHBOARD_VERSION_KEY": "v2",
                "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["GRID_ID"]},
                "GRID_ID": {"type": "GRID", "id": "GRID_ID", "children": [], "parents": ["ROOT_ID"]},
                "HEADER_ID": {"type": "HEADER", "id": "HEADER_ID", "meta": {"text": title}}}
    row, used = None, 12
    for chart in charts:
        width = int(chart.get("width", 6))
        if used + width > 12:
            row, used = f"ROW-{uuid.uuid4().hex[:10]}", 0
            position[row] = {"type": "ROW", "id": row, "children": [], "parents": ["ROOT_ID", "GRID_ID"],
                             "meta": {"background": "BACKGROUND_TRANSPARENT"}}
            position["GRID_ID"]["children"].append(row)
        node = f"CHART-{uuid.uuid4().hex[:10]}"
        position[node] = {"type": "CHART", "id": node, "children": [], "parents": ["ROOT_ID", "GRID_ID", row],
                          "meta": {"chartId": chart["id"], "sliceName": chart["name"], "width": width,
                                   "height": int(chart.get("height", 50))}}
        position[row]["children"].append(node)
        used += width
    s.call("PUT", f"/api/v1/dashboard/{dashboard_id}", {
        "position_json": json.dumps(position),
        "json_metadata": json.dumps({"positions": position, "color_scheme": "supersetColors",
                                     "cross_filters_enabled": False})})


def dashboard_charts(s: SupersetSession, dashboard_id: int) -> list[dict]:
    """Charts already placed on a dashboard, in order."""
    raw = s.call("GET", f"/api/v1/dashboard/{dashboard_id}")["result"].get("position_json")
    position = json.loads(raw) if raw else {}
    charts = []
    for row in position.get("GRID_ID", {}).get("children", []):
        for node in position[row]["children"]:
            meta = position[node]["meta"]
            charts.append({"id": meta["chartId"], "name": meta["sliceName"], "width": meta["width"], "height": meta["height"]})
    return charts


def guest_token(s: SupersetSession, embedded_uuid: str, organization_id, user_key: str) -> str:
    """Token for ONE dashboard. The RLS clause comes from the server-side session, never from the browser."""
    return s.call("POST", "/api/v1/security/guest_token/", {
        "user": {"username": user_key[:60], "first_name": "Analytics", "last_name": "Viewer"},
        "resources": [{"type": "dashboard", "id": embedded_uuid}],
        "rls": [{"clause": rls_clause(organization_id)}]})["token"]


def delete_quietly(s: SupersetSession, kind: str, object_id) -> None:
    """kind: dashboard, chart or dataset."""
    if object_id:
        try:
            s.call("DELETE", f"/api/v1/{kind}/{object_id}")
        except SupersetError:
            pass
