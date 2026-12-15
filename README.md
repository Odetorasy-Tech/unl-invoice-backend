# Uniterm Invoice API (Django REST Framework)

Port of the Express/Drizzle backend. Same URLs (all under `/api/`), same
request bodies and the same JSON responses, so the existing frontend keeps
working. It uses the database copied to RDS and the files copied to S3.

## What's new

- **Default bank account per client per currency.** Set in Settings →
  Clients. Invoices pick it automatically when no bank account is chosen
  (single or split). Location invoices that are paid 100% into one account
  per currency use it before falling back to "first active account".
- **Email documents** (Turbify SMTP by default):
  - invoice → `GET|POST /api/invoices/:id/email`
  - location-invoice batch (e.g. the NGN + USD pair, sent together) →
    `GET|POST /api/location-invoices/batches/:splitBatchId/email`
  - WCC → `GET|POST /api/wccs/:id/email`
  - `GET ?mode=client|internal` returns a pre-filled draft; `POST` sends.
  - Each document goes as one PDF made on the server (same layout as the
    browser PDF) with its supporting documents appended.
  - "To client": client's To list + general CC + client's template.
    "Internal": pick app users and/or type addresses.
  - Templates per client and document type with `{{placeholders}}`;
    the default template is used for clients without their own.
    Every send is logged in `email_logs`.
- WCC PDFs are named `WCC FOR <JOB DESCRIPTION>[ - RIG RATE|CATERING - <well>].pdf`.

- **Pending postings / payments** (`/api/tracking/...`, page "Postings & Payments"):
  posting status is PENDING (not in SAP) -> UPLOADED (in an SAP upload
  batch) -> POSTED. Pending payments show outstanding = amount due minus
  payments, with due-date aging; both lists export to Excel.
- **SAP ByD upload files** (`/api/sap/...`): one "New Sales Order" .xlsx
  per invoice, zipped per batch, built from a slimmed copy of the real
  template (`api/sap/so_template.xlsx`, ~25 KB instead of ~89 KB).
  Import the files SAP saves back to fill sales order numbers and mark
  invoices posted. Account IDs, sales units and products per client are in
  Settings -> SAP.
- **Bulk invoices** (Invoices -> Bulk create): Excel template with the
  client code on each row, one row per line item, rows grouped into
  invoices. Blank invoice number = next number for that client and month.
  The upload is checked first; it creates all invoices or none.
- **Supervisor approval (offline)** (Email dialog -> Send for approval): the
  supervisor (any email address) gets the PDF package and the client email
  that will go out; replies go to the preparer. After they approve (reply,
  call, in person), Approvals page -> tick one or many -> "Approved - send to
  client". Settings -> Email: supervisor's email and "approval required".
- **Split invoices in one email**: a split pair (same split batch) is sent
  together, one PDF each. Subject placeholders for any client format:
  `{{invoiceNumbers}}`, `{{amounts}}` (USD90,318.80, NGN31,311,622.10),
  `{{amountsSpaced}}`, `{{invoiceList}}`.
- **SAP catalog** (Settings -> SAP): sales units (the project type: U1110
  Drilling, U1120 Well Services Operations, U2000 Catering) and products,
  each linked to a sales unit and grouped by category (Rig rate, Catering,
  Reimbursable, Markup, Service). Client SAP settings are picked from these
  lists; a sales order takes its sales unit from its product.
- **SAP numbers filled in automatically** (from the real upload batches):
  account per client; sales unit U1110 drilling (BORR, SNEPCO, Renaissance),
  U1120 well services (HELIX), U2000 catering. Normal invoices: markup ->
  reimbursement + markup products (BORR 6066+6067, HELIX 6060+6073,
  Renaissance 6059+6068); "Reimbursement for ..." without markup ->
  reimbursement product; "Markup on ..." -> markup product; anything else ->
  direct service product (BORR 6067, HELIX 6060). Location invoices:
  catering 6003 USD / 6005 NGN (Renaissance 6004), rig rate SNEPCO 6001,
  Renaissance 6002. Posting date: invoice date, or the last day of the
  invoice's month if that month is over (override per batch if needed).
- **Send to SAP directly** (Postings & Payments -> Send to SAP): creates the
  sales orders through SAP ByD's ManageSalesOrderIn web service with the
  same values as the upload file, saves the SAP sales order number and marks
  the invoice posted. Login saved once in Settings -> SAP (password
  encrypted). An invoice that already has an SAP number is never sent twice.
  The Excel batch stays available as a fallback.
- **Smaller uploads.** Every supporting document is shrunk without quality
  loss after upload (background thread): PDFs are repacked (max Flate,
  object streams, duplicate images merged, thumbnails/editor data dropped,
  lossless JPEG optimisation). Only PDFs, pictures and Word-type files (DOC, DOCX, ODT, RTF, TXT) are accepted; anything else is refused at upload. Images and Word files
  are turned into PDF first (images keep their pixels; Office via
  LibreOffice), the original upload stays in S3. Older uploads:
  `bash scripts/deploy.sh manage compress_documents`. Email packages are
  shrunk the same way before sending.
- **Roles + audit log.** Each user is VIEWER, PREPARER, APPROVER or ADMIN
  (rules in `api/lib/permissions.py`). Users who existed before the
  migration become ADMIN; new users default to PREPARER. Admins manage
  users in Settings -> Users & roles (temporary passwords, MFA reset).
  Every change (POST/PUT/PATCH/DELETE) is written to `audit_logs` with
  passwords and codes removed; Settings -> Audit log.
- **Reports** (page "Reports", `/api/reports/...`): cash forecast by week
  and currency (due date + each client's usual delay), WCCs waiting to be
  invoiced, the Monday report (sent / paid / outstanding with client labels
  and splits, Excel), overdue reminders (preview and send).
- **Scheduled jobs** (`python manage.py run_job <job>`, run by EventBridge
  Scheduler, each with an on/off switch in Settings -> Automations):
  `weekly-report` Mondays 07:00, `reminders` Mondays 08:00, `weekly-sap`
  Fridays 15:00 (Lagos time).

## Behaviour that changed on purpose

- New passwords are hashed with Argon2id. Old Node scrypt hashes still
  work and are upgraded at the user's next login. Existing sessions and
  MFA secrets keep working.
- Location-invoice rate/catering lines now store their real currency
  (the Express app always stored USD).
- Invoices and debit notes now save the preparer's position.
- WCC vendor name is "Uniterm Nigeria Limited" (was misspelt "Unterm").
- `/invoices/export` was removed: it never worked in the Express app
  (the workbook builder was missing) and the frontend doesn't call it.
- Public assets (signatures, profile images) are served via
  `/api/storage/public-objects/<path>`, which redirects to a short-lived
  S3 link. The bucket stays private.

## Run locally

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env    # fill in
python manage.py migrate               # creates only the NEW tables
python manage.py runserver 0.0.0.0:8000
```

`migrate` is safe on the copied database: the existing tables are
unmanaged models, so Django never creates, alters or drops them. It
creates the new tables (default banks, email, SAP) plus Django's own small
`django_*` / `auth_*` bookkeeping tables, and adds two nullable SAP columns
to `location_invoices`.

## One-time steps on the migrated database

```bash
python manage.py migrate                         # new tables + default email templates + SAP settings
python manage.py rewrite_storage_urls --dry-run  # how many Supabase links will change
python manage.py rewrite_storage_urls            # point them at this API
```

## Deploy to AWS (af-south-1)

Run these in CloudShell from the project folder, in this order. Each one
is safe to run again.

1. `bash scripts/setup_aws.sh` - network, database, bucket, ECR repo (done).
2. `bash scripts/migrate_db.sh` - copy Supabase data (done).
3. `bash scripts/create_app_db_user.sh` - the app's own DB login, saved as
   secret `uniterm/app-db`. Needed because AWS rotates the master password
   every 7 days.
4. `FRONTEND_URL=https://<frontend> API_DOMAIN=<api domain> EMAIL_HOST_USER=<mailbox> REQUEST_CERT=1 bash scripts/setup_ecs.sh`
   requests the HTTPS certificate and prints a DNS record. Add it, wait for
   "Issued", then run again with `CERTIFICATE_ARN=...` instead of
   `REQUEST_CERT=1`. This creates secret `uniterm/app-config`, the load
   balancer, task definitions, service and schedules (stack `uniterm-ecs`).
5. `GITHUB_REPO=<owner>/<repo> bash scripts/setup_github_deploy.sh`, then
   add the printed `AWS_DEPLOY_ROLE_ARN` as a GitHub Actions variable.
   Each push to `main` runs tests, then `scripts/deploy.sh`.
6. First deploy: push to `main` (or run `bash scripts/deploy.sh` on any
   machine with Docker). It builds, pushes `:<sha>` and `:latest`, runs
   `migrate` as a one-off task with the master login, then rolls the
   service. A failed migration stops the rollout and restores `:latest`.
7. Point the API domain (CNAME) at the load balancer. Frontend on Netlify:
   set the API domain in the frontend's `public/_redirects` (Netlify
   proxies `/api/*` to it, so cookies stay same-site; leave `VITE_API_URL`
   unset). Then set
   `DB_PUBLIC=false` and re-run `setup_aws.sh` to close the CloudShell
   database access.

`bash scripts/deploy.sh restart` restarts the tasks (after changing a
secret). `bash scripts/deploy.sh migrate` runs migrations only.

## Tests

```bash
python -m pytest tests                 # calculations, amount in words, templates, SAP file, roles
python scripts/sample_pdfs.py          # renders sample PDFs to /tmp/pdfout
```

## Email providers

Settings -> Email -> Sending provider: pick the main provider and a backup
(tried once if the main one fails); "Send test" checks each one. Every
email log records which provider delivered it.

- Turbify: `EMAIL_HOST_USER` + `EMAIL_HOST_PASSWORD` (below).
- Microsoft 365, SMTP password: `MS_SMTP_USER` + `MS_SMTP_PASSWORD`. The M365
  admin must allow "Authenticated SMTP" on that mailbox. Microsoft turns this
  off by default from end of December 2026 and will remove it in 2027.
- Microsoft 365, Graph (OAuth): app registration with Microsoft Graph
  application permission `Mail.Send` and admin consent. `MS_TENANT_ID`,
  `MS_CLIENT_ID`, `MS_CLIENT_SECRET`, `MS_SENDER`. Large attachments go
  through upload sessions.

- My Outlook ("Connect my Outlook" in Settings -> Email): one person signs in
  once; the app sends only as them (delegated `Mail.Send`). Needs an app
  registration with redirect URI `https://<frontend>/api/email/microsoft/callback`
  and a client secret: `MS_TENANT_ID`, `MS_CLIENT_ID`, `MS_CLIENT_SECRET`.
  The refresh token is stored encrypted (key from `AUTH_SECRET`; changing
  `AUTH_SECRET` means connecting again).

On AWS: `MS_TENANT_ID=... MS_CLIENT_ID=... MS_SENDER=... UPDATE_MS_CLIENT_SECRET=1 bash scripts/setup_ecs.sh`
(plus the usual `FRONTEND_URL` etc.), or `MS_SMTP_USER=... UPDATE_MS_SMTP_PASSWORD=1`.

## Turbify email

Create an app password at mail.turbify.com (Account info → Manage App
Passwords) for the sending mailbox, then set `EMAIL_HOST_USER` (the full
address) and `EMAIL_HOST_PASSWORD` (the app password). Host
`smtp.bizmail.yahoo.com`, port 465, SSL.
