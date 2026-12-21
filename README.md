# BUYTOPIA ERP

Order, stock, purchase, dispatch, tracking, finance and loan management for BUYTOPIA (India Post parcels, Kerala).
Python standard library only — nothing to install.

## Run (Google Sheet as the database)

The data lives in the Google Sheet **BUYTOPIA ERP Database** (one tab per table). The app reaches it through an
Apps Script web app (`apps-script/Gateway.gs`) protected by a secret token.

```bash
pip install -r requirements.txt     # certifi (CA certificates for Python on macOS)
python3 app/server.py               # open http://127.0.0.1:8000
```

`data/config.json` (git-ignored) holds `{"gateway_url": "...", "token": "..."}`. Without it the app falls back to the
local file `data/erp.db` (made by `scripts/import_sheet.py`).

How it works: at start-up the whole sheet is loaded into memory; every change is written back to the sheet within the
same request. If Google is unreachable the app keeps working, warns, and pushes the missed changes on the next change.
`data/cache.db` is a local safety copy refreshed after each successful save.

## Layout
- `schema/erp_schema.sql` — full SQLite schema (all modules) + reference seed data
- `schema/standard-schema-plan.md` — design plan and code policy
- `scripts/import_sheet.py` — sheet → database importer with stock reconciliation
- `app/server.py` — JSON API + static file server
- `app/sheetstore.py` — Google Sheet <-> in-memory database sync
- `apps-script/Gateway.gs` — web-app gateway deployed in the Apps Script project (token placeholder in git)
- `app/static/index.html` — web UI (navy/gold, BUYTOPIA logo)
- `apps-script/Code.gs` — read-only Apps Script helpers for the sheet
- `prototype/index.html` — early clickable mock-up (superseded)

## Modules
Dashboard · Sales (orders, returns) · Customers · Products & stock · Purchase · Packing & dispatch (scan, batches, courier CSV) ·
Tracking (status import) · Finance (ledger) · Loans · Reports · Settings.

## Codes
Imported records keep their old codes. New ones are sequential: `ORD-000001`, `PUR-000001`, `CUS-…`, `PRD-0009`, `LON-…`, `TXN-…`, `RET-…`.
Stock on hand, profit, loan balances and account balances are always calculated, never typed.


## Deploying on Vercel

The app runs as one Vercel Python function (`api/index.py`, `vercel.json`). The database stays in the Google Sheet.

Environment variables (Project Settings > Environment Variables, Production):

| Name | Value |
|---|---|
| `GATEWAY_URL` | the Apps Script web-app URL (`gateway_url` in `data/config.json`) |
| `GATEWAY_TOKEN` | the gateway token (`token` in `data/config.json`) |
| `GEMINI_API_KEY` | the Gemini key (optional; Paste orders falls back to the basic parser) |
| `APP_PASSWORD` | a password; the site asks for it (any user name) before showing anything |

Notes:
- The first request after the app has been idle loads the whole sheet (about 30-60 seconds).
- Vercel can run more than one copy of the function. Each copy keeps its own in-memory data, so two people (or two tabs
  on different copies) writing at once can overwrite each other's rows in the sheet. Use it one person at a time.
- After 5 idle minutes (`ERP_IDLE_RELOAD`, seconds) a copy re-reads the sheet before serving, so it does not work from old data.
- `data/` (with the secrets) is never uploaded (`.vercelignore`).
