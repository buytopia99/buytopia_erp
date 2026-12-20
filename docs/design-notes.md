# Design notes

## Import results (from the Sheet, 2026-12-20)
- 1,026 orders, 68 returns, 966 customers, 17 purchases, 521 ledger entries, 672 shipments.
- Stock on hand matches the sheet's Quantity column for all 8 products.
- Ledger net (Done entries) = ₹24,857.46, equal to the sheet's account balance.

## Judgement calls made during import
- Line amount and cost are stored as entered (bundle prices exist); 219 old orders had no cost, so standard cost x qty was used and the order is flagged "cost estimated at import".
- Purchase totals are kept as paid; 12 differ from qty x unit cost (shown as "calc" in the Purchase page).
- Vendors normalised: owlstone/owl stone -> Owlstone, fareware/fairware -> Fareware.
- Loans: 5 loans from the sheet's `loan` entries (Done + Pending pairs became one loan each; the Pending half stays as a pending ledger entry, not as a second loan).
- Returns: 63 return rows pointed at the literal text "Order ID", so they are stored without an order link (listed under Reports > Needs attention).
- Batch "46304" (a date serial) was kept as a legacy batch.
- One tracking number was used on two orders; it stays on the first.
- Add Tracking tab held 2 barcodes with unknown product codes; stored as scans without a product.

## Known gaps
- Grains Container shows -7 in stock (same as the sheet). Missing purchase batches 2,3,4,5,11 would explain it.
- No login yet: the server listens on 127.0.0.1 only.
- Live courier tracking is by CSV import; no automatic India Post lookup.
