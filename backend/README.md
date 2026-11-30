# TargetHub backend

The canonical backend is the FastAPI application under `backend/app`. PostgreSQL and Alembic are used by the production Compose stack; SQLite is for development/evaluation only.

## Local validation

```bash
bash scripts/bootstrap-backend.sh
source backend/.venv/bin/activate
cd backend
python -m pytest -q
python -m compileall -q app
```

Without activating:

```bash
backend/.venv/bin/python -m pytest -q backend/tests/
backend/.venv/bin/python -m compileall -q backend/app
```

## Runtime layout

- API package: `backend/app`
- React production files: copied from `frontend/dist` to `backend/app/web/react`
- Agent and enrollment installers: `backend/app/web/agent`
- Admin console: `python -m app.manage --help`
- API service in Compose: `api`
- PostgreSQL service in Compose: `db`

## First administrator

There is no open public signup. A fresh installation generates `ADMIN_BOOTSTRAP_TOKEN`; the browser calls
the one-time bootstrap endpoint to create the first administrator. Bootstrap returns `409` after any user
exists. Administrators can then create accounts directly or issue one-time invitations. Invitation
registration fixes the invited e-mail, display name and role and is rate limited.

## Database lifecycle

```bash
cd backend
export SECRET_KEY=test-secret-key
python -m alembic heads
python -m alembic current
python -m alembic upgrade head
```

Back up the Compose PostgreSQL service before migration:

```bash
docker compose exec -T db pg_dump -U targethub targethub > targethub-backup.sql
```

Run migration lifecycle tests:

```bash
backend/.venv/bin/python -m pytest -q backend/tests/test_migrations_lifecycle.py
```

## Authorization conventions

- `401`: missing, invalid or expired authentication.
- `403`: authenticated but insufficient role.
- `409`: authorized request conflicts with current state.
- Agent enrollment/heartbeat use agent credentials rather than user bearer tokens.

See the root README, architecture overview and current project-status document before changing runtime or deployment behavior.