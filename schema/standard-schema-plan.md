# BUYTOPIA CRM/ERP — Standard Schema Plan (v2)

Source: the manual Google Sheet "Sales" (11 tabs: 9 data tables, 2 pivot reports).
Target: a normalized relational schema with clear modules, primary/foreign keys, computed values kept out of storage.

**Decisions recorded in v2**
- Existing codes (8-character order IDs, purchase codes, courier barcodes) are kept unchanged, because printing labels for them has already been sent to the lab.
- New records use sequential codes from the go-live date.
- "Batch" means the **dispatch batch**. It is temporary and may be removed later.
- **Loans are a separate module** that manages money borrowed from or lent to others. Normal cash flow stays in Transactions.
- **B P = Business Parcel** and **S P = Speed Post** (confirmed).
- The existing pivot reports from the sheet are ignored for now. Reports will be built when needed.

---

## 1. Design rules

1. **One fact, one place.** Customer, address, product, vendor and courier data are stored once and referenced by ID.
2. **Stable keys.** Every table has a surrogate primary key. Human codes (order code, barcode, product SKU) are unique columns, not join keys.
3. **Codes.** Existing codes are kept as-is. New codes are sequential, with a fixed prefix per entity (see section 1a).
4. **Derived values are computed, not typed.** Date from timestamp, line totals, profit, stock on hand and balances are calculated.
5. **Typed fields.** Phone numbers and pincodes are text. Money is decimal. Dates are date/time. Statuses are enums.
6. **Single ledgers.** Stock changes only through the stock movement ledger. Cash moves only through the transaction ledger. Loan money moves through the loan module, which posts to the transaction ledger.
7. **Reports are views or queries**, built on demand, never stored copies.

### 1a. Code policy

| Entity | Existing codes | New code format (sequential) |
|---|---|---|
| Sales order | 8-char hex (e.g. `66d75249`), keep as-is | `ORD-000001` |
| Purchase | 8-char hex (e.g. `7d56fd4f`), keep as-is | `PUR-000001` |
| Shipment (courier barcode) | Courier-issued, keep as-is | Issued by courier, not generated |
| Product | Numeric ID 1–8 in Inventory, keep as-is | `PRD-0001` |
| Customer | None (new) | `CUS-000001` |
| Loan | None (new) | `LON-000001` |
| Transaction | None (new) | `TXN-000001` |

Sequence rule: the counter only increases. Once used, a code is never reused, even if the record is deleted.

---

## 2. Hierarchy of modules

```
BUYTOPIA ERP
├── 1. Master Data
│   ├── 1.1 Product
│   ├── 1.2 Product Category
│   ├── 1.3 Packaging (dimensions and weight)
│   ├── 1.4 Customer
│   ├── 1.5 Address
│   ├── 1.6 Vendor (Supplier)
│   ├── 1.7 Carrier and Service (Business Parcel, Speed Post)
│   ├── 1.8 Category (income and expense)
│   ├── 1.9 Payment Method
│   ├── 1.10 Account (Cash / Bank)
│   └── 1.11 Company Profile (sender details)
│
├── 2. Sales (Order-to-Cash)
│   ├── 2.1 Sales Order
│   ├── 2.2 Sales Order Line
│   ├── 2.3 Return
│   ├── 2.4 Dispatch Batch (temporary, may be removed later)
│   └── 2.5 Bill file reference
│
├── 3. Inventory
│   ├── 3.1 Stock Movement (ledger)
│   ├── 3.2 Opening Balance (as a movement)
│   └── 3.3 Stock on Hand (computed)
│
├── 4. Purchasing
│   ├── 4.1 Purchase (vendor bill)
│   ├── 4.2 Purchase Line
│   └── 4.3 Vendor batch label (text on the purchase)
│
├── 5. Logistics (Dispatch and Tracking)
│   ├── 5.1 Packing Scan (product to tracking barcode)
│   ├── 5.2 Shipment (one per parcel)
│   ├── 5.3 Shipment Dimensions (weight, L, B, H)
│   ├── 5.4 Tracking Event (history, deduplicated)
│   └── 5.5 Courier Upload Export (generated, not stored)
│
├── 6. Finance (Cash Flow)
│   ├── 6.1 Transaction (cash ledger)
│   ├── 6.2 Courier Remittance (COD and prepaid payouts)
│   └── 6.3 Account Balance (computed)
│
├── 7. Loans (separate module)
│   ├── 7.1 Loan Party (person or company)
│   ├── 7.2 Loan (borrowed or lent)
│   ├── 7.3 Loan Repayment
│   └── 7.4 Loan Balance (computed)
│
└── 8. Reports (on demand, not built yet)
```

---

## 3. Standard tables (proposed)

### 1. Master Data

- **product** — `product_id` PK, `product_code` UNIQUE (e.g. `PRD-0001`, existing numeric IDs mapped in), `name` UNIQUE, `category_id` FK, `unit` (default `pc`), `standard_cost` DECIMAL, `selling_price` DECIMAL, `mrp` DECIMAL, `is_active` BOOL
- **product_category** — `category_id` PK, `name` UNIQUE
- **product_packaging** — `product_id` FK, `weight_g` INT, `length_cm`, `breadth_cm`, `height_cm` DECIMAL
- **customer** — `customer_id` PK, `customer_code` UNIQUE, `name`, `mobile` TEXT, `alt_mobile` TEXT, `email` NULL
- **address** — `address_id` PK, `customer_id` FK, `line1`, `line2`, `line3`, `city`, `district`, `state`, `pincode` TEXT, `country` DEFAULT `IN`
- **vendor** — `vendor_id` PK, `name` UNIQUE, `contact`, `is_active`
- **carrier** — `carrier_id` PK, `name` ("India Post")
- **carrier_service** — `service_id` PK, `carrier_id` FK, `name` ENUM(Business Parcel, Speed Post), `courier_code` (e.g. `BUSINESS_PARCEL`, `SP_INLAND_PARCEL`)
- **category** — `category_id` PK, `name` UNIQUE, `kind` ENUM(income, expense)
- **payment_method** — `code` PK (COD, PREPAID), `label`
- **account** — `account_id` PK, `name`, `type` ENUM(cash, bank)
- **company_profile** — single row: sender name, address, mobile, pincode, KYC and tax defaults for courier export

### 2. Sales

- **sales_order** — `order_id` PK, `order_code` UNIQUE (existing 8-char or `ORD-000001`), `customer_id` FK, `address_id` FK, `ordered_at` TIMESTAMP, `payment_method` FK, `batch_id` FK NULL, `parcel_type`, `bill_file` TEXT, `status` ENUM(new, packed, dispatched, delivered, returned, cancelled)
- **sales_order_line** — `line_id` PK, `order_id` FK, `product_id` FK, `qty` INT, `unit_price` DECIMAL, `unit_cost` DECIMAL (copied at sale time), `line_amount` = qty × unit_price (computed), `line_profit` = line_amount − qty × unit_cost (computed)
- **return_order** — `return_id` PK, `order_id` FK, `returned_at`, `return_amount` DECIMAL, `return_cost` DECIMAL, `reason`, `return_bill_file`
- **dispatch_batch** — `batch_id` PK, `name` UNIQUE, `batch_date` DATE, `is_active` BOOL (at most one active)

### 3. Inventory

- **stock_movement** — `movement_id` PK, `product_id` FK, `moved_on` DATE, `qty_change` INT (+ in, − out), `movement_type` ENUM(opening, purchase, sale, return_in, adjustment), `ref_table`, `ref_id`
- **stock_on_hand** (computed) — `SUM(qty_change)` per product

### 4. Purchasing

- **purchase** — `purchase_id` PK, `purchase_code` UNIQUE (existing 8-char or `PUR-000001`), `vendor_id` FK, `purchased_on` DATE, `vendor_batch_label` TEXT (e.g. "6th batch"), `notes`
- **purchase_line** — `line_id` PK, `purchase_id` FK, `product_id` FK, `qty` INT, `unit_cost` DECIMAL, `line_total` = qty × unit_cost (computed)

### 5. Logistics

- **packing_scan** — `scan_id` PK, `product_id` FK, `tracking_barcode` UNIQUE, `scanned_at`, `order_id` FK NULL (set when linked)
- **shipment** — `shipment_id` PK, `barcode` UNIQUE, `order_id` FK NULL, `service_id` FK, `cod_amount` DECIMAL NULL, `booked_at_office`, `booked_on` DATE, `destination_office`, `current_status`, `last_event_at`
- **shipment_dimensions** — `shipment_id` FK, `weight_g`, `length_cm`, `breadth_cm`, `height_cm`
- **tracking_event** — `event_id` PK, `shipment_id` FK, `event_at` TIMESTAMP, `status`, `event_text`, UNIQUE(`shipment_id`, `event_at`, `event_text`)
- **courier_export** — not a table; generated from `shipment`, `order`, `customer`, `address`, `company_profile`

### 6. Finance (Cash Flow)

- **transaction** — `txn_id` PK, `txn_code` UNIQUE (`TXN-000001`), `txn_date` DATE, `direction` ENUM(in, out), `amount` DECIMAL (always positive), `category_id` FK, `account_id` FK, `status` ENUM(done, pending), `description`, `reference_type` / `reference_id` (order, purchase, shipment or loan), `signed_amount` (computed: out → −amount)
- **courier_remittance** — `remittance_id` PK, `service_id` FK, `received_on` DATE, `amount` DECIMAL, `remit_type` ENUM(cod, prepaid), `txn_id` FK UNIQUE

### 7. Loans (separate module)

- **loan_party** — `party_id` PK, `party_code` UNIQUE, `name`, `type` ENUM(person, company), `contact`
- **loan** — `loan_id` PK, `loan_code` UNIQUE (`LON-000001`), `party_id` FK, `direction` ENUM(borrowed, lent), `principal` DECIMAL, `taken_on` DATE, `due_on` DATE NULL, `status` ENUM(open, closed), `purpose`
- **loan_repayment** — `repayment_id` PK, `loan_id` FK, `paid_on` DATE, `amount` DECIMAL, `txn_id` FK UNIQUE (the cash entry that moved the money)
- **loan_balance** (computed) — principal minus repayments per loan

**How loans post to cash:** taking a loan creates one `transaction` (direction in, reference = loan). A repayment creates one `transaction` (direction out, reference = loan repayment). No duplicate "pending" entries.

### 8. Reports

Built on demand. No tables.

---

## 4. Mapping: current tabs to standard tables

| Current tab | Standard tables | Notes |
|---|---|---|
| **Sales** | `sales_order`, `sales_order_line`, `customer`, `address`, `return_order` | Customer and address split out. Date formula dropped (use `ordered_at`). Profit and line totals computed. Existing order codes kept. |
| **Inventory** | `product`, `product_packaging`, `stock_movement` | Existing IDs 1–8 mapped into `product_code`. `Initial Qty` becomes an `opening` movement. `Quantity` becomes computed. |
| **Purchase** | `vendor`, `purchase`, `purchase_line`, `stock_movement` | Existing purchase codes kept. `Total Cost` computed. Vendor names unified. |
| **Transaction** | `transaction`, `category`, `account`, `courier_remittance`; loan rows move to `loan`, `loan_party`, `loan_repayment` | `OG Amount` replaced by `signed_amount`. Loan rows are split out, one record per loan. |
| **Batch** | `dispatch_batch` | Temporary. Sales.Batch becomes FK. |
| **Add Tracking** | `packing_scan` | Layout fixed to one row per scan. |
| **Dispatch I/P** | `shipment_dimensions` (via `shipment`) | Merged with Dispatch O/P by barcode. |
| **Dispatch O/P** | `courier_export` (generated), `shipment`, `customer` | Sender fields move to `company_profile`. |
| **Raw Status** | `tracking_event`, `shipment.current_status` | Deduplicated by (shipment, time, text). Blank import rows dropped. |
| **Daily Report** | — | Ignored for now. Built on demand later. |
| **Tran. Report** | — | Ignored for now. Built on demand later. |

---

## 5. Data cleanup to do during conversion

Existing codes are not changed, so the printed labels stay valid.

1. **Mobile numbers** — convert to text, keep leading zeros.
2. **Order codes** — check the 1,000-row boundary where the case changes (lowercase to uppercase). Both forms are kept as-is.
3. **Purchase totals** — 10+ rows where Total ≠ Qty × Unit Cost. Decide the correct value per row before converting.
4. **Vendor names** — `owlstone` / `owl stone`, `fareware` / `fairware` → one vendor each.
5. **Categories** — `meta`, `ad creation`, `grains ad`, typos (`contnr`, `fridhe`, `conatiner`, `1th`) → controlled list.
6. **Missing Purchase batches** — Grains Container batches 2, 3, 4, 5 and 11 exist in the ledger but not in Purchase. Add them or confirm they are not stock.
7. **Negative stock** — Grains Container (−7) and negative opening quantity (Spice Container −13). Verify against physical count.
8. **Dispatch I/P vs O/P weight/product mismatches** — verify barcode to product mapping before import.
9. **Loan rows** — each loan currently appears as a Done expense plus a Pending income. Convert each pair into one `loan` record, with repayments linked to cash transactions.

---

## 6. Build phases

1. **Phase 1 — Master data**: product, customer, address, vendor, carrier and services, category, account, payment method, company profile.
2. **Phase 2 — Purchase and stock**: purchase, purchase_line, stock_movement, opening balances, stock_on_hand.
3. **Phase 3 — Sales and returns**: sales_order, sales_order_line, return_order, dispatch_batch.
4. **Phase 4 — Logistics**: packing_scan, shipment, shipment_dimensions, tracking_event, courier_export.
5. **Phase 5 — Finance**: transaction, courier_remittance, account balance.
6. **Phase 6 — Loans**: loan_party, loan, loan_repayment, loan balance.
7. **Phase 7 — Data migration and reconciliation**: import each phase and reconcile counts and totals against the sheet before switching over.
8. **Phase 8 — Reports**: built on demand.

---

## 7. Decisions recorded

| # | Question | Decision |
|---|---|---|
| 1 | Keep 8-char codes or switch? | Keep existing codes. New records use sequential codes (section 1a). |
| 2 | What is Batch? | Dispatch batch. Temporary, may be removed later. |
| 3 | Loans in Transactions or separate? | Separate module (section 3, item 7). |
| 4 | What do B P / S P mean? | Business Parcel and Speed Post. |
| 5 | Must old reports match? | No. Old reports are ignored. Reports are built later. |

No open decisions remain in this plan.
