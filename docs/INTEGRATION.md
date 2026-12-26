# Other ways to connect, and production

The normal way is described in the [README](../README.md): the administrator drops a database file in the page. This guide
covers the other cases.

- [1. Use an existing PostgreSQL server](#1-use-an-existing-postgresql-server) instead of a file
- [2. Give users access](#2-give-users-access)
- [3. Show it inside another application](#3-optional-show-it-inside-another-application) (optional)
- [4. Production checklist](#4-production-checklist)

---

## 1. Use an existing PostgreSQL server

Useful when the data changes all the time: the application reads it directly, without importing files.

### Step 1: Prepare a database account

The database must be PostgreSQL, and the tables must show which organization each row belongs to, usually with an
`organization_id` column.

The application needs an account that **owns the tables** and may **create roles**. A superuser is not required. For an
existing account that already owns the tables, a database administrator runs:

```sql
ALTER ROLE account_name CREATEROLE;
```

At start, the application creates in that database:

- a group `nl2sql_tenant` and one read-only login `nl2sql_org_<id>` per organization;
- read access to the exposed columns only;
- two row-level security policies per exposed table. Accounts that already use the database keep their access.

It does not modify any data and does not create any table there.

### Step 2: Enter the address in `.env`

```dotenv
DATABASE_MODE=external
DB_HOST=db.example.com
DB_PORT=5432
DB_NAME=database_name
DB_USER=account_name
DB_PASSWORD=account_password
```

For a server on the same machine, use `DB_HOST=host.docker.internal`, not `localhost`. PostgreSQL must accept connections
from Docker.

### Step 3: Describe the tables in `resources/data_model.yaml`

1. `schemas`: the schemas to read.
2. `organization_column`: the column that holds the organization. Or `single_organization` when there is only one.
3. `organizations`: the table that lists the organizations, for their names.
4. `excluded_tables` and `excluded_columns`: what must never be shown.
5. `tables`: exceptions, such as `shared: true` for a table that everyone may see.
6. `relations`: joins that are missing from the database.

The file explains each setting. A table that cannot be linked to an organization is not exposed.

### Step 4: Start and check

```bash
docker compose up -d
docker compose logs -f app
```

The log lists the exposed tables. A mistake in `data_model.yaml` stops the start with a message that names it. When
`Application startup complete` appears, open http://localhost:8000 and create the administrator with the setup code.

A dashboard is created automatically. To write your own, see [resources/dashboards](../resources/dashboards/README.md).
Table and column comments in PostgreSQL (`COMMENT ON ...`) are given to the model and improve its answers.

### Special cases

- **The tables may not be altered**: set `DB_APPLY_RLS=false`. Every query is still limited to the organization by the
  application, but PostgreSQL no longer enforces it on its own.
- **The database is a read-only streaming copy**: the logins and policies must exist on the primary server. With logical
  replication, connect to the copy directly.
- **Large data model**: the log may ask for a larger `OLLAMA_NUM_CTX`. The data model is never cut silently.

---

## 2. Give users access

Sign in as the administrator and open **Administration**. Create one account per user and choose:

- the **organization**: the user sees only its data;
- **May ask questions**: otherwise the user sees the dashboards only;
- the **role**: `user`, or `admin` to manage accounts and organizations. An `admin` attached to **the whole portal** also
  manages the database and can view every organization.

Users then sign in on the page itself. Nothing else is needed.

---

## 3. Optional: show it inside another application

Do this only if users already sign in to another application and should find the analytics there, without a second
account. It needs a small addition to **that application**, because only it knows who is signed in.

### Step 1: Allow the other application

In `.env`, then `docker compose up -d`:

```dotenv
PLATFORM_ORIGINS=https://app.example.com
```

### Step 2: Sign a token on its server

The other application's **server** signs a token for the signed-in user with the `PLATFORM_SHARED_SECRET` of `.env`
(HS256). The browser never chooses the organization.

| Claim | Value |
|---|---|
| `aud` | `nl2sql-platform` |
| `organization_id` | integer, UUID or short code (letters, digits, `-`) |
| `user_id`, `user_name` | the user; `user_name` is optional |
| `can_ask` | `true` to allow questions; otherwise dashboards only |
| `iat`, `exp` | now, and at most 5 minutes later |
| `jti` | random and unique: a token works once |

Node.js:

```js
const token = jwt.sign({ organization_id: user.organizationId, user_id: user.id, user_name: user.name, can_ask: true },
  process.env.PLATFORM_SHARED_SECRET, { audience: "nl2sql-platform", expiresIn: "2m", jwtid: crypto.randomUUID() });
```

Python: `demo/platform_server.py` is a complete example. To see it at http://localhost:9000, set `SAMPLE_DATA=true` and
`COMPOSE_PROFILES=demo` in `.env` before the first start.

### Step 3: Display the page

The token is after `#`, so it never appears in a server log:

```html
<iframe src="https://analytics.example.com/#platform_token=TOKEN" title="Analytics"></iframe>
```

Optional parameters, before the `#`: `?lang=fr`, `?view=ask`, `?dashboard=<id>`.

### Step 4: Renew the session (optional)

After `SESSION_MINUTES`, the page sends `{type: "nl2sql:session-expired"}` to the page that contains it. Reload the
iframe, or answer with a new token:

```js
window.addEventListener("message", async e => {
  if (e.origin === "https://analytics.example.com" && e.data?.type === "nl2sql:session-expired")
    e.source.postMessage({ type: "nl2sql:platform-token", token: await newToken() }, e.origin);
});
```

### Without the page

The API can be called directly: `POST /api/session` with the token returns a session token, then `GET /api/dashboards`,
`POST /api/dashboards/{id}/access` (Superset guest token), `POST /api/questions` and `GET /api/questions/{id}`. See
`/api/docs`.

---

## 4. Production checklist

- Serve the application and Superset over HTTPS behind a reverse proxy, on two addresses of the same site
  (`analytics.example.com`, `superset.example.com`). Set `PUBLIC_URL`, `SUPERSET_BROWSER_URL` and `SUPERSET_HTTPS=true`.
- Generate a new `.env` on the server. Keep it out of Git and back it up: `ORG_CREDENTIAL_SECRET` derives the
  organizations' database passwords. After changing it, restart; the passwords are updated.
- Set `PREPARE_ALL_ORGANIZATIONS=true` to avoid a wait of about 10 seconds at each organization's first visit.
- If every user comes from another application, set `LOCAL_LOGIN_ENABLED=false`. The administration page is then
  unavailable.
- Back up the volumes `app-data` (accounts, history, dashboards) and `hosted-data` (the database).
- The reverse proxy must accept large files for the database: allow `MAX_UPLOAD_MB` and a long request.
- Memory: the 7B model uses about 5.5 GB and Superset about 1 GB.
- Speed: use a GPU for several simultaneous users. On a CPU, the first question of an organization waits while the model
  reads its data model (2 to 3 minutes); the next ones reuse it. Ollama keeps one data model per parallel slot:
  `OLLAMA_NUM_PARALLEL=2` on the Ollama server keeps two, with more memory.
