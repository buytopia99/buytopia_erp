-- BUYTOPIA ERP — Phase 1: code sequences (PostgreSQL)
-- NOT TESTED: no PostgreSQL server is installed in this environment.
-- Sequences generate new codes only. Existing codes are never regenerated.
-- Set START WITH to one more than the last code used in the sheet (verify before go-live).

CREATE SEQUENCE seq_customer_code START WITH 1 INCREMENT BY 1;
CREATE SEQUENCE seq_product_code  START WITH 9 INCREMENT BY 1;   -- existing products are '1'..'8'

-- Usage, e.g. for a new customer:
--   INSERT INTO customer (customer_code, name, mobile)
--   VALUES ('CUS-' || LPAD(nextval('seq_customer_code')::text, 6, '0'), 'Name', '9999999999');
--
-- New product:
--   INSERT INTO product (product_code, name, ...)
--   VALUES ('PRD-' || LPAD(nextval('seq_product_code')::text, 4, '0'), 'Name', ...);
