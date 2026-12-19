# Customers, Units and the Customer Portal

## Customers list

**Customers** in the sidebar. Button **"Add Customer"**. Search "Search
customers by any field..." (company, contact names, phone, email, address).
Next to the search box is the status filter **Active customers** (default) /
**Inactive customers** / **All customers** — the same filter exists on
Vendors, Parts, Users and the customer's Units tab. Once the shop has at
least one customer group, a **Groups** filter appears right after it (see
"Customer groups" below). Columns: Company (the customer's group as a
small grey badge next to the name; address underneath), Name (main
contact; "Inactive" badge for deactivated), Phone, Email, **Current
Balance**, Actions → "Open". Rows are
clickable. The **Current Balance** column (and the balance on the customer
profile, the Payments and Estimates tabs, totals in the work-order history)
appear only for users with "View part costs inside WO"; a Senior mechanic
sees the customer without any amounts, and a paid work order is shown to
them as "completed". "Add Customer" needs "Create customers", the profile
Save button "Edit customers", "Portal Link" "Manage customer portal links".
The **Groups** button in the page header (create / rename / delete
customer groups) needs "Edit customers".

**Export** (button on the right of the search row) downloads the customer
list as **Excel (.xlsx)** or **CSV (.csv)**: every customer the current
search, status filter and Groups filter show — all pages, in the order on
screen. Columns: Company, Group, Contact, Phone, Email, Address, Active
(Yes / No), Current Balance. Contact / Phone / Email are the customer's
**main contact**. **Current Balance** is in the file only for users who
see that column on the page ("View part costs inside WO"). The file is
named customers_<date>.xlsx. The button needs the **"Run data exports"**
permission (Import / Export group in Settings → Roles) and is hidden
without it. This is a snapshot of what you are looking at — to move
customers into another shop use Sidebar → Import / Export instead (its
file has the import columns). Full rules: "Export button on the lists" in
the Settings help.

## Customer record

- The **Add Customer** dialog has: Company Name, **Group** (optional —
  see "Customer groups" below), **Default Labor Rate**
  (the shop default, usually "Standard", is preselected), Taxable, Pricing
  Scale, Override part selling price, Address and the Contacts block. All
  of them can be changed later on the Details tab.
- One record type for both companies and private clients. Rule: **"You must
  enter either Company Name or at least one contact with a name."**
- **Contacts** — any number; each has First/Last Name, Phone, Email; exactly
  one is the **"Main contact"** (shown in tables, default email recipient).
  There are no separate customer-level phone/email fields.
- **Address** — required (autocomplete).
- **Taxable** switch — "No" = tax exempt; it presets the Taxable toggle on
  the customer's work orders.
- There is no customer notes field; use attachments on the customer page if
  needed.

## Per-customer settings (summary card + Details tab)

- **Default Labor Rate** — pre-selected labor rate on this customer's WOs
  (on every new labor line). Chosen already in the Add Customer dialog at
  creation (the shop default, usually "Standard", is preselected there) and
  changeable later on the Details tab. Never empty: falls back to the shop
  default ("standard").
- **Pricing Scale** — which margin/markup scale prices parts on this
  customer's WOs ("Choose which pricing scale is applied to parts in work
  orders for this customer."). This is how one customer gets special parts
  pricing.
- **Override part selling price** — "Always use the scale, ignore part's
  selling price". Shows an "Override" badge on the summary card.

## Customer groups

A group is a label the shop makes up to sort its customers — "Fleet",
"Dealers", "Internal", "Walk-in", "Net 30" — so the Customers and Work
Orders lists can be narrowed to one kind of customer or cleared of another.

- **One group per customer**, or none ("No group"). Groups belong to the
  location: every shop has its own list of groups.
- A name is up to 60 characters and unique in the shop regardless of letter
  case — "Fleet" and "fleet" are the same group.
- A group only sorts and filters. It does not change prices, tax or the
  labor rate (special pricing for a customer is the **Pricing Scale**), and
  the customer never sees it: it is not printed on the PDF, in emails or in
  the customer portal. Reports are not split by group.
- The search box does not look for group names — to find the customers of
  a group use the **Groups** filter, not the search text.

**Giving a customer its group.** The **Group** dropdown is in the **Add
Customer** dialog and on the customer page → **Details** tab (saving it
there needs "Edit customers"): pick the group → Save. **"No group"** takes
the customer out of its group. The current group is shown as a grey badge
in the customer's summary card and next to the company name in the
Customers list.

**Where group names are created** — two places, use whichever is closer:

- **Right in the customer form**: Group → **"+ New group…"** → a field
  "New group name, e.g. Fleet" appears under the dropdown → type the name →
  save the customer. The group is created together with the customer and
  is in the dropdown from then on. If a group with that name already
  exists, the customer simply joins it — no twin is created. Leaving the
  name empty stops the save with "Enter a name for the new customer
  group."
- **Customers → "Groups"** (button in the page header next to Add Customer;
  needs "Edit customers") → the **Customer Groups** window: type a name →
  **Add group** (or Enter). The table lists every group with the number of
  its customers (active and inactive together). Move the mouse over a row
  for **Rename** (edit the name → Save; customers stay in the group and the
  new name shows everywhere at once) and **Delete**. A name that is already
  taken is refused: 'Group "Fleet" already exists.' Closing the window
  refreshes the page so the list shows the new names.

**Deleting a group** removes only the label: its customers stay in the list
with all their units and history, they just become "No group" (the
confirmation says how many customers that is). There is no undo — to bring
a group back, add it again and put the customers into it one by one.

**Groups filter.** It is on the Customers list and on all three tabs of the
Work Orders page, and it appears **only when the shop has at least one
group** — with no groups there is nothing to filter by, so the control is
not drawn. Click **Groups**, then:

1. Choose what to do with the ticked groups with the two buttons at the
   top of the menu: **"Show only"** (only customers of the ticked groups
   stay) or **"All except"** (everyone stays except the ticked groups —
   this is how a group is hidden). The line under the buttons says in
   words what the chosen one does.
2. Tick one or several groups. **"No group"** at the bottom of the list
   stands for the customers that are in no group.
3. Press **Apply**. The list reloads in place, and the button now reads
   what is shown — "Groups: Fleet", "Groups: Fleet, Dealers +1" or
   "Groups: all but Internal" — and is highlighted so an active filter is
   hard to miss.

**Clear** in the same menu (or **Reset** next to the filters) removes the
filter. It works together with the search box, the status filter and the
pages of the list. On the Work Orders page a work order belongs to the
group of its customer, so "Show only" with Fleet ticked leaves the work
orders, payments and estimates of Fleet customers and the totals count
only them.

**Import / Export.** The Customers file has a **Group** column: the export
writes each customer's group name, the import puts a new customer into the
group named there and creates the group if the shop does not have it yet
(an empty cell = no group).

## Customer page tabs

**Work Orders** (search, paid filter, date presets; footer totals Labor /
Parts / Total / Unpaid) · **Units** · **Payments** (payments across their
WOs; delete possible) · **Estimates** (WOs in estimate/quote status) ·
**Details** (the edit form + attachments).

**Current Balance** = Σ over active WOs of max(0, total − paid) — an
overpaid WO never offsets another one.

**Export on the customer page.** The Work Orders, Units, Payments and
Estimates tabs each have an **Export** button (next to Reset; on the Units
tab — next to Add Unit) that downloads the table of that tab as Excel or
CSV — everything the tab's search, filters and dates show, all pages. The
file is named after the customer, e.g. sunrise_transport_work_orders_<date>.xlsx.

- **Work Orders**: WO #, Status, Unit, Grand Total, Paid, Remaining, Date.
  Grand Total − Paid = Remaining (never below zero). This tab lists the
  customer's estimates too, so they are in the file as well (Status
  "Estimate") — filter that column out in Excel if you only need real
  work orders.
- **Units**: Unit #, Year, Make, Model, VIN, Mileage, Active, Created —
  year, make and model are separate columns in the file even though the
  screen shows them in one cell.
- **Payments**: WO #, Amount, Method, Notes, Date.
- **Estimates**: Estimate #, Status, Unit, Total, Date.
- The **unit page** has the same button on its Work Orders tab: WO #,
  Status, Grand Total, Paid, Remaining, Date for that one unit (file
  unit_<number>_work_orders_<date>.xlsx).
- Money follows the page: without "View part costs inside WO" the Work
  Orders file has no Grand Total / Paid / Remaining columns and a paid
  work order reads "Completed"; the Payments and Estimates tabs are not
  available at all. The Units file has no money in it.
- The Details tab has no table, so no Export button.
- Needs **"Run data exports"**, like every Export button on the lists.

Header buttons: **"Back"**, **"Portal Link"**, **"Create Work Order"**.

## Units (vehicles)

- Units are created either from the customer page — **Units tab → "Add
  Unit"** (needs the "Create/edit customer units" permission; a deactivated
  customer cannot get new units) — or from the **work order flow** ("+ Add
  Unit" next to the unit picker). Both open the same form.
- Fields: **Unit Number**, **VIN** (typing a 17-character VIN auto-fills
  Year, Make, Model, Type via the national VIN decoder), Year, Make, Model,
  Type, Mileage. License plates are not stored.
- Unit page tabs: **Work Orders** (full service history; "Show labor
  details" expands a card per job — description, hours badge, labor total,
  and a parts table with qty, price, per-line totals and a parts subtotal)
  and **Details** (edit, **Deactivate Unit** / **Activate Unit**,
  attachments, **Create Work Order**).
- **Recalls** button — checks NHTSA safety recalls for the unit (needs
  Year+Make+Model or a valid VIN). New recalls show a "NEW" badge; a nightly
  job also emails customers a recall digest automatically.
- **Annual Inspection** card shows the unit's latest DOT annual inspection
  with its **Valid until** date — an
  inspection lasts 12 months, the card turns yellow within 30 days of
  expiry and red once expired. **History** expands all previous inspections
  of the unit; each row has its own Download PDF. **Edit** (pencil) on the
  card and on every History row opens the saved inspection in the same
  dialog to fix it — unit number, date, carrier, inspector, VIN, checklist
  — and **Save Changes** updates that record and downloads the corrected
  PDF (needs the "Edit work orders" permission). Users with the "Delete
  work orders" permission can delete records. A new inspection can
  be created right here — the **Annual Inspection** button in the unit
  header (and the **Inspection** button on each row of the customer's
  Units tab) opens the same dialog as the work order editor, prefilled
  with the unit's VIN, its unit number and the customer as the carrier.
  The **Unit Number** in the dialog is what the report prints as "Fleet
  Unit Number"; changing it there affects only this inspection, not the
  unit card (to rename the unit itself use the Details tab).

## Customer portal

- Staff send access from the customer page: **"Portal Link"** → enter one or
  more emails → the customer gets a "Your Customer Portal" email. The link
  is valid **30 days** and auto-renews while in use; re-sending usually
  keeps the same link.
- The customer sees tabs: **Work Orders** (with totals, paid, balance; each
  opens a detailed view with a Download PDF button), **Vehicles** (clicking
  one filters the other tabs; per-vehicle **Recalls** check), **Payments**,
  **Authorizations** (history of approvals/declines), **Maintenance Files**
  (quarterly maintenance PDF per vehicle: pick Quarter + Year → Download
  PDF).
- **Search.** One search box sits above the tabs and searches the tab that
  is open, as the customer types (no button to press). The words stay when
  the customer switches tabs, so "105" typed on Vehicles also narrows Work
  Orders to that truck. What it looks at:
  - **Work Orders** — the WO number ("8301" or "#8301"), the vehicle (unit
    number, VIN, year, make, model, type), the job descriptions, part
    numbers and part names, the status, the date as shown (03/05/2026, or
    just 3/5) and the total ("528.35").
  - **Vehicles** and **Maintenance Files** — unit number, VIN, year, make,
    model, type.
  - **Payments** — WO number, date, method, amount, note.
  - **Authorizations** — WO number, whole WO / labor number, status, date,
    comment.

  Several words narrow the result — every word must be found ("volvo
  brake" = brake jobs on the Volvo). Letter case does not matter, and unit
  numbers and VINs are found without their dashes and spaces ("t105" finds
  "T-105"). When nothing matches, the list says so (e.g. 'No vehicles match
  "brake".') with a **Clear search** link; **Clear** next to the box does
  the same. The search works together with the vehicle filter and with
  **Show more**. A customer only ever searches their own records.
- **Unit numbers — the one thing a customer can change.** On the
  **Vehicles** tab every unit number has a pencil (a vehicle without a
  number shows "Add"): click it → type the number → **Save** (or Enter;
  Esc / Cancel leaves it as it was). The customer sees "Unit number saved."
  and the new number shows at once in the shop too — on the unit, in work
  orders, in every search and on the PDF. This is meant for fleets: the
  shop often creates a truck from a VIN scan with no number, and the fleet
  knows its own truck numbers. Rules: up to 30 characters; a vehicle that
  has no VIN cannot be left without a number ("This vehicle has no VIN, so
  it needs a unit number."); only active vehicles of that customer can be
  changed. Every change is written to Reports → Activity Journal: source
  "portal", user "<customer name> (customer portal)", with the old and the
  new Unit #. The shop can always correct the number on the unit's Details
  tab.
- Everything else in the portal is **read-only** (the footer says "You can
  set your own unit numbers on the Vehicles tab. Everything else here is
  read-only — to change it, please contact the shop."): VIN, year, make,
  model, mileage, contacts and work orders are changed by the shop.
- Approving/declining work happens through the separate **authorization
  email link** (see the Work Orders doc), not through the portal — the
  portal only shows the history.

## Deactivating

Customers and units are deactivated (soft), never deleted — history stays.
The single exception is the system customer "NEW Customer": its stray units
that carry no history at all are deleted by the nightly cleanup (see below).
There is no customer merge feature.

- **Finding an inactive one**: Customers list → status filter **Inactive
  customers** (or **All**); on a customer page → **Units** tab → **Inactive
  units**. Inactive rows carry a grey **Inactive** badge.
- **Activating back**: open the customer → **Activate Customer**; open the
  unit → **Details** → **Activate Unit**. Everything (history, units,
  balances) is where it was.
- Inactive customers and units are hidden from work-order pickers, the
  mobile app and the customer portal until activated.

## "NEW Customer" (system customer)

If mechanics use VIN scanning in the mobile app, the shop gets a technical
customer named **"NEW Customer"**. When a mechanic scans a VIN that is not
in the system yet, the unit is created under it automatically so work can
start immediately. This customer **cannot be deactivated** — instead, move
its work orders to the real company with the **Transfer** button on the WO
page (the unit follows the work order automatically, and labor rates, part
prices and the tax flag are recalculated for the real company).

Nobody has to tidy "NEW Customer" up by hand: **every night** the system
deletes the stray units under it — units that have **no work order (or
estimate), no calendar appointment, no annual inspection and no attached
file**. Anything scanned or edited in the last 6 hours is left alone, so a
VIN a mechanic has just scanned is never touched. A unit that has a work
order stays until the office transfers that WO. After the Transfer the
original unit left behind under "NEW Customer" (deactivated when the
Transfer created a copy for the real company, or simply no longer linked
when the company already had that VIN) is deleted the next night — unless
it still has attached files, an annual inspection or an appointment of its
own, which Transfer does not move; move or delete those first. Deleted
units are listed in Reports → Activity Journal (source "System", user
"Nightly cleanup") with their VIN, unit # and id. Only the system customer
is cleaned this way — an ordinary customer that merely happens to be named
"New Customer" and its units are never touched.
