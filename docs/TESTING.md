# Tests

Unit tests need no service:

```bash
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest tests/unit
```

Live tests use the real PostgreSQL, Superset and language model. **They replace the database and create accounts: use a test
installation**, just started and without administrator. The first one plays the whole first start and leaves the sample data
that the others need:

```bash
bash scripts/live_tests.sh tests/live/test_installation.py # first administrator, files, detection, replacement
bash scripts/live_tests.sh tests/live/test_database.py     # PostgreSQL isolation
bash scripts/live_tests.sh tests/live/test_superset.py     # Superset RBAC, RLS, embedding, platform tokens
bash scripts/live_tests.sh tests/live/test_actions.py      # changing, saving and protecting an answer
bash scripts/live_tests.sh tests/live/test_questions.py    # real questions, figures compared with reference SQL (slow)
```

The last one replaces the sample with `demo/example_shop.db`:

```bash
bash scripts/live_tests.sh tests/live/test_uploaded_questions.py # questions on a dropped file (slow)
```

Choice of the model, on an installation that starts with `OLLAMA_MODEL=qwen2.5-coder:0.5b`:

```bash
bash scripts/live_tests.sh tests/live/test_assistant.py    # automatic download, other models, wrong names
```

To measure the model on your own data, add questions and reference queries to `CASES` in `tests/live/test_questions.py`.
