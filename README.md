<p align="center">
  <img src="assets/tallyflow_logo.png" alt="TallyFlow logo" width="120" />
</p>

<h1 align="center">TallyFlow</h1>

<p align="center">
  <b>Add bills and pay suppliers in Tally Prime from a simple Windows app</b><br/>
  <i>Developed by <b>ThoorigAi</b> — Colour Your Future through Intelligent Accounting Automation</i>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Release-v2.0.15%20Universal%20Windows-blue" alt="Release v2.0.15" />
  <img src="https://img.shields.io/badge/Architecture-FastAPI%20%2B%20React%2019%20SPA-009688?logo=fastapi&logoColor=white" alt="FastAPI + React Architecture" />
  <img src="https://img.shields.io/badge/Desktop-Native%20Edge%20WebView2-blue?logo=microsoftedge&logoColor=white" alt="Edge WebView2" />
  <img src="https://img.shields.io/badge/Installer-1--Click%20Inno%20Setup-purple" alt="1-Click Installer" />
  <img src="https://img.shields.io/badge/Tally%20Prime-XML%20Server%20(port%209000)-green" alt="Tally Prime XML server" />
  <img src="https://img.shields.io/badge/Security-JWT%20%2B%20PBKDF2%20%2B%20Roles-blueviolet" alt="Security & roles" />
  <img src="https://img.shields.io/badge/MCA%20Rule%203(1)-Audit%20Log-orange" alt="MCA Rule 3(1)" />
  <img src="https://img.shields.io/badge/Tests-202%20Python%20%2B%2040%20frontend%20passing-brightgreen" alt="Tests passing" />
</p>

---

## 📌 Overview

**TallyFlow** is a Windows app for entering purchase bills and supplier payments into **Tally Prime** (through Tally's XML server, port 9000 by default), with user logins, an MCA Rule 3(1) audit log, and keyboard use like Tally.

* **1-click Windows installer** (`TallyFlow_Universal_Setup_v<version>.exe`). No Python, Node.js or command line needed on accountant PCs, and no administrator rights.
* **Native desktop window** (Microsoft Edge WebView2), with a fallback to the default browser.
* **Updates itself** from GitHub Releases: it asks **Install now / Later** at start-up (required updates show only **Install now**).
* **Works with licensed Tally Prime and TallyPrime EDU** (EDU date limits are handled automatically).
* **Any setup:** Tally on the same PC, on an office server (LAN), on any port, or several Tallys on one PC.
* **Keeps working when Tally is offline:** bills and payments are saved and posted when Tally is back.
* **Bill images and payment proofs:** attach the supplier's invoice (photo or PDF) to a bill, and a UTR screenshot / cheque photo / bank advice to a non-cash payment.
* **Cash rules:** one cash payment above ₹10,000 is always refused; when a supplier's cash for the day goes above ₹10,000 (Income Tax s.40A(3)) the user must confirm a notice, and a **Cash report** lists those days for the CA.
* **TDS on supplier bills (off until an administrator switches it on per company):** PAN per supplier, a Section 393 selector on Add Bill with the rate, limit and reason shown, a TDS Payable line in the Tally voucher, the PAN's yearly totals read from Tally, and a **TDS register** with an Excel for the CA. See [docs/TDS_User_Guide.md](docs/TDS_User_Guide.md). Rates and limits must be confirmed by your CA.
* **Safe by design:** warns before posting the same supplier bill twice, never posts an offline entry twice, and never types into the wrong window.
* **Program files** in `%LOCALAPPDATA%\Programs\TallyFlow`, **your data** in `%APPDATA%\TallyFlow` (see [Data and log files](#-data-and-log-files)).

---

## 🏗️ How It Fits Together

```mermaid
flowchart TD
    subgraph ClientPC["💻 Windows PC"]
        subgraph DesktopApp["🖥️ TallyFlow"]
            WebView["Edge WebView2 window"]
            FastAPI["Built-in API server<br/>(127.0.0.1:8000)"]
            LocalDB["Users, audit log, saved-offline entries<br/>(%APPDATA%/TallyFlow/.state)"]

            WebView <-->|"REST / JSON (signed-in token)"| FastAPI
            FastAPI <-->|"SQLite"| LocalDB
        end

        subgraph TallyERP["📊 Tally Prime"]
            TallyServer["Tally XML server (port 9000, or the one you chose)"]
            Company1["Company books"]
            Company2["Company books"]

            TallyServer <--> Company1
            TallyServer <--> Company2
        end

        FastAPI <-->|"XML over HTTP"| TallyServer
    end
```

---

## ✨ What's New

### v2.2.7

* **Money with no invoice or bill.** On **Receipt** and **Payment**, choose **No invoice** / **No bill** for a loan, the owner's own money, rent, salary, bank interest and so on: pick the ledger (or type a new one and choose its group), the bank or cash, and the amount. It is posted as a Receipt / Payment straight to that ledger (a Contra between your own accounts). A warning says there is no invoice / bill, and it asks again before saving. Customers and suppliers are refused there: their money goes against an invoice or bill. Cash limits apply as elsewhere.
* **Bill number is optional on Add Bill.** Left empty, TallyFlow warns, asks, and gives the bill an **NB-** reference so it can still be paid. A bill **with GST** still needs the supplier's bill number.
* A receipt with no invoice picked (an advance) now says so and asks before saving.

### v2.2.6

* **Bank reconciliation is simpler.** The top of the screen is now one sentence (for example *93 entries are not in Tally yet. 2 suggestions are waiting for you. nothing unexplained*), four buttons (**Settle deposits**, **Settle payments**, **Finish month** and **More ▾**) and four boxes that are also the filters: click **Not in Tally**, **Suggested**, **Matched** or **Not in the bank** to show only those lines, click it again to go back. The books / bank / difference figures are one click away under *Show the full figures*. The six filter buttons are gone; *To look at* and *All lines* remain beside the search box. **Bank only** and **Books only** are now called *Not in Tally* and *Not in the bank*.
* **More ▾** holds everything used less often, in groups: *Not in Tally (Excel lists)* and *Add a statement*, *Look back* (Posted batches, Remembered, BRS, Excel) and *Match again*, *Close* and *Delete this reconciliation* (red).
* **Invoices (money in) and Bills (money out) as separate Excel files.** From **More ▾** download *invoices - money in*, *bills - money out* or both in one file: a working list of the bank lines not in Tally. **Import filled template** has been removed from the screen.
* **New company** is now only on **Today**, **Add Bill** and **Add Invoice** (removed from Bank reconciliation and Import from Excel).
* **Add a new bank from the Receipt screen.** Under *Into bank account*, **+ Add a new bank** creates the bank ledger in Tally (with its opening balance) and selects it. Administrators only.
* **Numbered pages.** The list shows 10 lines a page (or 25 / 50) with page numbers 1 2 3 ... at the bottom. The search box looks through every line, not only the page on screen, and starts again at page 1.

### v2.2.5

* **Undo of a no-match import now removes the invoices and bills too.** Undo in **Posted batches** deletes the Receipts / Payments and the invoice or bill that import posted (each by its MasterID, and only while nothing else is paid against it). If one cannot be deleted, it says so, stays in Tally, and Undo can be tried again. Checked live: invoice, bill, receipt and payment all gone from Tally.
* **The no-match template handles bills with TDS deducted.** Two new columns, *Bill amount before TDS* and *TDS rate*, and **Deduct** in the TDS column (with the TDS section code). TallyFlow works out the TDS exactly as Add Bill does and checks that the bill less TDS is what the bank paid (a bill of Rs. 50,000 at 2% against a bank payment of Rs. 49,000 posts the expense Rs. 50,000, TDS Payable Rs. 1,000, the supplier Rs. 49,000 and the Payment). Checked live. An older template without the new columns is still read.
* **Create Company works on a slow Tally.** It typed "C" before Tally's Company menu had opened, so the Company Creation screen never appeared. It now waits for each screen to settle (and tries twice) before typing anything. Checked live on an administrator Tally.

### v2.2.4
* **No-match template (bank reconciliation).** **No-match template** downloads one Excel file of every bank line not in Tally: *Invoices (money in)* and *Bills (money out)*, with the bank's date, amount, UTR and narration already filled in (grey) and a guess of who it is. You add the customer / supplier (pick from the list, or type *Yes* for a new one), the ledger and the bill number. **Import filled template** checks every row first (nothing is posted), then each ready row posts the invoice (or bill) in Tally and the Receipt (or Payment) from the bank line against it, with the bank's date and UTR; the bank line is matched. Each import is a batch in **Posted batches** (Undo deletes the Receipts / Payments by MasterID; in v2.2.5 it deletes the invoices and bills too).
* **Names are matched as whole words.** PRIYA is no longer found inside PRIYADHARSHINI, and Kumar / Devi / Singh alone never name a person. A spelling slip is still suggested, more carefully.
* **Part payments no longer lean on an unposted line.** A part payment planned against what an earlier, unticked instalment would leave on the invoice says so, ticking it ticks the earlier line too, and it is refused unless that line is posted with it.
* Smaller fixes: the local Receipt register keeps the Round Off credit; ledger postings carry the UTR from the narration and are undone by the MasterID Tally returned; the books-start date is not cached when Tally is offline; Receive from a bank line needs the bank-reconcile permission too, and only an administrator creates a bank account.
* **Guide and test report:** `TallyFlow_Bank_Reconciliation_Guide_and_Test_Report.pdf` (how bank reconciliation works, with screenshots, and every test).

### v2.2.3
* **Bank reconciliation: settle in bulk.** **Settle deposits** posts the receipts of all deposits that match one open invoice (same amount, and the customer's name in the narration); **Settle payments** does the same for supplier bills. Each receipt / payment carries the bank's date, UTR / cheque number and way of payment. A match by amount alone is not ticked for you. A deposit a few paise off its invoice is closed with a small write-off or round-off. **Money in / Money out** buttons show one side of the statement.
* **Part payments and one deposit for several invoices.** An instalment goes against the customer's oldest open invoice (what is left stays due); one deposit that covers several invoices is split oldest first, one Receipt per invoice with the same UTR. Both are ticked by you, never automatic.
* **TallyFlow remembers (per company).** Which payer pays for which customer, and which payer / payee goes to which ledger (Rent, Salaries...). The next time it is a sure match, or one click to post to the remembered ledger. **Remembered** lists everything learned, with **Forget**.
* **Undo a batch.** Every Settle is a batch; **Posted batches** (or **Undo this batch** in the result) deletes, in Tally, exactly the vouchers it posted (each by its MasterID, never by number) and the bank lines are "not in Tally" again.
* **Add a bank account from the bank screen** (with an opening balance suggested from the statement), and **Create company** is reachable from Bank reconciliation and Import.
* **TMB / UPI / NEFT statements:** the UTR in the narration is used when the Chq. No. column holds a short number; "Chrgs" is bank charges; a small spelling slip in a customer's name is only suggested.
* **Import:** a date before the company's *Books beginning from* date is reported as a problem before anything is sent to Tally. **What to Collect** has one calendar for the date range.
* **Live-test report:** `TallyFlow_Bank_Reconciliation_Live_Test_Report.pdf` (screenshots of the tests in a licensed Tally Prime).

### v2.1.7
* **Launch Tally button.** When Tally Prime is offline the header shows **Launch Tally**: it starts Tally Prime on this PC, then watches until it answers. It starts only the Tally install that served TallyFlow before (or the only one installed), and never when some Tally is already open or when it cannot tell which one to use; it then says why.
* **The company list follows Tally within a few seconds.** A company closed or opened in Tally shows up (or goes) within about 6 seconds, there is a **Refresh companies** button in the header, and a red notice under the menu says when the company you were working in is closed in Tally (and which company TallyFlow moved to) or when no company is open. While Tally is offline the names say *(last known, Tally offline)*.
* **No advance payments to suppliers.** Pay Bill needs an unpaid bill and the amount cannot be more than what is due on it (a TDS bill: after TDS). The same rule is checked on the server, for payments saved offline and for edits in Pending.
* **Supplier Statements: Excel.** *Excel* (this supplier) and *All suppliers*: a summary, every bill (status, due date, GST, TDS), every payment and return, payments not against a bill, the ledger, and what is still waiting in Pending. The timeline has numbered pages (1 2 3 ...) at the top and bottom, 5 / 10 / 25 bills per page.
* **What to Pay shows two views**, *Unpaid bills* and *Government TDS*, instead of a mixed list; the cards follow the view.
* **Alignment:** table headers line up with their values (Unpaid Invoices, Customer Statements, What to Pay); a one-line invoice fills its row.

### v2.1.6
* **GST on a bill no longer needs TDS.** The GST rate, *Included / Extra* and *Same state: CGST + SGST / Other state: IGST* are on Add Bill for every company; the TDS box shows only where TDS is switched on. The split is kept when you edit the bill and when a bill saved offline is posted later.
* **What to Pay is up to date straight after Edit or Delete.** The list could show the old row for a few seconds after a change; it now reads Tally again.
* **Customer-only users** (Add Invoice / Customers without the supplier screens) now open on Add Invoice, Receive Payment or Customers after sign-in, not on an "Access Restricted" page.
* **No red "Company is not open" message** when Add Bill first opens.
* Checked on live Tally: CGST + SGST and IGST vouchers balance, and TDS (2% rent, 20% without PAN, below-limit and GST-included cases) is calculated on the amount before GST.

### v2.1.5
* **CGST + SGST or IGST on a supplier bill.** When you pick a GST rate on Add Bill, choose *Same state: CGST + SGST* or *Other state: IGST*. Tally gets the GST in its own ledgers (*Input CGST*, *Input SGST*, *Input IGST*; an Input ledger you already have is used, otherwise it is created under Duties & Taxes), so the expense carries only the amount before GST and your GST return picks the tax up. Editing the bill in What to Pay, or posting it from Pending, keeps the split. Bills saved earlier, and bills where you do not choose, are posted as before.
* **A clearer Preview.** It is now just *Preview*, and reads top to bottom: amount before GST, CGST + SGST (or IGST), bill total, TDS, **You pay the supplier**, then *Entries made in Tally* (Dr / Cr).
* **Removed** from the TDS box: *Use a different rate for this bill* and *Company bears the tax (gross-up)*. TDS always uses the rate of the chosen category, on the amount before GST.
* **TDS box tells you what is missing** (for example "TDS is worked out once you give the supplier name, the bill amount, the TDS category") instead of staying blank.
* **Layouts.** Add Invoice and Receive Payment no longer squeeze a step into a narrow column on screens under 1536 px; Add Bill is two columns there. What to Pay, Unpaid Invoices and Customer Statements use the full page width. The Shortcuts button moved to the footer. Unpaid Invoices, Customer Statements and the Pending history have search and paging; the TDS page has a company picker; the Audit Log shows a full detail line when you click it.
* **Fixed:** a hook-order error on Supplier Statements.

### v2.1.4
* **Unpaid Bills is now What to Pay.** One screen for what the company has to pay: every open supplier bill (Pay now, attachments, **Edit** and **Delete**, as before) plus the TDS not yet paid to the government. It has a search box, sorting, pages of 25 / 50 / 100 and Excel. The old *Unpaid Bills* link and **Alt+3** open it. People who only had the *Unpaid Bills* permission see the supplier bills (never the TDS rows).
* **TDS and Supplier PAN are one menu item,** **TDS**, with two tabs: *Register and report* and *Supplier PAN*. **Lists ▾** is now What to Pay · Supplier Statements · TDS.
* **GST included / extra.** On Add Bill, next to the GST rate: *Included* (the amount you type already holds the GST) or *Extra* (the GST is added on top: ₹12,000 at 5% gives a ₹12,600 bill). The preview shows which.
* **Everything on one screen.** Add Bill (with the TDS box), Pay Bill, Add Invoice and Receive Payment now fit a 1920 x 1080 screen without scrolling: wider page, three columns, company in the title row. The TDS answer keeps its "why, year total and notes" one click away.
* **Bills & Payments report:** the *By supplier* and *Bills* lists have a search box, clickable column headers and pages of 25 / 50 / 100. The totals at the top always cover everything; the PDF and Excel follow the dropdown filters.
* The frontend of v2.1.1 and v2.1.2 was out of date (the screens of v2.1.0 with the newer engine); v2.1.3 and v2.1.4 are built from the current screens.

### v2.1.3
* **Edit and delete on the Customers side.** In **Customer Statements** and **Unpaid Invoices**:
  * **Delete a receipt:** the invoice it settled is open again.
  * **Delete an invoice** that has nothing received against it. Its number is never given out again.
  * **Edit an invoice** (date, lines, GST, credit days) that has nothing received against it. The customer and the invoice number stay. The old invoice is replaced in Tally by the new one; if Tally refuses the new one, the old one is put back.
  * **Edit a receipt** (amount, date, how it was received, bank and reference). The customer and the invoice stay. A receipt with TDS or a write-off can be deleted but not edited.
  * Every change asks first, is done in Tally by the voucher's own id (never by number), and is written to the audit log with the before and after.
  * Invoices and receipts **waiting in Pending** can now be edited too (the **Edit** pencil on the Pending screen).
* **No TDS anywhere until it is switched on.** For a company that does not use TDS, the TDS master button in Settings and the TDS and Supplier PAN items in the Lists menu are hidden for everyone, administrators included. Switch it on under **Settings ⚙️ → Rules → TDS**.

### v2.1.2
* **What to Pay** (under **Lists ▾**): one list of what the company has to pay, soonest first: open supplier bills plus TDS deducted but not yet paid to the government (tick a month as paid). Filters (Suppliers, Government, Late, Due this week), Excel, and **Pay now** opens Pay Bill filled in. GST payable, salary, rent and the bank balance are not included yet. TDS due dates are the usual ones (7th of the next month, 30 April for March): confirm them with your CA.
* **Deduct TDS on this bill? Yes / No.** On Add Bill, **No** is one click (recorded as "Not deducted"); **Yes** opens the TDS choices. The starting choice can be set per company (**Settings ⚙️ → Rules → TDS**) and per supplier (**Supplier PAN → Edit**); a warning shows on **No** when the supplier already had TDS this tax year.
* **The bill preview shows GST and TDS:** the TDS Payable credit line, the GST included, the amount before GST, the TDS rate and base, and the amount payable to the supplier.
* **Customers pages:** Unpaid Invoices has a *Due this week* total and age buttons (0-30, 31-60, 61-90, 90+ days); Customer Statements show *Oldest late* and *Last received* (and how fast a customer usually pays); Add Invoice lines are compact rows.

Older changes are in the [GitHub releases](https://github.com/thooriga-pravina/TallyFlow/releases).

---

## ⌨️ Using TallyFlow from the Keyboard

You can enter a whole bill or payment without the mouse. Press **Ctrl + /** in the app to see this list at any time.

| Key | What it does |
| :--- | :--- |
| **F9** or **Alt + 1** | Add Bill (Purchase, as in Tally) |
| **F5** or **Alt + 2** | Pay Bill (Payment, as in Tally) |
| **Alt + 3 / 4 / 5 / 6 / 7** | What to Pay / Supplier Statements / Audit Log / Pending (saved while Tally was offline) / Reports |
| **F8** | Add Invoice (Sales, as in Tally) |
| **F6** or **Alt + 8** | Receive Payment (Receipt, as in Tally) |
| **Alt + 9 / 0** | Unpaid Invoices / Customer Statements |
| **Enter** | Next field. On the last field it moves to the **Save / Post** button; press Enter again to post. Enter in a field never posts by itself. |
| **Shift + Enter** | Previous field |
| **↑ / ↓** | Move through the supplier, item, group or bill list |
| **Enter** (in a list) | Pick the highlighted entry and move on. If nothing is typed, nothing is picked, so you cannot post to the wrong party by accident. |
| **C / U / B / N** | Payment method on Pay Bill: Cash, UPI, Bank (cheque) or NEFT/RTGS (or use ← / →) |
| **Ctrl + S** or **Ctrl + Enter** | Save / post the current form |
| **Esc** | Close a list or a dialog |
| **Ctrl + /** | Show all shortcuts |

The cursor is placed in the first field whenever you open a screen. The keys are also shown next to each tab and in the menus.

**Top bar:** **Suppliers | Customers**, then that side's two daily screens (Add Bill · Pay Bill, or Add Invoice · Receive Payment), **Lists ▾** (What to Pay · Supplier Statements · TDS, or Unpaid Invoices · Customer Statements), **More ▾** (Reports, Audit Log) and **Pending** on the right (highlighted with a count when entries are waiting). The open page's name is shown on its menu.

---

## ⚡ Quick Setup: Two Ways to Run

### Method 1: The 1-Click Desktop Installer (recommended)

No Python, Node.js, Git, or terminal commands are needed.

1. **Download the installer**
   * Get the latest `TallyFlow_Universal_Setup_v<version>.exe` (~52 MB) from the [GitHub Releases page](https://github.com/thooriga-pravina/TallyFlow/releases).
2. **Run setup**
   * Double-click the installer. No administrator rights are needed.
   * If Windows SmartScreen shows "Windows protected your PC", click **More info ➔ Run anyway** (the installer is not code-signed yet).
   * Click **Next ➔ Install**. It creates a **TallyFlow** desktop shortcut and Start-menu entry.
   * The last page has a ticked **Launch TallyFlow** box: leave it ticked to open the app right away, or untick it to just finish.
3. **Open the app**
   * Double-click **TallyFlow** on the desktop.
   * The first start after an install or update can take up to a minute while Windows Defender scans the new files.
   * TallyFlow finds Tally Prime and connects to it. If Tally is closed, see [When Tally Prime is closed](#when-tally-prime-is-closed).
   * TallyFlow starts only when you open it (not with Windows), and only one copy runs at a time: opening it again brings the open window to the front.
   * **First sign-in:** user `admin`, password `Admin@2026Secure`. You must change it before you can work (see [Sign-in](#-sign-in)).
4. **Updates install themselves.** See [Automatic Updates](#-automatic-updates).

> **Tip:** start Tally Prime normally, **not** with *Run as administrator*. Windows does not let TallyFlow create companies in a Tally that runs as administrator.

---

### Method 2: From the source code (developers)

#### 1. Prerequisites
* **Windows** 10 / 11 / Server (64-bit).
* **Python** 3.10 or newer ([download](https://www.python.org/downloads/); tick "Add python.exe to PATH").
* **Node.js** 18+ and npm (only to change the frontend).
* **Tally Prime** (any version, including TallyPrime EDU) with its XML server enabled.

#### 2. Get the code
```powershell
git clone -b main https://github.com/thooriga-pravina/TallyFlow.git
cd TallyFlow
pip install -r requirements.txt

# Only if you change files under frontend/src:
cd frontend
npm install
npm run build
cd ..
```

#### 3. Run
* **Desktop app (recommended):**
  ```powershell
  python desktop_app.py
  ```
  Starts the built-in server and opens the TallyFlow window.
* **Browser launcher:**
  ```powershell
  .\start_production.bat
  ```
  Pulls the latest code from `main`, installs missing Python packages (again whenever `requirements.txt` changes), finds Tally Prime, starts the server on port 8000 and opens your default browser.

---

## 🔌 Connecting to Any Tally Prime Setup

TallyFlow connects to Tally Prime through Tally's built-in XML server.

### Step 1: Enable the XML server in Tally Prime
1. Open **Tally Prime**.
2. Press **F1 (Help) ➔ Settings ➔ Connectivity**.
3. Set:
   * **TallyPrime acts as**: `Both` (or `Server`)
   * **Enable ODBC**: `Yes`
   * **Port**: `9000` (default)
4. Restart Tally Prime and open your company.

### Step 2: Connecting across different setups
TallyFlow finds every Tally Prime running on the PC and the port each one uses. The header shows which one is in use, e.g. **TALLY PORT 9000 ONLINE**.

* **One Tally Prime running (most PCs):** used automatically, whatever its port. No setup needed.
* **Two or more Tally Prime running** (e.g. TallyPrime and TallyPrime EDU):
  * Each Tally must use its **own port** (e.g. `9000` and `9001`; F1 ➔ Settings ➔ Connectivity).
  * After you sign in, a **Choose Tally Prime** window lists each Tally with its port, install folder and open companies. Click **Use this Tally**.
  * Your choice is remembered; TallyFlow asks again only if that Tally is not running next time.
  * Two Tallys cannot share one port (the second one's XML server does not start). TallyFlow warns about such a Tally; give it another port and restart it.
* **Switching later:** **Settings (⚙️) ➔ Tally Prime Connection ➔ Use this Tally** on another one. All screens reload from the new Tally.
* **Tally on an office server (LAN):** in **Settings (⚙️)**, enter the server address and port under *Tally on another PC or a custom port*, then click **Connect**.

Every switch is recorded in the audit log (`TALLY_CONNECTION_SWITCHED`). The chosen Tally is saved in `%APPDATA%\TallyFlow\.state\tally_connection.json`, together with the install folder (`tally.exe`) it runs from.

### When Tally Prime is closed
Opening TallyFlow's screens **never starts Tally**. When TallyFlow opens and no Tally Prime is running, it may open Tally once for you, and only when it knows which Tally is the right one:

| Situation | What TallyFlow does |
| :--- | :--- |
| You chose a Tally before | Opens **that same install** (the folder it ran from), so it comes up on the same port with the same companies. |
| Only one Tally Prime is installed on the PC | Opens it. |
| Two or more installs and no saved choice | **Opens nothing.** It does not guess. Open the right Tally yourself; TallyFlow then finds it. |
| Another Tally is already open (but not the chosen one) | Opens nothing, so two Tallys do not clash on a port. The message tells you to choose that Tally in **Settings** or close it. |
| The chosen Tally is on another PC (LAN server) | Opens nothing. Start Tally on that PC. |

TallyFlow never opens more than one copy: if it has just opened Tally, it waits for it instead of opening it again.

If Tally cannot be reached, TallyFlow shows the companies it last saw in that Tally, or **No company open in Tally Prime** if it has never seen any. It never shows made-up company names.

---

## 🧾 Adding, Editing and Paying Bills

* **Add Bill (F9):** company, supplier, bill number, date, item / expense, Tally group and amount. The right-hand panel shows exactly what will be posted.
* **Duplicate-bill warning:** if this supplier already has a bill with the same number in Tally (paid or unpaid; case and spaces ignored), TallyFlow shows **"This bill is already in Tally"** with its date and amount:
  * **Change bill number** (default) returns to the bill number field; nothing is posted.
  * **Post anyway** posts it (for the rare supplier who really reuses a number).
  * If Tally cannot be asked at that moment, the bill is posted normally (the check never blocks your work).
* **What to Pay (Alt+3):** every open bill and the TDS still to be paid to the government. **Pay now** opens Pay Bill for a bill; the pencil **edits** and the bin **deletes** the bill in Tally. Paid or part-paid bills cannot be edited or deleted. Bills entered directly in Tally show no entry time (TallyFlow does not invent one).
* **Pay Bill (F5):** pick the bill (or leave it empty for an advance), method (Cash / UPI / Cheque / NEFT-RTGS), bank and reference. Paying more than the bill is split automatically into *bill cleared + advance*.
* **Supplier Statements (Alt+4):** every bill and payment of a supplier with running balance.
* **Audit Log (Alt+5, admins):** every action, with **Download PDF** and **Export Excel**.

---

## 📎 Bill Images and Payment Proofs

* **Add Bill:** *Bill image or PDF* (optional) under the amount. **Pay Bill:** *Payment proof* (optional), shown only for UPI, cheque and NEFT/RTGS (not for Cash).
* **Files:** JPG, PNG or PDF, **up to 10 MB each**, up to 10 per entry. The real content is checked, so a renamed `.exe` is refused. Big phone photos are made smaller automatically; PDFs are kept exactly as uploaded.
* **Viewing:** the 📎 icon (with the number of files) on **What to Pay**, **Supplier Statements**, **Pending** and the **Audit Log** opens the file inside TallyFlow, with **Download**. From What to Pay you can also **Add file** or **Replace** a file later.
* **In Tally:** the voucher narration gets a reference such as `[Doc: TF-ATT-1A2B3C4D]`, so a voucher seen in Tally can be matched to its file.
* **Proof it was not changed:** every file gets a SHA-256 fingerprint, shown under the file and written to the audit log (**File attached / replaced / viewed**).
* **Never deleted:** a replaced file is kept as a previous version; when a bill is deleted, its files are kept and marked *bill deleted*.
* **Who can see them:** only users with access to that company, after signing in.
* **Saved while Tally is offline:** the files are stored at once and the reference is added when the entry is posted.

Files are stored on the TallyFlow PC (not in Tally):

```
%APPDATA%\TallyFlow\attachments\<Company>\<year>\<month>\BILL_<bill no>_TF-ATT-xxxxxxxx.pdf
%APPDATA%\TallyFlow\attachments\<Company>\<year>\<month>\PAY_<bill no>_TF-ATT-xxxxxxxx.jpg
```

Each update backs up new files to `%APPDATA%\TallyFlow\backups\attachments\`. **Settings (⚙️)** shows how many files and MB are stored (administrators).

---

## 💵 Cash Rules

**1. Single cash payment limit (always enforced)**
* One cash payment **above ₹10,000 is refused for every user, administrators included**, for every supplier. There are no exceptions and no override.
* Exactly ₹10,000 is allowed, and several payments of up to ₹10,000 are allowed (e.g. ₹10,000 three times on the same day).
* Applies everywhere: Pay Bill, payments saved while Tally is offline, and editing a waiting payment on **Pending**.
* Message: *"A single cash payment cannot be more than Rs. 10,000. Pay this amount by UPI / NEFT / cheque, or split it into separate payments."*

**2. Day notice (Income Tax section 40A(3))**
* Section 40A(3) counts the **total cash paid to one person in one day**: cash above ₹10,000 in a day may be disallowed as an expense, even when each payment is ₹10,000 or less.
* When a cash payment would take a supplier's cash for that day above ₹10,000, Pay Bill shows **"Cash above the day limit"** with the total (e.g. *₹30,000 = this payment ₹10,000 + ₹20,000 earlier*). The user ticks **"I understand — post in cash anyway"** and clicks **Post in cash**, or **Change the payment**.
* Each confirmation is written to the audit log (*Cash above day limit (confirmed)*, with the user, supplier, date and total).
* The day's total counts cash already **in Tally** (any Cash-in-Hand ledger, also entries made in Tally by hand) and cash payments **waiting offline**.
* On **Pay Bill** with **Cash**, a box always shows the single limit and the cash paid to the supplier on that date so far.

**3. Cash report for your CA (Audit Log ➔ Cash report, administrators)**
* Lists every supplier paid **more than ₹10,000 in cash on one day** in the chosen period: date, supplier, number of cash payments, total cash, and who confirmed the notice in TallyFlow (*"entered in Tally"* if it was not paid through TallyFlow).
* Read directly from Tally, so payments entered in Tally by hand are included. **Export Excel** for the CA.

**Settings (administrators: Settings ⚙️ ➔ Rules ➔ Cash payments ➔ Change)**
| Setting | Default |
| :--- | :--- |
| Single cash payment limit | ₹10,000 (refused above this, no exceptions) |
| Day notice | On, above ₹10,000 per supplier per day |

Every change is written to the audit log (*Cash rules changed*, with old and new values). The rules apply only to **Cash**; UPI, cheque and NEFT/RTGS are never limited.

---

## 🗂️ Voucher Folders (Tally Vch No.)

Every bill and payment posted through TallyFlow gets its own folder named after Tally's voucher number:

```
%APPDATA%\TallyFlow\vouchers\
   └── <Company>\
        └── 2026-11-23\
             ├── Payment_Vch-12\
             │     ├── payment_details.pdf    supplier, bill paid, method, bank, UTR / cheque, amount, cleared / advance, user, time
             │     ├── UTR_screenshot_TF-ATT-....png   (the proof you attached, if any)
             │     └── tallyflow.json
             └── Journal_Vch-1\
                   ├── bill_details.pdf       supplier, bill no., item, group, amount, user, time
                   ├── invoice_TF-ATT-....pdf (the bill you attached, if any)
                   └── tallyflow.json
```

**How the number is found:** every voucher TallyFlow posts carries a tag such as `[TF-1A2B3C4D]` in its Tally narration. Right after posting, TallyFlow asks Tally for the voucher with that tag and reads its **type, Vch No. and date** as Tally has them.

**Where you see it**
* **Add Bill / Pay Bill** success message: *Tally Vch No.: Journal 4* / *Payment 3*.
* **Reports:** the *Tally Vch* column for every bill and payment.

**Opening the folders:** **Settings ⚙️ → Data & folders → Where your data is saved → Voucher folders → Open** (administrators), or **Win + R ➔ `%APPDATA%\TallyFlow\vouchers` ➔ Enter**.
* **Pay Bill:** each bill in the list (*#6489 · Vch 1 · Blue Star*), the *Unpaid bills* card and the *Matched Unpaid Bill* line.
* **What to Pay:** under the bill number. These numbers come straight from Tally, so they are always current.

**Special cases**
| Situation | Folder |
| :--- | :--- |
| Saved while Tally is offline | `Pending_TF-xxxxxxxx`, renamed to `<Type>_Vch-<No>` when it is posted |
| Vch No. could not be read | `Unnumbered_TF-xxxxxxxx` (fixed by **Refresh Vch numbers**) |
| Bill edited | Tally re-posts it (it may get a new number); the folder is renamed and the PDF updated |
| Bill deleted | Folder kept, renamed `... (deleted)` |
| Files added later (📎 Add / Replace) | Copied into the voucher's folder too |
| Tally renumbered vouchers (e.g. after deleting one with automatic numbering) | **Settings ⚙️ → Data & folders → Tally voucher numbers → Refresh** (administrators) re-reads the numbers and renames changed folders; each rename is in the audit log (*Tally voucher renumbered*) |

The `tallyflow.json` file in each folder keeps the TallyFlow id, so the link to Tally is never lost, even if numbers change. Nothing in these folders is ever deleted by TallyFlow.

---

## 👥 Customers (money to collect)

Switch to **Customers** at the top left (**Suppliers | Customers**). Make sales invoices in TallyFlow (**Add Invoice**) or in Tally as usual; TallyFlow reads every sales invoice from Tally.

| Screen | What it does | Permission |
| :--- | :--- | :--- |
| **Add Invoice** (**F8**) | Make a sales invoice: customer (a new name is created in Tally, in the group you choose), automatic number (prefix set in **Settings → Rules**) or your own, one or more lines (sales / income ledger, description, amount, GST: none, 5 / 12 / 18 / 28 % or a custom rate), same state (CGST + SGST) or other state (IGST), credit days. Saved in Tally as a **Sales** voucher. | Add Invoice |
| **Receive Payment** (**F6**) | Record money received: customer → invoice (or *no invoice* = advance) → UPI / NEFT / cheque / cash, bank, UTR or cheque no., amount, optional TDS and proof. Posted to Tally as a **Receipt** set against the invoice (*Agst Ref*). | Receive Payment |
| **Unpaid Invoices** (**Alt + 9**) | What customers still owe: amount, received, to collect, *Due* or *Late N days*; **All · Late · Due this week**; sort by date, due date, amount or name; **Excel** download; a **Receive** button on each invoice. | Customers |
| **Customer Statements** (**Alt + 0**) | **All customers**: invoiced, received, credit notes, still to receive and late for each customer. One customer: every invoice with the receipts against it (*Received / Partly received / Not received*), and receipts without an invoice. **Excel** download for one or all customers. | Customers |

**Rules when receiving money**
* **Cash:** ₹2,00,000 or more from one customer in a day is **blocked** (Income Tax s.269ST; the penalty is equal to the amount). Cash already received that day in Tally counts too.
* **TDS:** tick *The customer deducted TDS* and enter the amount (quick 1% / 2% / 10% buttons). It is posted to your *TDS Receivable* ledger (created under Current Assets if you have none), so the invoice is settled in full.
* **Small difference:** if a customer pays a little less, the difference up to the **write-off limit** (₹100 to start with, **Settings ⚙️ → Rules**) can be written off as *Discount Allowed* to close the invoice. More than that stays as balance due.
* Received + TDS + write-off cannot be more than the invoice balance; record the extra as an advance (no invoice).
* Only **bank ledgers that exist in Tally** are offered.
* **Due dates:** the invoice's Credit Period in Tally if it has one, otherwise invoice date + the **customer credit days** (**Settings ⚙️ → Rules → Customer credit days**).
* Each receipt gets a voucher folder (*Receipt_Vch-N*, with a details PDF and the proof) and an audit log entry (*Payment received (Receipt)*).
* When Tally is offline, invoices and receipts are saved in **Pending** (see [Save when Tally is offline](#-save-when-tally-is-offline)). The same checks apply (cash limit, UTR / cheque number, amounts).

---

## 📅 Credit days and due dates

**Due date of a bill** = the bill's **Credit Period in Tally** (if it has one), otherwise **bill date + credit days**.

* **Settings ⚙️ → Rules → Credit days → Change** (administrators, per company): a **default** (30 days to start with) and **suppliers with their own days** (e.g. Blue Star 45). Changes are in the audit log (*Credit days changed*).
* **Add Bill** has a **Credit days** box next to the amount. Left empty, it uses the supplier's days (shown as the hint, e.g. *Due 11-12-2026 (default)*); type a number to change it for this bill only.
* **In Tally:** TallyFlow writes the credit period into the bill (bill-wise details), so Tally's *Bills Payable* / *Ledger Outstandings* show the same due date. Bills entered in Tally with a credit period keep Tally's date; older bills without one use the credit days.
* Bills saved while Tally was offline get their credit days when they are posted.

---

## 📊 Reports: Bills & Payments

**More ▾ → Reports** (**Alt + 7**). Needs the **Reports** permission (Users → Feature Access Permissions).

**Choose:** Company · Supplier (**All suppliers** or one) · **From** and **To** dates · **Show**: *All bills*, *Still to pay* (not paid + partly paid), *Not paid*, *Partly paid* or *Fully paid*.

The report lists the bills **dated between the two dates**, and for each one how much is paid **up to today** (so a November bill paid in December shows as paid).

| Shown | |
| :--- | :--- |
| Three numbers | **Bills** (amount, how many), **Paid**, **Still to pay** (and how much of it is late) |
| By supplier | Bills, bill amount, paid, still to pay, late. Click a supplier to see only their bills. |
| Bills | Bill date, supplier, bill no. (with its Tally voucher), amount, paid, still to pay, status (*Not paid / Partly paid / Paid*) with the **due date** or **Late by N days**, and **how it was paid**: date, amount, UPI / NEFT / cheque / cash and UTR or cheque number |
| Payments not against a bill | Advances / on-account payments between the dates |
| Not in Tally yet | Bills and payments saved while Tally was offline (not in the totals) |

**PDF / Excel:** the same report with totals, ready for your CA or the supplier.

**How it is read:** all bills and payments of the company come from Tally in **one** request, and each payment is matched to its bill by Tally's bill-wise allocation (*Agst Ref*), the same way as Supplier Statements, so both always agree. The company must be **open in Tally Prime**. Each user sees only their own companies.

---

## 🏢 Creating a Company from TallyFlow

Tally's XML interface cannot create companies, so **New Company** (on Add Bill) fills Tally's own *Company Creation* screen for you:

**Alt+K (Company) ➔ C (Create) ➔ name ➔ address ➔ State ➔ Pincode ➔ Ctrl+A (save)**, then it closes the *Company Features* screen that follows (defaults kept) and switches TallyFlow to the new company.

**Safety**
* Keys are sent **only to the Tally window TallyFlow is connected to** (Settings), never to whatever window is in front. Tally does not need to be in front or even visible; you can keep working in other programs.
* It works only with a Tally on **this PC**, refuses a name that is already open, and confirms the company really exists by asking Tally.
* Before typing anything it checks that Tally **reacts** (the Company menu opens, then the Creation screen). If not, it stops and nothing is typed.
* If Tally runs **as administrator** and TallyFlow does not, Windows blocks the keys; TallyFlow says so immediately instead of trying.
* It waits up to **60 seconds** for Tally to confirm (slow PCs).

**If it fails** the message says why, and TallyFlow saves a **picture of the Tally screen** here:

```
C:\Users\<your Windows user name>\AppData\Roaming\TallyFlow\logs\create_company_<name>_<date>_<time>.png
```

Open the folder with **Win + R ➔ `%APPDATA%\TallyFlow\logs` ➔ Enter** and send the picture to support. You can always create the company in Tally yourself (**Alt+K ➔ Create**); TallyFlow shows it automatically.

New companies are added to Tally's `tally.ini` *Load* list so Tally opens them at start-up.

---

## 📴 Save when Tally is offline

TallyFlow talks to Tally Prime on your PC or office network, so **an internet outage does not stop it**. What can stop it is Tally itself being unreachable: Tally closed, the company not open, or the Tally server PC switched off or off the network. In that case you can keep working.

**While Tally is offline**
* Add Bill, Pay Bill, Add Invoice and Receive Payment show that Tally is offline; you can keep working.
* Company, supplier and ledger lists come from the last time TallyFlow read them from this Tally, with the time shown (e.g. *as of 09:45 today*). TallyFlow saves these every time it reads them while Tally is online.
* Press **Save** as usual. The bill, payment, invoice or receipt is kept safely in TallyFlow and marked **Waiting for Tally**. Bills saved this way also appear in **What to Pay** and in Pay Bill's bill list as **Not in Tally yet**; invoices appear in **Unpaid Invoices** and Receive Payment as **Waiting in Pending** (with their number already given), so you can pay or receive against them straight away.
* **Pending** at the right of the top bar (**Alt + 6**) shows a count of waiting entries. There you can **Edit** (bills and payments) or **Delete** an entry before it is posted. A waiting invoice or receipt is changed by deleting it and entering it again.

**When Tally is back**
* A banner appears: **"Tally Prime is back. N entries saved while it was offline are waiting."** Choose **Post all to Tally**, **Review first** (opens Pending), or **Later**. TallyFlow never posts on its own without you choosing.
* Entries are posted **bills and invoices first, then payments and receipts, oldest first**, so a payment or receipt made against something you saved offline always finds it in Tally. A new customer typed on an offline invoice is created in Tally when the invoice is posted.
* If Tally rejects an entry (for example a date outside the financial year, or the same bill was entered in Tally meanwhile), it is marked **Needs attention** with the reason. Fix it with **Edit** and post again. A payment whose bill failed waits for that bill.
* If Tally goes offline again in the middle, posting stops and the rest keep waiting. Nothing is lost.

**Safety**
| Risk | How TallyFlow prevents it |
| :--- | :--- |
| The same entry posted twice (e.g. the connection dropped just after Tally saved it) | Every entry gets a tag such as `TF-1A2B3C4D` in its Tally narration. Before retrying, TallyFlow asks Tally whether a voucher with that tag exists, and if so marks it done instead of posting again. |
| The same bill saved twice | A bill with the same company, supplier and bill number that is already waiting is refused. |
| The bill was entered in Tally by hand while it waited | Before posting, TallyFlow checks Tally for the same supplier + bill number and marks the entry **Needs attention** instead of posting a duplicate. |
| A payment against a bill that is not in Tally yet | That payment is saved too (even if Tally is online) and posted right after its bill. |
| Posting into the wrong Tally | Each entry remembers the Tally (address and port) it was saved for and is only posted there. |
| Checks skipped offline | The same checks as online apply when saving and editing (amount, UTR / cheque number, bank, required fields). |
| Who did what | The audit log records **Saved (Tally offline)**, **Saved entry edited / deleted / posted / failed**, plus the normal *Bill created* / *Payment posted* entries. |

Users see the entries they saved; administrators see everyone's. The Pending tab needs the **Pending** permission (Users → Feature Access Permissions).

---

## 🔐 Sign-in

| Account | Username | First password | Access |
| :--- | :--- | :--- | :--- |
| **Administrator** | `admin` | `Admin@2026Secure` | Everything, including users and the audit log |

* The administrator **must change this password at first sign-in**; TallyFlow's screens stay locked until it is changed.
* Administrators add users (**Users** in the header) and choose, per user, which companies and screens (Add Bill, Pay Bill, Unpaid Bills (now What to Pay), Supplier Statements) they can use.
* After 5 wrong passwords an account is locked for 15 minutes.
* Each install signs its sign-in tokens with its own random key (`.state\jwt_secret.key`, created automatically). A token from one PC is not accepted by another.

---

## 📂 Data and Log Files

Everything TallyFlow stores is in **`%APPDATA%\TallyFlow`** (`C:\Users\<your Windows user name>\AppData\Roaming\TallyFlow`). Open it with **Win + R ➔ `%APPDATA%\TallyFlow` ➔ Enter**, or (administrators) **Settings ⚙️ → Data & folders → Where your data is saved**, which lists every folder below with its size and an **Open** button. The installer and updates never delete it.

| File / folder | What it is |
| :--- | :--- |
| `.state\tallyflow_system.db` | Users, audit log, bills/payments saved while Tally was offline, attachment records, cash rules |
| `.state\audit_trail.jsonl` | Append-only copy of the audit log |
| `.state\tally_connection.json` | The Tally TallyFlow is connected to (address, port, install folder) |
| `.state\tally_snapshot.json` | Last-known companies, ledgers and unpaid bills (used while Tally is offline) |
| `.state\jwt_secret.key` | This install's sign-in key |
| `logs\errors.log` | Details of unexpected errors (search for the *ref* shown on screen) |
| `logs\app.log` | Start-up messages and server problems |
| `logs\create_company_*.png` | Picture of the Tally screen when **New Company** failed |
| `attachments\<company>\<year>\<month>\` | Bill images / PDFs and payment proofs (never deleted by TallyFlow) |
| `vouchers\<company>\<YYYY-MM-DD>\<Type>_Vch-<No>\` | One folder per bill / payment: details PDF, attached files, `tallyflow.json` |
| `updates\update.log`, `updates\install.log` | Update checks and installer runs |
| `backups\` | Database backup taken before each update (last 5 kept), and `backups\attachments\` (copy of every attached file) |
| `data\input\<company>\*.xlsx` | Excel copy of bills and payments, per company |

---

## 🔄 Automatic Updates

Installed copies of TallyFlow (v2.0.2 and later) update themselves from the [GitHub Releases](https://github.com/thooriga-pravina/TallyFlow/releases) of this repository.

### What users see
1. Every time TallyFlow starts, it checks GitHub in the background (the app opens normally even without internet).
2. If a newer version exists, it is downloaded in the background and a dialog appears: **Install now** or **Later**.
   * **Later** hides the dialog until the next start.
   * A release published as **mandatory** shows only **Install now**.
3. **Install now** backs up the database, runs the installer with a progress bar, and restarts TallyFlow on the new version. Your data in `%APPDATA%\TallyFlow` is never touched by the installer.

### How it works
| Piece | Role |
| :--- | :--- |
| `src/version.py` | Single source of the app version (used by the app, API and installer). |
| `src/updater.py` | Finds the newest release created from the `main` branch (other branches are ignored), downloads the `.exe`, verifies its SHA-256, backs up the database, and runs the installer silently. |
| `src/update_ui.py` | The in-app **Install now / Later** dialog. |
| `update.json` (release asset) | `{"version", "sha256", "mandatory", "notes"}` published with each release. |

**Safety:** downloads are accepted only over HTTPS from GitHub, only if the SHA-256 checksum matches, and never for an older version. The repository must be **public** for installed copies to see new releases.

**Turn updates off on one PC:** set the environment variable `TALLYFLOW_DISABLE_UPDATES=1`.

---

## 🛠️ How to Publish a New Release

### One command (recommended)
Commit and push your code changes on the `main` branch, then run:
```powershell
.\build_release.ps1 -Version 2.0.9 -Notes "What changed, in plain words"

# Required update (users cannot choose "Later"):
.\build_release.ps1 -Version 2.0.9 -Notes "Critical fix" -Mandatory

# Build only, without publishing (for testing):
.\build_release.ps1 -Version 2.0.9 -SkipPublish

# Publish an installer already built with -SkipPublish:
.\build_release.ps1 -Version 2.0.9 -PublishOnly
```
The script:
1. Checks the version is higher than the current one and that there are no uncommitted code changes.
2. **Runs all Python tests** (including the check for undefined names and syntax errors). If any fail, it stops: nothing is built or published.
3. Updates `src/version.py`.
4. Builds the app with PyInstaller and the installer with Inno Setup.
5. Writes `release/update.json` with the installer's SHA-256 checksum.
6. Commits and pushes the version change.
7. Creates the GitHub release `v<version>` and uploads the installer and `update.json`. The release is made public only after both files are uploaded.

Every installed copy offers the update the next time it starts.

**Requirements:** Python with `requirements.txt` (includes `pytest` and `pyflakes`) + `pyinstaller pywebview pystray`, Inno Setup 6 (`winget install JRSoftware.InnoSetup`), and git signed in to GitHub with write access to this repository.

### Frontend changes
`frontend/dist` (the built UI) is committed and bundled as-is. If you changed anything under `frontend/src`, rebuild it before releasing and commit the result:
```powershell
npm --prefix frontend ci       # first time only
npm --prefix frontend run build
```

### Manual build (without publishing)
```powershell
python -m PyInstaller tallyflow.spec --clean --noconfirm
& "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe" /DMyAppVersion=2.0.9 "installer\TallyFlow_Universal_Setup.iss"
```
*Output:* `dist/TallyFlow/TallyFlow.exe` and `release/TallyFlow_Universal_Setup_v2.0.9.exe`.

> **Note:** UPX compression is disabled in `tallyflow.spec` on purpose. Compressed Python DLLs are often removed by antivirus software, which breaks the app with *"Failed to load Python DLL"*.

---

## 🩺 Troubleshooting

| Problem | What to do |
| :--- | :--- |
| Every screen shows **Network Failure**, or TallyFlow does not start | Install the latest version. Details are in `%APPDATA%\TallyFlow\logs\app.log`. |
| A screen shows **Something went wrong … ref XXXXXX** | Send `%APPDATA%\TallyFlow\logs\errors.log` to support (search for the ref). |
| Header shows **Tally offline**, or the company list is empty | Open Tally Prime and your company. The XML port must be on (F1 ➔ Settings ➔ Connectivity, port 9000). Check **Settings ⚙️ ➔ Tally connection**. |
| *Company '…' is not open in Tally Prime* | Open that company in Tally (F3: Company), then refresh. TallyFlow never uses another company instead. |
| TallyFlow uses the wrong Tally | **Settings ⚙️ ➔ Tally connection ➔ Use this Tally** on the right one. |
| A supplier or customer is missing | Suppliers are ledgers under **Sundry Creditors**, customers under **Sundry Debtors** (or a group inside them). Check the ledger's group in Tally. |
| *This bill is already in Tally* | The supplier already has a bill with that number. Check it; choose **Post anyway** only if it really is a different bill. |
| Edit / Delete says *Tally has payments against it* | Delete or change that payment in Tally first, then edit the bill. |
| A cash payment or receipt is refused | One cash payment can be at most ₹10,000 (s.40A(3)); cash of ₹2,00,000 or more from one customer in a day is not allowed (s.269ST). Use UPI, NEFT or cheque. |
| Tally rejects the date | TallyPrime **EDU** accepts only the 1st, 2nd and 31st of a month; the date must be inside the financial year. |
| An entry on **Pending** says **Needs attention** | The reason is shown. Fix it with the pencil, then **Post**. |
| A user does not see a tab | Give the permission under **Users ➔ Feature Access Permissions** (Add Bill, Pay Bill, Add Invoice, Receive Payment, Customers, Reports, Pending, …). |
| A bill or invoice shows *Opening balance* and cannot be edited | It was entered as an opening balance in the ledger in Tally. Change it there (alter the ledger). You can still pay / receive against it. |
| *Bill-wise is off for this customer / supplier* | In Tally, alter the ledger and set **Maintain balances bill-by-bill** to Yes, so every invoice / bill is tracked on its own. |
| A due date looks wrong | The bill's / invoice's Credit Period in Tally is used first; otherwise check **Settings ⚙️ ➔ Rules ➔ credit days**. |
| The update is not offered | See `%APPDATA%\TallyFlow\updates\update.log`. The GitHub repository must be public; installs older than v2.0.2 need the new installer once. |

---

## 🛡️ Licensed Tally Prime vs. TallyPrime EDU

```mermaid
flowchart TD
    A["User posts a voucher (e.g. date 16-Nov-2026)"] --> B["TallyFlow sends it to Tally"]
    B --> C{"Which Tally edition?"}

    C -->|"Licensed (Silver/Gold)"| D["Tally accepts the exact date"]
    D --> E["Voucher recorded"]

    C -->|"TallyPrime EDU"| F["EDU allows only the 1st, 2nd and 31st of a month"]
    F --> G["TallyFlow moves the date to day 01 of that month"]
    G --> H["Posts again"]
    H --> I["Voucher recorded; the message says the date was adjusted"]
```

| | Licensed Tally Prime | TallyPrime EDU |
| :--- | :--- | :--- |
| **Allowed dates** | Any day | Days 1, 2 and 31 of each month |
| **TallyFlow** | Posts on the exact date | Moves the date to day `01` and says so |

---

## 🧪 Testing

### 1. Python unit & API tests (safe to run anywhere)
```powershell
python -m pytest
```
Current result: **706 passed, 34 skipped** (the skipped tests need a live Tally, see below). They include:
* `tests/test_code_health.py`: finds undefined names and syntax errors without running the code (would have caught the v2.0.6 Edit/Delete bug).
* `backend/tests/test_voucher_folders.py`: Vch No. read from Tally, folder naming, details PDF, attachments copied, offline Pending folders, renumbering, edit, delete.
* `backend/tests/test_cash_limit.py`, `test_attachments.py`: cash rules (single payment limit for everyone, day notice and confirmation, offline, CA report and Excel) and attachments (file checks, links, permissions, replace, delete, offline).
* `backend/tests/test_bill_edit_delete.py`, `test_duplicate_bill.py`, `test_pending_queue.py`, `test_tally_connection.py`, `tests/test_tally_rpa.py`: edit/delete, duplicate warning, offline queue, Tally connection and Create Company rules.

A normal test run never touches your real setup (enforced in `conftest.py`):
* App data (system database, audit trail, snapshots, voucher logs) goes to a temporary folder that is deleted afterwards.
* Connections to Tally's XML ports (9000 / 9001 / 9002 / 9080) are refused.
* Starting or killing `tally.exe` and editing the real `tally.ini` are blocked.

### 2. Live Tally integration tests (test company only!)
```powershell
python -m pytest --live-tally        # or set TALLYFLOW_LIVE_TALLY=1
```
These **post, edit and delete real vouchers and ledgers** in the `Demo` / `Demo_new` companies of the running Tally Prime. Only run them against a test company, never against real books. `tests/test_playwright_qa.py` is also included in this mode (needs `pip install playwright`).

### 3. Frontend tests
```powershell
npm --prefix frontend ci       # first time only
npm --prefix frontend run test
```
Current result: **40 passed**.

### 4. Production smoke test (against a running server + live Tally)
```powershell
python production_smoke_test.py
```
Checks SPA delivery, health, sign-in, company masters, paginated bills and user management on a running TallyFlow server.

**Checked for v2.0.15 against a real TallyPrime EDU (test company):** opening bills OLD-1 / OLD-2 (supplier) and OB-INV-1 (customer) read from the ledgers, paid / received against (OLD-1 8,000 → 6,000, OB-INV-1 20,000 → 15,000), edit / delete of an opening bill refused with the reason; a Credit Note (1,000) and a Debit Note (200) reduce the invoice / bill but are shown as returns and not counted as money; a customer with bill-wise off is flagged and a receipt and an invoice for it are accepted by Tally; Add Invoice (F8) for a new customer in a new group with a new income ledger and 18 % GST: Tally got group *QA Batch …* under Sundry Debtors, the customer inside it with bill-wise on, *QA Course Fees* under Sales Accounts and Sales voucher INV/2026-27/001 (customer 11,800 Dr, sales 10,000 Cr, CGST 900, SGST 900, due 16-11); *Receive payment now* opened it with ₹11,800 filled in and Receipt 9 closed it; a second invoice with an own number for an existing customer remembered the ledger; the same number again was refused.

**Checked for v2.0.14 against a real TallyPrime EDU (test company):** a customer in a group inside Sundry Debtors (*QA Students*) is found by search; a ₹15,000 invoice received as 5,000 + 5,000 + 5,000 (Receipts 6, 7, 8) through the Receive Payment screen, with the amount left filled in after each part and the earlier payments listed; the statement shows the three payments and the invoice as Received; all supplier screens still open and their figures are unchanged (TF QA Co ₹3,960 in 9 bills, PK ₹65,000 in 3).

**Checked for v2.0.13 against a real TallyPrime EDU (test company):** sales invoices entered in Tally are read with Tally's due dates (late 8 days shown); UPI 10,600 + TDS 1,180 + write-off 20 posted one Receipt that settles INV-QA-1 (Tally: customer credited 11,800 against the invoice; bank, TDS and discount debited); part receipt by NEFT; more than the balance refused; cash ₹2,00,000 refused and a second cash receipt the same day refused when the day total reaches ₹2,00,000; a receipt from the Receive Payment form (27,000 UPI + TDS 2,990 + write-off 10) settled INV-QA-2 as Receipt 5; Customer Statements, Unpaid Invoices with *Late*, Unpaid Bills with *Due / Late*; a bill deleted by its Tally MasterID with every payment kept; only real bank ledgers offered.

---

## 📁 Repository Directory Structure

```text
tallysync/
├── backend/                       # FastAPI backend
│   ├── alembic/                   # Database schema migrations
│   ├── app/
│   │   ├── main.py                # App, error handler (logs\errors.log with ref)
│   │   ├── config.py              # Settings, per-install sign-in key
│   │   ├── routers/               # API: bills, payments, companies, pending, tally, audit, users...
│   │   └── services/
│   │       ├── tally_gateway.py   # Tally access, last-known data, duplicate-bill check
│   │       ├── cash_limit.py      # Cash rules: single payment limit, day notice, CA cash report
│   │       ├── attachments.py     # Bill images / payment proofs: checks, storage, fingerprints
│   │       ├── voucher_folders.py # Company/Date/Type_Vch-No folders, details PDF, Vch No. refresh
│   │       └── pending_queue.py   # Save-now-post-later queue: order, no double posting
│   └── tests/                     # API tests
├── frontend/                      # React 19 + TypeScript + Tailwind CSS
│   ├── dist/                      # Built UI (bundled into the app)
│   ├── index.html                 # Vite entry page (needed to rebuild dist/)
│   └── src/                       # Pages, components, keyboard shortcuts
├── src/                           # Tally and system services
│   ├── app_paths.py               # Where program files and data live
│   ├── audit_service.py           # MCA Rule 3(1) audit log
│   ├── audit_pdf.py               # Audit log PDF report
│   ├── auth_service.py            # Users, passwords, roles
│   ├── sqlite_utils.py            # SQLite connections that close automatically
│   ├── tally_connection.py        # Finds running Tallys; remembers the chosen one; safe start
│   ├── tally_rpa.py               # New Company: input sent only to the Tally window, with checks
│   ├── tally_service.py           # Tally XML: bills, payments, ledgers, statements
│   ├── updater.py                 # Auto-update: check, download, verify, install
│   ├── update_ui.py               # In-app "Install now / Later" dialog
│   └── version.py                 # Single source of the app version
├── installer/
│   └── TallyFlow_Universal_Setup.iss   # Inno Setup 6 installer
├── release/                       # Built installers (.exe) and update.json
├── assets/                        # Logo and app icon (.ico)
├── tests/                         # Python tests (incl. code-health check)
├── build_release.ps1              # Test + build + GitHub release in one command
├── start_production.bat           # Browser-based launcher (auto git pull + pip install)
├── desktop_app.py                 # Desktop app entry point (window, single copy, updates)
├── tallyflow.spec                 # PyInstaller build configuration
├── requirements.txt               # Python dependencies
├── conftest.py                    # Test safety net: isolated data, no real Tally access
├── pytest.ini                     # Test configuration
├── production_smoke_test.py       # Production readiness check
└── README.md                      # This guide
```

---

## 📜 MCA Rule 3(1) Audit Log

TallyFlow keeps an audit log as required by **Rule 3(1) of the Companies (Accounts) Rules, 2014**:
* Every bill, payment, edit, delete, company creation, Tally switch, sign-in and saved-offline step is recorded with the user, date and time, and the old and new values.
* Entries are only ever added, never changed or removed by TallyFlow; a second append-only copy is kept in `.state\audit_trail.jsonl`.
* Administrators can view the log and download it as PDF or Excel (**Audit Log**, Alt+5).

---

<p align="center">
  <b>TallyFlow</b> &bull; Developed by <b>ThoorigAi</b> &bull; Audit log as per MCA Rule 3(1)
</p>
