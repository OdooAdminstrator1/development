==========================================
Distribution (Van Sales) — User guide (EN)
==========================================

This guide follows a normal working day. Buttons appear only for the roles allowed to use them and only in the
states where they apply; when an action is refused, the message says what blocks it and which record to fix.

Roles
=====

* **Distribution Admin** — settings, warehouse configuration, distributors, vehicles; everything a Supervisor and a
  Warehouse Keeper can do.
* **Supervisor** — opens the Business Day, approves retailers and cash differences, cancels pre-invoices and
  collections, creates Day Sales Orders, sees reports and Live Monitoring.
* **Warehouse Keeper** — loads vans (top-up), Start closing, validates van transfers, Stock done, counts vans,
  returns, reports damaged/lost goods.
* **Cashier / Accountant** — register cash handovers and later collections (Distribution Payments); the Accountant
  also invoices Day Sales Orders with the standard screens.
* **Auditor** — reads everything, changes nothing.
* Supervisors, Warehouse Keepers and Cashiers work only in their **allowed warehouses**.

1. Morning
==========

1. *Operations › Open Today's Business Day* (Supervisor). One Business Day per company and date; not on a public
   holiday.
2. *Master Data › Vehicles* › **Top-up** (Warehouse Keeper): choose the template, adjust quantities and confirm.
   This creates the distributor-day and a draft load transfer; validate the load transfer.

2. During the day
=================

* Sales (pre-invoices) and collections come from the distributor's phone. In the backend they are read-only.
* A Supervisor can **Cancel** a pre-invoice (reason required) while its day is not posted; a collection can be
  cancelled while its Business Day is open.
* Retailers proposed from the phone appear "To approve": **Approve**, or **Reject** › *Deactivate* or *Merge into
  existing retailer*. A deactivated retailer keeps its pre-invoices and balance. Merge moves every pre-invoice of the
  duplicate, also of closed Business Days, to the chosen retailer (amounts and states do not change). It is refused
  if some of them are outside your warehouses; a target in another region needs your confirmation, because the
  distributor who proposed the retailer may no longer see those debts on the phone.

3. Closing a distributor-day
============================

1. **Start closing** (Warehouse Keeper or Supervisor): the phone can no longer send sales for that day; the
   ``sold`` transfer (van → Delivery location) is created from the pre-invoices. Validate it at full quantity.
2. Count the van if needed (**Count van**, then **Apply van count**), return goods (**Return to warehouse**) and
   report damaged/lost goods (reason required; a Supervisor validates the scrap).
3. **Stock done** (Warehouse Keeper).
4. Cash: the Cashier registers the **cash handover** from the day (*Register cash handover*). If the money handed
   does not cover the cash expected (retailer credit explains its part), the day becomes **Pending** and the
   Supervisor gets a "Cash difference to review" activity; the Supervisor explains it with **Approve cash
   difference**. Later collections of the day are registered with *Register later collections* once closing has
   started (one payment per distributor and day, covering every collection of that day).
5. The day becomes **Cleared** when stock is done and cash is confirmed.

4. Day Sales Orders and closing the Business Day
================================================

1. On the Business Day: **Create Day SO** (Supervisor). One draft order per warehouse; days without sales are
   posted without an order. Pressing again with nothing new shows "Nothing to post".
2. Confirm the Day SO (Admin, Supervisor or Accountant); validate its delivery after the van transfers are done.
   A draft or sent Day SO can be cancelled (its days return to Cleared); a confirmed one cannot. Its warehouse,
   customer, company and pricelist cannot be changed. The delivery cannot be cancelled or shortened without a
   backorder; a return is accepted only while the Business Day is open.
3. **Close** the Business Day (Supervisor) when every distributor-day is posted, van transfers and Day SO deliveries
   are done and no collection of that day is unregistered. The message lists what still blocks it; records in
   warehouses you cannot see are only counted.

A van transfer cancelled because every sale of that day was cancelled does not block the close.

4. **Record correction** on a closed Business Day: the correction is created on an open Business Day and the closed
   day is never changed. Supervisor: extra sales order, transfer, scrap. Warehouse Keeper: transfer, scrap, van count
   (count the van first). Accountant: credit note of a Day SO invoice, or a money correction journal entry. The
   closed day's **Corrections** button lists them.

5. Reports and monitoring
=========================

*Reports*: Daily Distribution (also as PDF from the Business Day's Print menu), Van Stock, Cash Differences,
Retailer Balances & Aging, Sales Analysis, Damaged / Lost. Every report can be filtered by Business Day or date,
warehouse and distributor and exported from the list view.

*Monitoring › Live Monitoring* (Supervisor, Admin, Auditor): one card per distributor-day of open Business Days
with sales, cash collected and last sync; the **Van stock** link opens the vehicle's stock. A Business Day open
longer than the configured maximum shows an "Overdue" ribbon and supervisors get a daily activity.
The overdue count uses the company's working calendar timezone, so every user sees the same number of open days.

6. Vehicles and phones
======================

* **Changing a vehicle's home warehouse** (Distribution Admin) needs an empty van and no Open or Closing
  distributor-day. It is also refused while the van still has sales not transferred on a day that is not posted, or
  while a transfer from or to the van is neither done nor cancelled. The message names the days and transfers to
  finish first (DEC-116).
* **Blocking a lost or stolen phone** (*Master Data › Devices* › **Block device**, Distribution Admin) revokes its
  token at once. The supervisors of the distributor's home warehouse each get one *Distribution* activity, with the
  unsent count the phone last reported and when. A second block of the same phone is refused and creates nothing.
