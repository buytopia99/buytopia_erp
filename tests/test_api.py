#!/usr/bin/env python3
"""End-to-end API test. Run against a SCRATCH server only (it writes data):

    cp data/erp.db /tmp/scratch.db
    ERP_DB=/tmp/scratch.db PORT=8780 python3 app/server.py &
    python3 tests/test_api.py http://127.0.0.1:8780
"""
import json
import sys
import urllib.error
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8780"
passed, failed = 0, []


def call(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + "/api/" + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read()
            try:
                return r.status, json.loads(raw)
            except ValueError:
                return r.status, raw.decode()
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def check(name, cond, detail=""):
    global passed
    if cond:
        passed += 1
    else:
        failed.append(f"{name} {detail}")
        print("FAIL:", name, detail)


def stock(pid):
    return next(p["stock"] for p in call("GET", "products")[1] if p["product_id"] == pid)


def balance():
    return call("GET", "accounts")[1][0]["balance"]


# ---------- read endpoints ----------
for path in ["dashboard", "products", "orders?limit=5", "customers", "purchases", "batches", "shipments?limit=5", "categories", "accounts",
             "loans", "returns", "scans", "services", "company", "vendors", "transactions?limit=5", "reports/daily", "reports/monthly",
             "reports/cashflow", "reports/stock-value", "reports/pending", "sync-status", "payment-methods"]:
    s, d = call("GET", path)
    check("GET " + path, s == 200, str(d)[:100])

# ---------- order lifecycle ----------
s0, bal0 = stock(5), balance()
s, o = call("POST", "orders", {"customer_name": "Test Buyer", "mobile": "09123456780", "payment_method": "COD", "service_id": 2,
                               "address": {"line1": "1 Road", "city": "Town", "state": "KERALA", "pincode": "679322"},
                               "items": [{"product_id": 5, "qty": 2, "amount": 480}]})
check("create order", s == 200 and o.get("order_code", "").startswith("ORD-"), str(o))
oid = o["order_id"]
check("stock reduced by 2", stock(5) == s0 - 2, f"{stock(5)} vs {s0 - 2}")
s, d = call("GET", f"orders/{oid}")
check("order detail", d["lines"][0]["amount"] == 480 and d["lines"][0]["cost"] == 209.0 and d["status"] == "new", str(d)[:200])
s, o2 = call("POST", "orders", {"customer_name": "Test Buyer", "mobile": "9123456780", "payment_method": "PREPAID", "items": [{"product_id": 5, "qty": 1}]})
s, cs = call("GET", "customers?q=9123456780")
check("same mobile reuses customer (0-prefix normalised)", len(cs) == 1 and cs[0]["orders"] == 2, str(cs))
check("order needs items", call("POST", "orders", {"customer_name": "x", "mobile": "9000000000", "payment_method": "COD", "items": []})[0] == 400)
check("order needs mobile", call("POST", "orders", {"customer_name": "x", "payment_method": "COD", "items": [{"product_id": 5, "qty": 1}]})[0] == 400)
check("bad payment rejected", call("POST", "orders", {"customer_name": "x", "mobile": "9000000000", "payment_method": "CASH", "items": [{"product_id": 5, "qty": 1}]})[0] == 400)
check("status change", call("PATCH", f"orders/{oid}", {"status": "packed"})[0] == 200)
check("invalid status rejected", call("PATCH", f"orders/{oid}", {"status": "lost"})[0] == 400)
s, d = call("POST", f"orders/{oid}/return", {"product_id": 5, "qty": 1, "return_amount": 240, "return_cost": 40})
check("return recorded", s == 200)
check("return adds stock back", stock(5) == s0 - 2 + 1 - 1 + 0 or stock(5) == s0 - 3 + 1, f"{stock(5)}")
check("order marked returned", call("GET", f"orders/{oid}")[1]["status"] == "returned")
before = stock(5)
check("cancel", call("PATCH", f"orders/{o2['order_id']}", {"status": "cancelled"})[0] == 200)
check("cancel restores stock", stock(5) == before + 1, f"{stock(5)} vs {before + 1}")

# ---------- filters ----------
for q, label in [("orders?payment=PREPAID", "payment"), ("orders?status=returned", "status"), ("orders?product_id=5&from=2026-12-01", "product+date"),
                 ("orders?min_amount=400&max_amount=500", "amount"), ("orders?has_tracking=0", "tracking"), ("orders?q=Test%20Buyer", "search"),
                 ("customers?min_orders=2", "cust orders"), ("customers?city=Town", "cust city"), ("returns?linked=1", "returns linked"),
                 ("purchases?vendor_id=1", "purchase vendor"), ("shipments?status=Delivered&service_id=2", "ship"),
                 ("transactions?direction=in&status=pending", "txn")]:
    s, d = call("GET", q)
    check("filter " + label, s == 200 and isinstance(d, list), str(d)[:100])
s, d = call("GET", "orders?payment=PREPAID")
check("payment filter correct", all(r["payment_method"] == "PREPAID" for r in d) and len(d) > 50)
s, d = call("GET", "orders?min_amount=400&max_amount=500")
check("amount filter correct", all(400 <= r["amount"] <= 500 for r in d))

# ---------- purchase, stock, ledger ----------
b1, s1 = balance(), stock(1)
s, p = call("POST", "purchases", {"vendor_name": "owlstone", "items": [{"product_id": 1, "qty": 10, "unit_cost": 900}]})
check("purchase", s == 200 and p["total"] == 9000, str(p))
check("purchase adds stock", stock(1) == s1 + 10)
check("purchase pays from account", abs(balance() - (b1 - 9000)) < 0.01)
check("vendor reused (case-insensitive)", len([v for v in call("GET", "vendors")[1] if v["name"].lower() == "owlstone"]) == 1)

# ---------- ledger ----------
b2 = balance()
check("txn out", call("POST", "transactions", {"direction": "out", "amount": 100, "description": "t"})[0] == 200 and abs(balance() - (b2 - 100)) < 0.01)
s, t = call("POST", "transactions", {"direction": "in", "amount": 50, "status": "pending"})
check("pending txn does not change balance", abs(balance() - (b2 - 100)) < 0.01)
call("PATCH", f"transactions/{t['txn_id']}", {"status": "done"})
check("mark done changes balance", abs(balance() - (b2 - 50)) < 0.01)
check("negative amount rejected", call("POST", "transactions", {"direction": "out", "amount": -5})[0] == 400)
check("bad direction rejected", call("POST", "transactions", {"direction": "sideways", "amount": 5})[0] == 400)

# ---------- loans ----------
b3 = balance()
s, l = call("POST", "loans", {"party_name": "QA Friend", "direction": "borrowed", "amount": 1000})
check("loan created", s == 200 and abs(balance() - (b3 + 1000)) < 0.01)
call("POST", f"loans/{l['loan_id']}/repay", {"amount": 400})
ln = next(x for x in call("GET", "loans")[1] if x["loan_id"] == l["loan_id"])
check("loan partial repay", ln["disbursed"] == 1000 and ln["repaid"] == 400 and ln["status"] == "open", str(ln))
call("POST", f"loans/{l['loan_id']}/repay", {"amount": 600})
ln = next(x for x in call("GET", "loans")[1] if x["loan_id"] == l["loan_id"])
check("loan closes at zero", ln["status"] == "closed")
check("loan balance back", abs(balance() - b3) < 0.01)
s, l2 = call("POST", "loans", {"party_name": "QA Friend", "direction": "borrowed", "amount": 50})
check("second loan to same party reuses loan", l2["loan_id"] == l["loan_id"])
check("loan entries (1000 in, 400+600 repaid, 50 more)", len(call("GET", f"loans/{l['loan_id']}/entries")[1]) == 4)

# ---------- batches, scans, tracking ----------
s, b = call("POST", "batches", {"name": "QA batch", "activate": True})
check("batch active", s == 200 and b["is_active"] == 1)
check("only one active batch", len([x for x in call("GET", "batches")[1] if x["is_active"]]) == 1)
s, o3 = call("POST", "orders", {"customer_name": "Scan Test", "mobile": "9222222222", "payment_method": "COD", "service_id": 1, "items": [{"product_id": 3, "qty": 1}]})
check("order joins active batch", call("GET", f"orders/{o3['order_id']}")[1]["batch"] == "QA batch")
check("scan ok", call("POST", "scan", {"barcode": "el111222333in", "order_code": o3["order_code"]})[0] == 200)
check("scan duplicate rejected", call("POST", "scan", {"barcode": "EL111222333IN"})[0] == 400)
check("scan too short rejected", call("POST", "scan", {"barcode": "AB1"})[0] == 400)
check("scan unknown order rejected", call("POST", "scan", {"barcode": "EL999888777IN", "order_code": "NOPE"})[0] == 404)
s, d = call("GET", "export/courier?batch_id=" + str(b["batch_id"]))
check("courier export", s == 200 and isinstance(d, str) and "EL111222333IN" in d)
check("scan marks dispatched", call("GET", f"orders/{o3['order_id']}")[1]["status"] == "dispatched")
csv = "Article Number,Status,Last Event\nEL111222333IN,Delivered,Item Delivered at Test SO on 20/12/2026 10:00:00\n"
s, r = call("POST", "tracking/import", {"csv": csv})
check("tracking import", s == 200 and r["processed"] == 1 and r["new_events"] == 1, str(r))
check("delivered updates order", call("GET", f"orders/{o3['order_id']}")[1]["status"] == "delivered")
check("tracking import bad csv", call("POST", "tracking/import", {"csv": "a,b\n1,2"})[0] == 400)

# ---------- bulk / paste / import ----------
s, r = call("POST", "orders/bulk", {"orders": [
    {"customer_name": "B1", "mobile": "9333333331", "payment_method": "COD", "items": [{"product_id": 7, "qty": 1}]},
    {"customer_name": "B2", "mobile": "9333333332", "payment_method": "COD", "items": [{"product_id": 7, "qty": 1}]}]})
check("bulk orders", s == 200 and len(r["created"]) == 2)
n0 = len(call("GET", "customers?q=9333333339")[1])
s, r = call("POST", "orders/bulk", {"orders": [
    {"customer_name": "OK", "mobile": "9333333339", "payment_method": "COD", "items": [{"product_id": 7, "qty": 1}]},
    {"customer_name": "NoMobile", "payment_method": "COD", "items": [{"product_id": 7, "qty": 1}]}]})
check("bulk is all-or-nothing", s == 400 and len(call("GET", "customers?q=9333333339")[1]) == n0)
s, r = call("POST", "orders/check", {"rows": [{"name": "Imp", "mobile": "98 95 123 456", "pincode": "679322", "product": "grains container", "qty": "2",
                                               "payment_method": "prepaid", "service": "Speed Post"},
                                              {"name": "", "mobile": "123", "product": "Nonexistent"}]})
check("orders check", s == 200 and r["rows"][0]["mobile"] == "9895123456" and r["rows"][0]["product_id"] == 1 and r["rows"][0]["service_id"] == 2
      and r["rows"][0]["payment_method"] == "PREPAID" and len(r["rows"][1]["flags"]) >= 3, str(r)[:300])
s, r = call("POST", "parse-orders", {"text": "Asha Nair\nVilla 3, Test Nagar\n679322\n9444455555\nCOD 399"})
check("parse-orders", s == 200 and r["rows"][0]["mobile"] == "9444455555" and r["rows"][0]["pincode"] == "679322", str(r)[:300])
s, r = call("POST", "customers/bulk", {"rows": [{"name": "Imp C", "mobile": "9555555551", "pincode": "679322"}, {"name": "Imp D", "mobile": "9555555551"}]})
check("customer bulk rejects duplicate in file", s == 400)
s, r = call("POST", "customers/bulk", {"rows": [{"name": "Imp C", "mobile": "9555555551", "pincode": "679322"}]})
check("customer bulk", s == 200 and r["created"] == 1)
s, r = call("POST", "customers/bulk", {"rows": [{"name": "Imp C", "mobile": "9555555551"}]})
check("customer bulk skips existing", s == 200 and r["skipped"] == 1 and r["created"] == 0)
s, r = call("POST", "products/bulk", {"rows": [{"name": "QA Product", "standard_cost": "10", "selling_price": "20", "opening_qty": "5"}]})
check("product bulk create", s == 200 and r["created"] == 1)
check("opening stock applied", any(p["name"] == "QA Product" and p["stock"] == 5 for p in call("GET", "products")[1]))
s, r = call("POST", "purchases/bulk", {"rows": [
    {"date": "2026-12-20", "vendor": "QA Vendor", "product": "QA Product", "qty": "5", "unit_cost": "9", "batch": "x"},
    {"date": "20/12/2026", "vendor": "QA Vendor", "product": "grains container", "qty": "1", "total": "900", "batch": "x"}]})
check("purchase bulk groups lines", s == 200 and len(r["created"]) == 1 and r["rows"] == 2, str(r))
check("purchase bulk bad date", call("POST", "purchases/bulk", {"rows": [{"date": "nope", "product": "QA Product", "qty": "1", "unit_cost": "1"}]})[0] == 400)

# ---------- delete order ----------
sd = stock(5)
s, od = call("POST", "orders", {"customer_name": "Del Test", "mobile": "9888888881", "payment_method": "COD", "items": [{"product_id": 5, "qty": 2}]})
call("POST", "scan", {"barcode": "EL777000111IN", "order_code": od["order_code"]})
call("POST", f"orders/{od['order_id']}/return", {"product_id": 5, "qty": 1, "return_amount": 100, "return_cost": 0})
check("delete needs matching code", call("POST", f"orders/{od['order_id']}/delete", {"confirm": "nope"})[0] == 400)
check("delete order", call("POST", f"orders/{od['order_id']}/delete", {"confirm": od["order_code"]})[0] == 200)
check("delete restores stock", stock(5) == sd, f"{stock(5)} vs {sd}")
check("deleted order gone", call("GET", f"orders/{od['order_id']}")[0] == 404)
check("barcode reusable after delete", call("POST", "scan", {"barcode": "EL777000111IN"})[0] == 200)

# ---------- labels and one tracking ID per order ----------
s, od = call("POST", "orders", {"customer_name": "Label T", "mobile": "9888888882", "payment_method": "PREPAID", "service_id": 2,
                                "address": {"line1": "Some House, Place", "city": "Place", "pincode": "679322"}, "items": [{"product_id": 5, "qty": 2, "amount": 500}]})
s, lb = call("GET", f"labels?order_ids={od['order_id']}")
check("labels endpoint", s == 200 and lb["orders"][0]["order_code"] == od["order_code"] and lb["orders"][0]["lines"][0]["amount"] == 500
      and lb["company"]["postal_customer_id"], str(lb)[:200])
check("first tracking ok", call("POST", "scan", {"barcode": "EL999000111IN", "order_code": od["order_code"]})[0] == 200)
check("second tracking on same order rejected", call("POST", "scan", {"barcode": "EL999000222IN", "order_code": od["order_code"]})[0] == 400)
check("scanned order drops out of unscanned labels", all(o["order_id"] != od["order_id"] for o in call("GET", "labels?unscanned=1")[1]["orders"]))

# ---------- dispatch queue and bulk actions ----------
sq0 = stock(5)
ids = []
for i in range(3):
    s, ob = call("POST", "orders", {"customer_name": f"Q{i}", "mobile": f"98000000{i}1", "payment_method": "COD", "items": [{"product_id": 5, "qty": 1}]})
    ids.append(ob["order_id"])
check("stock after 3 orders", stock(5) == sq0 - 3)
s, r = call("POST", "orders/bulk-status", {"order_ids": ids, "status": "in_dispatch"})
check("add to dispatch", s == 200 and r["moved"] == 3 and r["skipped"] == 0, str(r))
s, r = call("POST", "orders/bulk-status", {"order_ids": ids, "status": "in_dispatch"})
check("adding again is skipped", r["moved"] == 0 and r["skipped"] == 3, str(r))
s, d = call("GET", "orders?statuses=in_dispatch,label_printed")
check("queue filter lists them", {o["order_id"] for o in d} >= set(ids) and all(o["status"] in ("in_dispatch", "label_printed") for o in d) and "qty" in d[0])
s, r = call("POST", "orders/bulk-status", {"order_ids": ids[:2], "status": "label_printed"})
check("mark label printed", r["moved"] == 2)
check("new order cannot be marked printed", call("POST", "orders/bulk-status", {"order_ids": [o2["order_id"]], "status": "label_printed"})[1]["skipped"] == 1)
check("bad bulk status rejected", call("POST", "orders/bulk-status", {"order_ids": ids, "status": "delivered"})[0] == 400)
check("remove from dispatch", call("POST", "orders/bulk-status", {"order_ids": [ids[2]], "status": "new"})[1]["moved"] == 1)
check("scan accepts label printed order", call("POST", "scan", {"barcode": "EL123123123IN", "order_code": call("GET", f"orders/{ids[0]}")[1]["order_code"]})[0] == 200)
check("scan sets dispatched", call("GET", f"orders/{ids[0]}")[1]["status"] == "dispatched")
check("bulk delete needs typed phrase", call("POST", "orders/bulk-delete", {"order_ids": ids, "confirm": "DELETE"})[0] == 400)
check("bulk delete wrong count rejected", call("POST", "orders/bulk-delete", {"order_ids": ids, "confirm": "DELETE 2"})[0] == 400)
s, r = call("POST", "orders/bulk-delete", {"order_ids": ids, "confirm": "delete 3"})
check("bulk delete", s == 200 and r["deleted"] == 3, str(r))
check("bulk delete restores stock", stock(5) == sq0, f"{stock(5)} vs {sq0}")
check("bulk delete removed orders", all(call("GET", f"orders/{i}")[0] == 404 for i in ids))

# ---------- scan matches the order code regardless of case ----------
s, oc = call("POST", "orders", {"customer_name": "Case T", "mobile": "9888888883", "payment_method": "COD", "items": [{"product_id": 5, "qty": 1}]})
code = oc["order_code"].lower()
check("scan order code case-insensitive", call("POST", "scan", {"barcode": "EL555111222IN", "order_code": code})[0] == 200)

# ---------- product weight (grams) ----------
s, pw = call("POST", "products", {"name": "Weight Test", "selling_price": "10", "weight_g": "450"})
check("create product with weight", s == 200)
wt = lambda pid: next(p["weight_g"] for p in call("GET", "products")[1] if p["product_id"] == pid)
check("weight stored", wt(pw["product_id"]) == 450)
check("update weight", call("PUT", f"products/{pw['product_id']}", {"weight_g": "600"})[0] == 200 and wt(pw["product_id"]) == 600)
check("update price keeps weight", call("PUT", f"products/{pw['product_id']}", {"selling_price": "12"})[0] == 200 and wt(pw["product_id"]) == 600)
check("negative weight rejected", call("PUT", f"products/{pw['product_id']}", {"weight_g": "-5"})[0] == 400)
check("decimal weight rejected", call("PUT", f"products/{pw['product_id']}", {"weight_g": "12.5"})[0] == 400)
check("clear weight", call("PUT", f"products/{pw['product_id']}", {"weight_g": ""})[0] == 200 and wt(pw["product_id"]) is None)
s, r = call("POST", "products/bulk", {"rows": [{"name": "Weight Test", "weight_g": "700"}, {"name": "Weight Test 2", "selling_price": "5", "weight_g": "90"}]})
check("bulk import sets weight", s == 200 and wt(pw["product_id"]) == 700 and any(p["name"] == "Weight Test 2" and p["weight_g"] == 90 for p in call("GET", "products")[1]), str(r))

# ---------- packing materials ----------
s, bx = call("POST", "packing-materials", {"material_key": "box-s", "kind": "box", "length_cm": "20", "width_cm": "15", "height_cm": "10", "note": "small"})
check("create box", s == 200 and bx["material_key"] == "BOX-S" and bx["note"] == "small", str(bx))
s, cv = call("POST", "packing-materials", {"material_key": "COVER-A", "kind": "cover", "length_cm": "30", "width_cm": "40", "height_cm": "2"})
check("create cover with l/w/h", s == 200 and cv["height_cm"] == 2 and cv["note"] == "", str(cv))
check("duplicate ID rejected", call("POST", "packing-materials", {"material_key": "box-s", "kind": "cover", "length_cm": 1, "width_cm": 1, "height_cm": 1})[0] == 400)
check("height required", call("POST", "packing-materials", {"material_key": "B2", "kind": "box", "length_cm": 1, "width_cm": 1})[0] == 400)
check("bad type rejected", call("POST", "packing-materials", {"material_key": "Z", "kind": "bag", "length_cm": 1, "width_cm": 1, "height_cm": 1})[0] == 400)
check("zero size rejected", call("POST", "packing-materials", {"material_key": "Z", "kind": "cover", "length_cm": 0, "width_cm": 5, "height_cm": 1})[0] == 400)
s, up = call("PUT", f"packing-materials/{bx['material_id']}", {"note": "updated", "height_cm": "12"})
check("update box", s == 200 and up["height_cm"] == 12 and up["length_cm"] == 20 and up["note"] == "updated", str(up))
check("deactivate", call("PUT", f"packing-materials/{cv['material_id']}", {"is_active": 0})[1]["is_active"] == 0)
check("list materials", len(call("GET", "packing-materials")[1]) >= 2)
check("delete material", call("POST", f"packing-materials/{cv['material_id']}/delete", {})[0] == 200 and all(m["material_id"] != cv["material_id"] for m in call("GET", "packing-materials")[1]))

# ---------- product packing choice ----------
s, pm1 = call("POST", "packing-materials", {"material_key": "BOX-P", "kind": "box", "length_cm": 10, "width_cm": 10, "height_cm": 10})
s, pp = call("POST", "products", {"name": "Packing Test", "selling_price": "10", "packing_material_id": pm1["material_id"]})
pk = lambda pid: next((p["packing"], p["packing_material_id"]) for p in call("GET", "products")[1] if p["product_id"] == pid)
check("product created with packing", s == 200 and pk(pp["product_id"]) == ("BOX-P", pm1["material_id"]))
check("unknown packing rejected", call("PUT", f"products/{pp['product_id']}", {"packing_material_id": 999999})[0] == 400)
check("weight update keeps packing", call("PUT", f"products/{pp['product_id']}", {"weight_g": "300"})[0] == 200 and pk(pp["product_id"])[0] == "BOX-P")
check("clear packing keeps weight", call("PUT", f"products/{pp['product_id']}", {"packing_material_id": ""})[0] == 200 and pk(pp["product_id"]) == (None, None)
      and next(p["weight_g"] for p in call("GET", "products")[1] if p["product_id"] == pp["product_id"]) == 300)
check("set packing on existing row", call("PUT", f"products/{pp['product_id']}", {"packing_material_id": pm1["material_id"]})[0] == 200 and pk(pp["product_id"])[0] == "BOX-P")
check("delete material clears products", call("POST", f"packing-materials/{pm1['material_id']}/delete", {})[0] == 200 and pk(pp["product_id"]) == (None, None))

# ---------- split an order into parcels ----------
def stock(pid): return next(p["stock"] for p in call("GET", "products")[1] if p["product_id"] == pid)
s0, s5, s6 = stock(5), stock(5), stock(6)
s, so = call("POST", "orders", {"customer_name": "Split T", "mobile": "9888888885", "payment_method": "COD",
                                "items": [{"product_id": 5, "qty": 3, "amount": "100"}, {"product_id": 6, "qty": 1, "amount": "50"}]})
sid, scode = so["order_id"], so["order_code"]
st5, st6 = stock(5), stock(6)
check("stock taken for 4 units", st5 == s5 - 3 and st6 == s6 - 1)
sd = call("GET", f"orders/{sid}")[1]
l5, l6 = sd["lines"][0]["line_id"], sd["lines"][1]["line_id"]
check("split needs 2+ parcels", call("POST", f"orders/{sid}/split", {"groups": [[{"line_id": l5, "qty": 3}, {"line_id": l6, "qty": 1}]]})[0] == 400)
check("split needs every unit placed", call("POST", f"orders/{sid}/split", {"groups": [[{"line_id": l5, "qty": 1}], [{"line_id": l6, "qty": 1}]]})[0] == 400)
check("split rejects empty parcel", call("POST", f"orders/{sid}/split", {"groups": [[{"line_id": l5, "qty": 3}, {"line_id": l6, "qty": 1}], []]})[0] == 400)
call("POST", "orders/bulk-status", {"order_ids": [sid], "status": "in_dispatch"})
s, r = call("POST", f"orders/{sid}/split", {"groups": [[{"line_id": l5, "qty": 2}], [{"line_id": l5, "qty": 1}, {"line_id": l6, "qty": 1}]]})
check("split ok, codes get -A -B", s == 200 and [x["order_code"] for x in r["orders"]] == [scode + "-A", scode + "-B"], str(r))
a, b = (call("GET", f"orders/{x['order_id']}")[1] for x in r["orders"])
check("parcel A keeps the original order id, qty 2, amount 66.67", a["order_id"] == sid and a["status"] == "in_dispatch" and len(a["lines"]) == 1 and a["lines"][0]["qty"] == 2 and a["lines"][0]["amount"] == 66.67, str(a["lines"]))
check("parcel B has the rest, amount 33.33 + 50", b["status"] == "in_dispatch" and [(l["qty"], l["amount"]) for l in b["lines"]] == [(1, 33.33), (1, 50)] and b["customer"] == a["customer"], str(b["lines"]))
check("amounts add up", round(sum(l["amount"] for l in a["lines"] + b["lines"]), 2) == 150)
check("stock unchanged by split", stock(5) == st5 and stock(6) == st6)
check("a split part cannot be split again", call("POST", f"orders/{sid}/split", {"groups": [[{"line_id": a["lines"][0]["line_id"], "qty": 1}], [{"line_id": a["lines"][0]["line_id"], "qty": 1}]]})[0] == 400)
check("scan works on a part code", call("POST", "scan", {"barcode": "EL700000001IN", "order_code": scode + "-A"})[0] == 200 and call("GET", f"orders/{sid}")[1]["status"] == "dispatched")
check("order B still in dispatch", call("GET", f"orders/{b['order_id']}")[1]["status"] == "in_dispatch")
check("deleting part B gives back only its stock", call("POST", f"orders/{b['order_id']}/delete", {"confirm": scode + "-B"})[0] == 200 and stock(5) == st5 + 1 and stock(6) == st6 + 1)
check("shipped order cannot be split", call("POST", f"orders/{sid}/split", {"groups": [[{"line_id": 1, "qty": 1}], [{"line_id": 1, "qty": 1}]]})[0] == 400)
s, so2 = call("POST", "orders", {"customer_name": "Split N", "mobile": "9888888886", "payment_method": "COD", "items": [{"product_id": 7, "qty": 2}]})
l7 = call("GET", f"orders/{so2['order_id']}")[1]["lines"][0]["line_id"]
s, r2 = call("POST", f"orders/{so2['order_id']}/split", {"suffix": "numbers", "groups": [[{"line_id": l7, "qty": 1}], [{"line_id": l7, "qty": 1}]]})
check("numbered suffix -1 -2 from a new order", s == 200 and [x["order_code"] for x in r2["orders"]] == [so2["order_code"] + "-1", so2["order_code"] + "-2"], str(r2))

# ---------- packing shown for single-unit orders only ----------
s, pmx = call("POST", "packing-materials", {"material_key": "BOX-Q", "kind": "box", "length_cm": 5, "width_cm": 5, "height_cm": 5})
call("PUT", "products/8", {"packing_material_id": pmx["material_id"]})
s, q1 = call("POST", "orders", {"customer_name": "Pack Q", "mobile": "9888888887", "payment_method": "COD", "items": [{"product_id": 8, "qty": 1}]})
s, q2 = call("POST", "orders", {"customer_name": "Pack Q2", "mobile": "9888888888", "payment_method": "COD", "items": [{"product_id": 8, "qty": 2}]})
s, q3 = call("POST", "orders", {"customer_name": "Pack Q3", "mobile": "9888888889", "payment_method": "COD", "items": [{"product_id": 8, "qty": 1}, {"product_id": 7, "qty": 1}]})
pk = lambda o: call("GET", f"orders?q={o['order_code']}")[1][0]["packing"]
check("packing shown for a single unit", pk(q1) == "BOX-Q")
check("packing empty for quantity above 1", pk(q2) is None and pk(q3) is None)

# ---------- packing chosen while splitting ----------
s, pmq = call("POST", "packing-materials", {"material_key": "BOX-SPL", "kind": "box", "length_cm": 9, "width_cm": 9, "height_cm": 9})
s, spo = call("POST", "orders", {"customer_name": "Split P", "mobile": "9888888890", "payment_method": "COD", "items": [{"product_id": 5, "qty": 2}, {"product_id": 6, "qty": 1}]})
spl = call("GET", f"orders/{spo['order_id']}")[1]["lines"]
check("bad packing id rejected", call("POST", f"orders/{spo['order_id']}/split", {"groups": [[{"line_id": spl[0]["line_id"], "qty": 2}], [{"line_id": spl[1]["line_id"], "qty": 1}]], "packing": [999999, None]})[0] == 400)
s, spr = call("POST", f"orders/{spo['order_id']}/split", {"groups": [[{"line_id": spl[0]["line_id"], "qty": 2}], [{"line_id": spl[1]["line_id"], "qty": 1}]], "packing": [pmq["material_id"], None]})
pks = {x["order_code"]: x["packing"] for x in (call("GET", f"orders?q={r['order_code']}")[1][0] for r in spr["orders"])}
check("packing chosen for a 2-unit parcel is stored and shown", s == 200 and pks[spo["order_code"] + "-A"] == "BOX-SPL", str(pks))
check("parcel with no choice has no packing here", pks[spo["order_code"] + "-B"] is None, str(pks))

# ---------- merge split parts back ----------
def merge_stock(pid): return next(p["stock"] for p in call("GET", "products")[1] if p["product_id"] == pid)
s, mo = call("POST", "orders", {"customer_name": "Merge T", "mobile": "9888888891", "payment_method": "COD",
                                "items": [{"product_id": 5, "qty": 2, "amount": "100"}, {"product_id": 6, "qty": 1, "amount": "50"}]})
mst5, mst6 = merge_stock(5), merge_stock(6)
ml = call("GET", f"orders/{mo['order_id']}")[1]["lines"]
call("POST", "orders/bulk-status", {"order_ids": [mo["order_id"]], "status": "in_dispatch"})
s, ms = call("POST", f"orders/{mo['order_id']}/split", {"suffix": "letters", "groups": [[{"line_id": ml[0]["line_id"], "qty": 1}], [{"line_id": ml[0]["line_id"], "qty": 1}], [{"line_id": ml[1]["line_id"], "qty": 1}]]})
ida, idb, idc = (x["order_id"] for x in ms["orders"])
check("merge needs 2 parts", call("POST", "orders/merge", {"order_ids": [ida]})[0] == 400)
check("merge a plain order refused", call("POST", "orders/merge", {"order_ids": [ida, so2["order_id"]]})[0] == 400)
s, m1 = call("POST", "orders/merge", {"order_ids": [idb, ida]})
check("merging A+B keeps -A (C still exists)", s == 200 and m1["order_code"] == mo["order_code"] + "-A" and m1["status"] == "in_dispatch", str(m1))
am = call("GET", f"orders/{ida}")[1]
check("merged lines add up", len(am["lines"]) == 1 and am["lines"][0]["qty"] == 2 and am["lines"][0]["amount"] == 100, str(am["lines"]))
check("part B is gone", call("GET", f"orders/{idb}")[0] == 404)
check("stock unchanged after merge", merge_stock(5) == mst5 and merge_stock(6) == mst6)
call("POST", "scan", {"barcode": "EL700000077IN", "order_code": mo["order_code"] + "-A"})
check("part with tracking ID cannot be merged", call("POST", "orders/merge", {"order_ids": [ida, idc]})[0] == 400)
s, ms2 = call("POST", "orders", {"customer_name": "Merge U", "mobile": "9888888892", "payment_method": "COD", "items": [{"product_id": 5, "qty": 1}, {"product_id": 6, "qty": 1}]})
ml2 = call("GET", f"orders/{ms2['order_id']}")[1]["lines"]
s, sp2 = call("POST", f"orders/{ms2['order_id']}/split", {"groups": [[{"line_id": ml2[0]["line_id"], "qty": 1}], [{"line_id": ml2[1]["line_id"], "qty": 1}]]})
s, m2 = call("POST", "orders/merge", {"order_ids": [x["order_id"] for x in sp2["orders"]]})
check("merging every part restores the original order ID", s == 200 and m2["order_code"] == ms2["order_code"] and m2["status"] == "new", str(m2))
check("restored order has both products", len(call("GET", f"orders/{ms2['order_id']}")[1]["lines"]) == 2)
s, a1 = call("POST", "orders", {"customer_name": "Merge V", "mobile": "9888888893", "payment_method": "COD", "items": [{"product_id": 8, "qty": 2}]})
s, a2 = call("POST", "orders", {"customer_name": "Merge W", "mobile": "9888888894", "payment_method": "COD", "items": [{"product_id": 8, "qty": 2}]})
la1, la2 = (call("GET", f"orders/{x['order_id']}")[1]["lines"][0]["line_id"] for x in (a1, a2))
pa = call("POST", f"orders/{a1['order_id']}/split", {"groups": [[{"line_id": la1, "qty": 1}], [{"line_id": la1, "qty": 1}]]})[1]["orders"]
pb = call("POST", f"orders/{a2['order_id']}/split", {"groups": [[{"line_id": la2, "qty": 1}], [{"line_id": la2, "qty": 1}]]})[1]["orders"]
check("parts of different orders refused", call("POST", "orders/merge", {"order_ids": [pa[0]["order_id"], pb[1]["order_id"]]})[0] == 400)

# ---------- edit an order completely ----------
def estock(pid): return next(p["stock"] for p in call("GET", "products")[1] if p["product_id"] == pid)
s, eo = call("POST", "orders", {"customer_name": "Edit T", "mobile": "9111111101", "payment_method": "COD",
                                "address": {"line1": "Old house", "city": "Oldtown", "state": "KERALA", "pincode": "679322"},
                                "items": [{"product_id": 5, "qty": 2}, {"product_id": 6, "qty": 1}]})
eid = eo["order_id"]; e5, e6, e7 = estock(5), estock(6), estock(7)
ed = call("GET", f"orders/{eid}")[1]
call("POST", "orders/bulk-status", {"order_ids": [eid], "status": "in_dispatch"})
call("POST", "orders/bulk-status", {"order_ids": [eid], "status": "label_printed"})
s, r = call("POST", f"orders/{eid}/edit", {"customer_name": "Edited Name", "mobile": "91111 11102", "alt_mobile": "9222222202",
            "address": {"line1": "New house", "city": "Newtown", "state": "KERALA", "pincode": "679576"},
            "payment_method": "PREPAID", "notes": "edited", "ordered_at": "2026-12-01",
            "items": [{"line_id": ed["lines"][0]["line_id"], "product_id": 5, "qty": 3, "amount": "600"}, {"product_id": 7, "qty": 1, "amount": ""}]})
check("edit ok and label must be reprinted", s == 200 and r["label_reprint"] and r["status"] == "in_dispatch", str(r))
ed2 = call("GET", f"orders/{eid}")[1]
check("customer and address edited", ed2["customer"] == "Edited Name" and ed2["mobile"] == "9111111102" and ed2["address"]["line1"] == "New house" and ed2["address"]["pincode"] == "679576", str(ed2["address"]))
check("payment, date and notes edited", ed2["payment_method"] == "PREPAID" and ed2["ordered_at"].startswith("2026-12-01") and ed2["notes"] == "edited")
check("items replaced with amounts", sorted((l["product_id"], l["qty"], l["amount"]) for l in ed2["lines"]) == [(5, 3, 600), (7, 1, 249)], str(ed2["lines"]))
check("stock follows the edit", estock(5) == e5 - 1 and estock(6) == e6 + 1 and estock(7) == e7 - 1)
check("notes-only edit keeps the label", call("POST", f"orders/{eid}/edit", {"notes": "again"})[1]["label_reprint"] is False)
check("edit with no products refused", call("POST", f"orders/{eid}/edit", {"items": []})[0] == 400)
check("edit with bad qty refused", call("POST", f"orders/{eid}/edit", {"items": [{"product_id": 5, "qty": 0}]})[0] == 400)
check("edit with bad date refused", call("POST", f"orders/{eid}/edit", {"ordered_at": "yesterday"})[0] == 400)
# mobile of another customer moves the order to that customer
s, other = call("POST", "orders", {"customer_name": "Other Cust", "mobile": "9111111103", "payment_method": "COD", "items": [{"product_id": 8, "qty": 1}]})
check("mobile of another customer moves the order", call("POST", f"orders/{eid}/edit", {"mobile": "9111111103"})[0] == 200 and call("GET", f"orders/{eid}")[1]["customer"] == "Other Cust")

# ---------- set / change / clear tracking ID from the dispatch table ----------
s, to = call("POST", "orders", {"customer_name": "Track T", "mobile": "9111111104", "payment_method": "COD", "items": [{"product_id": 8, "qty": 1}]})
tid = to["order_id"]
call("POST", "orders/bulk-status", {"order_ids": [tid], "status": "in_dispatch"})
check("set tracking dispatches the order", call("POST", f"orders/{tid}/tracking", {"barcode": "el910000001in"})[0] == 200 and call("GET", f"orders/{tid}")[1]["status"] == "dispatched")
check("tracking stored in capitals", call("GET", f"orders/{tid}")[1]["shipments"][0]["barcode"] == "EL910000001IN")
check("change tracking", call("POST", f"orders/{tid}/tracking", {"barcode": "EL910000002IN"})[0] == 200 and call("GET", f"orders/{tid}")[1]["shipments"][0]["barcode"] == "EL910000002IN")
check("used tracking refused", call("POST", f"orders/{eid}/tracking", {"barcode": "EL910000002IN"})[0] == 400)
check("bad tracking format refused", call("POST", f"orders/{eid}/tracking", {"barcode": "123"})[0] == 400)
check("clear tracking reopens the order", call("POST", f"orders/{tid}/tracking", {"barcode": ""})[0] == 200 and call("GET", f"orders/{tid}")[1]["shipments"] == [] and call("GET", f"orders/{tid}")[1]["status"] == "in_dispatch")
check("cleared barcode can be reused", call("POST", f"orders/{eid}/tracking", {"barcode": "EL910000002IN"})[0] == 200)

# ---------- packing set from the dispatch table ----------
s, pmd = call("POST", "packing-materials", {"material_key": "BOX-D", "kind": "box", "length_cm": 7, "width_cm": 7, "height_cm": 7})
s, dpo = call("POST", "orders", {"customer_name": "Pack D", "mobile": "9111111105", "payment_method": "COD", "items": [{"product_id": 8, "qty": 2}]})
check("quantity above 1 has no packing at first", call("GET", f"orders/{dpo['order_id']}")[1]["packing"] is None)
check("set packing on an order", call("POST", f"orders/{dpo['order_id']}/edit", {"packing_material_id": pmd["material_id"]})[0] == 200 and call("GET", f"orders/{dpo['order_id']}")[1]["packing"] == "BOX-D")
check("unknown packing refused", call("POST", f"orders/{dpo['order_id']}/edit", {"packing_material_id": 999999})[0] == 400)
check("clear packing", call("POST", f"orders/{dpo['order_id']}/edit", {"packing_material_id": ""})[0] == 200 and call("GET", f"orders/{dpo['order_id']}")[1]["packing"] is None)

# ---------- dispatched orders stay in the list until cleared ----------
s, ko = call("POST", "orders", {"customer_name": "Keep K", "mobile": "9111111106", "payment_method": "COD", "items": [{"product_id": 8, "qty": 1}]})
kid = ko["order_id"]
call("POST", "orders/bulk-status", {"order_ids": [kid], "status": "in_dispatch"})
call("POST", f"orders/{kid}/tracking", {"barcode": "KEEP0001"})
inq = lambda: [o["order_id"] for o in call("GET", "orders?limit=2000&queue=1")[1]]
check("dispatched order stays in the dispatch list", kid in inq() and call("GET", f"orders/{kid}")[1]["status"] == "dispatched")
check("old dispatched orders are not in the list", len(inq()) < 50 and all(call("GET", f"orders/{i}")[1]["status"] in ("in_dispatch", "label_printed", "dispatched") for i in inq()))
check("clear removes it from the list", call("POST", "orders/dispatch-clear", {"order_ids": [kid]})[1]["cleared"] == 1 and kid not in inq())
check("cleared order stays dispatched", call("GET", f"orders/{kid}")[1]["status"] == "dispatched")

# ---------- three address lines ----------
s, a3 = call("POST", "orders", {"customer_name": "Addr Three", "mobile": "9111111107", "payment_method": "COD",
                                "address": {"line1": "House 1", "line2": "Near temple", "line3": "Edappal PO", "city": "Edappal", "pincode": "679576"},
                                "items": [{"product_id": 8, "qty": 1}]})
ad = call("GET", f"orders/{a3['order_id']}")[1]["address"]
check("order keeps address lines 1, 2 and 3", (ad["line1"], ad["line2"], ad["line3"]) == ("House 1", "Near temple", "Edappal PO"), str(ad))
s, a4 = call("POST", "orders", {"customer_id": call("GET", f"orders/{a3['order_id']}")[1]["customer_id"], "payment_method": "COD",
                                "address": {"line1": "L1", "line2": "L2", "line3": "L3", "pincode": "679576"}, "items": [{"product_id": 8, "qty": 1}]})
ad = call("GET", f"orders/{a4['order_id']}")[1]["address"]
check("existing customer's new address keeps all lines", (ad["line2"], ad["line3"]) == ("L2", "L3"), str(ad))
s, cr = call("POST", "customers/bulk", {"rows": [{"name": "Bulk Addr", "mobile": "9111111108", "address": "A1", "address2": "A2", "address3": "A3", "pincode": "679576"}]})
cid = next(c["customer_id"] for c in call("GET", "customers?q=9111111108")[1])
ca = call("GET", f"customers/{cid}")[1]["addresses"][0]
check("customer import keeps address lines 1-3", (ca["line1"], ca["line2"], ca["line3"]) == ("A1", "A2", "A3"), str(ca))

# ---------- pasted address is split into 3 lines ----------
s, pr = call("POST", "parse-orders", {"text": "Rahul K\nSree Nivas House\nTemple Road, Edappal\nPerinthalmanna PO\nMalappuram\n679322\n9444000111\nCOD"})
rr = pr["rows"][0] if s == 200 and pr.get("rows") else {}
if pr.get("engine") == "local":
    check("pasted address spread over lines 1-3", (rr.get("address"), rr.get("address2"), rr.get("address3")) == ("Sree Nivas House, Temple Road, Edappal", "Perinthalmanna PO", "Malappuram"), str(rr))
else:
    check("pasted address has at least lines 1 and 2", bool(rr.get("address") and rr.get("address2")), str(rr))

# ---------- India Post XLSX export of selected dispatch orders ----------
import io, zipfile
s, xm = call("POST", "packing-materials", {"material_key": "XBOX", "kind": "box", "length_cm": 15, "width_cm": 12, "height_cm": 10})
xo = []
for k, pay in enumerate(("COD", "PREPAID")):
    s, o = call("POST", "orders", {"customer_name": f"Xl {k}", "mobile": f"911111120{k}", "alt_mobile": "9222222222", "payment_method": pay,
                                   "address": {"line1": "Line one", "line2": "Line two", "line3": "Line three", "city": "Edappal", "state": "KERALA", "pincode": "679576"},
                                   "items": [{"product_id": 8, "qty": 1, "amount": 300}]})
    call("POST", f"orders/{o['order_id']}/edit", {"packing_material_id": xm["material_id"]})
    call("POST", "orders/bulk-status", {"order_ids": [o["order_id"]], "status": "in_dispatch"})
    xo.append(o)
check("xlsx export refused while a tracking ID is missing", call("POST", "export/dispatch-xlsx", {"order_ids": [xo[0]["order_id"]]})[0] == 400)
for k, o in enumerate(xo):
    call("POST", f"orders/{o['order_id']}/tracking", {"barcode": f"XLS00000{k}"})
req = urllib.request.Request(BASE + "/api/export/dispatch-xlsx", data=json.dumps({"order_ids": [o["order_id"] for o in xo]}).encode(), method="POST", headers={"Content-Type": "application/json"})
with urllib.request.urlopen(req, timeout=60) as r:
    xb = r.read(); xt = r.headers.get("Content-Type", "")
zf = zipfile.ZipFile(io.BytesIO(xb))
sheet = zf.read("xl/worksheets/sheet1.xml").decode()
check("xlsx export is a workbook", "spreadsheetml.sheet" in xt and "SERIAL NUMBER" in sheet and "XLS000000" in sheet and "XLS000001" in sheet)
check("xlsx has receiver address lines, packing size and COD only on COD", "Line three" in sheet and "679576" in sheet and sheet.count(">COD<") == 1 and "9222222222" in sheet)

# ---------- copy undelivered tracking IDs ----------
s, ud = call("GET", "shipments/undelivered-ids")
alls = call("GET", "shipments?limit=5000")[1]
ids_ud = ud["text"].split(", ") if ud["text"] else []
check("undelivered list has no delivered parcel", s == 200 and ud["count"] == len(ids_ud) and all(x["barcode"] not in ids_ud for x in alls if (x["current_status"] or "").lower() == "delivered"))
check("undelivered list keeps other statuses", all(x["barcode"] in ids_ud for x in alls if (x["current_status"] or "").lower() not in ("delivered",) and x["order_code"] is None or (x["current_status"] or "").lower() in ("not delivered", "in transit")))

# ---------- status update from the India Post sheet ----------
s, so = call("POST", "orders", {"customer_name": "Stat S", "mobile": "9111111301", "payment_method": "COD", "items": [{"product_id": 8, "qty": 1}]})
call("POST", "orders/bulk-status", {"order_ids": [so["order_id"]], "status": "in_dispatch"})
call("POST", f"orders/{so['order_id']}/tracking", {"barcode": "EL930001234IN"})
s, up = call("POST", "tracking/update-status", {"rows": [
    {"barcode": "el930001234in", "status": "In Transit", "event": "Received at hub", "event_on": "01/12/2026 10:20:30"},
    {"barcode": "ZZ000000000IN", "status": "Delivered"}]})
sh = next(x for x in call("GET", "shipments?q=EL930001234IN")[1])
check("status updated by tracking ID, unknown skipped", s == 200 and up["updated"] == 1 and up["not_found"] == 1 and sh["current_status"] == "In Transit" and sh["last_event_text"] == "Received at hub" and sh["last_event_at"].startswith("2026-12-01"), str(up))
s, up = call("POST", "tracking/update-status", {"rows": [{"barcode": "EL930001234IN", "status": "Delivered"}]})
check("delivered status marks the order delivered", up["orders_delivered"] == 1 and call("GET", f"orders/{so['order_id']}")[1]["status"] == "delivered", str(up))
check("same status again is unchanged", call("POST", "tracking/update-status", {"rows": [{"barcode": "EL930001234IN", "status": "Delivered"}]})[1]["unchanged"] == 1)

# ---------- stock integrity ----------
s, prods = call("GET", "products")
s, sv = call("GET", "reports/stock-value")
check("stock report matches products", {p["name"]: p["stock"] for p in prods} == {r["name"]: r["qty"] for r in sv})
check("unknown route 404", call("GET", "nothing")[0] == 404)

print(f"\n{passed} passed, {len(failed)} failed")
for f in failed:
    print(" -", f)
sys.exit(1 if failed else 0)
