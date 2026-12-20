# BUYTOPIA ERP

Order, stock, purchase, dispatch, tracking, finance and loan management for BUYTOPIA (India Post parcels, Kerala).
Python standard library only — nothing to install.

## Run

```bash
python3 scripts/import_sheet.py --download   # one-time: read the Google Sheet (read-only) and build data/erp.db
python3 app/server.py                        # open http://127.0.0.1:8000
```

`data/` holds customer details and is git-ignored. Re-running the import **recreates** `data/erp.db` from the sheet,
so do not re-run it after you start entering real data in the app.

## Layout
- `schema/erp_schema.sql` — full SQLite schema (all modules) + reference seed data
- `schema/standard-schema-plan.md` — design plan and code policy
- `scripts/import_sheet.py` — sheet → database importer with stock reconciliation
- `app/server.py` — JSON API + static file server
- `app/static/index.html` — web UI (navy/gold, BUYTOPIA logo)
- `apps-script/Code.gs` — read-only Apps Script helpers for the sheet
- `prototype/index.html` — early clickable mock-up (superseded)

## Modules
Dashboard · Sales (orders, returns) · Customers · Products & stock · Purchase · Packing & dispatch (scan, batches, courier CSV) ·
Tracking (status import) · Finance (ledger) · Loans · Reports · Settings.

## Codes
Imported records keep their old codes. New ones are sequential: `ORD-000001`, `PUR-000001`, `CUS-…`, `PRD-0009`, `LON-…`, `TXN-…`, `RET-…`.
Stock on hand, profit, loan balances and account balances are always calculated, never typed.
