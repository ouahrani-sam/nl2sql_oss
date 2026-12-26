# NL2SQL Analytics

A complete analytics application: page, accounts, administration and backend. **All it needs is a database file.** The administrator drops it in the page, and it is loaded into PostgreSQL. Users see Superset dashboards of their own organization and, if allowed, ask questions in plain French or English. A local LLM turns each question into a checked PostgreSQL query, Superset runs it, and the page shows an explanation, key figures and a chart.

**Contents**

1. [What it can do](#1-what-it-can-do)
2. [First-time installation](#2-first-time-installation)
3. [Starting it again later](#3-starting-it-again-later)
4. [Useful commands](#4-useful-commands)
5. [Settings](#5-settings)
6. [Troubleshooting](#6-troubleshooting)
7. [Security notes](#7-security-notes)
8. [More documentation](#8-more-documentation)

---

## 1. What it can do

### For users

- **Dashboards** of their organization, made with Superset and shown directly in the page.
- **Questions in plain language**, in French or English, for example "Top 5 customers by invoiced amount". Each answer contains:
  - a short explanation and the key figures;
  - a Superset chart: bars, line, area, pie, single figure or table;
  - the data, and the SQL query that was used.
- **Change the chart** with a button or a sentence ("make it a pie"), and **save it** to a personal "My analyses" dashboard. Saved charts can be removed one by one or all together. The dashboards of the organization cannot be deleted by users.
- **Question history** for each user.

### For the organization

- **Works on its own**, with its own sign-in page and accounts.
- **Can also be shown inside another application** (optional), through an iframe. That application's server signs the `organization_id`, so a user cannot change it in the browser.
- **Questions can be allowed or blocked** per user and per organization.
- **Several schemas** in one PostgreSQL database, and **JSON/JSONB fields** that differ from one organization to another, including lists of task items.

### For the administrator of the portal

- **Drop a database file** to start: SQLite (`.db`, `.sqlite`) or a PostgreSQL export (`.sql`, `.dump`). It is copied into the application's own PostgreSQL.
- **Automatic detection** of the tables, links, JSON fields and organizations. The administrator checks the result, chooses which tables to use and adds business vocabulary. Password columns are hidden.
- **A first dashboard is created automatically** for each organization.
- **Replace or update the database** at any time with a new file.
- **Choose the language model** in the page. It is downloaded, tried on the machine, then used.
- **View any organization**, manage user accounts, allow or block questions, and read the activity log.
- An existing PostgreSQL server can be used instead of a file.

### How a question is answered

1. The model receives the question with the full data model of the organization: tables, columns, relations, allowed codes and JSON fields.
2. It writes a PostgreSQL query.
3. The query is checked before it runs: `SELECT` only, known tables, columns and JSON keys, safe functions, row limit and cost. A refused query goes back to the model with the reason.
4. The query is limited to the user's organization.
5. Superset runs it with that organization's own role and connection.
6. The model explains the result and proposes a chart. Figures that are not in the data are rejected.

Organizations are separated by the application, by PostgreSQL row-level security and by Superset roles, independently of each other.

### Architecture

```text
Browser
┌───────────────────────────────────────────────────────────────┐
│ Analytics page                      http://localhost:8000     │
│   └─ iframe: Superset dashboard     http://localhost:8088     │
│ Optional: the page inside another app (demo: localhost:9000)  │
└───────────────┬───────────────────────────────┬───────────────┘
                │                               │
Docker Compose  ▼                               ▼
┌───────────────────────────────────────────────────────────────┐
│ ┌─────────────────────────┐ API ┌───────────────────────────┐ │
│ │ app :8000               │────▶│ superset :8088            │ │
│ │ page, API, SQL checks   │     │ queries, charts, RBAC     │ │
│ └───┬──────────────┬──────┘     └──────┬─────────────┬──────┘ │
│     │              │                   │             │        │
│     │              ▼                   ▼             │        │
│     │   ┌──────────────────────────────────────┐     │        │
│     │   │ app-db: users, history, Superset     │     │        │
│     │   │ metadata                             │     │        │
│     │   └──────────────────────────────────────┘     │        │
│     ▼                                                ▼        │
│ ┌───────────────────────────────────────────────────────────┐ │
│ │ data-db: PostgreSQL that holds your database              │ │
│ └───────────────────────────────────────────────────────────┘ │
└───────────────┬───────────────────────────────────────────────┘
                │ app only
                ▼
┌───────────────────────────────────────────────────────────────┐
│ Ollama :11434, with the language model. In Docker, or in      │
│ Windows when the computer has an AMD card                     │
└───────────────────────────────────────────────────────────────┘
```

---

## 2. First-time installation

On Windows, run every command in **WSL Ubuntu**.

### Step 1: Check what you need

- Windows with WSL2 and Ubuntu, or Linux
- 8 GB of memory available to WSL or Linux, and 25 GB of free disk space
- Docker with Compose 2.20 or later, Git and Python 3

```bash
docker --version
docker compose version
git --version
python3 --version
```

Every command must print a version. If one is missing, install it first: [Docker](https://docs.docker.com/engine/install/ubuntu/), or `sudo apt install git python3`.

The language model does not have to be installed by hand.

### Step 2: Get the project

```bash
git clone https://github.com/ouahrani-sam/nl2sql.git
cd nl2sql
```

All the following commands are run from this folder.

### Step 3: Install

```bash
bash install.sh
```

The script checks the machine, creates the passwords, starts everything and prints a **setup code**. It also chooses the fastest way to run the language model:

| Machine | Where the model runs |
|---|---|
| Windows with an AMD Radeon RX or PRO card | On the card, in Ollama for Windows. WSL cannot use most AMD cards. The script asks before it installs or changes anything in Windows |
| Windows with an NVIDIA card | On the card, in Docker |
| Linux with an NVIDIA or AMD card | On the card, in Docker |
| No suitable card | On the processor. Everything works, but answers take longer |

With an NVIDIA card, Docker needs the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html). If it is missing, the script says so and uses the processor. Install it, then run the script again.

The model (about 5 GB) is then downloaded in the background. The administration page shows the progress.

### Step 4: Create the administrator

Open **http://localhost:8000**. The first visit asks for the setup code of step 3, then a username and a password. This account manages the whole portal.

If you no longer have the code:

```bash
grep ^SETUP_CODE .env
```

### Step 5: Add the database

1. Drop the database file in the page. To try the product first, use [demo/example_shop.db](demo/example_shop.db), or click **Try with sample data**.
2. Check what was found:
   - **Whose data does it contain?** With several organizations, each user only sees the rows of their own. With a single one, every user sees everything.
   - **Tables**: a table that is not linked to an organization stays hidden, unless you choose to show it to everyone.
   - **Business vocabulary** (optional): rules that help the assistant, such as "Sales never include cancelled orders".
3. Click **Use this database**. The dashboards are created in less than a minute.

Accepted files:

| File | How to get it |
|---|---|
| `.db`, `.sqlite` | The SQLite file itself. Close the program that uses it first |
| `.dump` | `pg_dump -Fc -f export.dump database_name` |
| `.sql` | `pg_dump -f export.sql database_name` |

### Step 6: Create the users

In **Administration**, create one account per user and choose the organization. Users then sign in at the same address.

The first question of an organization takes longer, because the model reads the whole data model:

| | First question | Next questions |
|---|---|---|
| Graphics card (measured on a Radeon RX 6800M) | about 25 seconds | 5 to 15 seconds |
| Processor | 2 to 3 minutes | 25 to 80 seconds |

---

## 3. Starting it again later

The installation is done once. After restarting the computer:

**1.** Open WSL Ubuntu and go to the project:

```bash
cd nl2sql        # the folder where you cloned it
```

**2.** Start the services. Nothing is rebuilt and your data is kept:

```bash
docker compose up -d
```

**3.** Wait until `app` is `healthy`:

```bash
docker compose ps
```

**4.** Open http://localhost:8000.

> **On Windows with an AMD card,** Ollama must also be running in Windows (its icon is near the clock). It normally starts with Windows.

> **On Windows, keep the WSL window open.** WSL shuts down shortly after its last window is closed, and the application stops with it.

To stop everything and keep the data:

```bash
docker compose down
```

### After downloading a new version

```bash
git pull
bash install.sh
```

---

## 4. Useful commands

```bash
docker compose ps                  # status
docker compose logs -f app         # follow the application log (Ctrl+C to leave)
docker compose logs -f superset    # follow the Superset log
docker compose restart app         # apply a change made in resources/
docker compose up -d               # apply a change made in .env
grep ^SETUP_CODE .env              # show the setup code again
docker compose up -d --build       # apply a change made in the code
```

**Destructive, use with care:** this deletes the accounts, the history, the dashboards **and the database** given to the application.

```bash
docker compose down -v
```

---

## 5. Settings

The database, its tables and the business vocabulary are set **in the page** (Administration, then Replace the database). The files below are for finer settings.

| File | What it controls | Apply with |
|---|---|---|
| `.env` | Addresses, passwords, language model, limits | `docker compose up -d` |
| `resources/business_rules/` | Row, cost and time limits; one optional file per organization | `docker compose restart app` |
| `resources/dashboards/` | Your own dashboards, instead of the automatic one | `docker compose restart app` |
| `resources/prompts/` | Instructions given to the model | `docker compose restart app` |

The most useful values in `.env` (each one is explained in `.env.example`):

| Variable | Meaning |
|---|---|
| `SETUP_CODE` | Asked at the first visit to create the administrator |
| `DATABASE_MODE` | `hosted`: a file dropped in the page. `external`: an existing PostgreSQL server |
| `MAX_UPLOAD_MB` | Largest accepted file |
| `PUBLIC_URL`, `SUPERSET_BROWSER_URL` | Addresses used by the browser |
| `OLLAMA_MODEL`, `OLLAMA_NUM_CTX` | First model to download, and how much text it can read at once |
| `PLATFORM_SHARED_SECRET`, `PLATFORM_ORIGINS` | Optional: display inside another application |

### Language model and graphics card

In **Administration**, the **Assistant** section shows the model in use and whether it runs on the graphics card. Choose another one in the list and click **Use this model**: it is downloaded if needed, then tried. The current model stays in use until the new one works.

| Model | Download | Memory | |
|---|---|---|---|
| `qwen2.5-coder:3b` | 1.9 GB | 3 GB | Light, less reliable |
| `qwen2.5-coder:7b` | 4.7 GB | 6 GB | Recommended. The tests of this product use it |
| `qwen2.5-coder:14b` | 9 GB | 11 GB | More reliable, slower |
| `qwen2.5-coder:32b` | 20 GB | 23 GB | Powerful machine only |

Any other model of [ollama.com/library](https://ollama.com/library) can be entered by name. A model larger than the memory of the graphics card runs partly on the processor and is slower.

After adding or changing a graphics card, run `bash install.sh` again. To ignore the card: `bash install.sh --cpu`.

---

## 6. Troubleshooting

**`app` does not become healthy.** Read the reason in its log.

```bash
docker compose logs --tail=50 app
```

**The database file is refused.** The page says why. The usual causes: a compressed file (extract it), a MySQL or Access file (convert it to SQLite first), or an export that is not in UTF-8 (`pg_dump --encoding=UTF8`).

**A table is missing after the import.** It is not linked to an organization. Drop the file again and tick **Show it to everyone** for this table, if every organization may see it.

**The administrator's password is lost.** Create another administrator from the server. The command asks for the password:

```bash
docker compose exec app python scripts/create_admin.py new_username
```

**"The assistant is unavailable".** Look at the **Assistant** section of the administration page. If the model server is not reachable: with an AMD card on Windows, start Ollama from the Start menu; otherwise run `docker compose up -d`.

**On Windows with an AMD card, the wrong Ollama answers.** Another Ollama inside WSL uses the same port. The application does not need it. Stop it with `sudo snap stop --disable ollama` or `sudo systemctl disable --now ollama`.

**"The data model is too large for the current model settings".** Increase `OLLAMA_NUM_CTX` in `.env`. The log gives the size needed. A larger value uses more memory.

**Dashboards stay empty or show an error in the iframe.** Superset must be `healthy`, and `PUBLIC_URL` must be exactly the address typed in the browser. Use `localhost`, not `127.0.0.1`.

**"port is already allocated".** Another program uses the port. Stop it, or add `APP_PORT`, `SUPERSET_PORT` or `DEMO_PLATFORM_PORT` to `.env`. For the first two, also change `PUBLIC_URL` or `SUPERSET_BROWSER_URL`.

**Answers are very slow, or Ollama stops.** The memory is probably full: the model needs about 5.5 GB and the services about 1 GB. Close other programs, or give WSL more memory in `C:\Users\<you>\.wslconfig`, then run `wsl --shutdown` in PowerShell:

```ini
[wsl2]
memory=10GB
```

**"password authentication failed" after creating a new `.env`.** The databases still have the old passwords. Put the old `.env` back, or erase all the data with `docker compose down -v`.

---

## 7. Security notes

- Keep `.env` out of Git, and use a different one on each server.
- The file given by the administrator is loaded by an account without any privilege on the server. Accounts and rights written in it are ignored.
- When a **different** database replaces the current one, user accounts lose their organization and must be created again, so that nobody sees the data of another organization.
- `PLATFORM_SHARED_SECRET` belongs on a **server**, never in a web page.
- Do not expose PostgreSQL or Ollama to the internet.
- This installation uses HTTP on one machine. For production, follow the [checklist](docs/INTEGRATION.md#4-production-checklist): HTTPS, real addresses, backups.
- A language model can misunderstand an ambiguous question. The query used is always shown with the answer.

---

## 8. More documentation

| Document | For |
|---|---|
| [Other ways to connect](docs/INTEGRATION.md) | An existing PostgreSQL server instead of a file, display inside another application, production |
| [How it works](docs/ARCHITECTURE.md) | Pipeline, isolation, code map, known limits |
| [Tests](docs/TESTING.md) | Running the unit and live tests |
| [Requirements](docs/REQUIREMENTS.md) | Where each point of the cahier des charges is met |
