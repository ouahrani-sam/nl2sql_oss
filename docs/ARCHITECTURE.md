# How it works

## From a question to an answer

1. **Prompt** (`llm/prompt_builder.py`): the complete data model of the organization, the business rules, then the question.
   The model receives names, types, keys, allowed codes, comments and the JSON structure. It receives no business data at
   this step, only the identifiers of JSON items such as `temperature`.
2. **SQL** (`llm/sql_generator.py`).
3. **Checks** (`services/catalog.py`, `OrgContext.check`): one read-only statement, known functions, tables, columns and
   JSON keys; then the limit to the organization; then `EXPLAIN` for the cost, which also makes PostgreSQL verify every
   name and type without running the query.
4. **Retry**: a refused query goes back to the model with the reason, up to `SQL_ATTEMPTS` times.
5. **Execution** in Superset SQL Lab, as the organization's own Superset user.
6. **Explanation and chart**: the model sees at most 30 result rows. Key figures are calculated in Python. If the text
   contains a figure that is not in the data, it is replaced with a calculated summary. An unsuitable chart is corrected
   (`llm/chart_suggester.py`).
7. **Display**: a Superset dataset, chart and embedded dashboard are created. Answers that were not saved are removed after
   `ANSWER_RETENTION_DAYS`, at the next start.

## Language model

`services/assistant.py` downloads the model at the first start, and lets the administrator choose another one. A new model
is loaded once with the real context size before it is put in use. `install.sh` decides where it runs: the `ollama` service
of Docker, with `docker/gpu-nvidia.yml` or `docker/gpu-amd.yml` for a graphics card, or Ollama for Windows with an AMD card
(`scripts/windows_gpu.ps1`), because WSL cannot use most of these cards. The application only knows an address, `OLLAMA_HOST`.

## Isolation between organizations

Each layer works even if the others fail:

| Layer | What it does | Code |
|---|---|---|
| Session | `organization_id` comes only from a token signed by the platform's server | `auth/security.py` |
| SQL rewriting | every table becomes a subquery with the allowed columns and the organization's rows | `sql_pipeline/tenant_isolation.py` |
| PostgreSQL | one login per organization; row-level security reads the organization from the login itself | `database/isolation.py` |
| Superset RBAC | one connection, role and user per organization; the role reaches only its own connection | `execution/superset_admin.py` |
| Superset RLS | every dataset carries `tenant_org_id`, filtered by the role's rule and by the guest token | `execution/superset_admin.py` |

A guest token opens one dashboard for 5 minutes and is renewed by the page while the session is valid.

Every dashboard belongs to one organization, because the JSON structure differs from one to another.

## Installation of a database file

`services/installation.py` runs the steps below. The database in use is not touched until the last one succeeds.

1. The file is recognized by its content. A new, empty PostgreSQL database is created for it, owned by `nl2sql_import`, an
   account without any privilege on the server.
2. **SQLite** (`importer/sqlite_file.py`): column types are decided from the values, because SQLite does not enforce them.
   Names become `lowercase_with_underscores`. **PostgreSQL exports** (`importer/postgres_file.py`): executed statement by
   statement, never by `psql`, whose commands can start programs. Accounts, rights and policies in the file are ignored.
3. `importer/detect.py` finds the links (declared, or suggested by names and confirmed by the values), the organization
   column and the sensitive columns.
4. The administrator checks and confirms. `importer/auto_dashboards.py` writes a first dashboard.
5. Roles, policies and Superset access are created. The previous database is then deleted.

A file that contains all the tables of the current database is an update: accounts and saved analyses are kept. Otherwise it
is a different database: accounts are detached and analyses removed.

## Code map

```text
api/            HTTP routes                      auth/       sessions, platform tokens, local accounts
services/       question pipeline, organization  database/   connections, application tables, PostgreSQL isolation
                setup, data model cache          schema/     relational and JSON discovery, prompt text
sql_pipeline/   SQL checks and rewriting         llm/        Ollama client, prompts, answers, chart choice
execution/      Superset API                     frontend/   the page (no build step)
importer/       reading database files, detection, automatic dashboard
resources/      settings: business rules, dashboards, prompts, data model of an external server
docker/         Superset image and configuration demo/       sample data, example .db file
```

`data-db` holds the database given by the administrator, or an external server replaces it. `app-db` holds Superset's metadata
and the application's users, history, dashboards and activity log.

## Known limits

- A question whose wording is ambiguous can produce a valid query with another meaning. The page shows the query used, and
  comments and business rules reduce the risk.
- Views, materialized views and foreign tables are not exposed, because PostgreSQL cannot apply row-level security to them.
- The application runs as one process. Several copies would need a shared lock for organization setup.
- Changes to the database structure are seen after one hour, or at once with **Rebuild** in the administration page.
