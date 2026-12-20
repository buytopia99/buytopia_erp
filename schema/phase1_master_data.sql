-- BUYTOPIA ERP — Phase 1: Master data
-- Portable SQL (tested on SQLite; standard enough for PostgreSQL/MySQL with minor type changes).
-- Money is NUMERIC(12,2). Phone numbers and pincodes are TEXT to keep leading zeros.
-- Enum-like fields use CHECK constraints.
-- Existing codes are kept as-is (see standard-schema-plan.md, section 1a).

PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------
-- 1.2 Product category
-- ---------------------------------------------------------------
CREATE TABLE product_category (
    category_id  INTEGER PRIMARY KEY,
    name         TEXT    NOT NULL UNIQUE
);

-- ---------------------------------------------------------------
-- 1.1 Product
-- product_code keeps the existing Inventory IDs ('1'..'8').
-- New products use the PRD-xxxx sequence from Phase 1 sequences.
-- ---------------------------------------------------------------
CREATE TABLE product (
    product_id     INTEGER PRIMARY KEY,
    product_code   TEXT    NOT NULL UNIQUE,
    name           TEXT    NOT NULL UNIQUE,
    category_id    INTEGER REFERENCES product_category (category_id),
    unit           TEXT    NOT NULL DEFAULT 'pc',
    standard_cost  NUMERIC(12,2) NOT NULL DEFAULT 0 CHECK (standard_cost >= 0),
    selling_price  NUMERIC(12,2) NOT NULL DEFAULT 0 CHECK (selling_price >= 0),
    mrp            NUMERIC(12,2) NOT NULL DEFAULT 0 CHECK (mrp >= 0),
    is_active      INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1))
);

-- ---------------------------------------------------------------
-- 1.3 Product packaging (one row per product, optional)
-- ---------------------------------------------------------------
CREATE TABLE product_packaging (
    product_id   INTEGER PRIMARY KEY REFERENCES product (product_id) ON DELETE CASCADE,
    weight_g     INTEGER      CHECK (weight_g >= 0),
    length_cm    NUMERIC(8,2) CHECK (length_cm >= 0),
    breadth_cm   NUMERIC(8,2) CHECK (breadth_cm >= 0),
    height_cm    NUMERIC(8,2) CHECK (height_cm >= 0)
);

-- ---------------------------------------------------------------
-- 1.4 Customer
-- ---------------------------------------------------------------
CREATE TABLE customer (
    customer_id    INTEGER PRIMARY KEY,
    customer_code  TEXT NOT NULL UNIQUE,            -- CUS-000001 format
    name           TEXT NOT NULL,
    mobile         TEXT NOT NULL,
    alt_mobile     TEXT,
    email          TEXT
);

-- ---------------------------------------------------------------
-- 1.5 Address (a customer can have several)
-- ---------------------------------------------------------------
CREATE TABLE address (
    address_id   INTEGER PRIMARY KEY,
    customer_id  INTEGER NOT NULL REFERENCES customer (customer_id) ON DELETE CASCADE,
    line1        TEXT,
    line2        TEXT,
    line3        TEXT,
    city         TEXT,
    district     TEXT,
    state        TEXT,
    pincode      TEXT NOT NULL,
    country      TEXT NOT NULL DEFAULT 'IN'
);

-- ---------------------------------------------------------------
-- 1.6 Vendor (supplier)
-- ---------------------------------------------------------------
CREATE TABLE vendor (
    vendor_id  INTEGER PRIMARY KEY,
    name       TEXT    NOT NULL UNIQUE,
    contact    TEXT,
    is_active  INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1))
);

-- ---------------------------------------------------------------
-- 1.7 Carrier and carrier service
-- ---------------------------------------------------------------
CREATE TABLE carrier (
    carrier_id  INTEGER PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE
);

CREATE TABLE carrier_service (
    service_id    INTEGER PRIMARY KEY,
    carrier_id    INTEGER NOT NULL REFERENCES carrier (carrier_id),
    name          TEXT    NOT NULL CHECK (name IN ('Business Parcel', 'Speed Post')),
    courier_code  TEXT    NOT NULL UNIQUE,          -- as printed by the courier export
    UNIQUE (carrier_id, name)
);

-- ---------------------------------------------------------------
-- 1.8 Category (income and expense)
-- ---------------------------------------------------------------
CREATE TABLE category (
    category_id  INTEGER PRIMARY KEY,
    name         TEXT NOT NULL UNIQUE,
    kind         TEXT NOT NULL CHECK (kind IN ('income', 'expense'))
);

-- ---------------------------------------------------------------
-- 1.9 Payment method
-- ---------------------------------------------------------------
CREATE TABLE payment_method (
    code   TEXT PRIMARY KEY CHECK (code IN ('COD', 'PREPAID')),
    label  TEXT NOT NULL
);

-- ---------------------------------------------------------------
-- 1.10 Account (cash and bank)
-- ---------------------------------------------------------------
CREATE TABLE account (
    account_id  INTEGER PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    type        TEXT NOT NULL CHECK (type IN ('cash', 'bank'))
);

-- ---------------------------------------------------------------
-- 1.11 Company profile (single row, sender details for courier export)
-- ---------------------------------------------------------------
CREATE TABLE company_profile (
    id             INTEGER PRIMARY KEY CHECK (id = 1),
    name           TEXT NOT NULL,
    address_line1  TEXT,
    address_line2  TEXT,
    address_line3  TEXT,
    city           TEXT,
    state          TEXT,
    pincode        TEXT,
    mobile         TEXT
);

-- ===============================================================
-- Seed data (Phase 1)
-- ===============================================================

-- Payment methods (from Sales.Payment Method)
INSERT INTO payment_method (code, label) VALUES
    ('COD',     'Cash on delivery'),
    ('PREPAID', 'Prepaid');

-- Carrier and services (B P = Business Parcel, S P = Speed Post; confirmed)
INSERT INTO carrier (carrier_id, name) VALUES (1, 'India Post');
INSERT INTO carrier_service (service_id, carrier_id, name, courier_code) VALUES
    (1, 1, 'Business Parcel', 'BUSINESS_PARCEL'),
    (2, 1, 'Speed Post',      'SP_INLAND_PARCEL');

-- Products: existing Inventory IDs kept as product_code. Costs and prices from the sheet.
-- Packaging is NOT seeded: Dispatch I/P and O/P disagree for some barcodes (cleanup item 8).
INSERT INTO product (product_id, product_code, name, standard_cost, selling_price, mrp) VALUES
    (1, '1', 'Grains Container',         1100.00, 1799.00, 1999.00),
    (2, '2', 'Herb Saver Pods',           160.00,  299.00,  499.00),
    (3, '3', 'Splash Stopper',            136.00,  299.00,  349.00),
    (4, '4', 'Spice Container',           244.00,  449.00,  549.00),
    (5, '5', 'Sink cady organiser',       104.50,  249.00,  378.00),
    (6, '6', 'Fridge storage container',  466.00,  699.00,  999.00),
    (7, '7', 'Knife sharpner',            100.00,  249.00,  499.00),
    (8, '8', 'Micro fibre',               141.00,  249.00,  499.00);

-- NOT seeded yet (waiting on decisions in the cleanup list):
--   vendor            (name variants: owlstone / owl stone, fareware / fairware)
--   category          (controlled list still to be agreed)
--   account           (names not yet given)
--   company_profile   (sender details to be confirmed)
--   product_category  (no grouping decided yet)
