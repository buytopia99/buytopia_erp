#!/usr/bin/env python3
"""Import the BUYTOPIA Google Sheet into the ERP SQLite database.

Read-only on the sheet: it only downloads CSV exports. Run:

    python3 scripts/import_sheet.py --download          # fetch CSVs, then import
    python3 scripts/import_sheet.py --csv-dir ./csv     # import already-downloaded CSVs

Existing codes (order IDs, purchase IDs, barcodes, product IDs) are kept as-is.
"""
import argparse
import csv
import os
import re
import sqlite3
import sys
import urllib.request
from datetime import datetime

SHEET_ID = "1WOFiv8mOVGOOriBJDUgiUmI9b5qUkaf-AKKCGHvRSZU"
TABS = {
    "sales": 0, "transaction": 1460247674, "inventory": 440665804, "purchase": 1870629755,
    "batch": 2077503716, "rawstatus": 722196262, "dispip": 1392589682,
    "dispop": 398587707, "addtrack": 26287198,
}
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCHEMA = os.path.join(ROOT, "schema", "erp_schema.sql")
DEFAULT_DB = os.path.join(ROOT, "data", "erp.db")

VENDOR_NAMES = {
    "owlstone": "Owlstone", "owl stone": "Owlstone", "supply zone": "Supply Zone",
    "mishwa enterprise": "Mishwa Enterprise", "mega deals": "Mega Deals",
    "fareware": "Fareware", "fairware": "Fareware", "vihant enterprises": "Vihant Enterprises",
    "angadimart": "Angadimart",
}
LOAN_PARTIES = {  # description -> (party name, direction)
    "aju dad": ("Aju's dad", "borrowed"), "aju frnd": ("Aju's friend", "borrowed"),
    "aju taken": ("Aju", "lent"), "aju": ("Aju", "lent"),
    "liyan taken": ("Liyan", "lent"), "nivedh": ("Nivedh", "lent"),
}


def download(csv_dir):
    os.makedirs(csv_dir, exist_ok=True)
    for name, gid in TABS.items():
        url = f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/export?format=csv&gid={gid}"
        with urllib.request.urlopen(url, timeout=60) as resp:
            data = resp.read()
        with open(os.path.join(csv_dir, name + ".csv"), "wb") as fh:
            fh.write(data)
        print(f"downloaded {name}: {len(data)} bytes")


def read(csv_dir, name):
    with open(os.path.join(csv_dir, name + ".csv"), encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def num(value, default=0.0):
    value = (value or "").strip().replace(",", "")
    try:
        return float(value)
    except ValueError:
        return default


def parse_ts(value):
    value = (value or "").strip()
    for fmt in ("%m/%d/%Y %H:%M:%S", "%m/%d/%Y"):
        try:
            return datetime.strptime(value, fmt).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            pass
    return None


def parse_day(value):
    value = (value or "").strip()
    for fmt in ("%m/%d/%Y", "%d-%b-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(value, fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return None


def digits(mobile):
    d = re.sub(r"\D", "", mobile or "")
    return d[-10:] if len(d) >= 10 else d


def norm(text):
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv-dir", default=os.path.join(ROOT, "data", "csv"))
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--download", action="store_true")
    args = ap.parse_args()

    if args.download:
        download(args.csv_dir)
    if not os.path.isdir(args.csv_dir):
        sys.exit("CSV folder not found. Use --download or --csv-dir.")

    os.makedirs(os.path.dirname(args.db), exist_ok=True)
    if os.path.exists(args.db):
        os.remove(args.db)
    db = sqlite3.connect(args.db)
    db.execute("PRAGMA foreign_keys = ON")
    with open(SCHEMA, encoding="utf-8") as fh:
        db.executescript(fh.read())
    db.execute("PRAGMA foreign_keys = ON")
    cur = db.cursor()
    notes = []

    # ---------- products and opening stock ----------
    inv = read(args.csv_dir, "inventory")
    product_by_name = {}
    for row in inv:
        if not row["Product Name"].strip():
            continue
        pid = int(row["ID"])
        cur.execute(
            "INSERT INTO product (product_id, product_code, name, standard_cost, selling_price, mrp) VALUES (?,?,?,?,?,?)",
            (pid, row["ID"].strip(), row["Product Name"].strip(), num(row["Cost"]),
             num(row["Selling Price"]), num(row["MRP"])))
        product_by_name[norm(row["Product Name"])] = pid
        qty = int(num(row["Initial Qty"]))
        if qty:
            cur.execute("INSERT INTO stock_movement (product_id, moved_on, qty_change, movement_type, note) VALUES (?,?,?,?,?)",
                        (pid, "2026-06-01", qty, "opening", "Initial Qty from sheet"))
    std_cost = dict(cur.execute("SELECT product_id, standard_cost FROM product"))

    # ---------- vendors and purchases ----------
    vendor_ids = {}

    def vendor_for(text):
        key = norm(text)
        if not key:
            return None
        canon = None
        for k, v in VENDOR_NAMES.items():
            if k in key:
                canon = v
                break
        if canon is None:
            canon = text.strip().title()
        if canon not in vendor_ids:
            cur.execute("INSERT INTO vendor (name) VALUES (?)", (canon,))
            vendor_ids[canon] = cur.lastrowid
        return vendor_ids[canon]

    purchase_total = 0.0
    for row in read(args.csv_dir, "purchase"):
        code = row["Purchase ID"].strip()
        if not code:
            continue
        pid = product_by_name.get(norm(row["Item"]))
        if pid is None:
            notes.append(f"purchase {code}: unknown product {row['Item']!r}")
            continue
        vend_text, remark = row["Vender"].strip(), row["Remark"].strip()
        if "/" in vend_text:  # vendor column holds a remark, e.g. '10th batch/owlstone/16psc'
            remark, vend_text = vend_text, vend_text
        vendor_id = vendor_for(vend_text)
        day = parse_day(row["Date"]) or "2026-01-01"
        cur.execute("INSERT INTO purchase (purchase_code, vendor_id, purchased_on, vendor_batch_label, notes) VALUES (?,?,?,?,?)",
                    (code, vendor_id, day, remark, row["Description"].strip() or None))
        purchase_id = cur.lastrowid
        qty, unit, total = int(num(row["Qty"])), num(row["Unit Cost"]), num(row["Total Cost"])
        cur.execute("INSERT INTO purchase_line (purchase_id, product_id, qty, unit_cost, line_total) VALUES (?,?,?,?,?)",
                    (purchase_id, pid, qty, unit, total))
        purchase_total += total
        if abs(qty * unit - total) > 1:
            notes.append(f"purchase {code}: total {total:g} differs from qty x unit cost {qty * unit:g} (kept as paid)")
        if qty:
            cur.execute("INSERT INTO stock_movement (product_id, moved_on, qty_change, movement_type, ref_table, ref_id) VALUES (?,?,?,?,?,?)",
                        (pid, day, qty, "purchase", "purchase", purchase_id))

    # ---------- batches ----------
    batch_ids = {}
    for row in read(args.csv_dir, "batch"):
        name = row["Batch Name"].strip()
        if not name:
            continue
        cur.execute("INSERT INTO dispatch_batch (name, batch_date, is_active) VALUES (?,?,?)",
                    (name, parse_day(row["Date"]), 1 if row["Active"].strip().upper() == "TRUE" else 0))
        batch_ids[name] = cur.lastrowid

    def batch_for(name):
        name = (name or "").strip()
        if not name:
            return None
        if name not in batch_ids:
            cur.execute("INSERT INTO dispatch_batch (name, batch_date, is_active) VALUES (?,?,0)", (name, None))
            batch_ids[name] = cur.lastrowid
            notes.append(f"batch {name!r} used in Sales but missing from the Batch tab; created as legacy")
        return batch_ids[name]

    # ---------- customers, orders, returns ----------
    customer_ids, address_ids = {}, {}
    counter = {"cus": 0}

    def customer_for(name, mobile, alt):
        key = digits(mobile) or ("name:" + norm(name))
        if key not in customer_ids:
            counter["cus"] += 1
            code = f"CUS-{counter['cus']:06d}"
            cur.execute("INSERT INTO customer (customer_code, name, mobile, alt_mobile) VALUES (?,?,?,?)",
                        (code, (name or "Unknown").strip() or "Unknown", digits(mobile) or "", digits(alt) or None))
            customer_ids[key] = cur.lastrowid
        return customer_ids[key]

    def address_for(customer_id, row):
        text = (row["Address"] or "").strip()
        city = row["Receiver City"].strip() or None
        pin = row["Receiver Pincode"].strip()
        if not pin:
            m = re.findall(r"\b\d{6}\b", text)
            pin = m[-1] if m else None
        if not text and not city:
            return None
        key = (customer_id, text, city)
        if key not in address_ids:
            cur.execute("INSERT INTO address (customer_id, line1, line2, line3, city, state, pincode) VALUES (?,?,?,?,?,?,?)",
                        (customer_id, text or row["Receiver Add Line 1"].strip() or None,
                         row["Receiver Add Line 2"].strip() or None, row["Receiver Add Line 3"].strip() or None,
                         city, row["Receiver State/Ut"].strip() or None, pin))
            address_ids[key] = cur.lastrowid
        return address_ids[key]

    SERVICE = {"BUSINESS PARCEL": 1, "SPEED PARCEL": 2}
    sales = read(args.csv_dir, "sales")
    order_by_code, order_rows, returns = {}, {}, []
    sales_total = 0.0
    for row in sales:
        code = row["Order ID"].strip()
        if not code:
            continue
        pid = product_by_name.get(norm(row["Product Name"]))
        ts = parse_ts(row["Timestamp"])
        if pid is None or ts is None:
            notes.append(f"sales {code}: skipped (product {row['Product Name']!r}, timestamp {row['Timestamp']!r})")
            continue
        if row["Payment Method"].strip() == "RETURN":
            returns.append((row, pid, ts))
            continue
        qty = int(num(row["Quantity"], 1)) or 1
        amount = num(row["Amount"])
        cost_text = row["Cost"].strip()
        cost = num(cost_text) if cost_text else std_cost[pid] * qty
        customer_id = customer_for(row["Customer Name"], row["Mobile Number"], row["Alternate Mobile"])
        address_id = address_for(customer_id, row)
        method = row["Payment Method"].strip() or "COD"
        cur.execute(
            "INSERT INTO sales_order (order_code, customer_id, address_id, ordered_at, payment_method, service_id, batch_id, bill_file, status, notes) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (code, customer_id, address_id, ts, method, SERVICE.get(row["Parcel Type"].strip().upper()),
             batch_for(row["Batch"]), row["Bill"].strip() or None, "packed" if row["Batch"].strip() else "new",
             None if cost_text else "cost estimated at import"))
        order_id = cur.lastrowid
        order_by_code[code] = order_id
        cur.execute("INSERT INTO sales_order_line (order_id, product_id, qty, amount, cost) VALUES (?,?,?,?,?)",
                    (order_id, pid, qty, amount, cost))
        cur.execute("INSERT INTO stock_movement (product_id, moved_on, qty_change, movement_type, ref_table, ref_id) VALUES (?,?,?,?,?,?)",
                    (pid, ts[:10], -qty, "sale", "sales_order", order_id))
        sales_total += amount
        order_rows[order_id] = row
        tracking = row["Tracking ID"].strip()
        if tracking:
            exists = cur.execute("SELECT 1 FROM shipment WHERE barcode=?", (tracking,)).fetchone()
            if exists:
                notes.append(f"sales {code}: tracking {tracking} already used by another order (kept on the first)")
            else:
                cur.execute("INSERT INTO shipment (barcode, order_id, service_id, cod_amount, booked_on, current_status) VALUES (?,?,?,?,?,?)",
                            (tracking, order_id, SERVICE.get(row["Parcel Type"].strip().upper()),
                             amount if method == "COD" else None, ts[:10], None))
                cur.execute("UPDATE sales_order SET status='dispatched' WHERE order_id=?", (order_id,))

    return_total = 0.0
    for row, pid, ts in returns:
        qty = abs(int(num(row["Quantity"], 1))) or 1
        linked = order_by_code.get(row["Return Order"].strip())
        customer_id = customer_for(row["Customer Name"], row["Mobile Number"], row["Alternate Mobile"])
        cur.execute(
            "INSERT INTO return_order (return_code, order_id, customer_id, product_id, qty, return_amount, return_cost, returned_at, batch_id, note) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (row["Order ID"].strip(), linked, customer_id, pid, qty, abs(num(row["Amount"])), num(row["Return Cost"]),
             ts, batch_for(row["Batch"]), None if linked else "original order not identified in sheet"))
        rid = cur.lastrowid
        cur.execute("INSERT INTO stock_movement (product_id, moved_on, qty_change, movement_type, ref_table, ref_id) VALUES (?,?,?,?,?,?)",
                    (pid, ts[:10], qty, "return_in", "return_order", rid))
        if linked:
            cur.execute("UPDATE sales_order SET status='returned' WHERE order_id=?", (linked,))
        return_total += abs(num(row["Amount"]))

    # ---------- shipments: courier status, dimensions, scans ----------
    ART_SERVICE = {"BUSINESS_PARCEL": 1, "SP_INLAND_PARCEL": 2}

    def shipment_id_for(barcode, service_id=None):
        r = cur.execute("SELECT shipment_id FROM shipment WHERE barcode=?", (barcode,)).fetchone()
        if r:
            return r[0]
        cur.execute("INSERT INTO shipment (barcode, service_id) VALUES (?,?)", (barcode, service_id))
        return cur.lastrowid

    for row in read(args.csv_dir, "rawstatus"):
        barcode = row["Article Number"].strip()
        if not barcode:
            continue
        sid = shipment_id_for(barcode, ART_SERVICE.get(row["Article Type"].strip()))
        event = row["Last Event"].strip()
        m = re.search(r"on (\d{2}/\d{2}/\d{4}) (\d{2}:\d{2}:\d{2})", event)
        last_at = None
        if m:
            last_at = datetime.strptime(m.group(1) + " " + m.group(2), "%d/%m/%Y %H:%M:%S").strftime("%Y-%m-%d %H:%M:%S")
        booked = parse_day(row["Booked On"])
        cur.execute(
            """UPDATE shipment SET booked_at_office=COALESCE(NULLIF(?, ''), booked_at_office),
               booked_on=COALESCE(?, booked_on), destination_office=COALESCE(NULLIF(?, ''), destination_office),
               current_status=?, last_event_text=?, last_event_at=? WHERE shipment_id=?""",
            (row["Booked At"].strip(), booked, row["Destination"].strip(), row["Status"].strip() or None,
             event or None, last_at, sid))
        if event:
            cur.execute("INSERT OR IGNORE INTO tracking_event (shipment_id, seen_at, status, event_text) VALUES (?,?,?,?)",
                        (sid, parse_ts(row["Timestamp"]) or "2026-01-01 00:00:00", row["Status"].strip() or None, event))
    cur.execute("""UPDATE sales_order SET status='delivered' WHERE status IN ('dispatched','packed','new')
                   AND order_id IN (SELECT order_id FROM shipment WHERE current_status='Delivered' AND order_id IS NOT NULL)""")

    for row in read(args.csv_dir, "dispop"):
        barcode = row["BARCODE NO"].strip()
        if not barcode:
            continue
        sid = shipment_id_for(barcode)
        cod = num(row["VALUE FOR CODR/COD"], None) if row["VALUE FOR CODR/COD"].strip() else None
        cur.execute("UPDATE shipment SET cod_amount=COALESCE(?, cod_amount) WHERE shipment_id=?", (cod, sid))
        cur.execute("INSERT OR REPLACE INTO shipment_dimensions (shipment_id, weight_g, length_cm, breadth_cm, height_cm) VALUES (?,?,?,?,?)",
                    (sid, int(num(row["PHYSICAL WEIGHT"])), num(row["LENGTH"]), num(row["BREADTH/DIAMETER"]), num(row["HEIGHT"])))

    scan_values = [r["Product ID and Tracking ID"].strip() for r in read(args.csv_dir, "addtrack")
                   if r["Product ID and Tracking ID"].strip()]
    pending_product = None
    for value in scan_values:
        if re.fullmatch(r"[A-Z]{2}\d{9}IN", value):
            cur.execute("INSERT OR IGNORE INTO packing_scan (product_id, tracking_barcode, scanned_at, order_id) VALUES (NULL,?,?,NULL)",
                        (value, "2026-12-01 00:00:00"))
            notes.append(f"Add Tracking: barcode {value} paired with unknown product code {pending_product!r}")
        else:
            pending_product = value

    # ---------- finance ----------
    categories = {}
    for row in read(args.csv_dir, "transaction"):
        if not row["Amount"].strip():
            continue
        name = norm(row["Category"]) or "uncategorized"
        kind = "income" if row["Exp/Income"].strip().lower() == "income" else "expense"
        categories.setdefault(name, set()).add(kind)
    category_ids = {}
    for name, kinds in sorted(categories.items()):
        cur.execute("INSERT INTO category (name, kind) VALUES (?,?)",
                    (name, "both" if len(kinds) > 1 else next(iter(kinds))))
        category_ids[name] = cur.lastrowid

    party_ids, loan_ids = {}, {}
    rows = []
    for index, row in enumerate(read(args.csv_dir, "transaction")):
        if not row["Amount"].strip():
            continue
        day = parse_day(row["Date"])
        if day is None:
            notes.append(f"transaction row {index + 2}: bad date {row['Date']!r}")
            continue
        rows.append((day, index, row))
    rows.sort(key=lambda t: (t[0], t[1]))
    counters = {"txn": 0, "loan": 0, "party": 0}
    net = 0.0
    for day, _, row in rows:
        direction = "in" if row["Exp/Income"].strip().lower() == "income" else "out"
        amount = abs(num(row["Amount"]))
        status = "pending" if row["Status"].strip().lower() == "pending" else "done"
        cat = norm(row["Category"]) or "uncategorized"
        desc = row["Description"].strip()
        counters["txn"] += 1
        loan_id = loan_role = None
        if cat == "loan" and norm(desc) in LOAN_PARTIES:
            party, loan_dir = LOAN_PARTIES[norm(desc)]
            if party not in party_ids:
                counters["party"] += 1
                cur.execute("INSERT INTO loan_party (party_code, name) VALUES (?,?)", (f"PTY-{counters['party']:04d}", party))
                party_ids[party] = cur.lastrowid
            key = (party, loan_dir)
            if key not in loan_ids:
                counters["loan"] += 1
                cur.execute("INSERT INTO loan (loan_code, party_id, direction, opened_on, purpose) VALUES (?,?,?,?,?)",
                            (f"LON-{counters['loan']:06d}", party_ids[party], loan_dir, day, "imported from sheet"))
                loan_ids[key] = cur.lastrowid
            loan_id = loan_ids[key]
            money_in_is_disbursement = loan_dir == "borrowed"
            loan_role = "disbursement" if (direction == "in") == money_in_is_disbursement else "repayment"
        cur.execute(
            """INSERT INTO txn (txn_code, txn_date, direction, amount, category_id, account_id, status, description, remark, loan_id, loan_role)
               VALUES (?,?,?,?,?,1,?,?,?,?,?)""",
            (f"TXN-{counters['txn']:06d}", day, direction, amount, category_ids[cat], status, desc or None,
             row["Remark"].strip() or None, loan_id, loan_role))
        txn_id = cur.lastrowid
        if status == "done":
            net += amount if direction == "in" else -amount
        if cat == "payout" and direction == "in":
            remit = "cod" if "cod" in norm(desc) else "prepaid"
            cur.execute("INSERT INTO courier_remittance (received_on, amount, remit_type, txn_id, note) VALUES (?,?,?,?,?)",
                        (day, amount, remit, txn_id, row["Remark"].strip() or None))

    # ---------- counters ----------
    for prefix, value in (("CUS", counter["cus"]), ("TXN", counters["txn"]), ("LON", counters["loan"]), ("PTY", counters["party"])):
        cur.execute("UPDATE code_counter SET next_value=? WHERE prefix=?", (value + 1, prefix))
    db.commit()

    # ---------- reconciliation ----------
    print("\n=== Import summary ===")
    for table in ("product", "customer", "address", "sales_order", "sales_order_line", "return_order",
                  "purchase", "vendor", "dispatch_batch", "shipment", "tracking_event", "packing_scan",
                  "txn", "loan_party", "loan", "courier_remittance", "stock_movement"):
        print(f"{table:20s} {cur.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]}")
    print(f"\nsales amount (orders)  {sales_total:,.2f}   returns amount {return_total:,.2f}")
    print(f"purchase total paid    {purchase_total:,.2f}")
    print(f"ledger net (done)      {net:,.2f}")
    print("\nStock on hand vs the sheet's Quantity column:")
    sheet_qty = {norm(r["Product Name"]): int(num(r["Quantity"])) for r in inv if r["Product Name"].strip()}
    ok = True
    for pid, name, qty in cur.execute("SELECT product_id, name, qty FROM stock_on_hand ORDER BY product_id").fetchall():
        expected = sheet_qty.get(norm(name))
        flag = "OK" if expected == qty else "DIFF"
        ok = ok and flag == "OK"
        print(f"  {name:28s} app={qty:5d} sheet={expected!s:>5s} {flag}")
    print("\nNotes (%d):" % len(notes))
    for n in notes[:40]:
        print("  -", n)
    if len(notes) > 40:
        print(f"  ... and {len(notes) - 40} more")
    print("\nStock reconciliation:", "ALL MATCH" if ok else "DIFFERENCES FOUND")
    db.close()


if __name__ == "__main__":
    main()
