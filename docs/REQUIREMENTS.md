# Cahier des charges: where each requirement is met

| Requirement | Where |
|---|---|
| Prompt from the request, business context and rules | `llm/prompt_builder.py`, `resources/prompts/`, `resources/business_rules/` |
| Dynamic PostgreSQL structure: tables, columns, relations, types, constraints | `schema/introspection.py` |
| JSON/JSONB structure specific to each company | `schema/jsonb_discovery.py`, sampled per organization |
| Syntax analysis and control of authorized objects | `sql_pipeline/tenant_isolation.py`, `sql_pipeline/schema_validation.py` |
| Rejection of ambiguous, invalid or too costly queries | same files, and `sql_pipeline/cost_estimation.py` |
| SELECT only | `sql_pipeline/tenant_isolation.py`, read-only PostgreSQL logins, Superset connection without DML |
| Execution by Apache Superset | `execution/superset_client.py` |
| Suitable visualization: table, time series, bars, pie... | `llm/chart_suggester.py`, `execution/superset_content.py` |
| Final answer: summary, key indicators, BI chart | `llm/answer_generator.py`, `frontend/` |
| Authentication, access rights and resource limits respected | `auth/security.py`; row, cost and time limits in `resources/business_rules/` |

Later requests:

| Request | Where |
|---|---|
| One "Superset DB" with several schemas | `importer/`, `schema/introspection.py`; or an external server with `resources/data_model.yaml` |
| Administrator of the portal, who drops the database file | `services/installation.py`, `api/routes_database.py` |
| The platform sends `organization_id`; users see only their own data | [INTEGRATION.md](INTEGRATION.md), section 3; isolation table in [ARCHITECTURE.md](ARCHITECTURE.md) |
| Ready-made datasets and queries | `importer/auto_dashboards.py`, `resources/dashboards/` |
| Built on demand from natural language, if allowed | `services/questions.py`; `can_ask` in the token, and per organization in the administration page |
| Dashboard page returned as an embedded iframe | `frontend/`, Superset guest tokens |
| The LLM works from the data model, including the JSON of task type items | `schema/schema_formatter.py` |
