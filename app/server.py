#!/usr/bin/env python3
"""BUYTOPIA ERP — backend (Python standard library only, no installs needed).

Run:  python3 app/server.py            (serves http://127.0.0.1:8000)
Data: data/erp.db (SQLite). Create it first with scripts/import_sheet.py.
"""
import csv
import io
import json
import mimetypes
import os
import re
import sqlite3
import sys
import threading
import time
import base64
import hmac
from datetime import datetime, date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # lets sheetstore be found however this file is loaded (Vercel too)
from sheetstore import SheetStore, SharedConn  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.environ.get("ERP_DB", os.path.join(ROOT, "data", "erp.db"))
CONFIG_PATH = os.environ.get("ERP_CONFIG", os.path.join(ROOT, "data", "config.json"))
SCHEMA_PATH = os.path.join(ROOT, "schema", "erp_schema.sql")
STORE = None  # set to a SheetStore when running with the Google Sheet as the database
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
ROUTES = []


class ApiError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class Raw:
    def __init__(self, body, content_type, filename=None):
        self.body, self.content_type, self.filename = body, content_type, filename


def route(method, pattern):
    def deco(fn):
        ROUTES.append((method, re.compile("^" + pattern + "$"), fn))
        return fn
    return deco


def connect():
    if STORE is not None:
        return SharedConn(STORE.conn)
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    if "postal_customer_id" not in [c[1] for c in db.execute("PRAGMA table_info(company_profile)")]:
        db.execute("ALTER TABLE company_profile ADD COLUMN postal_customer_id TEXT")
        db.execute("UPDATE company_profile SET postal_customer_id='1378605615' WHERE id=1")
        db.commit()
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='product_packaging'").fetchone() and \
            "service_id" not in [c[1] for c in db.execute("PRAGMA table_info(product_packaging)")]:
        db.execute("ALTER TABLE product_packaging ADD COLUMN service_id INTEGER REFERENCES carrier_service (service_id) ON DELETE SET NULL")
        db.commit()
    return db


def rows(db, sql, args=()):
    return [dict(r) for r in db.execute(sql, args).fetchall()]


def one(db, sql, args=()):
    r = db.execute(sql, args).fetchone()
    return dict(r) if r else None


def next_code(db, prefix, width=6):
    row = db.execute("SELECT next_value FROM code_counter WHERE prefix=?", (prefix,)).fetchone()
    if row is None:
        raise ApiError("unknown code prefix " + prefix, 500)
    db.execute("UPDATE code_counter SET next_value = next_value + 1 WHERE prefix=?", (prefix,))
    return f"{prefix}-{row[0]:0{width}d}"


def need(body, *keys):
    for k in keys:
        if body.get(k) in (None, ""):
            raise ApiError(f"'{k}' is required")


def today():
    return date.today().isoformat()


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def to_num(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


# ====================== Dashboard ======================
def loan_balances(db):
    out = rows(db, """
        SELECT l.loan_id, l.loan_code, p.name AS party, l.direction, l.status, l.opened_on, l.due_on, l.purpose,
          COALESCE(SUM(CASE WHEN t.status='done' AND t.loan_role='disbursement' THEN t.amount END),0) AS disbursed,
          COALESCE(SUM(CASE WHEN t.status='done' AND t.loan_role='repayment' THEN t.amount END),0) AS repaid,
          COALESCE(SUM(CASE WHEN t.status='pending' AND t.loan_role='repayment' THEN t.amount END),0) AS expected
        FROM loan l JOIN loan_party p ON p.party_id=l.party_id
        LEFT JOIN txn t ON t.loan_id=l.loan_id
        GROUP BY l.loan_id ORDER BY l.loan_id""")
    for l in out:      # fully repaid = closed, whatever was stored
        l["status"] = "closed" if l["disbursed"] > 0 and l["disbursed"] - l["repaid"] <= 0 else "open"
    return out


@route("GET", "/api/dashboard")
def dashboard(db, params, q, body):
    t = today()
    month = t[:7]
    balance = one(db, "SELECT COALESCE(SUM(CASE direction WHEN 'in' THEN amount ELSE -amount END),0) AS v FROM txn WHERE status='done'")["v"]
    loans = loan_balances(db)
    owe = sum(l["disbursed"] - l["repaid"] for l in loans if l["direction"] == "borrowed")
    owed = sum(l["disbursed"] - l["repaid"] for l in loans if l["direction"] == "lent")
    last = one(db, "SELECT MAX(substr(ordered_at,1,10)) AS d FROM sales_order")["d"]
    return {
        "today": t, "latest_order_date": last,
        "orders_today": one(db, "SELECT COUNT(*) AS n FROM sales_order WHERE substr(ordered_at,1,10)=?", (t,))["n"],
        "orders_month": one(db, "SELECT COUNT(*) AS n FROM sales_order WHERE substr(ordered_at,1,7)=?", (month,))["n"],
        "sales_month": one(db, """SELECT COALESCE(SUM(l.amount),0) AS v FROM sales_order o JOIN sales_order_line l ON l.order_id=o.order_id
                                  WHERE substr(o.ordered_at,1,7)=?""", (month,))["v"],
        "in_transit": one(db, "SELECT COUNT(*) AS n FROM shipment WHERE current_status IN ('In Transit','Out for Delivery')")["n"],
        "not_delivered": one(db, "SELECT COUNT(*) AS n FROM shipment WHERE current_status='Not Delivered'")["n"],
        "low_stock": rows(db, """SELECT s.name, s.qty, p.low_stock_limit FROM stock_on_hand s JOIN product p ON p.product_id=s.product_id
                                 WHERE s.qty <= p.low_stock_limit ORDER BY s.qty"""),
        "account_balance": balance, "loans_we_owe": owe, "loans_owed_to_us": owed,
        "recent_orders": rows(db, """SELECT o.order_id, o.order_code, o.ordered_at, c.name AS customer, o.status,
                                     (SELECT SUM(amount) FROM sales_order_line WHERE order_id=o.order_id) AS amount
                                     FROM sales_order o JOIN customer c ON c.customer_id=o.customer_id
                                     ORDER BY o.ordered_at DESC, o.order_id DESC LIMIT 8"""),
    }


# ====================== Customers ======================
@route("GET", "/api/customers")
def customers(db, params, q, body):
    term = "%" + (q.get("q") or "") + "%"
    having, args = [], [term, term, term]
    sql = """SELECT * FROM (SELECT c.*, (SELECT COUNT(*) FROM sales_order o WHERE o.customer_id=c.customer_id) AS orders,
             (SELECT city FROM address a WHERE a.customer_id=c.customer_id ORDER BY address_id DESC LIMIT 1) AS city,
             (SELECT pincode FROM address a WHERE a.customer_id=c.customer_id ORDER BY address_id DESC LIMIT 1) AS pincode,
             (SELECT MAX(ordered_at) FROM sales_order o WHERE o.customer_id=c.customer_id) AS last_order,
             (SELECT COALESCE(SUM(l.amount),0) FROM sales_order o JOIN sales_order_line l ON l.order_id=o.order_id WHERE o.customer_id=c.customer_id) AS spent
             FROM customer c WHERE c.name LIKE ? OR c.mobile LIKE ? OR c.customer_code LIKE ?)"""
    if q.get("city"):
        having.append("city LIKE ?")
        args.append("%" + q["city"] + "%")
    if q.get("pincode"):
        having.append("pincode LIKE ?")
        args.append(q["pincode"] + "%")
    if q.get("min_orders"):
        having.append("orders >= ?")
        args.append(int(to_num(q["min_orders"])))
    if q.get("max_orders"):
        having.append("orders <= ?")
        args.append(int(to_num(q["max_orders"])))
    if q.get("min_spent"):
        having.append("spent >= ?")
        args.append(to_num(q["min_spent"]))
    if having:
        sql += " WHERE " + " AND ".join(having)
    sql += " ORDER BY customer_id DESC LIMIT ?"
    return rows(db, sql, (*args, int(q.get("limit", 300))))


def make_customer(db, name, mobile, alt=None, address=None):
    mobile = re.sub(r"\D", "", mobile or "")[-10:]
    existing = one(db, "SELECT * FROM customer WHERE mobile=? AND mobile<>''", (mobile,)) if mobile else None
    if existing:
        cid = existing["customer_id"]
    else:
        cur = db.execute("INSERT INTO customer (customer_code, name, mobile, alt_mobile) VALUES (?,?,?,?)",
                         (next_code(db, "CUS"), name.strip(), mobile, re.sub(r"\D", "", alt or "")[-10:] or None))
        cid = cur.lastrowid
    aid = None
    if address and any(address.get(k) for k in ("line1", "city", "pincode")):
        cur = db.execute("INSERT INTO address (customer_id, line1, line2, line3, city, district, state, pincode) VALUES (?,?,?,?,?,?,?,?)",
                         (cid, address.get("line1"), address.get("line2"), address.get("line3"), address.get("city"),
                          address.get("district"), address.get("state"), address.get("pincode")))
        aid = cur.lastrowid
    return cid, aid


@route("POST", "/api/customers")
def customer_create(db, params, q, body):
    need(body, "name", "mobile")
    cid, aid = make_customer(db, body["name"], body["mobile"], body.get("alt_mobile"), body.get("address"))
    return one(db, "SELECT * FROM customer WHERE customer_id=?", (cid,))


@route("GET", r"/api/customers/(?P<id>\d+)")
def customer_get(db, params, q, body):
    c = one(db, "SELECT * FROM customer WHERE customer_id=?", (params["id"],))
    if not c:
        raise ApiError("customer not found", 404)
    c["addresses"] = rows(db, "SELECT * FROM address WHERE customer_id=?", (c["customer_id"],))
    c["orders"] = rows(db, """SELECT o.order_id, o.order_code, o.ordered_at, o.status, o.payment_method,
                              (SELECT SUM(amount) FROM sales_order_line WHERE order_id=o.order_id) AS amount
                              FROM sales_order o WHERE customer_id=? ORDER BY ordered_at DESC""", (c["customer_id"],))
    return c


# ====================== Products & stock ======================
@route("GET", "/api/products")
def products(db, params, q, body):
    return rows(db, """SELECT p.*, s.qty AS stock,
                       (SELECT weight_g FROM product_packaging k WHERE k.product_id=p.product_id) AS weight_g,
                       (SELECT packing_material_id FROM product_packaging k WHERE k.product_id=p.product_id) AS packing_material_id,
                       (SELECT k.service_id FROM product_packaging k WHERE k.product_id=p.product_id) AS service_id,
                       (SELECT sv.name FROM product_packaging k JOIN carrier_service sv ON sv.service_id=k.service_id WHERE k.product_id=p.product_id) AS service,
                       (SELECT m.material_key FROM product_packaging k JOIN packing_material m ON m.material_id=k.packing_material_id
                         WHERE k.product_id=p.product_id) AS packing
                       FROM product p JOIN stock_on_hand s ON s.product_id=p.product_id ORDER BY p.product_id""")


def _set_packing(db, pid, value):
    """Choose which packing material a product ships in. Blank clears it."""
    if value in (None, ""):
        mid = None
    else:
        mid = int(to_num(value, -1))
        if not db.execute("SELECT 1 FROM packing_material WHERE material_id=?", (mid,)).fetchone():
            raise ApiError("packing material not found")
    if db.execute("SELECT 1 FROM product_packaging WHERE product_id=?", (pid,)).fetchone():
        db.execute("UPDATE product_packaging SET packing_material_id=? WHERE product_id=?", (mid, pid))
    elif mid is not None:
        db.execute("INSERT INTO product_packaging (product_id, packing_material_id) VALUES (?,?)", (pid, mid))


def _set_service(db, pid, value):
    """Choose the parcel type (Business Parcel or Speed Post) a product normally ships as. Blank clears it."""
    if value in (None, ""):
        sid = None
    else:
        sid = int(to_num(value, -1))
        if not db.execute("SELECT 1 FROM carrier_service WHERE service_id=?", (sid,)).fetchone():
            raise ApiError("parcel type not found")
    if db.execute("SELECT 1 FROM product_packaging WHERE product_id=?", (pid,)).fetchone():
        db.execute("UPDATE product_packaging SET service_id=? WHERE product_id=?", (sid, pid))
    elif sid is not None:
        db.execute("INSERT INTO product_packaging (product_id, service_id) VALUES (?,?)", (pid, sid))


def _set_weight(db, pid, value):
    """Store a product's weight in grams (product_packaging). Blank clears it."""
    if value in (None, ""):
        db.execute("UPDATE product_packaging SET weight_g=NULL WHERE product_id=?", (pid,))
        return
    w = to_num(value)
    if w < 0 or w != int(w):
        raise ApiError("weight must be a whole number of grams")
    if db.execute("SELECT 1 FROM product_packaging WHERE product_id=?", (pid,)).fetchone():
        db.execute("UPDATE product_packaging SET weight_g=? WHERE product_id=?", (int(w), pid))
    else:
        db.execute("INSERT INTO product_packaging (product_id, weight_g) VALUES (?,?)", (pid, int(w)))


@route("POST", "/api/products")
def product_create(db, params, q, body):
    need(body, "name")
    code = next_code(db, "PRD", 4)
    cur = db.execute("INSERT INTO product (product_code, name, standard_cost, selling_price, mrp, low_stock_limit) VALUES (?,?,?,?,?,?)",
                     (code, body["name"].strip(), to_num(body.get("standard_cost")), to_num(body.get("selling_price")),
                      to_num(body.get("mrp")), int(to_num(body.get("low_stock_limit"), 10))))
    pid = cur.lastrowid
    if body.get("weight_g") not in (None, ""):
        _set_weight(db, pid, body["weight_g"])
    if body.get("packing_material_id") not in (None, ""):
        _set_packing(db, pid, body["packing_material_id"])
    if body.get("service_id") not in (None, ""):
        _set_service(db, pid, body["service_id"])
    if to_num(body.get("opening_qty")):
        db.execute("INSERT INTO stock_movement (product_id, moved_on, qty_change, movement_type, note) VALUES (?,?,?,?,?)",
                   (pid, today(), int(to_num(body["opening_qty"])), "opening", "opening stock"))
    return one(db, "SELECT * FROM product WHERE product_id=?", (pid,))


@route("PUT", r"/api/products/(?P<id>\d+)")
def product_update(db, params, q, body):
    fields = {k: body[k] for k in ("name", "standard_cost", "selling_price", "mrp", "low_stock_limit", "is_active") if k in body}
    if not fields and "weight_g" not in body and "packing_material_id" not in body and "service_id" not in body:
        raise ApiError("nothing to update")
    if fields:
        sets = ", ".join(f"{k}=?" for k in fields)
        db.execute(f"UPDATE product SET {sets} WHERE product_id=?", (*fields.values(), params["id"]))
    if "weight_g" in body:
        _set_weight(db, params["id"], body["weight_g"])
    if "packing_material_id" in body:
        _set_packing(db, params["id"], body["packing_material_id"])
    if "service_id" in body:
        _set_service(db, params["id"], body["service_id"])
    return one(db, """SELECT p.*, (SELECT weight_g FROM product_packaging k WHERE k.product_id=p.product_id) AS weight_g,
                      (SELECT packing_material_id FROM product_packaging k WHERE k.product_id=p.product_id) AS packing_material_id
                      FROM product p WHERE product_id=?""", (params["id"],))


# ====================== Packing materials (boxes and covers) ======================
def _pm_values(body, existing=None):
    """Validate and normalise a packing material (box or cover): unique ID, length x width x height in cm, short note."""
    e = existing or {}
    key = str(body.get("material_key", e.get("material_key", "")) or "").strip().upper()
    kind = str(body.get("kind", e.get("kind", "")) or "").strip().lower()
    note = str(body.get("note", e.get("note", "")) or "").strip()
    if not key:
        raise ApiError("'material_key' is required")
    if kind not in ("box", "cover"):
        raise ApiError("type must be box or cover")
    dims = {}
    for n, title in (("length_cm", "length"), ("width_cm", "width"), ("height_cm", "height")):
        v = body.get(n, e.get(n))
        if v in (None, ""):
            raise ApiError(f"'{title}' is required")
        v = to_num(v, -1)
        if v <= 0:
            raise ApiError(f"{title} must be a number greater than 0")
        dims[n] = v
    active = 1 if str(body.get("is_active", e.get("is_active", 1))) in ("1", "True", "true") else 0
    return {"material_key": key, "kind": kind, **dims, "note": note, "is_active": active}


@route("GET", "/api/packing-materials")
def packing_materials(db, params, q, body):
    return rows(db, "SELECT * FROM packing_material ORDER BY kind, material_key")


@route("POST", "/api/packing-materials")
def packing_material_create(db, params, q, body):
    v = _pm_values(body)
    if db.execute("SELECT 1 FROM packing_material WHERE material_key=?", (v["material_key"],)).fetchone():
        raise ApiError(f"key {v['material_key']} already exists")
    cols = ", ".join(v)
    cur = db.execute(f"INSERT INTO packing_material ({cols}) VALUES ({','.join('?' * len(v))})", tuple(v.values()))
    return one(db, "SELECT * FROM packing_material WHERE material_id=?", (cur.lastrowid,))


@route("PUT", r"/api/packing-materials/(?P<id>\d+)")
def packing_material_update(db, params, q, body):
    cur = one(db, "SELECT * FROM packing_material WHERE material_id=?", (params["id"],))
    if not cur:
        raise ApiError("packing material not found", 404)
    v = _pm_values(body, cur)
    if db.execute("SELECT 1 FROM packing_material WHERE material_key=? AND material_id<>?", (v["material_key"], params["id"])).fetchone():
        raise ApiError(f"key {v['material_key']} already exists")
    db.execute(f"UPDATE packing_material SET {', '.join(k + '=?' for k in v)} WHERE material_id=?", (*v.values(), params["id"]))
    return one(db, "SELECT * FROM packing_material WHERE material_id=?", (params["id"],))


@route("POST", r"/api/packing-materials/(?P<id>\d+)/delete")
def packing_material_delete(db, params, q, body):
    if not db.execute("SELECT 1 FROM packing_material WHERE material_id=?", (params["id"],)).fetchone():
        raise ApiError("packing material not found", 404)
    db.execute("UPDATE product_packaging SET packing_material_id=NULL WHERE packing_material_id=?", (params["id"],))
    db.execute("DELETE FROM packing_material WHERE material_id=?", (params["id"],))
    return {"ok": True}


@route("POST", "/api/stock/adjust")
def stock_adjust(db, params, q, body):
    need(body, "product_id", "qty_change", "note")
    db.execute("INSERT INTO stock_movement (product_id, moved_on, qty_change, movement_type, note) VALUES (?,?,?,?,?)",
               (body["product_id"], today(), int(to_num(body["qty_change"])), "adjustment", body["note"]))
    return {"ok": True}


# ====================== Orders ======================
ORDER_SELECT = """SELECT o.order_id, o.order_code, o.ordered_at, o.payment_method, o.status, o.batch_id, o.notes, o.service_id,
    c.customer_id, c.name AS customer, c.mobile, b.name AS batch, cs.name AS service,
    (SELECT SUM(amount) FROM sales_order_line WHERE order_id=o.order_id) AS amount,
    (SELECT SUM(cost) FROM sales_order_line WHERE order_id=o.order_id) AS cost,
    (SELECT SUM(qty) FROM sales_order_line WHERE order_id=o.order_id) AS qty,
    (SELECT group_concat(p.name || ' x' || l.qty, ', ') FROM sales_order_line l JOIN product p ON p.product_id=l.product_id
       WHERE l.order_id=o.order_id) AS items,
    (SELECT barcode FROM shipment WHERE order_id=o.order_id LIMIT 1) AS barcode,
    COALESCE((SELECT material_key FROM packing_material WHERE material_id=o.packing_material_id),
      CASE WHEN (SELECT SUM(qty) FROM sales_order_line WHERE order_id=o.order_id)=1 THEN
        (SELECT m.material_key FROM sales_order_line l JOIN product_packaging k ON k.product_id=l.product_id
           JOIN packing_material m ON m.material_id=k.packing_material_id WHERE l.order_id=o.order_id) END) AS packing,
    o.packing_material_id
    FROM sales_order o JOIN customer c ON c.customer_id=o.customer_id
    LEFT JOIN dispatch_batch b ON b.batch_id=o.batch_id
    LEFT JOIN carrier_service cs ON cs.service_id=o.service_id"""


@route("GET", "/api/orders")
def orders(db, params, q, body):
    where, args = [], []
    if q.get("q"):
        term = "%" + q["q"] + "%"
        where.append("(o.order_code LIKE ? OR c.name LIKE ? OR c.mobile LIKE ? OR EXISTS (SELECT 1 FROM shipment s WHERE s.order_id=o.order_id AND s.barcode LIKE ?))")
        args += [term, term, term, term]
    if q.get("queue"):    # the Packing & dispatch list: waiting orders, plus dispatched ones until the user clears them
        where.append("(o.status IN ('in_dispatch','label_printed') OR (o.status='dispatched' AND o.dispatch_list=1))")
    if q.get("statuses"):
        sts = [x for x in q["statuses"].split(",") if x]
        where.append("o.status IN (%s)" % ",".join("?" * len(sts)))
        args += sts
    for key, col in (("status", "o.status"), ("batch_id", "o.batch_id"), ("payment", "o.payment_method"), ("service_id", "o.service_id")):
        if q.get(key):
            where.append(col + "=?")
            args.append(q[key])
    if q.get("from"):
        where.append("substr(o.ordered_at,1,10)>=?")
        args.append(q["from"])
    if q.get("to"):
        where.append("substr(o.ordered_at,1,10)<=?")
        args.append(q["to"])
    if q.get("product_id"):
        where.append("EXISTS (SELECT 1 FROM sales_order_line l WHERE l.order_id=o.order_id AND l.product_id=?)")
        args.append(q["product_id"])
    if q.get("min_amount"):
        where.append("(SELECT SUM(amount) FROM sales_order_line WHERE order_id=o.order_id) >= ?")
        args.append(to_num(q["min_amount"]))
    if q.get("max_amount"):
        where.append("(SELECT SUM(amount) FROM sales_order_line WHERE order_id=o.order_id) <= ?")
        args.append(to_num(q["max_amount"]))
    if q.get("has_tracking") == "1":
        where.append("EXISTS (SELECT 1 FROM shipment s WHERE s.order_id=o.order_id)")
    elif q.get("has_tracking") == "0":
        where.append("NOT EXISTS (SELECT 1 FROM shipment s WHERE s.order_id=o.order_id)")
    sql = ORDER_SELECT + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY o.ordered_at DESC, o.order_id DESC LIMIT ? OFFSET ?"
    return rows(db, sql, (*args, int(q.get("limit", 100)), int(q.get("offset", 0))))


@route("GET", r"/api/orders/(?P<id>\d+)")
def order_get(db, params, q, body):
    o = one(db, ORDER_SELECT + " WHERE o.order_id=?", (params["id"],))
    if not o:
        raise ApiError("order not found", 404)
    o["lines"] = rows(db, """SELECT l.*, p.name AS product FROM sales_order_line l JOIN product p ON p.product_id=l.product_id
                             WHERE order_id=?""", (o["order_id"],))
    o["address"] = one(db, """SELECT a.* FROM address a JOIN sales_order o ON o.address_id=a.address_id WHERE o.order_id=?""", (o["order_id"],))
    o["shipments"] = rows(db, "SELECT * FROM shipment WHERE order_id=?", (o["order_id"],))
    o["returns"] = rows(db, "SELECT * FROM return_order WHERE order_id=?", (o["order_id"],))
    return o


def _product_service(db, items):
    """Parcel type for an order that did not name one: the type set on its first product that has one."""
    for it in items or []:
        try:
            r = one(db, "SELECT service_id FROM product_packaging WHERE product_id=?", (int(it.get("product_id")),))
        except (TypeError, ValueError):
            continue
        if r and r["service_id"]:
            return r["service_id"]
    return None


@route("POST", "/api/orders")
def order_create(db, params, q, body):
    need(body, "payment_method")
    items = body.get("items") or []
    if not items:
        raise ApiError("add at least one product")
    if body.get("customer_id"):
        cid, aid = int(body["customer_id"]), body.get("address_id")
        if body.get("address"):
            _, aid = make_customer(db, "", "", None, None) if False else (cid, None)
            cur = db.execute("INSERT INTO address (customer_id, line1, line2, line3, city, state, pincode) VALUES (?,?,?,?,?,?,?)",
                             (cid, body["address"].get("line1"), body["address"].get("line2"), body["address"].get("line3"),
                              body["address"].get("city"), body["address"].get("state"), body["address"].get("pincode")))
            aid = cur.lastrowid
    else:
        need(body, "customer_name", "mobile")
        cid, aid = make_customer(db, body["customer_name"], body["mobile"], body.get("alt_mobile"), body.get("address"))
    code = next_code(db, "ORD")
    batch = body.get("batch_id") or (one(db, "SELECT batch_id FROM dispatch_batch WHERE is_active=1") or {}).get("batch_id")
    cur = db.execute("INSERT INTO sales_order (order_code, customer_id, address_id, ordered_at, payment_method, service_id, batch_id, status, notes) VALUES (?,?,?,?,?,?,?,?,?)",
                     (code, cid, aid, now(), body["payment_method"], body.get("service_id") or _product_service(db, items), batch, "new", body.get("notes")))
    oid = cur.lastrowid
    for it in items:
        prod = one(db, "SELECT * FROM product WHERE product_id=?", (it["product_id"],))
        if not prod:
            raise ApiError("unknown product")
        qty = int(to_num(it.get("qty"), 1)) or 1
        amount = to_num(it.get("amount"), prod["selling_price"] * qty) if it.get("amount") not in (None, "") else prod["selling_price"] * qty
        db.execute("INSERT INTO sales_order_line (order_id, product_id, qty, amount, cost) VALUES (?,?,?,?,?)",
                   (oid, prod["product_id"], qty, amount, prod["standard_cost"] * qty))
        db.execute("INSERT INTO stock_movement (product_id, moved_on, qty_change, movement_type, ref_table, ref_id) VALUES (?,?,?,?,?,?)",
                   (prod["product_id"], today(), -qty, "sale", "sales_order", oid))
    return {"order_id": oid, "order_code": code}


@route("PATCH", r"/api/orders/(?P<id>\d+)")
def order_update(db, params, q, body):
    fields = {k: body[k] for k in ("status", "batch_id", "service_id", "notes", "payment_method") if k in body}
    if "status" in fields and fields["status"] not in ("new", "in_dispatch", "label_printed", "packed", "dispatched", "delivered", "returned", "cancelled"):
        raise ApiError("invalid status")
    if not fields:
        raise ApiError("nothing to update")
    old = one(db, "SELECT status FROM sales_order WHERE order_id=?", (params["id"],))
    if not old:
        raise ApiError("order not found", 404)
    db.execute(f"UPDATE sales_order SET {', '.join(k + '=?' for k in fields)} WHERE order_id=?", (*fields.values(), params["id"]))
    if fields.get("status") == "cancelled" and old["status"] != "cancelled":
        for l in rows(db, "SELECT * FROM sales_order_line WHERE order_id=?", (params["id"],)):
            db.execute("INSERT INTO stock_movement (product_id, moved_on, qty_change, movement_type, ref_table, ref_id, note) VALUES (?,?,?,?,?,?,?)",
                       (l["product_id"], today(), l["qty"], "adjustment", "sales_order", params["id"], "order cancelled"))
    return {"ok": True}


def _delete_order(db, oid):
    o = one(db, "SELECT order_id, order_code FROM sales_order WHERE order_id=?", (oid,))
    if not o:
        raise ApiError("order not found", 404)
    rets = [r["return_id"] for r in rows(db, "SELECT return_id FROM return_order WHERE order_id=?", (oid,))]
    for rid in rets:
        db.execute("DELETE FROM stock_movement WHERE ref_table='return_order' AND ref_id=?", (rid,))
    db.execute("DELETE FROM return_order WHERE order_id=?", (oid,))
    db.execute("DELETE FROM stock_movement WHERE ref_table='sales_order' AND ref_id=?", (oid,))
    db.execute("DELETE FROM packing_scan WHERE order_id=?", (oid,))
    db.execute("DELETE FROM shipment WHERE order_id=?", (oid,))
    db.execute("DELETE FROM sales_order WHERE order_id=?", (oid,))
    return o["order_code"], len(rets)


@route("POST", r"/api/orders/(?P<id>\d+)/delete")
def order_delete(db, params, q, body):
    """Permanently remove an order with its lines, tracking, returns and the stock movements they caused."""
    oid = int(params["id"])
    o = one(db, "SELECT order_code FROM sales_order WHERE order_id=?", (oid,))
    if not o:
        raise ApiError("order not found", 404)
    if body.get("confirm") != o["order_code"]:
        raise ApiError("confirmation does not match the order code")
    code, n = _delete_order(db, oid)
    return {"deleted": code, "returns_removed": n}


@route("POST", r"/api/orders/(?P<id>\d+)/edit")
def order_edit(db, params, q, body):
    """Edit everything about an order except its order ID and status: customer details, address, payment, parcel type,
    batch, date, notes and the products (qty and amount). Stock and COD amounts follow the new items."""
    oid = int(params["id"])
    o = one(db, "SELECT * FROM sales_order WHERE order_id=?", (oid,))
    if not o:
        raise ApiError("order not found", 404)
    label_changed = False
    # --- customer (details are shared by all orders of the customer; a mobile that belongs to another customer moves the order to them)
    cid, aid = o["customer_id"], o["address_id"]
    cust = one(db, "SELECT * FROM customer WHERE customer_id=?", (cid,))
    if any(k in body for k in ("customer_name", "mobile", "alt_mobile")):
        name = str(body.get("customer_name", cust["name"]) or "").strip()
        mobile = re.sub(r"\D", "", str(body.get("mobile", cust["mobile"]) or ""))[-10:]
        alt = re.sub(r"\D", "", str(body.get("alt_mobile", cust["alt_mobile"]) or ""))[-10:] or None
        if not name or not mobile:
            raise ApiError("customer name and mobile are required")
        other = one(db, "SELECT * FROM customer WHERE mobile=? AND customer_id<>?", (mobile, cid))
        if other:
            cid, aid = other["customer_id"], None          # an existing customer owns that mobile: the order moves to them
            label_changed = True
        elif (name, mobile, alt) != (cust["name"], cust["mobile"], cust["alt_mobile"]):
            db.execute("UPDATE customer SET name=?, mobile=?, alt_mobile=? WHERE customer_id=?", (name, mobile, alt, cid))
            label_changed = True
    # --- address (copied to a new row so other orders that share the old one are not changed)
    if isinstance(body.get("address"), dict):
        new = {k: (str(body["address"].get(k) or "").strip() or None) for k in ("line1", "line2", "line3", "city", "district", "state", "pincode")}
        old = one(db, "SELECT * FROM address WHERE address_id=?", (aid,)) if aid else None
        if (old is None and any(new.values())) or (old is not None and any((old.get(k) or None) != new[k] for k in new)):
            if any(new.values()):
                aid = db.execute("INSERT INTO address (customer_id, line1, line2, line3, city, district, state, pincode) VALUES (?,?,?,?,?,?,?,?)",
                                 (cid, new["line1"], new["line2"], new["line3"], new["city"], new["district"], new["state"], new["pincode"])).lastrowid
            else:
                aid = None
            label_changed = True
    pay = body.get("payment_method", o["payment_method"])
    if pay != o["payment_method"]:
        if not one(db, "SELECT 1 AS x FROM payment_method WHERE code=?", (pay,)):
            raise ApiError("unknown payment method")
        label_changed = True
    svc = body.get("service_id", o["service_id"])
    svc = int(svc) if svc not in (None, "") else None
    if svc is not None and not one(db, "SELECT 1 AS x FROM carrier_service WHERE service_id=?", (svc,)):
        raise ApiError("unknown parcel type")
    if svc != o["service_id"]:
        label_changed = True
    batch = body.get("batch_id", o["batch_id"])
    batch = int(batch) if batch not in (None, "") else None
    if batch is not None and not one(db, "SELECT 1 AS x FROM dispatch_batch WHERE batch_id=?", (batch,)):
        raise ApiError("unknown batch")
    ordered_at = o["ordered_at"]
    if body.get("ordered_at"):
        d = str(body["ordered_at"]).strip().replace("/", "-")
        try:
            datetime.strptime(d[:10], "%Y-%m-%d")
        except ValueError:
            raise ApiError("date must look like 2026-12-21")
        ordered_at = d[:10] + (ordered_at[10:] if len(ordered_at) > 10 and len(d) == 10 else d[10:] or " 00:00:00")
    notes = body.get("notes", o["notes"])
    pack = o["packing_material_id"]
    if "packing_material_id" in body:
        pack = body["packing_material_id"]
        pack = int(to_num(pack, -1)) if pack not in (None, "") else None
        if pack is not None and not one(db, "SELECT 1 AS x FROM packing_material WHERE material_id=?", (pack,)):
            raise ApiError("packing material not found")
    # --- items
    new_total = None
    if "items" in body:
        if o["status"] in ("cancelled", "returned"):
            raise ApiError(f"the products of a {o['status']} order cannot be changed")
        items = body.get("items") or []
        if not items:
            raise ApiError("an order needs at least one product")
        old_lines = {l["line_id"]: l for l in rows(db, "SELECT * FROM sales_order_line WHERE order_id=?", (oid,))}
        new_lines = []
        for it in items:
            prod = one(db, "SELECT * FROM product WHERE product_id=?", (int(to_num(it.get("product_id"), -1)),))
            if not prod:
                raise ApiError("unknown product")
            qty = int(to_num(it.get("qty"), 0))
            if qty <= 0:
                raise ApiError("quantity must be at least 1")
            amount = to_num(it.get("amount"), prod["selling_price"] * qty) if it.get("amount") not in (None, "") else prod["selling_price"] * qty
            if amount < 0:
                raise ApiError("amount cannot be negative")
            prev = old_lines.get(int(to_num(it.get("line_id"), -1)))
            cost = (prev["cost"] / prev["qty"] * qty) if prev and prev["product_id"] == prod["product_id"] else prod["standard_cost"] * qty
            new_lines.append((prod["product_id"], qty, round(amount, 2), round(cost, 2)))
        shape = lambda ls: sorted((a, b, c) for a, b, c, *_ in ls)
        if shape(new_lines) != shape([(l["product_id"], l["qty"], l["amount"]) for l in old_lines.values()]):
            label_changed = True
        db.execute("DELETE FROM sales_order_line WHERE order_id=?", (oid,))
        db.execute("DELETE FROM stock_movement WHERE ref_table='sales_order' AND ref_id=? AND movement_type='sale'", (oid,))
        moved_on = (o["ordered_at"] or today())[:10]
        for pid, qty, amount, cost in new_lines:
            db.execute("INSERT INTO sales_order_line (order_id, product_id, qty, amount, cost) VALUES (?,?,?,?,?)", (oid, pid, qty, amount, cost))
            db.execute("INSERT INTO stock_movement (product_id, moved_on, qty_change, movement_type, ref_table, ref_id) VALUES (?,?,?,?,?,?)",
                       (pid, moved_on, -qty, "sale", "sales_order", oid))
        new_total = round(sum(x[2] for x in new_lines), 2)
    status = o["status"]
    if status == "label_printed" and label_changed:
        status = "in_dispatch"             # what is printed on the label changed, so it has to be printed again
    db.execute("""UPDATE sales_order SET customer_id=?, address_id=?, payment_method=?, service_id=?, batch_id=?, ordered_at=?, notes=?, status=?, packing_material_id=? WHERE order_id=?""",
               (cid, aid, pay, svc, batch, ordered_at, notes, status, pack, oid))
    ships = rows(db, "SELECT shipment_id FROM shipment WHERE order_id=?", (oid,))
    if len(ships) == 1:
        total = new_total if new_total is not None else one(db, "SELECT SUM(amount) AS a FROM sales_order_line WHERE order_id=?", (oid,))["a"]
        db.execute("UPDATE shipment SET cod_amount=?, service_id=? WHERE shipment_id=?", (total if pay == "COD" else None, svc, ships[0]["shipment_id"]))
    return {"ok": True, "status": status, "label_reprint": status != o["status"]}


SPLIT_CODE_RE = re.compile(r"-(?:[A-Z]|\d{1,2})$")


@route("POST", r"/api/orders/(?P<id>\d+)/split")
def order_split(db, params, q, body):
    """Split an order that has more than one unit into several orders (parcels).
    body: {groups: [[{line_id, qty}, ...], ...], suffix: 'letters'|'numbers'}. Every unit must be in exactly one group.
    The first group keeps this order (its code gets the first suffix); the others become new orders with the same customer,
    address, payment and date. Codes become ORD-000014-A, ORD-000014-B ... (or -1, -2 ...)."""
    oid = int(params["id"])
    o = one(db, "SELECT * FROM sales_order WHERE order_id=?", (oid,))
    if not o:
        raise ApiError("order not found", 404)
    if o["status"] not in ("new", "in_dispatch", "label_printed"):
        raise ApiError(f"an order that is {o['status'].replace('_', ' ')} cannot be split")
    if one(db, "SELECT 1 AS x FROM shipment WHERE order_id=?", (oid,)) or one(db, "SELECT 1 AS x FROM return_order WHERE order_id=?", (oid,)):
        raise ApiError("this order already has a tracking ID or a return, so it cannot be split")
    if SPLIT_CODE_RE.search(o["order_code"]):
        raise ApiError(f"{o['order_code']} is already a split part")
    lines = {l["line_id"]: l for l in rows(db, "SELECT * FROM sales_order_line WHERE order_id=? ORDER BY line_id", (oid,))}
    groups = body.get("groups")
    if not isinstance(groups, list) or not 2 <= len(groups) <= 26:
        raise ApiError("split into between 2 and 26 parcels")
    packs = list(body.get("packing") or [])
    packs += [None] * (len(groups) - len(packs))
    for i, v in enumerate(packs[:len(groups)]):
        if v in (None, ""):
            packs[i] = None
        else:
            packs[i] = int(to_num(v, -1))
            if not one(db, "SELECT 1 AS x FROM packing_material WHERE material_id=?", (packs[i],)):
                raise ApiError("packing material not found")
    used = {k: 0 for k in lines}
    clean = []
    for g in groups:
        part = []
        for it in (g or []):
            lid, qty = int(to_num(it.get("line_id"), -1)), int(to_num(it.get("qty"), 0))
            if lid not in lines or qty <= 0:
                raise ApiError("invalid item in a parcel")
            used[lid] += qty
            part.append((lid, qty))
        if not part:
            raise ApiError("every parcel needs at least one item")
        clean.append(part)
    if any(used[k] != lines[k]["qty"] for k in lines):
        raise ApiError("every unit of the order must be placed in exactly one parcel")
    letters = body.get("suffix", "letters") != "numbers"
    base = o["order_code"]
    codes = [f"{base}-{chr(65 + i) if letters else i + 1}" for i in range(len(clean))]
    for c in codes:
        if one(db, "SELECT 1 AS x FROM sales_order WHERE order_code=?", (c,)):
            raise ApiError(f"order ID {c} already exists")
    # share amount and cost of each line over the parcels that contain it; the last parcel takes the rounding remainder
    share = [dict() for _ in clean]
    for lid, l in lines.items():
        holders = [i for i, part in enumerate(clean) if any(x[0] == lid for x in part)]
        left_a, left_c = l["amount"], l["cost"]
        for n, i in enumerate(holders):
            qty = sum(x[1] for x in clean[i] if x[0] == lid)
            if n == len(holders) - 1:
                a, c = round(left_a, 2), round(left_c, 2)
            else:
                a, c = round(l["amount"] * qty / l["qty"], 2), round(l["cost"] * qty / l["qty"], 2)
                left_a, left_c = left_a - a, left_c - c
            share[i][lid] = (qty, a, c)
    moved_on = (o["ordered_at"] or today())[:10]
    new_status = "in_dispatch" if o["status"] == "label_printed" else o["status"]   # the printed label has the old order ID
    db.execute("DELETE FROM stock_movement WHERE ref_table='sales_order' AND ref_id=? AND movement_type='sale'", (oid,))
    result = []
    for i, part in enumerate(clean):
        if i == 0:
            target = oid
            db.execute("UPDATE sales_order SET order_code=?, status=?, packing_material_id=? WHERE order_id=?", (codes[0], new_status, packs[0], oid))
            for lid in lines:
                if lid not in share[0]:
                    db.execute("DELETE FROM sales_order_line WHERE line_id=?", (lid,))
            for lid, (qty, a, c) in share[0].items():
                db.execute("UPDATE sales_order_line SET qty=?, amount=?, cost=? WHERE line_id=?", (qty, a, c, lid))
        else:
            note = ((o["notes"] + " · ") if o["notes"] else "") + f"split from {base}"
            cur = db.execute("""INSERT INTO sales_order (order_code, customer_id, address_id, ordered_at, payment_method, service_id, batch_id, bill_file, status, notes, packing_material_id)
                                VALUES (?,?,?,?,?,?,?,?,?,?,?)""", (codes[i], o["customer_id"], o["address_id"], o["ordered_at"], o["payment_method"],
                                                                  o["service_id"], o["batch_id"], o["bill_file"], new_status, note, packs[i]))
            target = cur.lastrowid
            for lid, (qty, a, c) in share[i].items():
                db.execute("INSERT INTO sales_order_line (order_id, product_id, qty, amount, cost) VALUES (?,?,?,?,?)",
                           (target, lines[lid]["product_id"], qty, a, c))
        for lid, (qty, a, c) in share[i].items():
            db.execute("INSERT INTO stock_movement (product_id, moved_on, qty_change, movement_type, ref_table, ref_id) VALUES (?,?,?,?,?,?)",
                       (lines[lid]["product_id"], moved_on, -qty, "sale", "sales_order", target))
        result.append({"order_id": target, "order_code": codes[i]})
    return {"orders": result, "status": new_status}


@route("POST", "/api/orders/merge")
def order_merge(db, params, q, body):
    """Put split parts (ORD-000014-A, -B ...) of one order back together. Only parts with no tracking ID.
    The lowest part keeps its order ID; when no other part of the original order is left, it gets the original order ID back."""
    ids = sorted({int(to_num(x, -1)) for x in (body.get("order_ids") or [])})
    if len(ids) < 2:
        raise ApiError("select at least 2 parts to merge")
    parts = [one(db, "SELECT * FROM sales_order WHERE order_id=?", (i,)) for i in ids]
    if any(x is None for x in parts):
        raise ApiError("order not found", 404)
    bases = set()
    for x in parts:
        if not SPLIT_CODE_RE.search(x["order_code"]):
            raise ApiError(f"{x['order_code']} is not a split part")
        bases.add(SPLIT_CODE_RE.sub("", x["order_code"]))
        if x["status"] not in ("new", "in_dispatch", "label_printed"):
            raise ApiError(f"{x['order_code']} is {x['status'].replace('_', ' ')} and cannot be merged")
        if one(db, "SELECT 1 AS x FROM shipment WHERE order_id=?", (x["order_id"],)):
            raise ApiError(f"{x['order_code']} already has a tracking ID, so it cannot be merged")
        if one(db, "SELECT 1 AS x FROM return_order WHERE order_id=?", (x["order_id"],)):
            raise ApiError(f"{x['order_code']} has a return, so it cannot be merged")
    if len(bases) != 1:
        raise ApiError("the selected parts come from different orders")
    base = bases.pop()
    if len({(x["customer_id"], x["address_id"], x["payment_method"]) for x in parts}) != 1:
        raise ApiError("the selected parts have different customer, address or payment, so they cannot be merged")
    parts.sort(key=lambda x: x["order_code"])
    target, others = parts[0], parts[1:]
    for x in parts:
        db.execute("DELETE FROM stock_movement WHERE ref_table='sales_order' AND ref_id=? AND movement_type='sale'", (x["order_id"],))
    for x in others:
        for l in rows(db, "SELECT * FROM sales_order_line WHERE order_id=? ORDER BY line_id", (x["order_id"],)):
            same = one(db, "SELECT * FROM sales_order_line WHERE order_id=? AND product_id=? ORDER BY line_id", (target["order_id"], l["product_id"]))
            if same:
                db.execute("UPDATE sales_order_line SET qty=qty+?, amount=ROUND(amount+?,2), cost=ROUND(cost+?,2) WHERE line_id=?",
                           (l["qty"], l["amount"], l["cost"], same["line_id"]))
                db.execute("DELETE FROM sales_order_line WHERE line_id=?", (l["line_id"],))
            else:
                db.execute("UPDATE sales_order_line SET order_id=? WHERE line_id=?", (target["order_id"], l["line_id"]))
        db.execute("DELETE FROM sales_order WHERE order_id=?", (x["order_id"],))
    siblings = one(db, "SELECT 1 AS x FROM sales_order WHERE order_id<>? AND order_code LIKE ? ESCAPE '\\'",
                   (target["order_id"], base.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "-%"))
    code = target["order_code"] if siblings else base
    if code != target["order_code"] and one(db, "SELECT 1 AS x FROM sales_order WHERE order_code=?", (code,)):
        code = target["order_code"]
    status = "new" if all(x["status"] == "new" for x in parts) else "in_dispatch"   # the items on the label changed, so it must be reprinted
    db.execute("UPDATE sales_order SET order_code=?, status=? WHERE order_id=?", (code, status, target["order_id"]))
    moved_on = (target["ordered_at"] or today())[:10]
    for l in rows(db, "SELECT * FROM sales_order_line WHERE order_id=?", (target["order_id"],)):
        db.execute("INSERT INTO stock_movement (product_id, moved_on, qty_change, movement_type, ref_table, ref_id) VALUES (?,?,?,?,?,?)",
                   (l["product_id"], moved_on, -l["qty"], "sale", "sales_order", target["order_id"]))
    return {"order_id": target["order_id"], "order_code": code, "merged": len(parts), "status": status}


@route("POST", r"/api/orders/(?P<id>\d+)/tracking")
def order_tracking(db, params, q, body):
    """Set, change or clear the tracking ID of an order (the Packing & dispatch table). Setting one dispatches the order."""
    oid = int(params["id"])
    o = one(db, "SELECT * FROM sales_order WHERE order_id=?", (oid,))
    if not o:
        raise ApiError("order not found", 404)
    bc = str(body.get("barcode") or "").strip().upper()
    cur = one(db, "SELECT * FROM shipment WHERE order_id=? ORDER BY shipment_id LIMIT 1", (oid,))
    if not bc:
        if cur:
            db.execute("DELETE FROM packing_scan WHERE tracking_barcode=?", (cur["barcode"],))
            db.execute("DELETE FROM shipment WHERE shipment_id=?", (cur["shipment_id"],))
            if o["status"] == "dispatched":
                db.execute("UPDATE sales_order SET status='in_dispatch' WHERE order_id=?", (oid,))
        return {"ok": True, "barcode": None}
    if cur and cur["barcode"] == bc:
        return {"ok": True, "barcode": bc}
    if not cur:
        scan(db, {}, {}, {"barcode": bc, "order_code": o["order_code"]})
        return {"ok": True, "barcode": bc}
    if not re.fullmatch(r"[A-Z0-9]{4,}", bc):
        raise ApiError("tracking ID needs at least 4 letters or numbers")
    if one(db, "SELECT 1 AS x FROM shipment WHERE barcode=?", (bc,)) or one(db, "SELECT 1 AS x FROM packing_scan WHERE tracking_barcode=?", (bc,)):
        raise ApiError(f"tracking ID {bc} is already used")
    db.execute("UPDATE shipment SET barcode=? WHERE shipment_id=?", (bc, cur["shipment_id"]))
    db.execute("UPDATE packing_scan SET tracking_barcode=? WHERE tracking_barcode=?", (bc, cur["barcode"]))
    return {"ok": True, "barcode": bc}


@route("POST", "/api/orders/bulk-delete")
def orders_bulk_delete(db, params, q, body):
    """Delete several orders at once. The caller must type DELETE <count>. All or nothing."""
    ids = sorted({int(x) for x in (body.get("order_ids") or [])})
    if not ids:
        raise ApiError("select at least one order")
    if len(ids) > 1000:
        raise ApiError("delete at most 1000 orders at a time")
    if str(body.get("confirm", "")).strip().upper() != f"DELETE {len(ids)}":
        raise ApiError(f"type DELETE {len(ids)} to confirm")
    codes = [_delete_order(db, oid)[0] for oid in ids]
    return {"deleted": len(codes), "codes": codes[:20]}


@route("POST", "/api/orders/dispatch-clear")
def dispatch_clear(db, params, q, body):
    """Take dispatched orders off the Packing & dispatch list (they stay dispatched)."""
    ids = sorted({int(x) for x in (body.get("order_ids") or [])})
    if body.get("all"):
        ids = [r["order_id"] for r in rows(db, "SELECT order_id FROM sales_order WHERE status='dispatched' AND dispatch_list=1")]
    n = 0
    for oid in ids:
        n += db.execute("UPDATE sales_order SET dispatch_list=0 WHERE order_id=? AND status='dispatched' AND dispatch_list=1", (oid,)).rowcount
    return {"cleared": n}


@route("POST", "/api/orders/bulk-status")
def orders_bulk_status(db, params, q, body):
    """Move orders through the dispatch steps: new -> in_dispatch -> label_printed (or back to new)."""
    ids = sorted({int(x) for x in (body.get("order_ids") or [])})
    to = body.get("status")
    allowed = {"in_dispatch": ("new", "packed"), "label_printed": ("in_dispatch", "label_printed"), "new": ("in_dispatch", "label_printed")}
    if to not in allowed:
        raise ApiError("status must be in_dispatch, label_printed or new")
    if not ids:
        raise ApiError("select at least one order")
    moved = skipped = 0
    for oid in ids:
        o = one(db, "SELECT status FROM sales_order WHERE order_id=?", (oid,))
        busy = to == "new" and one(db, "SELECT 1 AS x FROM shipment WHERE order_id=?", (oid,))
        if not o or o["status"] not in allowed[to] or busy:
            skipped += 1
            continue
        if o["status"] != to:
            db.execute("UPDATE sales_order SET status=? WHERE order_id=?", (to, oid))
        moved += 1
    return {"moved": moved, "skipped": skipped}


@route("POST", r"/api/orders/(?P<id>\d+)/return")
def order_return(db, params, q, body):
    o = one(db, "SELECT * FROM sales_order WHERE order_id=?", (params["id"],))
    if not o:
        raise ApiError("order not found", 404)
    need(body, "product_id", "qty")
    qty = int(to_num(body["qty"]))
    db.execute("""INSERT INTO return_order (return_code, order_id, customer_id, product_id, qty, return_amount, return_cost, returned_at, batch_id, note)
                  VALUES (?,?,?,?,?,?,?,?,?,?)""",
               (next_code(db, "RET"), o["order_id"], o["customer_id"], body["product_id"], qty, to_num(body.get("return_amount")),
                to_num(body.get("return_cost")), now(), o["batch_id"], body.get("note")))
    rid = db.execute("SELECT last_insert_rowid()").fetchone()[0]
    db.execute("INSERT INTO stock_movement (product_id, moved_on, qty_change, movement_type, ref_table, ref_id) VALUES (?,?,?,?,?,?)",
               (body["product_id"], today(), qty, "return_in", "return_order", rid))
    db.execute("UPDATE sales_order SET status='returned' WHERE order_id=?", (o["order_id"],))
    return {"ok": True}


@route("GET", "/api/returns")
def returns(db, params, q, body):
    where, args = [], []
    if q.get("product_id"):
        where.append("r.product_id=?")
        args.append(q["product_id"])
    if q.get("from"):
        where.append("substr(r.returned_at,1,10)>=?")
        args.append(q["from"])
    if q.get("to"):
        where.append("substr(r.returned_at,1,10)<=?")
        args.append(q["to"])
    if q.get("linked") == "1":
        where.append("r.order_id IS NOT NULL")
    elif q.get("linked") == "0":
        where.append("r.order_id IS NULL")
    if q.get("q"):
        where.append("(r.return_code LIKE ? OR c.name LIKE ? OR o.order_code LIKE ?)")
        args += ["%" + q["q"] + "%"] * 3
    sql = """SELECT r.*, p.name AS product, c.name AS customer, o.order_code FROM return_order r
             JOIN product p ON p.product_id=r.product_id LEFT JOIN customer c ON c.customer_id=r.customer_id
             LEFT JOIN sales_order o ON o.order_id=r.order_id"""
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY r.returned_at DESC LIMIT 500"
    return rows(db, sql, args)


def _return_stock(db, rid, product_id, qty, day):
    """Keep the stock movement of a return in step with the return record (qty comes back into stock)."""
    if db.execute("SELECT 1 FROM stock_movement WHERE ref_table='return_order' AND ref_id=?", (rid,)).fetchone():
        db.execute("UPDATE stock_movement SET product_id=?, qty_change=?, moved_on=? WHERE ref_table='return_order' AND ref_id=?", (product_id, qty, day, rid))
    else:
        db.execute("INSERT INTO stock_movement (product_id, moved_on, qty_change, movement_type, ref_table, ref_id) VALUES (?,?,?,?,?,?)",
                   (product_id, day, qty, "return_in", "return_order", rid))


def _return_fields(db, body, cur=None):
    """Validate the fields of a return (add or edit) and resolve the order it belongs to."""
    c = cur or {}
    pid = int(to_num(body.get("product_id", c.get("product_id")), 0))
    if not one(db, "SELECT 1 AS x FROM product WHERE product_id=?", (pid,)):
        raise ApiError("choose a product")
    qty = int(to_num(body.get("qty", c.get("qty")), 0))
    if qty <= 0:
        raise ApiError("quantity must be at least 1")
    amount = to_num(body.get("return_amount", c.get("return_amount")))
    cost = to_num(body.get("return_cost", c.get("return_cost")))
    if amount < 0 or cost < 0:
        raise ApiError("amounts cannot be negative")
    oid, cust = c.get("order_id"), c.get("customer_id")
    if "order_code" in body:
        code = str(body["order_code"] or "").strip()
        if code:
            o = one(db, "SELECT order_id, customer_id FROM sales_order WHERE upper(order_code)=upper(?)", (code,))
            if not o:
                raise ApiError(f"order {code} not found")
            oid, cust = o["order_id"], o["customer_id"]
        else:
            oid = None
    day = str(body.get("returned_at") or c.get("returned_at") or now())[:19]
    if len(day) == 10:
        day += " 00:00:00"
    note = str(body.get("note", c.get("note") or "") or "").strip() or None
    return {"product_id": pid, "qty": qty, "return_amount": amount, "return_cost": cost, "order_id": oid, "customer_id": cust, "returned_at": day, "note": note}


@route("POST", "/api/returns")
def return_create(db, params, q, body):
    """Add a return by hand (with or without an order). Stock goes back up; a linked order becomes 'returned'."""
    f = _return_fields(db, body)
    if f["customer_id"] is None and body.get("customer_name"):
        c = one(db, "SELECT customer_id FROM customer WHERE lower(name)=lower(?)", (str(body["customer_name"]).strip(),))
        f["customer_id"] = c["customer_id"] if c else None
    batch = one(db, "SELECT batch_id FROM sales_order WHERE order_id=?", (f["order_id"],))["batch_id"] if f["order_id"] else None
    code = next_code(db, "RET")
    rid = db.execute("""INSERT INTO return_order (return_code, order_id, customer_id, product_id, qty, return_amount, return_cost, returned_at, batch_id, note)
                        VALUES (?,?,?,?,?,?,?,?,?,?)""", (code, f["order_id"], f["customer_id"], f["product_id"], f["qty"], f["return_amount"],
                                                          f["return_cost"], f["returned_at"], batch, f["note"])).lastrowid
    _return_stock(db, rid, f["product_id"], f["qty"], f["returned_at"][:10])
    if f["order_id"]:
        db.execute("UPDATE sales_order SET status='returned' WHERE order_id=?", (f["order_id"],))
    return {"return_id": rid, "return_code": code}


@route("PATCH", r"/api/returns/(?P<id>\d+)")
def return_update(db, params, q, body):
    rid = int(params["id"])
    cur = one(db, "SELECT * FROM return_order WHERE return_id=?", (rid,))
    if not cur:
        raise ApiError("return not found", 404)
    f = _return_fields(db, body, cur)
    db.execute("""UPDATE return_order SET order_id=?, customer_id=?, product_id=?, qty=?, return_amount=?, return_cost=?, returned_at=?, note=? WHERE return_id=?""",
               (f["order_id"], f["customer_id"], f["product_id"], f["qty"], f["return_amount"], f["return_cost"], f["returned_at"], f["note"], rid))
    _return_stock(db, rid, f["product_id"], f["qty"], f["returned_at"][:10])
    if f["order_id"]:
        db.execute("UPDATE sales_order SET status='returned' WHERE order_id=? AND status NOT IN ('returned')", (f["order_id"],))
    if cur["order_id"] and cur["order_id"] != f["order_id"]:
        _reopen_order(db, cur["order_id"])
    return {"ok": True}


def _reopen_order(db, oid):
    """After the last return of an order is deleted, take the order out of 'returned': dispatched if it has a tracking ID, else new."""
    if db.execute("SELECT 1 FROM return_order WHERE order_id=?", (oid,)).fetchone():
        return
    o = one(db, "SELECT status FROM sales_order WHERE order_id=?", (oid,))
    if o and o["status"] == "returned":
        has = db.execute("SELECT 1 FROM shipment WHERE order_id=?", (oid,)).fetchone()
        db.execute("UPDATE sales_order SET status=? WHERE order_id=?", ("dispatched" if has else "new", oid))


def _delete_returns(db, ids):
    codes = []
    for rid in ids:
        r = one(db, "SELECT * FROM return_order WHERE return_id=?", (rid,))
        if not r:
            continue
        db.execute("DELETE FROM stock_movement WHERE ref_table='return_order' AND ref_id=?", (rid,))
        db.execute("DELETE FROM return_order WHERE return_id=?", (rid,))
        if r["order_id"]:
            _reopen_order(db, r["order_id"])
        codes.append(r["return_code"])
    return codes


@route("POST", r"/api/returns/(?P<id>\d+)/delete")
def return_delete(db, params, q, body):
    """Delete a return and take its quantity back out of stock. The caller sends {"confirm": <return code>}."""
    r = one(db, "SELECT return_code FROM return_order WHERE return_id=?", (params["id"],))
    if not r:
        raise ApiError("return not found", 404)
    if body.get("confirm") != r["return_code"]:
        raise ApiError("confirmation does not match the return code")
    return {"deleted": _delete_returns(db, [int(params["id"])])[0]}


@route("POST", "/api/returns/bulk-delete")
def returns_bulk_delete(db, params, q, body):
    ids = sorted({int(x) for x in (body.get("return_ids") or [])})
    if not ids:
        raise ApiError("select at least one return")
    if str(body.get("confirm", "")).strip().upper() != f"DELETE {len(ids)}":
        raise ApiError(f"type DELETE {len(ids)} to confirm")
    return {"deleted": len(_delete_returns(db, ids))}


# ====================== Purchases ======================
@route("GET", "/api/vendors")
def vendors(db, params, q, body):
    return rows(db, "SELECT * FROM vendor ORDER BY name")


@route("POST", "/api/vendors")
def vendor_create(db, params, q, body):
    need(body, "name")
    cur = db.execute("INSERT INTO vendor (name, contact) VALUES (?,?)", (body["name"].strip(), body.get("contact")))
    return one(db, "SELECT * FROM vendor WHERE vendor_id=?", (cur.lastrowid,))


@route("GET", "/api/purchases")
def purchases(db, params, q, body):
    where, args = [], []
    if q.get("vendor_id"):
        where.append("pu.vendor_id=?")
        args.append(q["vendor_id"])
    if q.get("product_id"):
        where.append("EXISTS (SELECT 1 FROM purchase_line x WHERE x.purchase_id=pu.purchase_id AND x.product_id=?)")
        args.append(q["product_id"])
    if q.get("from"):
        where.append("pu.purchased_on>=?")
        args.append(q["from"])
    if q.get("to"):
        where.append("pu.purchased_on<=?")
        args.append(q["to"])
    if q.get("q"):
        where.append("(pu.purchase_code LIKE ? OR pu.vendor_batch_label LIKE ?)")
        args += ["%" + q["q"] + "%"] * 2
    sql = """SELECT pu.purchase_id, pu.purchase_code, pu.purchased_on, pu.vendor_batch_label, v.name AS vendor,
             group_concat(p.name || ' x' || l.qty, ', ') AS items, SUM(l.line_total) AS total,
             SUM(l.qty * l.unit_cost) AS computed_total
             FROM purchase pu LEFT JOIN vendor v ON v.vendor_id=pu.vendor_id
             JOIN purchase_line l ON l.purchase_id=pu.purchase_id JOIN product p ON p.product_id=l.product_id"""
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " GROUP BY pu.purchase_id ORDER BY pu.purchased_on DESC, pu.purchase_id DESC"
    return rows(db, sql, args)


@route("POST", "/api/purchases")
def purchase_create(db, params, q, body):
    items = body.get("items") or []
    if not items:
        raise ApiError("add at least one product")
    vendor_id = body.get("vendor_id")
    if not vendor_id and body.get("vendor_name"):
        v = one(db, "SELECT vendor_id FROM vendor WHERE lower(name)=lower(?)", (body["vendor_name"].strip(),))
        vendor_id = v["vendor_id"] if v else db.execute("INSERT INTO vendor (name) VALUES (?)", (body["vendor_name"].strip(),)).lastrowid
    day = body.get("purchased_on") or today()
    code = next_code(db, "PUR")
    cur = db.execute("INSERT INTO purchase (purchase_code, vendor_id, purchased_on, vendor_batch_label, notes) VALUES (?,?,?,?,?)",
                     (code, vendor_id, day, body.get("vendor_batch_label"), body.get("notes")))
    pid, grand = cur.lastrowid, 0.0
    for it in items:
        qty, unit = int(to_num(it.get("qty"))), to_num(it.get("unit_cost"))
        total = to_num(it.get("line_total"), qty * unit) if it.get("line_total") not in (None, "") else qty * unit
        db.execute("INSERT INTO purchase_line (purchase_id, product_id, qty, unit_cost, line_total) VALUES (?,?,?,?,?)",
                   (pid, it["product_id"], qty, unit, total))
        if qty:
            db.execute("INSERT INTO stock_movement (product_id, moved_on, qty_change, movement_type, ref_table, ref_id) VALUES (?,?,?,?,?,?)",
                       (it["product_id"], day, qty, "purchase", "purchase", pid))
        grand += total
    if body.get("record_payment", True) and grand:
        cat = one(db, "SELECT category_id FROM category WHERE name='purchase'")
        db.execute("INSERT INTO txn (txn_code, txn_date, direction, amount, category_id, account_id, status, description, reference_type, reference_id) VALUES (?,?,?,?,?,1,'done',?,?,?)",
                   (next_code(db, "TXN"), day, "out", grand, cat["category_id"] if cat else None, "purchase " + code, "purchase", pid))
    return {"purchase_id": pid, "purchase_code": code, "total": grand}


# ====================== Dispatch & batches ======================
@route("GET", "/api/batches")
def batches(db, params, q, body):
    return rows(db, """SELECT b.*, (SELECT COUNT(*) FROM sales_order o WHERE o.batch_id=b.batch_id) AS orders
                       FROM dispatch_batch b ORDER BY COALESCE(batch_date,'0000') DESC, batch_id DESC""")


@route("POST", "/api/batches")
def batch_create(db, params, q, body):
    need(body, "name")
    if body.get("activate"):
        db.execute("UPDATE dispatch_batch SET is_active=0")
    cur = db.execute("INSERT INTO dispatch_batch (name, batch_date, is_active) VALUES (?,?,?)",
                     (body["name"].strip(), body.get("batch_date") or today(), 1 if body.get("activate") else 0))
    return one(db, "SELECT * FROM dispatch_batch WHERE batch_id=?", (cur.lastrowid,))


@route("POST", r"/api/batches/(?P<id>\d+)/activate")
def batch_activate(db, params, q, body):
    db.execute("UPDATE dispatch_batch SET is_active=0")
    db.execute("UPDATE dispatch_batch SET is_active=1 WHERE batch_id=?", (params["id"],))
    return {"ok": True}


@route("GET", "/api/services")
def services(db, params, q, body):
    return rows(db, "SELECT * FROM carrier_service ORDER BY service_id")


@route("POST", "/api/scan")
def scan(db, params, q, body):
    need(body, "barcode")
    barcode = body["barcode"].strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{4,}", barcode):
        raise ApiError("tracking ID needs at least 4 letters or numbers")
    order = None
    if body.get("order_code"):
        order = one(db, "SELECT * FROM sales_order WHERE order_code=? COLLATE NOCASE", (body["order_code"].strip(),))
        if not order:
            raise ApiError("order not found: " + body["order_code"], 404)
    if one(db, "SELECT 1 AS x FROM packing_scan WHERE tracking_barcode=?", (barcode,)):
        raise ApiError("this barcode was already scanned")
    if order:
        had = one(db, "SELECT barcode FROM shipment WHERE order_id=?", (order["order_id"],))
        if had:
            raise ApiError(f"order {order['order_code']} already has tracking ID {had['barcode']}")
    db.execute("INSERT INTO packing_scan (product_id, tracking_barcode, scanned_at, order_id) VALUES (?,?,?,?)",
               (body.get("product_id") or None, barcode, now(), order["order_id"] if order else None))
    db.execute("DELETE FROM scan_pending WHERE barcode=?", (barcode,))
    if order:
        db.execute("DELETE FROM scan_pending WHERE order_code=? COLLATE NOCASE", (order["order_code"],))
    ship = one(db, "SELECT * FROM shipment WHERE barcode=?", (barcode,))
    if not ship:
        db.execute("INSERT INTO shipment (barcode, order_id, service_id, cod_amount, booked_on) VALUES (?,?,?,?,?)",
                   (barcode, order["order_id"] if order else None, order["service_id"] if order else None,
                    (one(db, "SELECT SUM(amount) AS a FROM sales_order_line WHERE order_id=?", (order["order_id"],))["a"]
                     if order and order["payment_method"] == "COD" else None), today()))
    if order:
        if order["status"] in ("in_dispatch", "label_printed"):
            db.execute("UPDATE sales_order SET dispatch_list=1 WHERE order_id=?", (order["order_id"],))   # stays in the dispatch list until cleared
        db.execute("UPDATE sales_order SET status='dispatched' WHERE order_id=? AND status IN ('new','in_dispatch','label_printed','packed')", (order["order_id"],))
    return {"ok": True, "barcode": barcode}


def _return_bills(db, ids):
    """Return bills (labels) for return records. They look like the normal bill with FROM and TO swapped: the customer sends the
    parcel back to us. Always PREPAID (no COD collection on a return), and the return code is the barcode."""
    if not ids:
        raise ApiError("select at least one return")
    recs = rows(db, f"""SELECT r.return_id, r.return_code, r.qty, r.return_amount, p.name AS product, o.order_code, o.service_id,
                       sv.name AS service, c.name, c.mobile, a.line1, a.line2, a.line3, a.city, a.state, a.pincode, r.order_id
                       FROM return_order r JOIN product p ON p.product_id=r.product_id
                       LEFT JOIN sales_order o ON o.order_id=r.order_id LEFT JOIN customer c ON c.customer_id=COALESCE(r.customer_id, o.customer_id)
                       LEFT JOIN address a ON a.address_id=o.address_id LEFT JOIN carrier_service sv ON sv.service_id=o.service_id
                       WHERE r.return_id IN ({",".join("?" * len(ids))}) ORDER BY r.return_id""", ids)
    missing = [r["return_code"] for r in recs if not r["name"] or not r["line1"]]
    if missing:
        raise ApiError("no customer address on record for: " + ", ".join(missing) + " (the return is not linked to an order with an address)")
    orders = []
    for r in recs:
        orders.append({"order_id": r["return_id"], "order_code": r["return_code"], "payment_method": "PREPAID", "service": r["service"],
                       "name": r["name"], "mobile": r["mobile"], "line1": r["line1"], "line2": r["line2"], "line3": r["line3"],
                       "city": r["city"], "state": r["state"], "pincode": r["pincode"], "is_return": True, "for_order": r["order_code"],
                       "lines": [{"product": r["product"], "qty": r["qty"], "amount": r["return_amount"]}]})
    return {"company": one(db, "SELECT * FROM company_profile WHERE id=1"), "orders": orders}


@route("GET", "/api/labels")
def labels(db, params, q, body):
    """Everything needed to print 4x6 bills/labels for a batch, or for specific orders."""
    if q.get("return_ids"):
        return _return_bills(db, [int(x) for x in q["return_ids"].split(",") if x.strip().isdigit()][:500])
    where, args = ["o.status IN ('new','in_dispatch','label_printed','packed','dispatched')"], []
    if q.get("order_ids"):
        ids = [int(x) for x in q["order_ids"].split(",") if x.strip().isdigit()][:500]
        where = ["o.order_id IN (%s)" % ",".join("?" * len(ids))]
        args = ids
    else:
        if q.get("batch_id"):
            where.append("o.batch_id=?")
            args.append(q["batch_id"])
        if q.get("unscanned") == "1":
            where.append("NOT EXISTS (SELECT 1 FROM shipment s WHERE s.order_id=o.order_id)")
    orders = rows(db, f"""SELECT o.order_id, o.order_code, o.payment_method, sv.name AS service, c.name, c.mobile,
                         a.line1, a.line2, a.line3, a.city, a.state, a.pincode,
                         (SELECT barcode FROM shipment WHERE order_id=o.order_id LIMIT 1) AS tracking
                         FROM sales_order o JOIN customer c ON c.customer_id=o.customer_id
                         LEFT JOIN address a ON a.address_id=o.address_id LEFT JOIN carrier_service sv ON sv.service_id=o.service_id
                         WHERE {' AND '.join(where)} ORDER BY o.ordered_at, o.order_id LIMIT 500""", args)
    for o in orders:
        o["lines"] = rows(db, """SELECT p.name AS product, l.qty, l.amount FROM sales_order_line l JOIN product p ON p.product_id=l.product_id
                                 WHERE l.order_id=? ORDER BY l.line_id""", (o["order_id"],))
    return {"company": one(db, "SELECT * FROM company_profile WHERE id=1"), "orders": orders}


@route("GET", "/api/scan-pending")
def scan_pending_list(db, params, q, body):
    return rows(db, "SELECT order_code, customer, barcode, scanned_at FROM scan_pending ORDER BY pending_id DESC")


@route("POST", "/api/scan-pending")
def scan_pending_add(db, params, q, body):
    """Remember a scanned pair so every device sees it before Update is pressed."""
    need(body, "order_code")
    need(body, "barcode")
    barcode = body["barcode"].strip().upper()
    code = body["order_code"].strip()
    if not re.fullmatch(r"[A-Z0-9]{4,}", barcode):
        raise ApiError("tracking ID needs at least 4 letters or numbers")
    order = one(db, "SELECT order_id, order_code FROM sales_order WHERE order_code=? COLLATE NOCASE", (code,))
    if not order:
        raise ApiError("order not found: " + code, 404)
    same = one(db, "SELECT order_code FROM scan_pending WHERE barcode=?", (barcode,))
    if same:
        if same["order_code"].upper() == order["order_code"].upper():
            return {"ok": True}
        raise ApiError(f"tracking ID {barcode} is already scanned for order {same['order_code']}")
    if one(db, "SELECT 1 AS x FROM shipment WHERE barcode=?", (barcode,)) or one(db, "SELECT 1 AS x FROM packing_scan WHERE tracking_barcode=?", (barcode,)):
        raise ApiError(f"tracking ID {barcode} is already used")
    db.execute("DELETE FROM scan_pending WHERE order_code=? COLLATE NOCASE", (order["order_code"],))
    db.execute("INSERT INTO scan_pending (order_code, customer, barcode, scanned_at) VALUES (?,?,?,?)",
               (order["order_code"], (body.get("customer") or "")[:120], barcode, now()))
    return {"ok": True}


@route("POST", "/api/scan-pending/delete")
def scan_pending_delete(db, params, q, body):
    need(body, "barcode")
    db.execute("DELETE FROM scan_pending WHERE barcode=?", (body["barcode"].strip().upper(),))
    return {"ok": True}


@route("GET", "/api/scans")
def scans(db, params, q, body):
    return rows(db, """SELECT s.*, p.name AS product, o.order_code FROM packing_scan s
                       LEFT JOIN product p ON p.product_id=s.product_id LEFT JOIN sales_order o ON o.order_id=s.order_id
                       ORDER BY s.scan_id DESC LIMIT 100""")


@route("GET", "/api/shipments/undelivered-ids")
def shipments_undelivered_ids(db, params, q, body):
    """Tracking IDs of every parcel that is not delivered yet (anything with a status other than Delivered, or no status), oldest first."""
    r = rows(db, """SELECT s.barcode FROM shipment s LEFT JOIN sales_order o ON o.order_id=s.order_id
                    WHERE LOWER(TRIM(COALESCE(s.current_status,''))) <> 'delivered' AND COALESCE(o.status,'') <> 'delivered'
                    ORDER BY COALESCE(s.booked_on,''), s.shipment_id""")
    ids = [x["barcode"] for x in r if x["barcode"]]
    return {"count": len(ids), "text": ", ".join(ids)}


@route("GET", "/api/whatsapp-list")
def whatsapp_list(db, params, q, body):
    """Customers to message on WhatsApp.
    kind=feedback: delivered parcels whose delivery was 1 to 3 days ago (ask for a review).
    kind=delayed:  parcels booked 6 or more days ago that are not delivered yet (to chase the post office)."""
    kind = q.get("kind", "feedback")
    base = """SELECT o.order_id, o.order_code, c.name AS customer, c.mobile, s.barcode AS tracking, s.booked_on, s.current_status, s.destination_office,
              substr(s.last_event_at,1,10) AS event_day,
              (SELECT group_concat(p.name || ' x' || l.qty, ', ') FROM sales_order_line l JOIN product p ON p.product_id=l.product_id WHERE l.order_id=o.order_id) AS items
              FROM shipment s JOIN sales_order o ON o.order_id=s.order_id JOIN customer c ON c.customer_id=o.customer_id"""
    t = today()
    if kind == "feedback":
        lo, hi = int(q.get("min_days", 1)), int(q.get("max_days", 3))
        out = rows(db, base + " WHERE s.current_status='Delivered' AND s.last_event_at IS NOT NULL AND o.status<>'returned' ORDER BY s.last_event_at DESC LIMIT 1000")
        from datetime import date
        keep = []
        for r in out:
            try:
                age = (date.fromisoformat(t) - date.fromisoformat(r["event_day"])).days
            except (TypeError, ValueError):
                continue
            if lo <= age <= hi:
                r["days"] = age
                keep.append(r)
        return keep
    if kind == "delayed":
        days = int(q.get("days", 6))
        out = rows(db, base + " WHERE COALESCE(s.current_status,'')<>'Delivered' AND s.booked_on IS NOT NULL AND o.status NOT IN ('returned','cancelled','delivered') ORDER BY s.booked_on LIMIT 2000")
        from datetime import date
        keep = []
        for r in out:
            try:
                age = (date.fromisoformat(t) - date.fromisoformat(r["booked_on"])).days
            except (TypeError, ValueError):
                continue
            if age >= days:
                r["days"] = age
                keep.append(r)
        return keep
    raise ApiError("kind must be feedback or delayed")


@route("GET", "/api/shipments")
def shipments(db, params, q, body):
    where, args = [], []
    if q.get("status"):
        where.append("s.current_status=?")
        args.append(q["status"])
    if q.get("q"):
        where.append("(s.barcode LIKE ? OR o.order_code LIKE ? OR c.name LIKE ? OR s.destination_office LIKE ?)")
        args += ["%" + q["q"] + "%"] * 4
    if q.get("service_id"):
        where.append("s.service_id=?")
        args.append(q["service_id"])
    if q.get("from"):
        where.append("COALESCE(s.booked_on, '')>=?")
        args.append(q["from"])
    if q.get("to"):
        where.append("COALESCE(s.booked_on, '9999')<=?")
        args.append(q["to"])
    if q.get("payment"):
        where.append("o.payment_method=?")
        args.append(q["payment"])
    if q.get("linked") == "1":
        where.append("s.order_id IS NOT NULL")
    elif q.get("linked") == "0":
        where.append("s.order_id IS NULL")
    sql = """SELECT s.*, o.payment_method, o.order_code, c.name AS customer, cs.name AS service, d.weight_g
             FROM shipment s LEFT JOIN sales_order o ON o.order_id=s.order_id LEFT JOIN customer c ON c.customer_id=o.customer_id
             LEFT JOIN carrier_service cs ON cs.service_id=s.service_id LEFT JOIN shipment_dimensions d ON d.shipment_id=s.shipment_id"""
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY COALESCE(s.last_event_at, s.booked_on) DESC, s.shipment_id DESC LIMIT ?"
    return rows(db, sql, (*args, int(q.get("limit", 200))))


@route("GET", r"/api/shipments/(?P<id>\d+)/events")
def shipment_events(db, params, q, body):
    return rows(db, "SELECT * FROM tracking_event WHERE shipment_id=? ORDER BY seen_at DESC, event_id DESC", (params["id"],))


def _post_date(text):
    text = str(text or "").strip()
    for fmt in ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, fmt).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            pass
    return None


@route("POST", "/api/tracking/update-status")
def tracking_update_status(db, params, q, body):
    """Update the status of existing parcels from the India Post bulk tracking sheet. Only tracking ID and status are needed;
    the latest event text and date are used when the sheet has them. Unknown tracking IDs are reported, not created."""
    items = body.get("rows") or []
    if not items:
        raise ApiError("the file has no rows to update")
    updated = unchanged = delivered = blank = 0
    missing = []
    for it in items[:10000]:
        bc = str(it.get("barcode") or "").strip().upper()
        st = str(it.get("status") or "").strip()
        if not bc:
            continue
        ship = one(db, "SELECT * FROM shipment WHERE barcode=?", (bc,))
        if not ship:
            missing.append(bc)
            continue
        if not st:
            blank += 1
            continue
        event = str(it.get("event") or "").strip() or None
        on = _post_date(it.get("event_on"))
        if (ship["current_status"] or "") != st or (event and ship["last_event_text"] != event):
            db.execute("UPDATE shipment SET current_status=?, last_event_text=COALESCE(?, last_event_text), last_event_at=COALESCE(?, last_event_at) WHERE shipment_id=?",
                       (st, event, on, ship["shipment_id"]))
            updated += 1
        else:
            unchanged += 1
        if event:
            db.execute("INSERT OR IGNORE INTO tracking_event (shipment_id, seen_at, status, event_text) VALUES (?,?,?,?)", (ship["shipment_id"], on or now(), st, event))
        if st.lower() == "delivered" and ship["order_id"]:
            delivered += db.execute("UPDATE sales_order SET status='delivered' WHERE order_id=? AND status IN ('new','in_dispatch','label_printed','packed','dispatched')",
                                    (ship["order_id"],)).rowcount
    return {"updated": updated, "unchanged": unchanged, "not_found": len(missing), "not_found_ids": missing[:20], "no_status": blank, "orders_delivered": delivered}


@route("POST", "/api/tracking/import")
def tracking_import(db, params, q, body):
    need(body, "csv")
    reader = csv.DictReader(io.StringIO(body["csv"]))
    needed = {"Article Number", "Status", "Last Event"}
    if not reader.fieldnames or not needed.issubset(set(reader.fieldnames)):
        raise ApiError("CSV must have the columns: Article Number, Status, Last Event (and optionally Article Type, Booked At, Booked On, Destination)")
    svc = {"BUSINESS_PARCEL": 1, "SP_INLAND_PARCEL": 2}
    updated = created = events = 0
    for row in reader:
        barcode = (row.get("Article Number") or "").strip()
        if not barcode:
            continue
        ship = one(db, "SELECT shipment_id FROM shipment WHERE barcode=?", (barcode,))
        if not ship:
            sid = db.execute("INSERT INTO shipment (barcode, service_id) VALUES (?,?)",
                             (barcode, svc.get((row.get("Article Type") or "").strip()))).lastrowid
            created += 1
        else:
            sid = ship["shipment_id"]
        event = (row.get("Last Event") or "").strip()
        m = re.search(r"on (\d{2}/\d{2}/\d{4}) (\d{2}:\d{2}:\d{2})", event)
        last_at = datetime.strptime(m.group(1) + " " + m.group(2), "%d/%m/%Y %H:%M:%S").strftime("%Y-%m-%d %H:%M:%S") if m else None
        booked = None
        if (row.get("Booked On") or "").strip():
            try:
                booked = datetime.strptime(row["Booked On"].strip(), "%d/%m/%Y").strftime("%Y-%m-%d")
            except ValueError:
                pass
        status = (row.get("Status") or "").strip() or None
        db.execute("""UPDATE shipment SET booked_at_office=COALESCE(NULLIF(?, ''), booked_at_office), booked_on=COALESCE(?, booked_on),
                      destination_office=COALESCE(NULLIF(?, ''), destination_office), current_status=?, last_event_text=?, last_event_at=? WHERE shipment_id=?""",
                   ((row.get("Booked At") or "").strip(), booked, (row.get("Destination") or "").strip(), status, event or None, last_at, sid))
        if event:
            cur = db.execute("INSERT OR IGNORE INTO tracking_event (shipment_id, seen_at, status, event_text) VALUES (?,?,?,?)", (sid, now(), status, event))
            events += cur.rowcount
        if status == "Delivered":
            db.execute("UPDATE sales_order SET status='delivered' WHERE order_id=(SELECT order_id FROM shipment WHERE shipment_id=?) AND status IN ('new','in_dispatch','label_printed','packed','dispatched')", (sid,))
        updated += 1
    return {"processed": updated, "new_shipments": created, "new_events": events}


COURIER_HEADERS = ["SERIAL NUMBER", "BARCODE NO", "PHYSICAL WEIGHT", "REG", "OTP", "RECEIVER CITY", "RECEIVER PINCODE", "RECEIVER NAME",
                   "RECEIVER ADD LINE 1", "RECEIVER ADD LINE 2", "RECEIVER ADD LINE 3", "ACK", "SENDER MOBILE NO", "RECEIVER MOBILE NO",
                   "PREPAYMENT CODE", "VALUE OF PREPAYMENT", "CODR/COD", "VALUE FOR CODR/COD", "INSURANCE TYPE",
                   "VALUE OF INSURANCE", "SHAPE OF ARTICLE", "LENGTH ", "BREADTH/DIAMETER", "HEIGHT", "PRIORITY FLAG", "DELIVERY INSTRUCTION",
                   "DELIVERY SLOT", "INSTRUCTION RTS", "SENDER NAME", "SENDER COMPANY NAME", "SENDER CITY", "SENDER STATE/UT", "SENDER PINCODE",
                   "SENDER EMAILID", "SENDER ALT CONTACT", "SENDER KYC", "SENDER TAX", "RECEIVER COMPANY NAME", "RECEIVER STATE/UT",
                   "RECEIVER EMAILID", "RECEIVER ALT CONTACT", "RECEIVER KYC", "RECEIVER TAX REF", "ALT ADDRESS FLAG", "BULK REFERENCE",
                   "SENDER ADD LINE 1", "SENDER ADD LINE 2", "SENDER ADD LINE 3"]


@route("GET", "/api/export/courier")
def export_courier(db, params, q, body):
    company = one(db, "SELECT * FROM company_profile WHERE id=1")
    sql = """SELECT s.barcode, o.order_code, o.payment_method, c.name, c.mobile, c.alt_mobile, a.line1, a.line2, a.line3, a.city, a.state, a.pincode,
             d.weight_g, d.length_cm, d.breadth_cm, d.height_cm,
             (SELECT SUM(amount) FROM sales_order_line WHERE order_id=o.order_id) AS amount
             FROM shipment s JOIN sales_order o ON o.order_id=s.order_id JOIN customer c ON c.customer_id=o.customer_id
             LEFT JOIN address a ON a.address_id=o.address_id LEFT JOIN shipment_dimensions d ON d.shipment_id=s.shipment_id
             WHERE o.status IN ('new','in_dispatch','label_printed','packed','dispatched')"""
    args = []
    if q.get("batch_id"):
        sql += " AND o.batch_id=?"
        args.append(q["batch_id"])
    sql += " ORDER BY o.ordered_at"
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(COURIER_HEADERS)
    for i, r in enumerate(rows(db, sql, args), start=1):
        cod = r["payment_method"] == "COD"
        line = {
            "SERIAL NUMBER": i, "BARCODE NO": r["barcode"], "PHYSICAL WEIGHT": r["weight_g"] or "", "REG": "FALSE", "OTP": "FALSE",
            "RECEIVER CITY": r["city"] or "", "RECEIVER PINCODE": r["pincode"] or "", "RECEIVER NAME": r["name"],
            "RECEIVER ADD LINE 1": clean_addr(r["line1"]), "RECEIVER ADD LINE 2": clean_addr(r["line2"]), "RECEIVER ADD LINE 3": clean_addr(r["line3"]),
            "ACK": "FALSE", "SENDER MOBILE NO": company["mobile"], "RECEIVER MOBILE NO": r["mobile"],
            "CODR/COD": "COD" if cod else "", "VALUE FOR CODR/COD": r["amount"] if cod else "", "DECLARED VALUE": r["amount"],
            "SHAPE OF ARTICLE": "NROL", "LENGTH ": r["length_cm"] or "", "BREADTH/DIAMETER": r["breadth_cm"] or "", "HEIGHT": r["height_cm"] or "",
            "PRIORITY FLAG": 0, "SENDER NAME": company["name"], "SENDER CITY": company["city"], "SENDER STATE/UT": company["state"],
            "SENDER PINCODE": company["pincode"], "RECEIVER STATE/UT": r["state"] or "", "ALT ADDRESS FLAG": 0, "BULK REFERENCE": r["order_code"],
            "SENDER ADD LINE 1": clean_addr(company["address_line1"]), "SENDER ADD LINE 2": clean_addr(company["address_line2"]), "SENDER ADD LINE 3": clean_addr(company["address_line3"], "-"),
        }
        w.writerow([line.get(h, "") for h in COURIER_HEADERS])
    return Raw(out.getvalue().encode("utf-8"), "text/csv", "courier_export.csv")


def clean_addr(text, keep=""):
    """India Post sheet: UPPERCASE letters, digits and single spaces only (commas, dots, slashes etc. become spaces); keep= extra characters to allow."""
    return re.sub(r" +", " ", re.sub(r"[^A-Za-z0-9 %s]" % re.escape(keep), " ", str(text or "").replace("\n", " "))).strip().upper()


def post_office_so(text):
    """India Post writes a post office as 'NAME SO' (sub office)."""
    t = clean_addr(text)
    return t if not t or t.endswith(" SO") else t + " SO"


def make_xlsx(table, sheet="Sheet1", text_cols=(), plain=False):
    """Minimal .xlsx writer (standard library only). table = list of rows, first row = header. Numbers stay numbers
    unless the column is in text_cols (mobile numbers, pincodes, tracking IDs).
    plain=True gives a pure-text sheet: no bold header, colours, column widths or frozen row (what the post office wants)."""
    import zipfile
    from xml.sax.saxutils import escape

    def col(i):
        s = ""
        i += 1
        while i:
            i, m = divmod(i - 1, 26)
            s = chr(65 + m) + s
        return s
    head = table[0]
    body = []
    for ri, row in enumerate(table, start=1):
        cells = []
        for ci, v in enumerate(row):
            ref = "%s%d" % (col(ci), ri)
            if v is None or v == "":
                continue
            if ri > 1 and isinstance(v, (int, float)) and head[ci] not in text_cols:
                cells.append('<c r="%s"><v>%s</v></c>' % (ref, repr(v) if isinstance(v, float) else v))
            else:
                cells.append('<c r="%s" t="inlineStr"%s><is><t xml:space="preserve">%s</t></is></c>' % (ref, ' s="1"' if ri == 1 and not plain else "", escape(str(v))))
        body.append('<row r="%d">%s</row>' % (ri, "".join(cells)))
    widths = "" if plain else "".join('<col min="%d" max="%d" width="%d" customWidth="1"/>' % (i + 1, i + 1, max(12, min(34, len(str(h)) + 3))) for i, h in enumerate(head))
    files = {
        "[Content_Types].xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/><Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/></Types>',
        "_rels/.rels": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="%s" sheetId="1" r:id="rId1"/></sheets></workbook>' % escape(sheet),
        "xl/_rels/workbook.xml.rels": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>',
        "xl/styles.xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts><fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills><borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders><cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs><cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/><xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/></cellXfs></styleSheet>',
        "xl/worksheets/sheet1.xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">%s%s<sheetData>%s</sheetData></worksheet>' % ("" if plain else '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>', "" if plain else "<cols>%s</cols>" % widths, "".join(body)),
    }
    if plain:   # one default style only: default font, no bold, no fill, no border
        files["xl/styles.xml"] = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
                                  '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills><borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
                                  '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs><cellXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/></cellXfs></styleSheet>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


COURIER_TEXT_COLS = {"BARCODE NO", "RECEIVER PINCODE", "SENDER MOBILE NO", "RECEIVER MOBILE NO", "SENDER PINCODE", "RECEIVER ALT CONTACT", "BULK REFERENCE"}


@route("POST", "/api/export/dispatch-xlsx")
def export_dispatch_xlsx(db, params, q, body):
    """India Post bulk-booking sheet (same columns as the courier CSV) for the selected dispatch orders. Every order needs a tracking ID."""
    ids = [int(x) for x in (body.get("order_ids") or [])]
    if not ids:
        raise ApiError("select at least one order")
    company = one(db, "SELECT * FROM company_profile WHERE id=1")
    out_rows, missing = [], []
    for oid in sorted(set(ids)):
        r = one(db, ORDER_SELECT + " WHERE o.order_id=?", (oid,))
        if not r:
            continue
        if not r["barcode"]:
            missing.append(r["order_code"])
            continue
        a = one(db, "SELECT a.* FROM address a JOIN sales_order o ON o.address_id=a.address_id WHERE o.order_id=?", (oid,)) or {}
        c = one(db, "SELECT * FROM customer WHERE customer_id=?", (r["customer_id"],))
        weight = one(db, """SELECT SUM(k.weight_g * l.qty) AS w, COUNT(*) AS n, SUM(k.weight_g IS NULL) AS blank
                            FROM sales_order_line l LEFT JOIN product_packaging k ON k.product_id=l.product_id WHERE l.order_id=?""", (oid,))
        mat = one(db, "SELECT * FROM packing_material WHERE material_id=?", (r["packing_material_id"],)) if r["packing_material_id"] else None
        if mat is None and r["packing"]:
            mat = one(db, "SELECT * FROM packing_material WHERE material_key=?", (r["packing"],))
        cod = r["payment_method"] == "COD"
        amount = round(r["amount"] or 0, 2)
        amount = int(amount) if amount == int(amount) else amount
        out_rows.append({
            "BARCODE NO": r["barcode"], "PHYSICAL WEIGHT": int(weight["w"]) if weight and weight["w"] and not weight["blank"] else "",
            "REG": "FALSE", "OTP": "FALSE", "RECEIVER CITY": clean_addr(a.get("line3")) or clean_addr(a.get("city")), "RECEIVER PINCODE": a.get("pincode") or "", "RECEIVER NAME": str(c["name"] or "").strip().upper(),
            "RECEIVER ADD LINE 1": clean_addr(a.get("line1")), "RECEIVER ADD LINE 2": post_office_so(a.get("line2")), "RECEIVER ADD LINE 3": clean_addr(a.get("line3")),
            "ACK": "FALSE", "SENDER MOBILE NO": company["mobile"], "RECEIVER MOBILE NO": c["mobile"],
            "CODR/COD": "cod" if cod else "", "VALUE FOR CODR/COD": amount if cod else "",
            "SHAPE OF ARTICLE": "NROL", "LENGTH ": mat["length_cm"] if mat else "", "BREADTH/DIAMETER": mat["width_cm"] if mat else "", "HEIGHT": mat["height_cm"] if mat else "",
            "PRIORITY FLAG": "FALSE", "SENDER NAME": company["name"], "SENDER CITY": company["city"], "SENDER STATE/UT": company["state"],
            "SENDER PINCODE": company["pincode"], "RECEIVER STATE/UT": str(a.get("state") or "").strip().upper(), "RECEIVER ALT CONTACT": c["alt_mobile"] or "",
            "ALT ADDRESS FLAG": "FALSE", "BULK REFERENCE": r["order_code"],
            "SENDER ADD LINE 1": clean_addr(company["address_line1"]), "SENDER ADD LINE 2": clean_addr(company["address_line2"]), "SENDER ADD LINE 3": clean_addr(company["address_line3"], "-"),
        })
    if missing:
        raise ApiError("these orders have no tracking ID yet: " + ", ".join(missing))
    if not out_rows:
        raise ApiError("nothing to export")
    table = [COURIER_HEADERS]
    for i, line in enumerate(out_rows, start=1):
        line["SERIAL NUMBER"] = i
        table.append([line.get(h, "") for h in COURIER_HEADERS])
    return Raw(make_xlsx(table, "Sales - Dispatch O_P", COURIER_TEXT_COLS, plain=True),
               "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "Bulk_CoD_Cash_BUYTOPIA_%s.xlsx" % datetime.now().strftime("%d-%m-%Y"))


# ====================== Finance ======================
@route("GET", "/api/categories")
def categories(db, params, q, body):
    return rows(db, "SELECT * FROM category ORDER BY name")


@route("POST", "/api/categories")
def category_create(db, params, q, body):
    need(body, "name", "kind")
    cur = db.execute("INSERT INTO category (name, kind) VALUES (?,?)", (body["name"].strip().lower(), body["kind"]))
    return one(db, "SELECT * FROM category WHERE category_id=?", (cur.lastrowid,))


@route("GET", "/api/accounts")
def accounts(db, params, q, body):
    return rows(db, """SELECT a.*, COALESCE((SELECT SUM(CASE direction WHEN 'in' THEN amount ELSE -amount END) FROM txn
                       WHERE account_id=a.account_id AND status='done'),0) AS balance FROM account a""")


@route("POST", "/api/accounts")
def account_create(db, params, q, body):
    need(body, "name", "type")
    cur = db.execute("INSERT INTO account (name, type) VALUES (?,?)", (body["name"].strip(), body["type"]))
    return one(db, "SELECT * FROM account WHERE account_id=?", (cur.lastrowid,))


@route("GET", "/api/transactions")
def transactions(db, params, q, body):
    where, args = [], []
    for key, col in (("category_id", "t.category_id"), ("status", "t.status"), ("direction", "t.direction")):
        if q.get(key):
            where.append(col + "=?")
            args.append(q[key])
    if q.get("from"):
        where.append("t.txn_date>=?")
        args.append(q["from"])
    if q.get("to"):
        where.append("t.txn_date<=?")
        args.append(q["to"])
    if q.get("q"):
        where.append("(t.description LIKE ? OR t.remark LIKE ? OR t.txn_code LIKE ?)")
        args += ["%" + q["q"] + "%"] * 3
    if q.get("account_id"):
        where.append("t.account_id=?")
        args.append(q["account_id"])
    if q.get("min_amount"):
        where.append("t.amount>=?")
        args.append(to_num(q["min_amount"]))
    if q.get("max_amount"):
        where.append("t.amount<=?")
        args.append(to_num(q["max_amount"]))
    sql = """SELECT t.*, c.name AS category, a.name AS account, CASE t.direction WHEN 'in' THEN t.amount ELSE -t.amount END AS signed_amount
             FROM txn t LEFT JOIN category c ON c.category_id=t.category_id LEFT JOIN account a ON a.account_id=t.account_id"""
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY t.txn_date DESC, t.txn_id DESC LIMIT ?"
    return rows(db, sql, (*args, int(q.get("limit", 300))))


@route("POST", "/api/transactions")
def txn_create(db, params, q, body):
    need(body, "direction", "amount")
    if body["direction"] not in ("in", "out"):
        raise ApiError("direction must be 'in' or 'out'")
    if to_num(body["amount"]) <= 0:
        raise ApiError("amount must be greater than zero")
    code = next_code(db, "TXN")
    cur = db.execute("""INSERT INTO txn (txn_code, txn_date, direction, amount, category_id, account_id, status, description, remark)
                        VALUES (?,?,?,?,?,?,?,?,?)""",
                     (code, body.get("txn_date") or today(), body["direction"], to_num(body["amount"]), body.get("category_id") or None,
                      body.get("account_id") or 1, body.get("status", "done"), body.get("description"), body.get("remark")))
    tid = cur.lastrowid
    cat = one(db, "SELECT name FROM category WHERE category_id=?", (body.get("category_id"),)) if body.get("category_id") else None
    if cat and cat["name"] == "payout" and body["direction"] == "in":
        db.execute("INSERT INTO courier_remittance (received_on, amount, remit_type, txn_id) VALUES (?,?,?,?)",
                   (body.get("txn_date") or today(), to_num(body["amount"]), body.get("remit_type", "cod"), tid))
    return {"txn_id": tid, "txn_code": code}


def _sync_loan_status(db, loan_id):
    """A loan is closed when what was lent/borrowed has been fully repaid, open otherwise."""
    if not loan_id:
        return
    bal = [b for b in loan_balances(db) if b["loan_id"] == loan_id]
    if bal:
        db.execute("UPDATE loan SET status=? WHERE loan_id=?", ("closed" if bal[0]["disbursed"] > 0 and bal[0]["disbursed"] - bal[0]["repaid"] <= 0 else "open", loan_id))


def _sync_remittance(db, tid):
    """Keep the courier payout record in step with the ledger entry (category payout + money in)."""
    t = one(db, "SELECT t.*, c.name AS category FROM txn t LEFT JOIN category c ON c.category_id=t.category_id WHERE t.txn_id=?", (tid,))
    rem = one(db, "SELECT remittance_id FROM courier_remittance WHERE txn_id=?", (tid,)) if t else None
    is_payout = bool(t and t["category"] == "payout" and t["direction"] == "in")
    if rem and not is_payout:
        db.execute("DELETE FROM courier_remittance WHERE txn_id=?", (tid,))
    elif rem:
        db.execute("UPDATE courier_remittance SET received_on=?, amount=? WHERE txn_id=?", (t["txn_date"], t["amount"], tid))
    elif is_payout:
        db.execute("INSERT INTO courier_remittance (received_on, amount, remit_type, txn_id) VALUES (?,?,?,?)", (t["txn_date"], t["amount"], "cod", tid))


@route("PATCH", r"/api/transactions/(?P<id>\d+)")
def txn_update(db, params, q, body):
    """Mark done/pending, or edit the entry (date, type, amount, category, account, status, description, remark).
    An entry that belongs to a loan keeps its type and category: only its amount, date, status and notes can change."""
    tid = int(params["id"])
    t = one(db, "SELECT * FROM txn WHERE txn_id=?", (tid,))
    if not t:
        raise ApiError("entry not found", 404)
    if "status" in body and body["status"] not in ("done", "pending"):
        raise ApiError("status must be done or pending")
    if "direction" in body and body["direction"] not in ("in", "out"):
        raise ApiError("direction must be 'in' or 'out'")
    amount = to_num(body["amount"]) if "amount" in body else t["amount"]
    if amount <= 0:
        raise ApiError("amount must be greater than zero")
    loan = t["loan_id"] is not None
    direction = t["direction"] if loan else body.get("direction", t["direction"])
    cat = t["category_id"] if loan else (body.get("category_id") or None) if "category_id" in body else t["category_id"]
    if cat is not None and not one(db, "SELECT 1 AS x FROM category WHERE category_id=?", (cat,)):
        raise ApiError("unknown category")
    acc = body.get("account_id") or t["account_id"]
    if not one(db, "SELECT 1 AS x FROM account WHERE account_id=?", (acc,)):
        raise ApiError("unknown account")
    def keep(key):
        v = body.get(key, t[key]) if key in body else t[key]
        v = str(v).strip() if v is not None else None
        return v or None
    day = (body.get("txn_date") or t["txn_date"]) if "txn_date" in body else t["txn_date"]
    db.execute("""UPDATE txn SET txn_date=?, direction=?, amount=?, category_id=?, account_id=?, status=?, description=?, remark=? WHERE txn_id=?""",
               (day, direction, amount, cat, acc, body.get("status", t["status"]), keep("description"), keep("remark"), tid))
    _sync_remittance(db, tid)
    _sync_loan_status(db, t["loan_id"])
    return {"ok": True}


@route("POST", r"/api/transactions/(?P<id>\d+)/delete")
def txn_delete(db, params, q, body):
    """Permanently remove a ledger entry (and its courier payout record). A loan entry is removed from the loan too."""
    tid = int(params["id"])
    t = one(db, "SELECT * FROM txn WHERE txn_id=?", (tid,))
    if not t:
        raise ApiError("entry not found", 404)
    if body.get("confirm") != t["txn_code"]:
        raise ApiError("confirmation does not match the entry code")
    db.execute("DELETE FROM courier_remittance WHERE txn_id=?", (tid,))
    db.execute("DELETE FROM txn WHERE txn_id=?", (tid,))
    _sync_loan_status(db, t["loan_id"])
    return {"deleted": t["txn_code"]}


# ====================== Loans ======================
@route("GET", "/api/loans")
def loans(db, params, q, body):
    return loan_balances(db)


@route("POST", "/api/loans")
def loan_create(db, params, q, body):
    need(body, "party_name", "direction", "amount")
    if body["direction"] not in ("borrowed", "lent"):
        raise ApiError("direction must be borrowed or lent")
    amount = to_num(body["amount"])
    if amount <= 0:
        raise ApiError("amount must be greater than zero")
    name = body["party_name"].strip()
    party = one(db, "SELECT party_id FROM loan_party WHERE lower(name)=lower(?)", (name,))
    pid = party["party_id"] if party else db.execute("INSERT INTO loan_party (party_code, name) VALUES (?,?)", (next_code(db, "PTY", 4), name)).lastrowid
    loan = one(db, "SELECT loan_id FROM loan WHERE party_id=? AND direction=?", (pid, body["direction"]))
    day = body.get("date") or today()
    lid = loan["loan_id"] if loan else db.execute("INSERT INTO loan (loan_code, party_id, direction, opened_on, due_on, purpose) VALUES (?,?,?,?,?,?)",
                                                  (next_code(db, "LON"), pid, body["direction"], day, body.get("due_on"), body.get("purpose"))).lastrowid
    cat = one(db, "SELECT category_id FROM category WHERE name='loan'")
    db.execute("""INSERT INTO txn (txn_code, txn_date, direction, amount, category_id, account_id, status, description, loan_id, loan_role)
                  VALUES (?,?,?,?,?,1,'done',?,?, 'disbursement')""",
               (next_code(db, "TXN"), day, "in" if body["direction"] == "borrowed" else "out", amount,
                cat["category_id"] if cat else None, name, lid))
    db.execute("UPDATE loan SET status='open' WHERE loan_id=?", (lid,))
    return {"loan_id": lid}


@route("PATCH", r"/api/loans/(?P<id>\d+)")
def loan_update(db, params, q, body):
    """Edit a loan: the person / company name, the date it started, due date, purpose and the principal amount.
    The principal can be changed here only when the loan has a single principal entry; otherwise edit the entries in Finance."""
    lid = int(params["id"])
    loan = one(db, "SELECT l.*, p.name AS party FROM loan l JOIN loan_party p ON p.party_id=l.party_id WHERE l.loan_id=?", (lid,))
    if not loan:
        raise ApiError("loan not found", 404)
    if "party_name" in body:
        name = str(body["party_name"] or "").strip()
        if not name:
            raise ApiError("name cannot be blank")
        if name.lower() != loan["party"].lower():
            other = one(db, "SELECT party_id FROM loan_party WHERE lower(name)=lower(?)", (name,))
            if other and one(db, "SELECT 1 AS x FROM loan WHERE party_id=? AND direction=?", (other["party_id"], loan["direction"])):
                raise ApiError(f"{name} already has a loan of this kind: add to that one instead")
            if other:
                db.execute("UPDATE loan SET party_id=? WHERE loan_id=?", (other["party_id"], lid))
            else:
                n = one(db, "SELECT COUNT(*) AS n FROM loan WHERE party_id=?", (loan["party_id"],))["n"]
                if n == 1:
                    db.execute("UPDATE loan_party SET name=? WHERE party_id=?", (name, loan["party_id"]))
                else:
                    pid = db.execute("INSERT INTO loan_party (party_code, name) VALUES (?,?)", (next_code(db, "PTY", 4), name)).lastrowid
                    db.execute("UPDATE loan SET party_id=? WHERE loan_id=?", (pid, lid))
            db.execute("UPDATE txn SET description=? WHERE loan_id=? AND description=?", (name, lid, loan["party"]))
    for key in ("opened_on", "due_on", "purpose"):
        if key in body:
            v = str(body[key] or "").strip() or None
            db.execute(f"UPDATE loan SET {key}=? WHERE loan_id=?", (v, lid))
    if "principal" in body and str(body["principal"]).strip() != "":
        amt = to_num(body["principal"])
        if amt <= 0:
            raise ApiError("principal must be greater than zero")
        ent = rows(db, "SELECT txn_id FROM txn WHERE loan_id=? AND loan_role='disbursement'", (lid,))
        if len(ent) != 1:
            raise ApiError("this loan has %d principal entries: edit them one by one in Finance" % len(ent))
        db.execute("UPDATE txn SET amount=? WHERE txn_id=?", (amt, ent[0]["txn_id"]))
    _sync_loan_status(db, lid)
    return {"ok": True}


@route("POST", r"/api/loans/(?P<id>\d+)/delete")
def loan_delete(db, params, q, body):
    """Permanently remove a loan together with all its principal and repayment entries in the cash ledger.
    The caller must send {"confirm": <loan code>}."""
    lid = int(params["id"])
    loan = one(db, "SELECT * FROM loan WHERE loan_id=?", (lid,))
    if not loan:
        raise ApiError("loan not found", 404)
    if body.get("confirm") != loan["loan_code"]:
        raise ApiError("confirmation does not match the loan code")
    ids = [r["txn_id"] for r in rows(db, "SELECT txn_id FROM txn WHERE loan_id=?", (lid,))]
    for tid in ids:
        db.execute("DELETE FROM courier_remittance WHERE txn_id=?", (tid,))
        db.execute("DELETE FROM txn WHERE txn_id=?", (tid,))
    db.execute("DELETE FROM loan WHERE loan_id=?", (lid,))
    if not one(db, "SELECT 1 AS x FROM loan WHERE party_id=?", (loan["party_id"],)):
        db.execute("DELETE FROM loan_party WHERE party_id=?", (loan["party_id"],))
    return {"deleted": loan["loan_code"], "entries_removed": len(ids)}


@route("POST", r"/api/loans/(?P<id>\d+)/repay")
def loan_repay(db, params, q, body):
    need(body, "amount")
    loan = one(db, "SELECT l.*, p.name AS party FROM loan l JOIN loan_party p ON p.party_id=l.party_id WHERE loan_id=?", (params["id"],))
    if not loan:
        raise ApiError("loan not found", 404)
    amount = to_num(body["amount"])
    if amount <= 0:
        raise ApiError("amount must be greater than zero")
    cat = one(db, "SELECT category_id FROM category WHERE name='loan'")
    db.execute("""INSERT INTO txn (txn_code, txn_date, direction, amount, category_id, account_id, status, description, loan_id, loan_role)
                  VALUES (?,?,?,?,?,1,'done',?,?, 'repayment')""",
               (next_code(db, "TXN"), body.get("date") or today(), "out" if loan["direction"] == "borrowed" else "in", amount,
                cat["category_id"] if cat else None, loan["party"], loan["loan_id"]))
    bal = [b for b in loan_balances(db) if b["loan_id"] == loan["loan_id"]][0]
    if bal["disbursed"] - bal["repaid"] <= 0:
        db.execute("UPDATE loan SET status='closed' WHERE loan_id=?", (loan["loan_id"],))
    return {"ok": True}


@route("GET", r"/api/loans/(?P<id>\d+)/entries")
def loan_entries(db, params, q, body):
    return rows(db, "SELECT txn_code, txn_date, direction, amount, status, loan_role FROM txn WHERE loan_id=? ORDER BY txn_date, txn_id", (params["id"],))


# ====================== Reports ======================
def date_range(q):
    start = q.get("from") or (today()[:8] + "01")
    end = q.get("to") or today()
    return start, end


@route("GET", "/api/reports/daily")
def report_daily(db, params, q, body):
    start, end = date_range(q)
    return rows(db, """SELECT substr(o.ordered_at,1,10) AS day, p.name AS product, o.payment_method,
                       SUM(l.qty) AS qty, SUM(l.amount) AS amount, SUM(l.cost) AS cost, SUM(l.amount - l.cost) AS profit
                       FROM sales_order o JOIN sales_order_line l ON l.order_id=o.order_id JOIN product p ON p.product_id=l.product_id
                       WHERE substr(o.ordered_at,1,10) BETWEEN ? AND ? GROUP BY day, p.name, o.payment_method ORDER BY day DESC, p.name""", (start, end))


@route("GET", "/api/reports/monthly")
def report_monthly(db, params, q, body):
    return rows(db, """SELECT substr(o.ordered_at,1,7) AS month, p.name AS product, SUM(l.qty) AS qty, SUM(l.amount) AS amount,
                       SUM(l.cost) AS cost, SUM(l.amount - l.cost) AS profit
                       FROM sales_order o JOIN sales_order_line l ON l.order_id=o.order_id JOIN product p ON p.product_id=l.product_id
                       WHERE o.status <> 'cancelled' GROUP BY month, p.name ORDER BY month DESC, p.name""")


@route("GET", "/api/reports/cashflow")
def report_cashflow(db, params, q, body):
    where = "WHERE status='done'" if q.get("done_only", "1") == "1" else ""
    return rows(db, f"""SELECT substr(txn_date,1,7) AS month,
                        SUM(CASE direction WHEN 'out' THEN amount ELSE 0 END) AS expense,
                        SUM(CASE direction WHEN 'in' THEN amount ELSE 0 END) AS income,
                        SUM(CASE direction WHEN 'in' THEN amount ELSE -amount END) AS net
                        FROM txn {where} GROUP BY month ORDER BY month DESC""")


@route("GET", "/api/reports/stock-value")
def report_stock_value(db, params, q, body):
    return rows(db, """SELECT s.product_code, s.name, s.qty, p.standard_cost, s.qty * p.standard_cost AS value
                       FROM stock_on_hand s JOIN product p ON p.product_id=s.product_id ORDER BY s.product_id""")


@route("GET", "/api/reports/pending")
def report_pending(db, params, q, body):
    return {
        "pending_transactions": rows(db, """SELECT t.txn_code, t.txn_date, t.direction, t.amount, t.description, c.name AS category
                                            FROM txn t LEFT JOIN category c ON c.category_id=t.category_id WHERE t.status='pending' ORDER BY t.txn_date DESC"""),
        "not_delivered": rows(db, """SELECT s.barcode, o.order_code, c.name AS customer, s.destination_office, s.last_event_text
                                     FROM shipment s LEFT JOIN sales_order o ON o.order_id=s.order_id LEFT JOIN customer c ON c.customer_id=o.customer_id
                                     WHERE s.current_status='Not Delivered' ORDER BY s.last_event_at DESC LIMIT 100"""),
        "unmatched_returns": rows(db, "SELECT return_code, returned_at, return_amount FROM return_order WHERE order_id IS NULL ORDER BY returned_at DESC"),
    }


# ====================== Paste orders (Gemini or local parser) ======================
GEMINI = {"key": os.environ.get("GEMINI_API_KEY"), "model": None, "ctx": None}


def gemini_call(path, payload=None):
    import urllib.request
    from sheetstore import SSL_CONTEXT
    url = "https://generativelanguage.googleapis.com/v1beta/" + path
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET",
                                 headers={"x-goog-api-key": GEMINI["key"], "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=90, context=SSL_CONTEXT) as resp:
        return json.loads(resp.read().decode("utf-8"))


def gemini_models():
    """Flash models to try, newest first (a configured gemini_model goes first)."""
    if GEMINI.get("list"):
        return GEMINI["list"]
    models = gemini_call("models?pageSize=200").get("models", [])
    ok = [m["name"].split("/")[-1] for m in models if "generateContent" in m.get("supportedGenerationMethods", [])]
    flash = [m for m in ok if "flash" in m and not any(x in m for x in ("lite", "image", "tts", "live", "audio", "omni", "thinking", "exp", "preview", "latest"))]
    flash.sort(key=lambda m: [int(x) if x.isdigit() else 0 for x in re.findall(r"\d+", m)], reverse=True)
    lite = [m for m in ok if "flash-lite" in m and not any(x in m for x in ("image", "tts", "live", "audio", "omni", "preview", "latest"))]
    lite.sort(key=lambda m: [int(x) if x.isdigit() else 0 for x in re.findall(r"\d+", m)], reverse=True)
    # lite models answer in ~2 s and are plenty for text extraction; full flash models are slower / often busy
    order = ([GEMINI["model"]] if GEMINI["model"] else []) + lite[:1] + flash[:2]
    GEMINI["list"] = list(dict.fromkeys(order))
    if not GEMINI["list"]:
        raise ApiError("no Gemini model available for this key", 502)
    return GEMINI["list"]


def split_address(text, n=3):
    """One address text (lines or comma separated) -> 3 short lines: house name, post office, district."""
    parts = [x.strip(" ,") for x in re.split(r"[\r\n]+", str(text or "")) if x.strip(" ,")]
    if len(parts) < 2:
        parts = [x.strip() for x in str(text or "").replace("\n", ",").split(",") if x.strip()]
    if len(parts) < n:
        return parts + [""] * (n - len(parts))
    # short address: house name (first part), post office and district (the last two parts); street/landmark parts are dropped
    return [parts[0].split(",")[0].strip(), parts[-2], parts[-1]]


def address_lines(r):
    """Address 1/2/3 of a pasted or imported row. Gemini gives address1-3; a single text is split into lines."""
    a1 = str(r.get("address1") or r.get("address") or "").strip()
    a2, a3 = str(r.get("address2") or "").strip(), str(r.get("address3") or "").strip()
    a1, a2, a3 = (split_label(x)[1] if split_label(x)[0] in ("address", "post", "district", "") else x for x in (a1, a2, a3))
    if not a2 and not a3:
        a1, a2, a3 = split_address(a1)
    return a1, a2, a3


PARSE_SCHEMA = {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
    "name": {"type": "STRING"}, "address1": {"type": "STRING"}, "address2": {"type": "STRING"}, "address3": {"type": "STRING"}, "pincode": {"type": "STRING"}, "city": {"type": "STRING"}, "state": {"type": "STRING"}, "mobile": {"type": "STRING"},
    "payment_method": {"type": "STRING", "enum": ["COD", "PREPAID"], "nullable": True}, "amount": {"type": "NUMBER", "nullable": True},
    "product_id": {"type": "INTEGER", "nullable": True}, "qty": {"type": "INTEGER", "nullable": True}},
    "required": ["name", "mobile"]}}


def parse_with_gemini(text, products):
    plist = "\n".join(f"{p['product_id']} = {p['name']}" for p in products)
    prompt = ("Extract one record per customer from the order messages below (they may be copied from WhatsApp; ignore timestamps, "
              "sender names and chat noise; a customer is usually separated by a blank line but may not be).\n"
              "Fields: name (only the customer's own name: never greetings or titles such as Hi, Hello, Hai, Dear, Mam, Madam, Sir, Mr; never the word 'Name'); the address as THREE SHORT lines only: address1 = the house name (or house number / shop or building name) only, no street, area or landmark; address2 = the post office name only; "
              "address3 = the district name only; leave everything else out (state, PIN, name, mobile, payment, street, landmark), use the customer's own words, leave a line empty if it is not written. IMPORTANT: if the name or address is written in Malayalam (or any other Indian script) output it in English letters (translate or transliterate it, e.g. house name, post office and district names as they are spelled in English on India Post), never in Malayalam script; "
              "city (the post office / city / town name only if it is clearly written as such, else empty); state (only if the state name is written, else empty); "
              "pincode (6 digits, as text); mobile (10-digit Indian mobile, digits only, no +91 or 0); "
              "payment_method: COD only if the message says COD / cash on delivery; PREPAID only if it says prepaid / paid / gpay / already paid; otherwise null (do NOT assume); "
              "amount: the COD amount in rupees if stated, else null; "
              "product_id: only if the message clearly names one of the products listed below, else null; qty: quantity if stated, else null.\n"
              "Include ONLY what is actually written in the message. Never guess, infer or invent anything. If a field is not written, use an empty string (or null for numbers/payment_method).\n\nProducts:\n" + plist +
              "\n\nMessages:\n" + text)
    import time
    import urllib.error
    body = {"contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0, "responseMimeType": "application/json", "responseSchema": PARSE_SCHEMA}}
    out, last = None, None
    for model in gemini_models():
        for attempt in range(2):
            try:
                out = gemini_call(f"models/{model}:generateContent", body)
                break
            except urllib.error.HTTPError as e:
                last = e
                if e.code not in (429, 500, 503):
                    break
                time.sleep(1.5)
        if out:
            break
    if not out:
        raise last or RuntimeError("Gemini returned nothing")
    raw = out["candidates"][0]["content"]["parts"][0]["text"]
    return json.loads(raw)


LABEL_RE = re.compile(r"^\W*(name|customer name|address|addr|add|district|dist|dt|post office|post|po|p\.?o|pin ?code|pin|phone|mobile|mob|contact|whatsapp)\s*[:\-\u2013]\s*(.*)$", re.I)
INVISIBLE = re.compile(r"[\u2060\u200b\u200c\u200d\u200e\u200f\ufeff\u00a0]")


def split_label(line):
    """'Post : Meloor' -> ('post', 'Meloor'); a line with no label -> ('', line). Bullets and invisible characters are dropped."""
    line = INVISIBLE.sub(" ", str(line or "")).strip()
    m = LABEL_RE.match(line)
    if not m:
        return "", re.sub(r"^[\W_]+", "", line) if re.match(r"^[•*\-–·]+\s", line) else line
    key = m.group(1).lower().replace(" ", "").replace(".", "")
    key = {"customername": "name", "addr": "address", "add": "address", "dist": "district", "dt": "district", "postoffice": "post", "po": "post",
           "pincode": "pin", "mob": "mobile", "phone": "mobile", "contact": "mobile", "whatsapp": "mobile"}.get(key, key)
    return key, m.group(2).strip(" ,")


def parse_locally(text):
    blocks = [b for b in re.split(r"\n\s*\n", text.replace("\r", "")) if b.strip()]
    res = []
    for b in blocks:
        lines = [re.sub(r"^\[[^\]]*\]\s*[^:]{0,40}:\s*", "", l.strip()) for l in b.split("\n") if l.strip()]
        lines = [l for l in lines if l]
        squash = lambda t: re.sub(r"(?<=\d)[\s-](?=\d)", "", t)
        joined = " ".join(squash(l) for l in lines)
        mob = re.findall(r"(?<!\d)(?:\+?91|0)?([6-9]\d{9})(?!\d)", joined)
        pin = re.findall(r"(?<!\d)(\d{6})(?!\d)", joined)
        amt = re.search(r"(?:cod|rs\.?|₹|amount)\D{0,4}(\d{2,6})", joined, re.I)
        is_cod = bool(re.search(r"\bcod\b|cash on delivery", joined, re.I))
        prepaid = bool(re.search(r"prepaid|paid|gpay|upi", joined, re.I)) and not is_cod
        lab = {}
        for l in lines:
            k, v = split_label(l)
            if k in ("name", "address", "district", "post") and v and k not in lab:
                lab[k] = v
        body = [split_label(l)[1] for l in lines if not (mob and mob[0] in squash(l)) and not re.fullmatch(r"(?i)\s*(cod.*|prepaid.*)", l)
                and not re.fullmatch(r"\D*\d{6}\D*", l) and split_label(l)[0] not in ("pin", "mobile")]
        if lab:      # a labelled message (Name: / Address: / District: / Post: / Pin: / Phone:)
            house = re.split(r"[,\n]", lab.get("address", ""))[0].strip()
            res.append({"name": lab.get("name") or (body[0] if body else ""), "address": house, "address2": lab.get("post", ""),
                        "address3": lab.get("district", ""), "pincode": pin[0] if pin else "",
                        "mobile": mob[0] if mob else "", "payment_method": "PREPAID" if prepaid else ("COD" if is_cod else ""),
                        "amount": float(amt.group(1)) if amt and not prepaid else None, "product_id": None, "qty": None})
            continue
        res.append({"name": body[0] if body else "", "address": "\n".join(body[1:]), "pincode": pin[0] if pin else "",
                    "mobile": mob[0] if mob else "", "payment_method": "PREPAID" if prepaid else ("COD" if is_cod else ""),
                    "amount": float(amt.group(1)) if amt and not prepaid else None, "product_id": None, "qty": None})
    return res


GREETING_RE = re.compile(r"(?i)\b(?:hi+|hello+|hey|hai+|dear|namaskaram|namaste|good\s*(?:morning|afternoon|evening|night)|ma['\u2019]?a?m|madam|maam|mam|sir|sirs|her|his|please|pls)\b")


def clean_name(text):
    """A customer name without greeting or title words that sneak in from chat (Hi, Hello, Mam, Sir, Dear ...) and without a 'Name :' label."""
    t = re.sub(r"(?i)^\W*(?:my\s+)?(?:customer\s+)?name\s*(?:is)?\s*[:\-\u2013]?\s*", "", str(text or "").strip())
    t = re.sub(r"[\u200b-\u200f\u202a-\u202e\ufeff]", "", t)
    t = GREETING_RE.sub(" ", t)
    t = re.sub(r"\s+", " ", t).strip(" ,.:;-\u2013\n\t")
    return t


INDIC_RE = re.compile(r"[\u0900-\u0DFF]")   # Devanagari ... Sinhala: Malayalam, Tamil, Hindi etc.


def normalize_rows(db, parsed, products):
    """Clean parsed/imported order rows and add warning flags. Used by Paste orders and CSV/Excel import."""
    by_name = {re.sub(r"\s+", " ", p["name"]).strip().lower(): p["product_id"] for p in products}
    by_code = {str(r["product_code"]).lower(): r["product_id"] for r in rows(db, "SELECT product_id, product_code FROM product")}
    services = {re.sub(r"[^a-z]", "", r["name"].lower()): r["service_id"] for r in rows(db, "SELECT service_id, name FROM carrier_service")}
    services.update({"bp": 1, "businessparcel": 1, "sp": 2, "speedpost": 2, "speedparcel": 2})
    out = []
    valid_products = {p["product_id"] for p in products}
    for r in parsed:
        addr1, addr2, addr3 = address_lines(r)
        mobile = re.sub(r"\D", "", str(r.get("mobile") or ""))[-10:]
        alt = re.sub(r"\D", "", str(r.get("alt_mobile") or ""))[-10:]
        pin = re.sub(r"\D", "", str(r.get("pincode") or ""))[:6]
        pay_text = str(r.get("payment_method") or "").upper().replace(" ", "")
        pay = "PREPAID" if pay_text.startswith("PRE") else "COD" if pay_text.startswith("COD") else ""
        amt = r.get("amount")
        amt = to_num(amt, None) if amt not in (None, "") else None
        pid = r.get("product_id") if r.get("product_id") in valid_products else None
        flags = []
        text = str(r.get("product") or "").strip()
        if text and pid is None:
            key = re.sub(r"\s+", " ", text).lower()
            pid = by_name.get(key) or by_code.get(key)
            if pid is None:
                flags.append("unknown product '" + text[:30] + "'")
        svc_text = re.sub(r"[^a-z]", "", str(r.get("service") or "").lower())
        service_id = services.get(svc_text) if svc_text else None
        r = dict(r, name=clean_name(r.get("name")))
        if not r["name"]:
            flags.append("name missing")
        if INDIC_RE.search(" ".join(str(x or "") for x in (r["name"], addr1, addr2, addr3, r.get("city")))):
            flags.append("not in English: translate the name / address")
        if not pay:
            flags.append("payment not stated")
        if pid is None and not text:
            flags.append("product not stated")
        if not (int(to_num(r.get("qty"), 0)) or 0):
            flags.append("qty not stated")
        if not re.fullmatch(r"[6-9]\d{9}", mobile):
            flags.append("mobile invalid")
        if len(pin) != 6:
            flags.append("PIN missing")
        existing = one(db, "SELECT customer_id, name FROM customer WHERE mobile=?", (mobile,)) if mobile else None
        recent = one(db, """SELECT o.order_code FROM sales_order o JOIN customer c ON c.customer_id=o.customer_id
                            WHERE c.mobile=? AND o.status IN ('new','in_dispatch','label_printed','packed','dispatched') ORDER BY o.ordered_at DESC LIMIT 1""", (mobile,)) if mobile else None
        if recent:
            flags.append("open order " + recent["order_code"])
        out.append({"name": str(r.get("name") or "").strip(), "address": addr1, "address2": addr2,
                    "address3": addr3, "pincode": pin, "mobile": mobile,
                    "alt_mobile": alt, "city": str(r.get("city") or "").strip(), "state": str(r.get("state") or "").strip(),
                    "notes": str(r.get("notes") or "").strip(), "service_id": service_id,
                    "payment_method": pay, "amount": amt, "product_id": pid, "qty": int(to_num(r.get("qty"), 0)) or None,
                    "flags": flags, "existing_customer": bool(existing)})
    return out


@route("POST", "/api/orders/check")
def orders_check(db, params, q, body):
    need(body, "rows")
    if len(body["rows"]) > 1000:
        raise ApiError("import at most 1000 rows at a time")
    products = rows(db, "SELECT product_id, name FROM product WHERE is_active=1")
    return {"rows": normalize_rows(db, body["rows"], products)}


@route("POST", "/api/parse-orders")
def parse_orders(db, params, q, body):
    need(body, "text")
    text = body["text"][:20000]
    products = rows(db, "SELECT product_id, name FROM product WHERE is_active=1")
    engine, note = "local", None
    parsed = None
    if GEMINI["key"]:
        try:
            parsed = parse_with_gemini(text, products)
            engine = "gemini"
        except Exception as e:
            note = "Gemini failed (" + str(e)[:120] + "); used the basic parser instead"
            sys.stderr.write("GEMINI ERROR %r\n" % (e,))
    else:
        note = "No Gemini key set; used the basic parser. Add gemini_api_key to data/config.json for smarter parsing."
    if parsed is None:
        parsed = parse_locally(text)
    out = normalize_rows(db, parsed, products)
    return {"engine": engine, "note": note, "rows": out}


@route("POST", "/api/orders/bulk")
def orders_bulk(db, params, q, body):
    items = body.get("orders") or []
    if not items:
        raise ApiError("no orders to save")
    if len(items) > 300:
        raise ApiError("save at most 300 orders at a time")
    created = []
    for i, o in enumerate(items, start=1):
        try:
            if o.get("payment_method") not in ("COD", "PREPAID"):
                raise ApiError("payment type (COD / PREPAID) is required")
            for it in o.get("items") or []:
                if not it.get("product_id") or not int(to_num(it.get("qty"), 0)):
                    raise ApiError("product and qty are required")
            created.append(order_create(db, {}, {}, o))
        except ApiError as e:
            raise ApiError(f"row {i}: {e}")
    return {"created": created}


# ====================== Bulk import: customers, products, purchases ======================
def _valid_mobile(m):
    return bool(re.fullmatch(r"[6-9]\d{9}", m))


def _num_or_none(v):
    if v in (None, ""):
        return None
    try:
        return float(str(v).replace(",", "").replace("₹", "").strip())
    except ValueError:
        return float("nan")


def _bad(x):
    return x is not None and (x != x or x < 0)


def norm_customers(db, rows_in):
    out, seen = [], set()
    for r in rows_in:
        name = str(r.get("name") or "").strip()
        mobile = re.sub(r"\D", "", str(r.get("mobile") or ""))[-10:]
        alt = re.sub(r"\D", "", str(r.get("alt_mobile") or ""))[-10:]
        pin = re.sub(r"\D", "", str(r.get("pincode") or ""))[:6]
        errors, notes = [], []
        if not name:
            errors.append("name missing")
        if not _valid_mobile(mobile):
            errors.append("mobile invalid")
        elif mobile in seen:
            errors.append("duplicate mobile in file")
        seen.add(mobile)
        if pin and len(pin) != 6:
            errors.append("PIN must be 6 digits")
        existing = one(db, "SELECT customer_code FROM customer WHERE mobile=?", (mobile,)) if mobile else None
        if existing:
            notes.append("already exists (" + existing["customer_code"] + ") - will be skipped")
        out.append({"name": name, "mobile": mobile, "alt_mobile": alt, "address": str(r.get("address") or "").strip(),
                    "address2": str(r.get("address2") or "").strip(), "address3": str(r.get("address3") or "").strip(),
                    "city": str(r.get("city") or "").strip(), "state": str(r.get("state") or "").strip(), "pincode": pin,
                    "errors": errors, "notes": notes, "action": "skip" if existing else "create"})
    return out


@route("POST", "/api/customers/check")
def customers_check(db, params, q, body):
    need(body, "rows")
    return {"rows": norm_customers(db, body["rows"][:2000])}


@route("POST", "/api/customers/bulk")
def customers_bulk(db, params, q, body):
    items = norm_customers(db, body.get("rows") or [])
    created = skipped = 0
    for i, r in enumerate(items, start=1):
        if r["errors"]:
            raise ApiError(f"row {i}: " + ", ".join(r["errors"]))
        if r["action"] == "skip":
            skipped += 1
            continue
        make_customer(db, r["name"], r["mobile"], r["alt_mobile"],
                      {"line1": r["address"], "line2": r["address2"] or None, "line3": r["address3"] or None,
                       "city": r["city"], "state": r["state"], "pincode": r["pincode"]})
        created += 1
    return {"created": created, "skipped": skipped}


def norm_products(db, rows_in):
    existing = {re.sub(r"\s+", " ", r["name"]).strip().lower(): r for r in rows(db, "SELECT product_id, product_code, name FROM product")}
    out, seen = [], set()
    for r in rows_in:
        name = re.sub(r"\s+", " ", str(r.get("name") or "")).strip()
        errors, notes = [], []
        nums = {k: _num_or_none(r.get(k)) for k in ("standard_cost", "selling_price", "mrp", "opening_qty", "low_stock_limit", "weight_g")}
        if not name:
            errors.append("name missing")
        elif name.lower() in seen:
            errors.append("duplicate product name in file")
        seen.add(name.lower())
        for k, v in nums.items():
            if _bad(v):
                errors.append(k.replace("_", " ") + " invalid")
        ex = existing.get(name.lower())
        if ex:
            notes.append("exists (" + ex["product_code"] + ") - prices will be updated")
        elif nums["selling_price"] is None:
            notes.append("selling price empty - will be 0")
        out.append({"name": name, **nums, "errors": errors, "notes": notes, "action": "update" if ex else "create",
                    "product_id": ex["product_id"] if ex else None})
    return out


@route("POST", "/api/products/check")
def products_check(db, params, q, body):
    need(body, "rows")
    return {"rows": norm_products(db, body["rows"][:500])}


@route("POST", "/api/products/bulk")
def products_bulk(db, params, q, body):
    items = norm_products(db, body.get("rows") or [])
    created = updated = 0
    for i, r in enumerate(items, start=1):
        if r["errors"]:
            raise ApiError(f"row {i}: " + ", ".join(r["errors"]))
        if r["action"] == "update":
            sets = {k: r[k] for k in ("standard_cost", "selling_price", "mrp", "low_stock_limit") if r[k] is not None}
            if sets:
                db.execute(f"UPDATE product SET {', '.join(k + '=?' for k in sets)} WHERE product_id=?", (*sets.values(), r["product_id"]))
            if r["weight_g"] is not None:
                _set_weight(db, r["product_id"], r["weight_g"])
            updated += 1
        else:
            product_create(db, {}, {}, {"name": r["name"], "standard_cost": r["standard_cost"] or 0, "selling_price": r["selling_price"] or 0,
                                       "mrp": r["mrp"] or 0, "low_stock_limit": int(r["low_stock_limit"] or 10), "opening_qty": r["opening_qty"] or 0,
                                       "weight_g": r["weight_g"]})
            created += 1
    return {"created": created, "updated": updated}


def parse_date_any(v):
    v = str(v or "").strip()
    if not v:
        return None
    if re.fullmatch(r"\d{5}(\.\d+)?", v) and 30000 < float(v) < 80000:  # Excel serial date
        from datetime import timedelta
        return (datetime(1899, 12, 30) + timedelta(days=int(float(v)))).strftime("%Y-%m-%d")
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d-%b-%Y", "%d %b %Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(v, fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return None


def norm_purchases(db, rows_in):
    plist = rows(db, "SELECT product_id, product_code, name FROM product")
    by_name = {re.sub(r"\s+", " ", p["name"]).strip().lower(): p["product_id"] for p in plist}
    by_code = {str(p["product_code"]).lower(): p["product_id"] for p in plist}
    vendors = {v["name"].lower() for v in rows(db, "SELECT name FROM vendor")}
    out = []
    for r in rows_in:
        errors, notes = [], []
        day = parse_date_any(r.get("date"))
        if not day:
            errors.append("date invalid (use YYYY-MM-DD or DD/MM/YYYY)")
        text = re.sub(r"\s+", " ", str(r.get("product") or "")).strip()
        pid = by_name.get(text.lower()) or by_code.get(text.lower())
        if not text:
            errors.append("product missing")
        elif pid is None:
            errors.append("unknown product '" + text[:30] + "'")
        qty = _num_or_none(r.get("qty"))
        unit = _num_or_none(r.get("unit_cost"))
        total = _num_or_none(r.get("total"))
        if qty is None or qty != qty or qty <= 0 or qty != int(qty):
            errors.append("qty must be a whole number above 0")
        if unit is None or _bad(unit):
            if total is not None and not _bad(total) and qty and qty == qty and qty > 0:
                unit = round(total / qty, 4)
            else:
                errors.append("unit cost missing")
        if _bad(total):
            errors.append("total invalid")
        vendor = re.sub(r"\s+", " ", str(r.get("vendor") or "")).strip()
        if vendor and vendor.lower() not in vendors:
            notes.append("new vendor '" + vendor + "' will be created")
        calc = (qty or 0) * (unit or 0)
        if total is None and not errors:
            total = calc
        elif total is not None and not errors and abs(total - calc) > 1:
            notes.append(f"paid {total:g} differs from qty x unit cost {calc:g} (kept as paid)")
        out.append({"date": day or str(r.get("date") or ""), "vendor": vendor, "product": text, "product_id": pid,
                    "qty": int(qty) if qty and qty == qty else None, "unit_cost": unit, "total": total,
                    "batch": str(r.get("batch") or "").strip(), "errors": errors, "notes": notes})
    return out


@route("POST", "/api/purchases/check")
def purchases_check(db, params, q, body):
    need(body, "rows")
    return {"rows": norm_purchases(db, body["rows"][:1000])}


@route("POST", "/api/purchases/bulk")
def purchases_bulk(db, params, q, body):
    items = norm_purchases(db, body.get("rows") or [])
    groups = {}
    for i, r in enumerate(items, start=1):
        if r["errors"]:
            raise ApiError(f"row {i}: " + ", ".join(r["errors"]))
        groups.setdefault((r["date"], r["vendor"].lower(), r["batch"]), []).append(r)
    made = []
    for (day, _v, batch), lines in groups.items():
        made.append(purchase_create(db, {}, {}, {
            "vendor_name": lines[0]["vendor"], "purchased_on": day, "vendor_batch_label": batch,
            "items": [{"product_id": l["product_id"], "qty": l["qty"], "unit_cost": l["unit_cost"], "line_total": l["total"]} for l in lines]}))
    return {"created": made, "rows": len(items)}


# ====================== Settings ======================
@route("GET", "/api/company")
def company_get(db, params, q, body):
    return one(db, "SELECT * FROM company_profile WHERE id=1")


@route("PUT", "/api/company")
def company_put(db, params, q, body):
    fields = {k: body[k] for k in ("name", "address_line1", "address_line2", "address_line3", "city", "state", "pincode", "mobile", "postal_customer_id") if k in body}
    if fields:
        db.execute(f"UPDATE company_profile SET {', '.join(k + '=?' for k in fields)} WHERE id=1", tuple(fields.values()))
    return one(db, "SELECT * FROM company_profile WHERE id=1")


@route("GET", "/api/payment-methods")
def payment_methods(db, params, q, body):
    return rows(db, "SELECT * FROM payment_method")


# ====================== HTTP plumbing ======================
class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def send_json(self, status, payload, headers=None):
        data = json.dumps(payload, default=str).encode("utf-8")
        self.send_response(status)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def handle_api(self, method):
        parsed = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        body = {}
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except json.JSONDecodeError:
                return self.send_json(400, {"error": "invalid JSON"})
        for m, pattern, fn in ROUTES:
            match = pattern.match(parsed.path)
            if m == method and match:
                lock = STORE.lock if STORE is not None else threading.RLock()
                lock.acquire()
                db = connect()
                synced = True
                try:
                    result = fn(db, match.groupdict(), query, body)
                    db.commit()
                    if STORE is not None and method != "GET":
                        synced = STORE.sync()
                except ApiError as e:
                    db.rollback()
                    return self.send_json(e.status, {"error": str(e)})
                except sqlite3.IntegrityError as e:
                    db.rollback()
                    return self.send_json(400, {"error": "data rule violated: " + str(e)})
                except Exception as e:  # unexpected
                    db.rollback()
                    sys.stderr.write("ERROR %r\n" % (e,))
                    return self.send_json(500, {"error": "server error: " + str(e)})
                finally:
                    db.close()
                    lock.release()
                if isinstance(result, Raw):
                    self.send_response(200)
                    self.send_header("Content-Type", result.content_type)
                    if result.filename:
                        self.send_header("Content-Disposition", f'attachment; filename="{result.filename}"')
                    self.send_header("Content-Length", str(len(result.body)))
                    self.end_headers()
                    self.wfile.write(result.body)
                    return
                return self.send_json(200, result, {"X-Sheet-Sync": "ok" if synced else "pending"})
        self.send_json(404, {"error": "not found"})

    def serve_static(self):
        path = urlparse(self.path).path
        if path in ("", "/"):
            path = "/index.html"
        elif path == "/favicon.ico":
            path = "/favicon-48.png"
        full = os.path.normpath(os.path.join(STATIC, path.lstrip("/")))
        if not full.startswith(STATIC) or not os.path.isfile(full):
            self.send_response(404)
            self.end_headers()
            return
        with open(full, "rb") as fh:
            data = fh.read()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(full)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def guard(self):
        """Optional password (APP_PASSWORD) and, on serverless, loading the sheet. Returns False after answering."""
        if APP_PASSWORD:
            given = ""
            auth = self.headers.get("Authorization") or ""
            if auth.startswith("Basic "):
                try:
                    given = base64.b64decode(auth[6:]).decode("utf-8").partition(":")[2]
                except Exception:
                    given = ""
            if not hmac.compare_digest(given.encode(), APP_PASSWORD.encode()):
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="BUYTOPIA ERP"')
                self.send_header("Content-Length", "0")
                self.end_headers()
                return False
        if SERVERLESS or IDLE_RELOAD:
            try:
                ensure_ready()
            except Exception as e:
                sys.stderr.write("LOAD ERROR %r\n" % (e,))
                self.send_json(503, {"error": "could not load the Google Sheet: " + str(e)})
                return False
        return True

    def do_GET(self):
        if self.guard():
            self.handle_api("GET") if self.path.startswith("/api/") else self.serve_static()

    def do_POST(self):
        if self.guard():
            self.handle_api("POST")

    def do_PUT(self):
        if self.guard():
            self.handle_api("PUT")

    def do_PATCH(self):
        if self.guard():
            self.handle_api("PATCH")


@route("GET", "/api/sync-status")
def sync_status(db, params, q, body):
    if STORE is None:
        return {"mode": "file", "pending": False}
    return {"mode": "sheet", "pending": STORE.pending, "error": STORE.last_error}


@route("POST", "/api/reload")
def reload_from_sheet(db, params, q, body):
    """Re-read the whole Google Sheet into memory, so edits made directly in the sheet (or by the other copy of the app) show up."""
    if STORE is None:
        raise ApiError("This copy of the app has no Google Sheet to reload from.")
    if STORE.pending and not STORE.sync():
        raise ApiError("Your latest changes could not be saved to the Google Sheet yet, so nothing was reloaded (that would lose them). Try again in a moment.")
    with _READY:
        init_store()
    return {"ok": True}


@route("POST", "/api/sync-retry")
def sync_retry(db, params, q, body):
    return {"ok": STORE.sync() if STORE is not None else True}


SERVERLESS = bool(os.environ.get("VERCEL"))      # on Vercel the process is short-lived and loads the sheet on its first request
APP_PASSWORD = os.environ.get("APP_PASSWORD") or ""
IDLE_RELOAD = int(os.environ.get("ERP_IDLE_RELOAD", "300" if SERVERLESS else "0"))   # reload from the sheet after this many idle seconds (0 = never)
_READY = threading.Lock()
_LAST_USED = 0.0


def init_store():
    """Open the database: the Google Sheet when configured (data/config.json or GATEWAY_URL + GATEWAY_TOKEN env), else the local SQLite file."""
    global STORE, _LAST_USED
    cfg = {}
    if os.path.exists(CONFIG_PATH) and not os.environ.get("ERP_DB"):
        with open(CONFIG_PATH, encoding="utf-8") as fh:
            cfg = json.load(fh)
    url = os.environ.get("GATEWAY_URL") or cfg.get("gateway_url")
    token = os.environ.get("GATEWAY_TOKEN") or cfg.get("token")
    if url and token and not os.environ.get("ERP_DB"):
        GEMINI["key"] = os.environ.get("GEMINI_API_KEY") or cfg.get("gemini_api_key") or GEMINI["key"]
        GEMINI["model"] = os.environ.get("GEMINI_MODEL") or cfg.get("gemini_model")
        cache = None if SERVERLESS else os.path.join(ROOT, "data", "cache.db")
        store = SheetStore(url, token, SCHEMA_PATH, cache)
        print("Loading database from the Google Sheet ...", file=sys.stderr)
        store.load()
        print("Loaded.", file=sys.stderr)
        STORE = store
        _LAST_USED = time.time()
    elif not os.path.exists(DB_PATH):
        raise RuntimeError(f"Database not found at {DB_PATH}. Create data/config.json for the Google Sheet, or run scripts/import_sheet.py")


def ensure_ready():
    """Serverless: load the sheet on the first request, and again after a long idle gap so another copy's changes are not missed."""
    global _LAST_USED
    with _READY:
        if STORE is None and (SERVERLESS or not os.path.exists(DB_PATH)):
            init_store()
        elif STORE is not None and IDLE_RELOAD and time.time() - _LAST_USED > IDLE_RELOAD and not STORE.pending:
            init_store()
        _LAST_USED = time.time()


def main():
    try:
        init_store()
    except RuntimeError as e:
        sys.exit(str(e))
    port = int(os.environ.get("PORT", "8000"))
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"BUYTOPIA ERP running at http://127.0.0.1:{port}  (database: {'Google Sheet' if STORE else DB_PATH})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
