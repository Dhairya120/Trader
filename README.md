# Personal Indian Market Intelligence Terminal

Private, single-user research terminal for NSE/BSE equities and indices (Phases 0 & 1 complete).

> **Disclaimer:** Analysis tool only — not investment advice. No profit guarantees. No live order placement exists anywhere in this codebase.

---

## Prerequisites

- **Python 3.12+** (backend venv already in `backend/.venv` or create one)
- **Node.js 20 LTS+** (`npm`)
- **Docker Desktop / Docker Compose** (optional for local TimescaleDB + Redis; when DB/Redis are down, the API falls back to an in-memory store and marks `/health` as `degraded`)
- **Zerodha Kite Connect (paid Connect plan)** API credentials for live/historical exchange data (see `docs/DATA_SETUP.md`)

---

## Setup

### 1. Environment variables

Copy `.env.example` to `.env` (never commit `.env` or `.kite_token.json`):

```powershell
Copy-Item .env.example .env
```

Fill in `.env`:
- `APP_SECRET`: any long random private string (used to encrypt the Kite access token in `provider_sessions`)
- `KITE_API_KEY` and `KITE_API_SECRET`: from `developers.kite.trade` (redirect URL `http://127.0.0.1:5000/callback`)
- Leave `DATA_PROVIDER=kite` (or set `DATA_PROVIDER=simulated` with `APP_ENV=development` for labelled UI walk testing without exchange credentials)

### 2. Full Stack via Docker Compose (Recommended)

After creating `.env` (ensure `POSTGRES_PASSWORD` and `APP_SECRET` are set), build and run **TimescaleDB, Redis, Backend API, IST Worker, and Frontend UI** together:

```powershell
docker compose up --build
```

- **Frontend UI:** `http://127.0.0.1:3000`
- **Backend API & Docs:** `http://127.0.0.1:5000/docs` and `http://127.0.0.1:5000/health`

*(Cloud backend hosting: Vercel Serverless cannot run WebSockets `/ws/market`, `worker.py`, or repo-root `config/`/`data/` reads from `backend/` alone. Deploy `backend/Dockerfile` from repo root `.` via [render.yaml](render.yaml) on Render/Railway/Fly — or use the published GHCR container `ghcr.io/dhairya120/trader-backend:latest` built by `.github/workflows/docker.yml` — and point Vercel `frontend` `NEXT_PUBLIC_API_URL` to that URL with `CORS_ORIGINS` set to your Vercel domain.)*

### 3. Local Native Setup (Without Docker)

Start TimescaleDB (PostgreSQL 16 or newer; tested on 19) and Redis 7 bound to `127.0.0.1` (`docker compose up -d timescaledb redis`), or for local PostgreSQL without Docker bootstrap roles/database with `backend\.venv\Scripts\python.exe scripts\setup_local_postgres.py`, then apply schema migrations as the owner role:

```powershell
backend\.venv\Scripts\python.exe -m app.schema
```

> **Role separation:** The Market Outlook ledger runtime connects using **only** `OUTLOOK_LEDGER_DATABASE_URL` (`outlook_writer`, `INSERT`/`SELECT` only, zero DDL/mutation privileges). Table-owner credentials (`DATABASE_URL` / `postgres`) are strictly for schema migrations (`python -m app.schema`) and throwaway DB verification (`scripts/verify_outlook_postgres.py`), never for runtime ledger mutations.

### 4. Native Backend (API + Worker, Without Docker)

Install into `backend/.venv` if not already installed:

```powershell
python -m venv backend\.venv
backend\.venv\Scripts\pip install -e backend[dev]
```

Run the FastAPI server on `127.0.0.1:5000` (from `backend/`):

```powershell
Push-Location backend
.\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 5000
```

Run the scheduler worker in a separate terminal (from `backend/`):

```powershell
Push-Location backend
.\.venv\Scripts\python.exe worker.py
```

### 5. Native Frontend (Next.js, Without Docker)

Install dependencies and start on `127.0.0.1:3000`:

```powershell
Push-Location frontend
npm install
npm run dev
```

Open `http://127.0.0.1:3000` in your browser. If no Kite session is active, click **Log in to Kite** in the top bar (or verify `SIMULATED` watermark if `DATA_PROVIDER=simulated`).

---

## Lint & Tests

Backend (from repo root):

```powershell
backend\.venv\Scripts\ruff.exe check backend
backend\.venv\Scripts\python.exe -m pytest backend\tests -v
```

Frontend (from `frontend/`):

```powershell
npm run lint
npm run build
```

---

## Key Documentation

- `docs/PRD.md` — Product spec and roadmap rules
- `docs/ARCHITECTURE.md` — Component boundaries, data flow, and failure modes
- `docs/SCHEMA.md` — PostgreSQL/TimescaleDB DDL and retention policies
- `docs/DATA_SETUP.md` — Zerodha Kite Connect setup & smoke tests (`scripts/kite_login.py`, `scripts/kite_smoke_test.py`)
- `docs/integrations/kite.md` — Verified Kite Connect v3 notes and index tradingsymbols
- `docs/PHASE_1_REPORT.md` — Phase 0 + Phase 1 verification checklist and known gaps
