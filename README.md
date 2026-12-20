# BUYTOPIA ERP

CRM and ERP software for BUYTOPIA, an online parcel business.

## Structure

- `schema/`: database design (standard schema plan, Phase 1 SQL)
- `apps-script/`: Google Apps Script code that works on the Google Sheet
- `docs/`: notes and decisions

## Data source

The current data lives in a Google Sheet (tabs: Sales, Inventory, Purchase,
Transaction, Batch, Add Tracking, Dispatch I/P, Dispatch O/P, Raw Status).
The schema plan maps each tab to standard tables.

## Setup

1. Clone this repository.
2. Open `schema/standard-schema-plan.md` for the design.
3. To test the Phase 1 SQL locally: `sqlite3 test.db < schema/phase1_master_data.sql`
