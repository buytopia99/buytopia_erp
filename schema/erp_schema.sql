-- BUYTOPIA ERP — full schema (SQLite)
-- Covers all modules from standard-schema-plan.md.
-- Differences from the plan, driven by the real sheet data (see docs/design-notes.md):
--   * sales_order_line stores the actual sold amount and cost per line (bundle prices exist).
--   * purchase_line stores the actual paid total (it often differs from qty x unit cost).
--   * loans are driven by the cash ledger (txn.loan_id / txn.loan_role); balances are computed.
--   * return_order may be unlinked (the sheet often does not say which order was returned).

PRAGMA foreign_keys = ON;

-- =============== 1. Master data =================================
CREATE TABLE product_category (
    category_id INTEGER PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE
);

CREATE TABLE product (
    product_id    INTEGER PRIMARY KEY,
    product_code  TEXT NOT NULL UNIQUE,
    name          TEXT NOT NULL UNIQUE,
    category_id   INTEGER REFERENCES product_category (category_id),
    unit          TEXT NOT NULL DEFAULT 'pc',
    standard_cost NUMERIC NOT NULL DEFAULT 0 CHECK (standard_cost >= 0),
    selling_price NUMERIC NOT NULL DEFAULT 0 CHECK (selling_price >= 0),
    mrp           NUMERIC NOT NULL DEFAULT 0 CHECK (mrp >= 0),
    low_stock_limit INTEGER NOT NULL DEFAULT 10,
    is_active     INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1))
);

CREATE TABLE product_packaging (
    product_id INTEGER PRIMARY KEY REFERENCES product (product_id) ON DELETE CASCADE,
    weight_g   INTEGER CHECK (weight_g >= 0),
    length_cm  NUMERIC CHECK (length_cm >= 0),
    breadth_cm NUMERIC CHECK (breadth_cm >= 0),
    height_cm  NUMERIC CHECK (height_cm >= 0),
    packing_material_id INTEGER REFERENCES packing_material (material_id) ON DELETE SET NULL,
    service_id INTEGER REFERENCES carrier_service (service_id) ON DELETE SET NULL
);

CREATE TABLE packing_material (
    material_id  INTEGER PRIMARY KEY,
    material_key TEXT NOT NULL UNIQUE,
    kind         TEXT NOT NULL CHECK (kind IN ('box', 'cover')),
    length_cm    NUMERIC NOT NULL CHECK (length_cm > 0),
    width_cm     NUMERIC NOT NULL CHECK (width_cm > 0),
    height_cm    NUMERIC NOT NULL CHECK (height_cm > 0),
    note         TEXT,
    is_active    INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1))
);

CREATE TABLE customer (
    customer_id   INTEGER PRIMARY KEY,
    customer_code TEXT NOT NULL UNIQUE,
    name          TEXT NOT NULL,
    mobile        TEXT NOT NULL,
    alt_mobile    TEXT,
    email         TEXT
);
CREATE INDEX idx_customer_mobile ON customer (mobile);

CREATE TABLE address (
    address_id  INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customer (customer_id) ON DELETE CASCADE,
    line1       TEXT,
    line2       TEXT,
    line3       TEXT,
    city        TEXT,
    district    TEXT,
    state       TEXT,
    pincode     TEXT,
    country     TEXT NOT NULL DEFAULT 'IN'
);

CREATE TABLE vendor (
    vendor_id INTEGER PRIMARY KEY,
    name      TEXT NOT NULL UNIQUE,
    contact   TEXT,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1))
);

CREATE TABLE carrier (
    carrier_id INTEGER PRIMARY KEY,
    name       TEXT NOT NULL UNIQUE
);

CREATE TABLE carrier_service (
    service_id   INTEGER PRIMARY KEY,
    carrier_id   INTEGER NOT NULL REFERENCES carrier (carrier_id),
    name         TEXT NOT NULL CHECK (name IN ('Business Parcel', 'Speed Post')),
    courier_code TEXT NOT NULL UNIQUE,
    UNIQUE (carrier_id, name)
);

CREATE TABLE category (
    category_id INTEGER PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    kind        TEXT NOT NULL CHECK (kind IN ('income', 'expense', 'both'))
);

CREATE TABLE payment_method (
    code  TEXT PRIMARY KEY CHECK (code IN ('COD', 'PREPAID')),
    label TEXT NOT NULL
);

CREATE TABLE account (
    account_id INTEGER PRIMARY KEY,
    name       TEXT NOT NULL UNIQUE,
    type       TEXT NOT NULL CHECK (type IN ('cash', 'bank'))
);

CREATE TABLE company_profile (
    id            INTEGER PRIMARY KEY CHECK (id = 1),
    name          TEXT NOT NULL,
    address_line1 TEXT,
    address_line2 TEXT,
    address_line3 TEXT,
    city          TEXT,
    state         TEXT,
    pincode       TEXT,
    mobile        TEXT,
    postal_customer_id TEXT      -- India Post customer ID printed on labels
);

-- Sequential code generator (new records only; imported records keep their codes)
CREATE TABLE code_counter (
    prefix     TEXT PRIMARY KEY,
    next_value INTEGER NOT NULL
);

-- =============== 2. Sales =======================================
CREATE TABLE dispatch_batch (
    batch_id   INTEGER PRIMARY KEY,
    name       TEXT NOT NULL UNIQUE,
    batch_date TEXT,
    is_active  INTEGER NOT NULL DEFAULT 0 CHECK (is_active IN (0, 1))
);
CREATE UNIQUE INDEX idx_one_active_batch ON dispatch_batch (is_active) WHERE is_active = 1;

CREATE TABLE sales_order (
    order_id       INTEGER PRIMARY KEY,
    order_code     TEXT NOT NULL UNIQUE,
    customer_id    INTEGER NOT NULL REFERENCES customer (customer_id),
    address_id     INTEGER REFERENCES address (address_id),
    ordered_at     TEXT NOT NULL,
    payment_method TEXT NOT NULL REFERENCES payment_method (code),
    service_id     INTEGER REFERENCES carrier_service (service_id),
    batch_id       INTEGER REFERENCES dispatch_batch (batch_id),
    bill_file      TEXT,
    status         TEXT NOT NULL DEFAULT 'new'
                   CHECK (status IN ('new', 'in_dispatch', 'label_printed', 'packed', 'dispatched', 'delivered', 'returned', 'cancelled')),
    notes          TEXT,
    packing_material_id INTEGER REFERENCES packing_material (material_id) ON DELETE SET NULL,
    dispatch_list  INTEGER DEFAULT 0
);
CREATE INDEX idx_order_date ON sales_order (ordered_at);
CREATE INDEX idx_order_customer ON sales_order (customer_id);

CREATE TABLE sales_order_line (
    line_id    INTEGER PRIMARY KEY,
    order_id   INTEGER NOT NULL REFERENCES sales_order (order_id) ON DELETE CASCADE,
    product_id INTEGER NOT NULL REFERENCES product (product_id),
    qty        INTEGER NOT NULL CHECK (qty > 0),
    amount     NUMERIC NOT NULL,            -- total sold amount for the line
    cost       NUMERIC NOT NULL DEFAULT 0   -- total cost for the line
);
CREATE INDEX idx_line_order ON sales_order_line (order_id);
CREATE INDEX idx_line_product ON sales_order_line (product_id);

CREATE TABLE return_order (
    return_id     INTEGER PRIMARY KEY,
    return_code   TEXT NOT NULL UNIQUE,
    order_id      INTEGER REFERENCES sales_order (order_id),
    customer_id   INTEGER REFERENCES customer (customer_id),
    product_id    INTEGER NOT NULL REFERENCES product (product_id),
    qty           INTEGER NOT NULL CHECK (qty > 0),
    return_amount NUMERIC NOT NULL,
    return_cost   NUMERIC NOT NULL DEFAULT 0,
    returned_at   TEXT NOT NULL,
    batch_id      INTEGER REFERENCES dispatch_batch (batch_id),
    note          TEXT
);

-- =============== 3. Inventory ===================================
CREATE TABLE stock_movement (
    movement_id   INTEGER PRIMARY KEY,
    product_id    INTEGER NOT NULL REFERENCES product (product_id),
    moved_on      TEXT NOT NULL,
    qty_change    INTEGER NOT NULL,
    movement_type TEXT NOT NULL CHECK (movement_type IN ('opening', 'purchase', 'sale', 'return_in', 'adjustment')),
    ref_table     TEXT,
    ref_id        INTEGER,
    note          TEXT
);
CREATE INDEX idx_move_product ON stock_movement (product_id);

CREATE VIEW stock_on_hand AS
SELECT p.product_id, p.product_code, p.name,
       COALESCE(SUM(m.qty_change), 0) AS qty
FROM product p LEFT JOIN stock_movement m ON m.product_id = p.product_id
GROUP BY p.product_id;

-- =============== 4. Purchasing ==================================
CREATE TABLE purchase (
    purchase_id        INTEGER PRIMARY KEY,
    purchase_code      TEXT NOT NULL UNIQUE,
    vendor_id          INTEGER REFERENCES vendor (vendor_id),
    purchased_on       TEXT NOT NULL,
    vendor_batch_label TEXT,
    notes              TEXT
);

CREATE TABLE purchase_line (
    line_id     INTEGER PRIMARY KEY,
    purchase_id INTEGER NOT NULL REFERENCES purchase (purchase_id) ON DELETE CASCADE,
    product_id  INTEGER NOT NULL REFERENCES product (product_id),
    qty         INTEGER NOT NULL CHECK (qty >= 0),
    unit_cost   NUMERIC NOT NULL,
    line_total  NUMERIC NOT NULL           -- actual amount paid
);

-- =============== 5. Logistics ===================================
CREATE TABLE shipment (
    shipment_id        INTEGER PRIMARY KEY,
    barcode            TEXT NOT NULL UNIQUE,
    order_id           INTEGER REFERENCES sales_order (order_id),
    service_id         INTEGER REFERENCES carrier_service (service_id),
    cod_amount         NUMERIC,
    booked_at_office   TEXT,
    booked_on          TEXT,
    destination_office TEXT,
    current_status     TEXT,
    last_event_text    TEXT,
    last_event_at      TEXT
);
CREATE INDEX idx_shipment_order ON shipment (order_id);

CREATE TABLE shipment_dimensions (
    shipment_id INTEGER PRIMARY KEY REFERENCES shipment (shipment_id) ON DELETE CASCADE,
    weight_g    INTEGER,
    length_cm   NUMERIC,
    breadth_cm  NUMERIC,
    height_cm   NUMERIC
);

CREATE TABLE tracking_event (
    event_id    INTEGER PRIMARY KEY,
    shipment_id INTEGER NOT NULL REFERENCES shipment (shipment_id) ON DELETE CASCADE,
    seen_at     TEXT NOT NULL,
    status      TEXT,
    event_text  TEXT NOT NULL,
    UNIQUE (shipment_id, event_text)
);

CREATE TABLE packing_scan (
    scan_id          INTEGER PRIMARY KEY,
    product_id       INTEGER REFERENCES product (product_id),
    tracking_barcode TEXT NOT NULL UNIQUE,
    scanned_at       TEXT NOT NULL,
    order_id         INTEGER REFERENCES sales_order (order_id)
);

-- Scanned order <-> tracking pairs waiting for "Update" on Packing & dispatch. Shared by every device (each browser also keeps a local copy for speed).
CREATE TABLE scan_pending (
    pending_id INTEGER PRIMARY KEY,
    order_code TEXT NOT NULL,
    customer   TEXT,
    barcode    TEXT NOT NULL UNIQUE,
    scanned_at TEXT NOT NULL
);

-- =============== 6. Finance =====================================
CREATE TABLE loan_party (
    party_id   INTEGER PRIMARY KEY,
    party_code TEXT NOT NULL UNIQUE,
    name       TEXT NOT NULL UNIQUE,
    type       TEXT NOT NULL DEFAULT 'person' CHECK (type IN ('person', 'company')),
    contact    TEXT
);

CREATE TABLE loan (
    loan_id   INTEGER PRIMARY KEY,
    loan_code TEXT NOT NULL UNIQUE,
    party_id  INTEGER NOT NULL REFERENCES loan_party (party_id),
    direction TEXT NOT NULL CHECK (direction IN ('borrowed', 'lent')),
    opened_on TEXT,
    due_on    TEXT,
    status    TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
    purpose   TEXT,
    UNIQUE (party_id, direction)
);

CREATE TABLE txn (
    txn_id         INTEGER PRIMARY KEY,
    txn_code       TEXT NOT NULL UNIQUE,
    txn_date       TEXT NOT NULL,
    direction      TEXT NOT NULL CHECK (direction IN ('in', 'out')),
    amount         NUMERIC NOT NULL CHECK (amount >= 0),
    category_id    INTEGER REFERENCES category (category_id),
    account_id     INTEGER REFERENCES account (account_id),
    status         TEXT NOT NULL DEFAULT 'done' CHECK (status IN ('done', 'pending')),
    description    TEXT,
    remark         TEXT,
    reference_type TEXT,
    reference_id   INTEGER,
    loan_id        INTEGER REFERENCES loan (loan_id),
    loan_role      TEXT CHECK (loan_role IN ('disbursement', 'repayment') OR loan_role IS NULL)
);
CREATE INDEX idx_txn_date ON txn (txn_date);
CREATE INDEX idx_txn_loan ON txn (loan_id);

CREATE TABLE courier_remittance (
    remittance_id INTEGER PRIMARY KEY,
    service_id    INTEGER REFERENCES carrier_service (service_id),
    received_on   TEXT NOT NULL,
    amount        NUMERIC NOT NULL,
    remit_type    TEXT NOT NULL CHECK (remit_type IN ('cod', 'prepaid')),
    txn_id        INTEGER UNIQUE REFERENCES txn (txn_id),
    note          TEXT
);

-- =============== Seed (reference data) ==========================
INSERT INTO payment_method (code, label) VALUES ('COD', 'Cash on delivery'), ('PREPAID', 'Prepaid');
INSERT INTO carrier (carrier_id, name) VALUES (1, 'India Post');
INSERT INTO carrier_service (service_id, carrier_id, name, courier_code) VALUES
    (1, 1, 'Business Parcel', 'BUSINESS_PARCEL'),
    (2, 1, 'Speed Post',      'SP_INLAND_PARCEL');
INSERT INTO account (account_id, name, type) VALUES (1, 'Business account', 'bank');
INSERT INTO company_profile (id, name, address_line1, address_line2, address_line3, city, state, pincode, mobile, postal_customer_id)
VALUES (1, 'BUYTOPIA', 'MAMPOZHIL,', 'NEAR MM MINI SUPERMARKET', 'POOKKOOTTUMPADAM - 679332',
        'POOKKOOTTUMPADAM', 'KERALA', '679332', '7012574956', '1378605615');
INSERT INTO code_counter (prefix, next_value) VALUES
    ('ORD', 1), ('PUR', 1), ('PRD', 9), ('CUS', 1), ('LON', 1), ('TXN', 1), ('PTY', 1), ('RET', 1);
