# HelixHR runbook

Operational steps for a human, and every environment gotcha found so far, in the order they
were found. Start with `README.md` for install, configure, verify and release; come here when
something does not behave. The go-live checklist is at the bottom.

## Install the app on a bench

The app is not published anywhere yet. Until it is, copy the source in and register it:

```bash
# on the bench host, inside the backend container (or a real bench checkout)
cp -r /path/to/HelixHR-Fronend/helixhr apps/helixhr/helixhr
cp /path/to/HelixHR-Fronend/pyproject.toml /path/to/HelixHR-Fronend/README.md /path/to/HelixHR-Fronend/LICENSE apps/helixhr/
uv pip install -e apps/helixhr --python env/bin/python
bench --site <site> install-app helixhr
```

If the site's Frappe process was already running before you added the app, **restart it** —
a long-running gunicorn worker does not pick up a newly added Python package on its own.
Also make sure the `helixhr` app directory exists inside **every** container that serves the
site (backend, and separately the frontend/nginx container if it is a distinct container from
the same image) — each has its own filesystem copy of `apps/`, even when they share the
`sites` data volume. If static assets 404 after install, check for a per-container missing
`assets/helixhr -> apps/helixhr/helixhr/public` symlink (`ls -la <bench>/assets/`) and create
it if absent, matching the symlinks already there for `frappe`/`erpnext`/`hrms`.

After changing the frontend, **clear the site's cache** (`bench --site <site> clear-cache`) --
website pages are cached, so a rebuilt `www/helixhr.html` can otherwise keep serving the old
one.

Build the frontend before or after installing the app (order doesn't matter, but the page
404s / 500s until it's built at least once):

```bash
cd frontend
yarn build
```

**Windows note:** building on Windows can hang indefinitely — `frappe-ui`'s Vite plugin walks
up the directory tree looking for a bench (`sites/` + `apps/` siblings) using a Unix-only root
check (`while (currentDir !== '/')`), which never terminates on a Windows drive root (`C:\`).
Build on Linux/macOS, or inside a Linux container, instead.

## Sign-in: local login first, Entra ID later

Phase 1 goes live with Frappe's own username/password login. No Entra ID app registration
exists yet, and the OAuth round trip cannot be verified without a real host, so the portal
does not depend on it. Two consequences for a local-login site:

- **System Settings → Disable Username/Password Login must stay off.** Turning it on with no
  enabled Social Login Key locks every user out, including Administrator over the web.
  `helixhr.preflight.run` fails on exactly that combination.
- **System Settings → Enable Password Policy** is the only strength check, so turn it on.

Portal users are ordinary Frappe Users. HR adds them from the portal (People → **Add employee**,
"Create login now"); that login has **no password**, so on a local-login site its holder cannot
sign in until a System Manager sets one in Desk or Entra ID is on (see *Onboarding and leaving
in the portal* below). The Desk path still works: create the Employee, then the User from the
Employee form (or set `user_id`), with the **Employee Self Service** role and "Create User
Permission" checked. HR can reset a password from Desk. When Entra ID is ready, follow the
section below; nothing in the app changes.

## Microsoft Entra ID login (when a real host exists)

1. In the Azure portal, register a new App registration.
   - Platform: **Web**.
   - Redirect URI: `https://<your-site>/api/method/frappe.integrations.oauth2_logins.login_via_office365`
   - Token configuration → add optional claim → ID token → **email**.
   - Certificates & secrets → create a client secret. Copy it now; it is not shown again.
2. In Frappe Desk: **Social Login Key** → new → provider **Office 365**.
   - Client ID = the app registration's Application (client) ID.
   - Client Secret = the secret from step 1.
   - Enable the key.
3. **Website Settings → Disable Signup**: turn **on**. Without this, an unknown Entra email
   gets a new Website User instead of the "contact HR" message the brief requires (D2/D3 in
   the brief; R2 in the plan).
4. **System Settings → Disable Username/Password Login**: turn on for **production only**.
   Leave password login on for dev/test sites so local and automated testing doesn't need
   Entra.
5. Behind a reverse proxy (nginx, the frontend container here), make sure
   `X-Forwarded-Proto` is set correctly so Frappe marks the session cookie `Secure`.

### Where people land after Microsoft sign-in

Frappe's OAuth callback does not ask `get_website_user_home_page` where to land: with no
`redirect-to` it sends a System User to `get_default_path()` -- `/desk/people` or `/apps`
with HRMS installed, both 404 on the portal host. `helixhr.api.login_via_office365` is
registered over `frappe.integrations.oauth2_logins.login_via_office365`
(`override_whitelisted_methods` in `hooks.py`), runs Frappe's own login unchanged, then
sends every user to `/helixhr` -- unless the login carried a `redirect-to` (read from the
login attempt's `state` before Frappe consumes it), which is honoured. HR and System
Managers reach Desk from **Open Desk** or by typing `/desk`. The Azure redirect URI does not
change. After deploying, `bench --site <site> clear-cache`: Frappe caches each user's
landing page.

An HR Manager, HR User or System Manager with **no** Employee record opening `/helixhr`
gets a desk-only portal (Home, plus whichever of People, Organisation, Projects, Reports and
Settings their roles open) and an **Open Desk** button, instead of "not set up". The button
uses `get_url("/desk")`, so set `host_name` to the Desk host on a two-host deployment.
Directory and Organisation show **Global Defaults → Default Company** for that persona, so
set it on a multi-company site.

The redirect correction is covered by `helixhr/tests/test_portal_landing.py` and preflight's
Entra check; the Microsoft round trip itself still has to be signed through by hand on the
real host after each deploy.

### If the Microsoft callback returns a 500

The traceback is in Desk → Error Log, or `logs/web.error.log`. Usual causes, in order:

- **Client secret**: the Social Login Key holds the secret's **Value**, not its ID, and
  it has not expired. A refused token exchange surfaces as `KeyError: 'id_token'`.
- **Tenant**: a single-tenant app registration cannot use `/common/`. Put the tenant ID
  in both the Authorize URL and the Access Token URL of the Social Login Key.
- **Scheme/host**: `bench --site <site> execute frappe.utils.oauth.get_redirect_uri --args
  "['office_365']"` must equal the Azure redirect URI exactly, `https` included. If not,
  `bench --site <site> set-config host_name https://<public-host>`.

### Known upstream issue: `redirect-to` can be lost on the OAuth round trip

Frappe has an open bug (frappe/frappe#27672) where `redirect-to` sent to `/login` can come
back empty after the Entra round trip. **Verify this on your own site before relying on it**:

```
https://<site>/login?redirect-to=/helixhr
```

Sign in and confirm you land on `/helixhr`, not the bare Desk/home page. If it fails, set
**Website Settings → Home Page** to `/helixhr` as the fallback (KTD4) — every user then lands
on the portal after login by default, `redirect-to` or not.

_Verified so far: password-login `redirect-to` works correctly on this environment's dev site
(confirmed both by hand and by the Playwright suite below). Entra isn't configured on the dev
VM, so the OAuth round trip itself is **not yet verified** -- do this before go-live._

## Test users, and the "how does a Guest get logged out" surprise

`helixhr/tests/utils.py` creates three users, on demand, from Python tests or via a
whitelisted HTTP method for Playwright (see below):

- `employee@helixhr.test` — reports to the manager below.
- `manager@helixhr.test`.
- `no-employee@helixhr.test` — a logged-in user with no Employee record, for the "not linked"
  page (R3).

All three log in with the password in `helixhr/tests/utils.py`'s `TEST_PASSWORD` constant.
**It is deliberately not `"password"`** -- any site with System Settings' password policy on
(the dev VM does; a barebones fresh test site may not) rejects that as a top-10 common
password.

Each employee is created with `create_user_permission=1`, which gives them a **User
Permission** scoping them to their own Employee record — this is the entire authorization
boundary (brief D4, plan KTD5). A user without it can see every employee's data.

**A logged-out visitor ("Guest") calling any of this app's whitelisted methods gets a `403
PermissionError`, not a `401 AuthenticationError`.** Frappe has no separate "not authenticated"
state — Guest is just another session — so `allow_guest=False` (the default, and what every
method here uses) denies Guest with a `PermissionError` whose message contains "Login to
access". `frontend/src/lib/api.js` matches on that phrase (in addition to a real
`AuthenticationError`) to redirect to `/login`, specifically so it does **not** also redirect a
logged-in user who is simply forbidden from a specific action (e.g. approving someone else's
timesheet, R25/R26) — that case must stay an in-app error, not a forced logout.

## Fixtures need a bit of seed data a headless install skips

`bench new-site --install-app erpnext` never runs the interactive setup wizard, so a fresh
site has **no Gender records and no "Transit" Warehouse Type** even though creating an
Employee or a Company needs them. `helixhr/tests/utils.py` creates both on demand
(`ensure_test_gender`, the `Warehouse Type` check in `ensure_test_company`) rather than
assuming they exist. If a future fixture hits a similar `MandatoryError` or
`LinkValidationError` for some other setup-wizard-seeded record, the fix is the same shape:
create it once, idempotently, in this file — don't reach for erpnext's own test-suite helpers
(`erpnext.setup.doctype.employee.test_employee.make_employee`) to sidestep it. That module's
*import* runs `erpnext.tests.utils.ERPNextTestSuite`'s bootstrap as a side effect, which tries
to create fiscal years and other master data unconditionally -- harmless on a pristine site,
but it throws on any site (any dev site that's been used at all) that already has real
Company/Fiscal Year records that overlap with what it tries to create.

## Multi-site gotchas found while wiring up this VM (read before adding another site)

This dev VM's nginx (`helixhr-platform`'s image) is built for **one fixed site**: it hardcodes
`try_files /<dev-vm-ip>/public/$uri ...` and `X-Frappe-Site-Name <dev-vm-ip>` regardless of
what `Host` header a client sends. A second site (`test.localhost`, used for the Python
integration test suite -- see below) is real, but it is **not reachable over HTTP through this
nginx at all** (see the lock-wait section below for a separate, real problem with running its
tests over SSH on this VM). Two consequences:

- **Python tests** (`bench --site <name> run-tests`) don't need HTTP host resolution at all --
  they select the site directly. In principle a dedicated site (`test.localhost` here) is fine
  for these; in practice, running them over SSH on **this specific VM** hits a separate, real
  problem -- see the next section.
- **Playwright** (real browser, needs real HTTP) runs against the dev site (`<dev-vm-ip>`)
  instead, using the three clearly-named test users above. `bench serve --port <n>` (Frappe's
  own dev server, which *does* do Host-header-based multi-site routing) was tried as a way to
  reach `test.localhost` over HTTP, but never resolved the header correctly in this
  environment for a still-unconfirmed reason -- not worth chasing further given the dev site
  works fine for this purpose. A from-scratch CI environment (one site, created fresh per run,
  matching `frappe/hrms`'s own CI) won't have this problem: with only one site, Frappe's
  `default_site` fallback picks it regardless of the `Host` header.

**Do not set a `Host` header override on a Playwright *browser* context** (`use.extraHTTPHeaders`
in `playwright.config.ts`). It breaks `page.goto()` outright with
`net::ERR_INVALID_ARGUMENT` -- confirmed by testing a bare Playwright script with and without
it, isolating it from every other variable (hostname vs IP, Docker networking, `--ipc=host`).
An **API-only** request context (`request.newContext()`, used by `auth.setup.ts` to log in) is
unaffected and can set `Host` freely.

## A `werkzeug.test.Client(application)` call inside a test can hang every test after it (U4)

**Correction after finding the real cause (see below) -- the first version of this note wrongly
blamed the dev VM.** `bench --site <site> run-tests --app helixhr` intermittently hit
`frappe.exceptions.QueryTimeoutError: (1205, 'Lock wait timeout exceeded')` on the **first**
insert of a brand-new row into some table (seen on Department, Designation, and plain User in
turn, as the fixture code changed), taking ~50s per hang. It reproduced on the dev VM even
after dropping and recreating the test site from scratch, which looked at the time like a
VM/environment problem worth routing around by trusting CI instead.

It also reproduced (same symptom, same ~50s stall, and the same "a second, otherwise-idle DB
connection is holding something the real insert waits on" shape visible in
`SHOW FULL PROCESSLIST`) on a completely fresh, from-scratch local Docker dev bench built for
U5 (`frappe_docker`-style, KTD14 -- `apps.json`-driven `bench get-app` for `erpnext`/`hrms` on
`version-16`, this repo bind-mounted as `apps/helixhr`), independently confirming this was never
about that one VM.

**Then the identical hang happened on a clean GitHub Actions runner**, on the real U4 code, one
test after `test_guest_is_refused` -- which called `werkzeug.test.Client(application).get(...)`
(a real nested WSGI request) from inside an `IntegrationTestCase` test to prove a whitelisted
method rejects Guest. That nested request leaves a database connection open that the test
framework's per-test rollback doesn't clean up, and it then blocks the next test's first insert
into any table. This is a real, general Frappe-testing gotcha, not specific to that VM -- it
would reproduce on any environment, including a fresh local Docker bench.

**The fix: don't make a real HTTP request from inside a Python test to prove a permission
check.** Frappe's own dispatch layer (`frappe.handler.is_whitelisted`) checks Guest access with
a plain set membership test -- a whitelisted method is only Guest-reachable if it's in the
module-level `frappe.guest_methods` set. Assert that directly instead:

```python
self.assertNotIn(get_dashboard, frappe.guest_methods)  # also: assertIn(get_dashboard, frappe.whitelisted)
```

No nested request, no leaked connection, and it tests the exact mechanism that actually runs in
production. Real HTTP-level Guest coverage (an actual 403, an actual redirect) belongs in
Playwright, not a Python unit test -- `login-dashboard.spec.ts`'s `guest` describe already
covers that end to end.

`helixhr/tests/test_install.py` still uses `Client(application)` for two tests (proving the
built page serves real HTML) and has not caused an observed hang -- no evidence it's unsafe by
itself. But **avoid adding a new `Client(application)` call inside any `IntegrationTestCase`
test without a specific reason**; if the built-page check needs extending, prefer checking
`helixhr.www.helixhr` directly where the plan's own notes allow it, and treat any new
mysterious lock-wait timeout as this class of bug first, before assuming it's environmental.

## `IntegrationTestCase` does not roll back between test *methods* here (U6)

Confirmed while writing U6's `test_leave_flow.py` on the from-scratch local Docker dev bench:
writes made by one test method are still visible to the *next* test method in the same
`TestCase`, within one `bench run-tests` invocation -- not just across test files, across
methods in the same class. A test that inserts a document and a later test that expects a
clean slate (or checks a count starting from zero) will see the earlier method's data.

- **Never assert against an assumed-empty baseline** ("this field is None", "this count is
  0"). Read the actual value at the top of the test first and compare against *that*.
- **Give each test method its own data window** where the assertion depends on nothing else
  existing yet -- a distinct Leave Type, a distinct date range, etc. -- rather than relying on
  isolation the framework isn't providing here.
- A stray `frappe.db.commit()` inside a test makes this worse, not better: it doesn't create
  isolation, it just guarantees the write survives into a *different* `bench run-tests`
  invocation too (this actually happened while debugging U6 -- a leftover Leave Application
  and Leave Allocation had to be deleted by hand from `test_site` afterwards). Don't call
  `frappe.db.commit()` inside a test or its `setUp`/`tearDown` unless the test is specifically
  about commit behavior -- same-connection visibility does not need it.
- Calling a `@frappe.whitelist()` test-setup helper (like `setup_playwright_fixtures`) over
  real HTTP against `test_site` has the same effect -- it's a real, separate commit outside
  any test's scope, and will linger and can affect an unrelated Python test's assumptions
  (seen directly: `test_leave_balances_matches_hrms_api_with_no_allocation` started failing
  after an interactive `curl`-driven Playwright-fixture setup left a real Leave Allocation
  behind). If you run that helper by hand while developing, clean up what it created
  afterwards, or expect to on a long-lived local `test_site`.

## Leave Application needs more than an Allocation row to actually work (U6)

A few HRMS behaviors that aren't obvious from the Leave Application doctype alone, found
while writing `test_leave_flow.py` and `LeaveForm.vue`:

- **`leave_approver` is not auto-filled from `Employee.leave_approver` server-side.**
  `validate_leave_approver` checks the field on the Leave Application document itself.
  `apply_for_leave` resolves it with `get_employee_leave_approver` (Employee's own, else the
  Department's first leave approver) and sends it explicitly on insert; a Python test
  inserting a Leave Application directly must do the same.
- **An approver set only on the Department used to empty the Ask-for-leave sheet.**
  `hrms.api.get_leave_approval_details` checks Department *read* before its department
  fallback, and the Employee role has none -- the whole `get_leave_form_context` call raised
  `PermissionError`, so no leave types showed and Send was refused. The portal no longer
  calls it; do not reintroduce it, or `hrms.api.get_leave_types`, on an employee path.
- **The sheet's leave types are allocations + the employee's Leave Policy Assignment.**
  HRMS creates no Leave Allocation for a policy row worth 0 days, nor ever for leave without
  pay, and `hrms.api.get_leave_types` lists every LWP type to everybody. So: a type HR wants
  offered at 0 (comp off before it is earned, WFH) must be on the employee's policy; a
  negative-balance type such as WFH also needs `allow_negative` on the Leave Type or HRMS
  refuses the send ("outside leave allocation period"); an LWP type shows only to employees
  whose policy lists it (`_policy_leave_types`). HRMS still decides on insert -- a 0-left
  comp off is listed but refused until a Compensatory Leave Request credits it.
- **A Leave Allocation only counts once it's submitted** (`docstatus = 1`) --
  `get_allocation_based_on_application_dates` filters on `docstatus == 1`, so a freshly
  inserted-but-not-submitted allocation makes every Leave Application look like it's "outside
  leave allocation period" even with a matching date range. `helixhr.tests.utils.
  ensure_leave_allocation` inserts and submits in one step.
- **Leave Application is itself submittable** (`is_submittable=1`), and the balance-consuming
  Leave Ledger Entry is only created `on_submit`, not on insert. An application sitting at
  `status="Open"`, `docstatus=0` (the normal pre-approval state this app's portal creates)
  does not yet consume any balance -- only a submitted (`status="Approved"`, `docstatus=1`)
  application does. A test that wants to prove a *second* application gets refused for
  insufficient balance has to insert, set `status = "Approved"`, then `submit()` the first one
  (standing in for the approver's action) before the balance check will actually see it as
  consumed. `submit()` also then requires a Holiday List reachable for the employee or their
  company on that date (see next point) -- `insert()` alone does not.
- **A headless site has no Holiday List either** (same class of gap as Gender and Warehouse
  Type, already documented above) -- `hrms.utils.holiday_list.get_holiday_list_for_employee`
  throws `No Holiday List was found for Employee ... or their company ...` the first time
  anything needs one (confirmed: triggered by `submit()` above, not by insert/apply).
  `helixhr.tests.utils.ensure_holiday_list_assignment(company)` creates a Holiday List and a
  submitted Holiday List Assignment (`applicable_for="Company"`) covering the current year.
- **Role "Employee" has no `delete` permission on Leave Application by default** in this
  HRMS version's base DocPerm, so withdraw (R14, KTD17 -- `frappe.delete_doc` on a pending
  Leave Application) is refused with a plain `PermissionError` out of the box. Fixed with one
  Custom DocPerm rule (role `Employee`, permlevel 0, `delete=1`, `if_owner=1` so it only ever
  applies to the caller's own documents) -- applied by
  `helixhr/patches/v1_0/apply_permission_deltas.py`. It is a **second** rule alongside the
  standard Employee one, not `if_owner` set on the standard rule: `if_owner` on the base rule
  moves read/write/report into the owner-only bucket too, and an employee then cannot see a
  leave request HR filed for them.
- **Never ship `Custom DocPerm` as a fixture.** `frappe.permissions.get_valid_perms` discards
  *every* standard DocPerm for a doctype that has at least one Custom DocPerm row, so a
  fixture carrying one role wipes out all the others on a fresh site -- Leave Application and
  Timesheet lost HR Manager, HR User, Leave Approver and Projects User this way, and it was
  invisible on this dev machine because HRMS's Employee Self Service User Type had already
  copied the standard rows in through `frappe.permissions.add_permission`. Apply deltas in a
  patch on top of `setup_custom_perms` instead (P2-U1).

## Backdated leave: the HelixHR grace rule, not HRMS's restriction (plan 2026-10-02-001 U3)

An employee may start leave up to N **working** days in the past (holiday-list dates are
skipped, so "sick Friday, applied Monday" fits N=1). With no resolvable holiday list the walk
counts calendar days instead. "Today" is `getdate()` in the system timezone.

- Stored in the `HelixHR Leave Rules` Single and edited from `/settings → Leave rules`
  (HR Manager and System Manager): grace days `0`–`365` (default `1`) plus an optional exempt
  role. HR Manager and that role are unlimited. The old `helixhr_backdated_leave_grace_days` /
  `helixhr_backdated_leave_exempt_role` site-config values were carried into the Single once by
  patch `migrate_backdated_leave_rules`; there is no site-config key to set any more.
- The rule (`events._refuse_backdated_past_grace`) runs on insert and on a From-date change
  only. An approver submitting a late request, or any other edit, is never blocked.
- Keep HR Settings `restrict_backdated_leave_application` **off**. HRMS checks the session
  user on every validate, approver submit included, so it would stop managers approving late
  requests. Preflight "Backdated leave grace" FAILs when it is on, and when the exempt role
  does not exist; its PASS line shows the effective N.
- The preview (`get_leave_day_count`) returns `earliest_start` and the same sentence, so Send
  is disabled before the insert would refuse: "Leave can start no earlier than {date}. For
  older dates, ask HR."
- **Sent back with wrong dates, now past grace:** the employee cannot move the start further
  back. They withdraw the request and ask HR, who files it in Desk (HR Manager is exempt).

## Notifications, overdue and corrections: operator notes (plan 2026-10-02-001)

**Site config keys** (all optional, all reported by preflight):

| Key | Default | Set with |
|---|---|---|
| `helixhr_approval_overdue_days` | `2` (calendar days) | `bench --site <site> set-config -p helixhr_approval_overdue_days 3` |

The backdated grace rule is **no longer a site-config key**: it lives in the `HelixHR Leave
Rules` Single, edited in `/settings → Leave rules`. Preflight's "Backdated leave grace" line
still reports the effective N and FAILs on a deleted exempt role.

**Must stay off in HR Settings:** `send_leave_notification` (HRMS's own leave mail;
duplicates HelixHR's; install turns it off and HR Settings refuses re-enabling it) and
`restrict_backdated_leave_application` (blocks approvers; see *Backdated leave* above).
Preflight FAILs on either.

**Retired notifications.** The four HR-queue email fixture `Notification`s are deleted by
patch `retire_hr_email_notifications`; their mail now comes from templates. Fixture sync never
deletes, so a site restored from an old backup can have them back: preflight "Retired HR email
notifications" FAILs and names them -- run `bench --site <site> migrate`, or delete them in
Desk. Bell fixtures are not retired.

**Who edits email.** The Email templates page (theme, message templates, celebrations &
holidays) needs All-orgs authority: an All-orgs `HelixHR Portal Admin`, a Manage access
holder, or a System Manager. Give it in People & access (Settings), not Desk. The user sees
Admin → Email templates (`/email-templates`); one with no Employee record lands there. A
Portal Admin on named orgs is refused, because the theme and templates are global. Preflight
"Portal Admin role" WARNs when no enabled user holds the role. HR Manager, HR User and
`HelixHR Notification Manager` are refused (Notification Manager still exists as an All-orgs
role for message templates; see "Who can change what" below).

**Granting portal roles without Desk.** Settings → People & access. Roles are assignments
(a person, a role, the orgs it covers) and HelixHR keeps the Frappe role in step; do not set
them in Desk. See "Giving access: People & access" and "Who can change what".

**A template email came out in default wording.** The saved template failed to render at
send time (e.g. a variable removed from the event). The send fell back to the default and
logged it: Desk → Error Log, title mentions the event key. Open the template, Save: the
validation names the unknown variable and line. Reset restores the default (an Info comment
records it).

**No overdue digest arrived.** Check in order: scheduler on (`bench --site <site>
scheduler status`; preflight "Overdue digests" WARNs when off); a default outgoing Email
Account; the item is really past `helixhr_approval_overdue_days` counted from
`helixhr_pending_since`, not from creation; the digest event not switched Off on the Email
templates page. The digest ticks on the hour and half hour and goes out per company, on the
first tick after midnight in *that company's* time zone (Desk → Company → **Time Zone**;
blank means System Settings' zone), with items aged against the company's own date. Someone
covering two companies gets one digest per company. Each company's run sets a guard key
`helixhr-overdue-digest|<company>|<local date>` **after** sending, kept through `clear-cache`
and expiring after 36 h, so a same-day manual rerun sends that company nothing by design. A
company whose collector raises is logged once (title `HelixHR overdue digests`) and retried
on the next tick.

**No who-is-on-leave email arrived.** It is off until HR switches `hr_leave_today` On in Email
templates (a fresh site shows it Off). Then the same checks as the overdue digest: scheduler on,
a default outgoing Email Account, and the recipient is an HR Manager whose HR scope reaches the
company. A company with nobody on approved leave that day sends nothing, and its guard
`helixhr-leave-today|<company>|<local date>` is still set, so a rerun the same day sends nothing
by design. A company whose leave cannot be read is logged once (title `HelixHR leave-today
emails`) and retried on the next tick.

**Bank-detail corrections** can be filed only from the portal (`create_my_request` passes the
double entry and proof as flags); a Desk-created HR Request with a correction field is
refused. HR applies by moving the request to Done in the portal; a Done refusal (stale
current value, or a `personal_email` change in the last 72 h) shows inline. Every Reveal is a
comment on the request. Open decision: the Employee's own Version log shows the changed bank
field after Done.

## Celebrations and holidays: operator notes (plan 2026-10-04-004)

**Where it is configured.** Portal → Email templates → "Celebrations & holidays",
per company per event. The Settings page's old Celebrations tab redirects there.
Each company decides its own birthday, anniversary and holiday mail; a company
with no enabled row sends nothing.

**After the migrate that ships this**: the split patch copied whatever was
configured globally to every company (R14). Open the group and switch off every
company that should not receive mail -- the copy is faithful, including "send
to selected people", narrowed per company. HRMS's own holiday reminder is
unticked by the same migrate (`send_holiday_reminders`, and its frequency
selector is read-only now); both are preflight FAILs if ever on.

**A celebration email went to the wrong company.** Almost always a duplicate
mailbox: two active Employee records in different companies that resolve to one
address (ERPNext only blocks a duplicate `user_id`). The sender drops such
addresses at send time and logs them once a day; preflight "Cross-company
mailboxes" WARNs and names both records. Find every pair with:

```sql
SELECT resolved, COUNT(*) AS employees, GROUP_CONCAT(name, ' (', company, ')' SEPARATOR ' | ') AS records
FROM (
  SELECT name, company,
         COALESCE(NULLIF(user_id, ''), NULLIF(company_email, ''), NULLIF(personal_email, '')) AS resolved
  FROM `tabEmployee`
  WHERE status = 'Active'
) t
WHERE resolved IS NOT NULL
GROUP BY resolved
HAVING COUNT(DISTINCT company) > 1;
```

Fix is data: set the stale duplicate to **Left**. Sharing one address *within*
one company is fine and is not warned.

**No celebration or holiday mail this morning.** Check in order: the company's
Time Zone (mail follows *its* midnight) and the row's Last sent on; the row for
that (event, company) enabled with a template that still exists (preflight
FAILs and names it otherwise); a default outgoing Email Account; for the
holiday reminder, the row's frequency against today (Weekly sends only on
Monday, Monthly only on the 1st -- nothing on any other day is by design); the
Error Log for `HelixHR celebration reminders` / `HelixHR holiday reminders`
(one swallowed render failure per company, the other companies unaffected);
`HelixHR celebrations skipped for want of a company` counts employees with no
company who were therefore skipped.

**When the mail goes out, and a same-day rerun (plan 2026-10-08-001).** Both
senders tick on the hour and half hour (`scheduler_events["cron"]`); a tick
with no company due is one small query and stops there. Each company is
mailed on the first tick after midnight in *its own* time zone -- Desk →
Company → **Time Zone** (`helixhr_time_zone`, an IANA name such as
`Asia/Kolkata`; blank means System Settings' zone) -- about the people
celebrating on its own date. Preflight "Company time zones" lists every
company's effective zone and WARNs on a value Python cannot load. Set the zone
for any company that does not work in the server's zone, or its mail arrives at
the server's midnight instead.

The send is claimed before anything goes out: the reminder row's read-only
**Last sent on** becomes that company's date (one conditional UPDATE, so two
ticks or a hand-run never both win). A second tick, `bench execute
helixhr.reminders.send_celebration_reminders`, a Redis restart or `clear-cache`
mails no company twice. If *nothing* went out (missing template, a render that
failed before the first mail) the claim is released, so fixing the cause lets
the next tick deliver the same day. If some mail went out before a failure,
the day stays claimed -- a retry would mail those people again -- and the Error
Log says so. Failures and skips are logged once per company per day, not on
every tick. A form save never moves **Last sent on** backwards (the later date wins), so to
deliberately resend today clear it from the bench: `bench --site <site> execute
frappe.db.set_value --args '["HelixHR Celebration Reminder", "<row>",
"last_sent_on", null]'`.

**Per-company templates (plan 2026-10-05-001 U11).** Each (event, company)
sends from its own Email Template, `HelixHR Birthday Reminder - <Company>`
(and the anniversary / holiday equivalents). The migrate that ships this runs
`clone_celebration_templates_per_company`: every row gets its company's copy
of what it sent before, except text still identical to the old seeded default,
which becomes the new body-only default. The shared templates stay but nothing
reads them. Verify after migrate:

```sql
SELECT event, company, email_template FROM `tabHelixHR Celebration Reminder`;
-- every email_template ends in " - <company>"
```

Rendering is the HelixHR sandbox now (no `frappe.*`, unknown variables
raise): an old custom template that called `frappe.db...` stops sending and
logs under `HelixHR celebration reminders` -- open it in the editor, which
refuses it with the reason, and fix or "Reset to default". A body-only
template is wrapped in the shared email theme; one containing `<html`, `<body`
or `logo_url` is sent as is. **Editing or resetting a template does not
lift the 36 h rerun guard**: a company already mailed today is not mailed
again by a hand-run job after the fix.

**Email theme: logo, colour, footer (one for all mail).** Portal → Email
templates → Theme. Logo (PNG/JPEG/WebP, 2 MB, stored public), brand colour
(presets or `#RRGGBB`; header text picked for contrast), footer text
(`{{ company }}`, `{{ portal_url }}`), or Advanced → theme code (full HTML,
must contain `{{ content }}`; placeholders `{{ logo }}`, `{{ company }}`,
`{{ subject }}`, `{{ portal_url }}`, `{{ brand_color }}`). "Send test email"
mails the caller; "Reset to default" clears colour, footer and code, keeps
the logo. Stored in the Single `HelixHR Email Theme`. Details: architecture
→ *The shared email theme*.

**"Test mail logo doesn't show."** Logos are embedded, not linked: sent mail
has `<img src="cid:...">` plus an inline image part. Check the queued mail:
`Email Queue.message` should contain `Content-ID` and `cid:`. No image means
the theme has no logo, the template has "Include company logo" off, or the
file under `sites/<site>/public/files/` is gone (Frappe drops an `embed=` it
cannot read). Do not "fix" it with `host_name`: the old linked logo pointed at
the internal site name, which mail clients cannot reach.

**"HelixHR email theme failed" in Error Log.** Saved theme code raised on
real data; that mail went out in the default theme. Fix the code on the
Theme tab (the save re-validates) or untick custom code.

**"This template failed when it was last sent" (plan 2026-10-05-001 U13).**
A customised portal message template raised on real data and the default
wording went out. The banner reads the newest `HelixHR message template
<event> failed` Error Log row newer than the template's last save; the full
traceback is there. Saving a fix clears the banner.

## Employee gets locked/HR-only fields from more than one place (U5 follow-up)

`helixhr/fixtures/property_setter.json`'s permlevel pass only queried the `DocField` doctype,
which covers fields defined in Employee's own doctype JSON. HRMS adds roughly fifteen more
fields to Employee as `Custom Field` records -- `leave_approver`, `employment_type`, `grade`,
`default_shift`, `expense_approver`, `shift_request_approver`, `payroll_cost_center`, the two
health-insurance fields, and others -- a **separate doctype** from `DocField`, easy to miss
with a query scoped to just the one. Found only because U6 needed `leave_approver` and it
turned out to still be writable by the ESS role. If a future unit needs another Employee
field and it doesn't show up under `DocField`, check `Custom Field` (`dt=Employee`) too.

## Playwright

Three identities log in once via `POST /api/method/login` (not the UI) and save
`storageState` for reuse across specs — see `frontend/tests/e2e/auth.setup.ts`. The
employee/manager `storageState` files back the `employee`/`manager` projects in
`playwright.config.ts`; the "no active Employee" scenario logs in fresh inline instead (it
isn't one of the two projects' identities).

Create the fixtures over HTTP before running Playwright against a site that doesn't already
have them (enable `allow_tests` first, same gate `bench run-tests` itself needs):

```bash
bench --site <site> set-config allow_tests true
# log in as Administrator, then:
curl -b <cookie-jar> -X POST https://<site>/api/method/helixhr.tests.utils.setup_playwright_fixtures
```

Run the suite (values below match this dev VM; adjust `BASE_URL`/`SITE_HOST` elsewhere):

```bash
cd frontend
BASE_URL=http://<frontend-host>:8080 SITE_HOST=<site> \
  TEST_USER_PASSWORD='<value of TEST_PASSWORD in helixhr/tests/utils.py>' \
  yarn test:e2e
```

**ROOT-CAUSED (U11): every JS/CSS asset 404s on a from-scratch CI bench, so the Vue app never
mounts.** CI's e2e job failed non-flakily across three separate pushes/reruns -- every real page
load blank (white screen), including the guest-redirect case first flagged back in U4. Chasing it
by reading text assertion diffs alone went nowhere; what actually cracked it was adding
`screenshot: 'only-on-failure'` to `playwright.config.ts` plus an `actions/upload-artifact` step
on the e2e job (`if: failure()`, diagnostic only, never affects pass/fail) so a failing run's
screenshots and traces survive the runner instead of being discarded on exit. The very first
downloaded trace showed the smoking gun: `page.goto('/helixhr')` returns the HTML shell fine
(200), but every asset under `/assets/helixhr/helixhr/assets/*` -- `index-*.js`, `index-*.css`,
etc. -- 404s. No JS ever runs, so nothing mounts and no client-side router logic (including the
guest-redirect check) ever fires. Confirmed directly: `sites/assets/<app>` is a **symlink to
`apps/<app>/public`**, created by `bench build`, and it's what the dev server actually serves
static assets from. `yarn build` (the CI "Build frontend" step) writes straight into
`apps/helixhr/public/helixhr/` -- it never touches `sites/assets/` at all. Reproduced locally by
deleting this bench's own `sites/assets/helixhr` symlink (404s appeared immediately) and fixed by
running `bench build --app helixhr` (recreated the symlink, 404s gone). CI's workflow had no step
that ever created this symlink; fixed by adding a `bench build --app helixhr` step between "New
site, install apps" and "Start bench" in the `e2e` job.

**Why local verification kept looking clean while CI kept failing**: this dev bench's
`sites/assets/helixhr` symlink was created once, early in this project's very first `bench init`,
and it lives at the *bench* level, not the *site* level -- so it survives every `bench new-site
test_site` / `bench drop-site test_site` cycle done since. Testing against a "freshly dropped and
recreated `test_site`" on this bench therefore never actually exercised the missing-symlink case
that a truly from-scratch bench (every CI run, `bench init` from nothing) hits every time. The
only environment that matched CI's real failure mode was a from-scratch `bench init`, which this
local session never did mid-investigation -- only `bench new-site`/`drop-site` on an
already-initialized bench. Lesson: "fresh site" and "fresh bench" are not the same reset, and only
the latter reproduces a bench-level asset-linking bug.

### Pointing the dev server at a fresh site needs a server reload, not just `bench use`

`localhost:8000` has no site named `localhost`, so `serve_default_site` answers with
`default_site` -- but `frappe serve` reads it **once at startup**. After `bench use e2e_verify`
the pages kept coming from `test_site` while the Playwright API contexts (which send
`Host: $SITE_HOST`) hit the fresh site: a mixed run whose failures were `test_site` drift. Trigger
the Werkzeug reloader (`touch apps/helixhr/helixhr/__init__.py`) after `bench use`, both ways, and
confirm which site answers (e.g. an Administrator `frappe.client.get_count` on a seeded doctype)
before trusting the run.

**As of plan 2026-10-17-001 this trick no longer applies to :8000.** The dev container's :8000 is
`bench --site test_site serve --port 8000`, pinned to `test_site` by `--site`, so neither
`bench use` nor a reload moves it. Run a fresh site's e2e on a second, Host-routed server instead
(next section).

### Fresh-site e2e: a second, Host-routed server on :8001

The final run must be on a fresh site with strict user permissions (memory: test_site drift
masked two real regressions). With :8000 pinned, the method that works on this bench is a second
server that picks the site from the `Host` header, plus sites whose names resolve to loopback:

1. **Name the site `uxN.localhost`** (`ux0.localhost`, `ux1.localhost`, …). Chromium and WebKit
   resolve any `*.localhost` name to 127.0.0.1 with no `/etc/hosts` edit, and the browser sends
   that name as `Host`, which is the site directory Frappe looks for.
2. **Create it** in the container, with strict permissions and a raised queue bound (see "No job
   worker" below):

   ```bash
   bench new-site ux3.localhost --db-root-password <root> --admin-password <admin> \
     --install-app erpnext --install-app hrms --install-app helixhr
   bench --site ux3.localhost set-config allow_tests true
   bench --site ux3.localhost set-config max_queued_jobs 100000
   bench --site ux3.localhost execute frappe.db.set_single_value \
     --args '["System Settings","apply_strict_user_permissions",1]'
   bench --site ux3.localhost execute helixhr.tests.utils.setup_playwright_fixtures
   ```

3. **Start the Host-routed server** inside the container, from `sites/`:

   ```bash
   cd sites && ../env/bin/python -c 'import frappe.app; frappe.app.serve(port=8001, site=None, sites_path=".", no_reload=True)'
   ```

   `site=None` is what makes it route by `Host`. `no_reload=True` keeps it from fighting the :8000
   server's reloader — and means it **does not pick up Python changes: restart it after every
   `api.py` (or any `helixhr/*.py`) edit**, or the e2e run tests the old server code against the
   new frontend.
4. **Forward the port.** The container publishes :8000 but not :8001, so forward the host's
   127.0.0.1:8001 to the container's :8001 (a 20-line socket relay or `socat`; the container's IP
   is `docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}'
   frappe_docker_dev-frappe-1`).
5. **Run** from `frontend/`, with the Chromium projects listed explicitly (mobile WebKit is a CI
   gate here):

   ```bash
   rm -rf tests/.auth
   BASE_URL=http://ux3.localhost:8001 SITE_HOST=ux3.localhost npx playwright test \
     -c tests/playwright.config.ts --workers=1 --project=setup --project=employee \
     --project=manager --project=hr --project=it --project=portal-admin --project=hr-user
   ```

   Delete `tests/.auth` first: stored sessions belong to the last site you ran against.

A spec that fails here must be proved pre-existing by running it against a fresh site built from
`main` the same way — never by comparing failure counts.

### No job worker in the dev container, and `QueueOverloaded`

The dev container runs the two `serve` processes and nothing else: no RQ worker, no scheduler. Every
`frappe.enqueue` (notification mail, background exports, the email queue flush) lands in Redis and
stays there. The queue is shared by every site on the bench, and `frappe.enqueue` refuses once it
holds `max_queued_jobs` (default 500, plus 50 per site) with `frappe.QueueOverloaded` — "Too many
queued background jobs". On this bench, with a couple of dozen verification sites, a few e2e runs
fill it and every write that sends a notification starts failing in ways that look like app bugs.
Set `max_queued_jobs` high on any test site (`bench --site <site> set-config max_queued_jobs
100000`), or start a worker (`bench worker`) for a run that needs queued jobs to actually execute.
Neither belongs on a real site.

### Playwright wipes `frontend/test-results/`; audit captures go to `.audit-shots/`

Every Playwright run empties `frontend/test-results/` before it starts. The U18 capture script
(`frontend/tests/audit-shots.mjs`) used to write its "before" set there, and the next e2e run deleted
it. Captures now land in `.audit-shots/<label>/` at the repo root (gitignored):

```bash
cd frontend
BASE_URL=http://localhost:8000 node tests/audit-shots.mjs before
BASE_URL=http://localhost:8000 node tests/audit-shots.mjs after
```

Anything else you want to keep across a run — the `/impeccable` probe's `test-results/audit/`
screenshots included — must not live under `test-results/` either.

### Full local Playwright runs need low parallelism, and a data reset between runs (U11)

`bench start`'s Werkzeug dev server (used both here and in CI) isn't built for the kind of
concurrency `fullyParallel: true` throws at it. On this local Docker bench, running the full
suite with its default worker count against an already-warm site produced transient failures
(login-dashboard heading not visible, leave-type dropdown not populated) that vanished when the
same suite was rerun with `--workers=1` — this is contention/timing on the single dev-server
process, not an application bug. CI gets away with the default parallelism because it always
runs against a freshly created site with no accumulated load; a long-lived local dev/test site
does not have that luxury.

Separately, `timesheet-approval.spec.ts` says up front that it's designed to run once per site
(it drives a real reject → resubmit → approve cycle against "this week", and a second run finds
that week's Timesheet already `Approved`, which is correct behavior, not a bug, but reads to
Playwright as "combobox is disabled" because the page correctly hides the edit form). Reset
before every local rerun of the full suite:

```python
# bench --site <site> console
import frappe
emp = frappe.db.get_value("Employee", {"user_id": "employee@helixhr.test"}, "name")
for ts in frappe.get_all("Timesheet", filters={"employee": emp}, pluck="name"):
    frappe.db.set_value("Timesheet", ts, "docstatus", 2, update_modified=False)
    frappe.db.delete("Timesheet Detail", {"parent": ts})
    frappe.db.delete("Timesheet", {"name": ts})
for la in frappe.get_all("Leave Application", filters={"employee": emp}, pluck="name"):
    frappe.db.set_value("Leave Application", la, "docstatus", 2, update_modified=False)
    frappe.db.delete("Leave Application", {"name": la})
frappe.db.commit()
```

Use raw `frappe.db.set_value`/`delete` here, not `doc.cancel()` / `frappe.delete_doc()` -- see
the next section for why a plain `doc.cancel()` from a bare `bench console` session can itself
throw.

### A bare `bench console` session can crash on `doc.cancel()`/`doc.save()` -- upstream Frappe bug, not ours (U11)

Cancelling or saving a document that has a Notification alert on it (this app ships
`HelixHR Timesheet Status Changed` on `Timesheet`, `["dt": "Notification"]` fixture) from a bare
`bench --site <site> console` session can raise:

```
UnboundLocalError: cannot access local variable 'value' where it is not associated with a value
```

from deep inside `frappe/locale.py:get_locale_value` (`return value or frappe.db.get_default(key)`
-- `value` is only assigned when `lang and lang != "en"`, so a session where `frappe.local.lang`
is `None` or exactly `"en"` hits an unbound local, not a project bug -- every frame in the
traceback is inside `apps/frappe`, none in `helixhr`). A real HTTP request (the browser sessions
Playwright drives, and presumably production traffic) sets `frappe.local.lang` from the request
context and does not hit this; a bare console session never goes through that request setup, so
`frappe.local.lang` stays `None`. Confirmed this only reproduces via direct console
`doc.cancel()`/`doc.save()` calls, never through the app's own `act_on_approval` /
`apply_workflow` code paths exercised by Playwright or the Python test suite -- so no HelixHR
code change here. Work around it in the console with raw `frappe.db.set_value` (see above)
instead of the full `Document.cancel()`/`.save()` lifecycle when cleaning up test data by hand.

## The app shell never existed until after U11, and the e2e suite could not see that

U3's plan step 1 ends "...load the shell with the bottom nav (phone) or side nav (desktop) from
U1". That shell was never built. `frontend/src/App.vue` shipped as `<div><router-view /></div>`
and stayed that way through U4-U12: eleven working pages with no way to reach ten of them except
by typing the URL. The dashboard's three quick-action buttons were the only links on the entire
portal.

**Why every unit passed anyway.** Every e2e spec written before this navigates with
`page.goto('/helixhr/leave')` and friends. Not one of them clicked a nav item, so "does this
portal have navigation at all" was never asserted, and a portal with zero navigation produced a
fully green suite. `tests/e2e/navigation.spec.ts` now covers the gap: it reaches every page by
clicking, checks `aria-current` follows the route, checks Approvals is hidden from a
non-manager and present for a manager, exercises the phone tab bar and its More sheet, and
checks `/not-linked` still renders with no nav chrome.

**Lesson for future units.** A route-level test that starts with `goto(url)` proves the page
renders. It proves nothing about whether a user can get there. At least one test per navigation
surface has to travel the way a person would.

### Three real bugs the shell work uncovered

- `createResource({ auto: true })` at *module* scope never fetches. frappe-ui hangs auto-fetch
  off the owning component's `onMounted`, and a module-scope resource has no owning component.
  The shared unread-notification count sat at zero with five unread rows in the API until
  `unreadCount.fetch()` was called explicitly. Anything created outside `setup()` must fetch by
  hand.
- The app mounts *before* the first router guard resolves. The shell's `onMounted` asked for the
  manager's direct-report count, saw `session.employee` still null, gave up, and never retried,
  so managers silently lost their Approvals nav item. That lookup is chained off the guard's own
  `setEmployee()` now, not off a component lifecycle hook.
- Profile rendered a literal `{}` for Manager. It resolved the name with
  `frappe.client.get_value` on the *manager's* Employee row, which U5's permlevel lock correctly
  forbids -- the call returns `{}`, not an error. Profile now reads everything, the manager's
  name included, from `helixhr.api.get_my_profile`; the same trap is why that is a server
  projection and not `frappe.client.get`.

### Do not run `prettier` on `frontend/`

The repo-root `.editorconfig` sets `indent_style = tab` for `*.js`/`*.vue` (it exists for
Frappe's Python and JSON conventions), Prettier honours `.editorconfig`, and the frontend is
2-space throughout. A single `npx prettier --write src` rewrote all 22 source files to tabs and
collapsed the one-attribute-per-line style `eslint-plugin-vue` enforces. `yarn lint`
(`eslint src`, with `--fix`) is the formatter for this directory; there is no prettier script in
`package.json` for a reason.

### The package manager is Yarn 1, whatever AGENTS.md's dependency section says

`frontend/` has a `yarn.lock` and is Yarn 1 (`yarn install`, `yarn add`). AGENTS.md's "Dependency
safety" list still says "Node: pnpm, commit the lockfile" — that line is wrong for this repo and
correcting it is tracked separately (plan 2026-10-17-001, Deferred). Do not run `pnpm install`
here: it writes a second lockfile and a different `node_modules` layout, and the reka-ui
single-copy guard below fails on it.

## shadcn-vue: copying a component in (plan 2026-10-17-001 U2)

Only shadcn-vue's Command is in the app (`frontend/src/components/ui/`), as plain JS on
Tailwind 3; copying in anything else is a design decision first (`docs/design-system.md`,
"`components/ui/`"). When one is taken, these are the defects the tooling has, each of which cost
time on 2026-10-17:

- **The shadcn-vue MCP's `view` is not a source of truth.** It drops dependencies and prints an
  add command that is wrong for this repo. Read the real dependency list with the CLI:
  `npx shadcn-vue@latest view @shadcn/<item>` (its `dependencies` and `registryDependencies`).
- **`shadcn-vue add` has no `--dry-run`, and it writes.** It installs packages, rewrites
  `package.json` ranges and adds files in one go. **Never run `add` in `frontend/`.** Preview in a
  scratch copy instead — copy `package.json`, `yarn.lock`, `components.json`, `jsconfig.json`,
  `tailwind.config.cjs`, `vite.config.js` and `src/` to a temp directory, run `add` there, and diff.
  In that preview, adding `command` rewrote the ranges to `reka-ui ^2.11.0` and `@vueuse/core
  ^15.0.0` and added `@lucide/vue` — none of which this app wants.
- **`view` prints TypeScript** (`<script setup lang="ts">`, typed `defineProps<...>()`) even with
  `"typescript": false` in `components.json`. Convert by hand: plain `defineProps({...})`, no type
  imports.
- **The CLI writes props for the newest reka-ui**, not the installed one. Check every forwarded
  prop and emit against the reka-ui version `yarn.lock` resolves.
- **It needs `frontend/jsconfig.json`** with the `@/*` → `./src/*` path; without it the CLI cannot
  resolve the `components.json` aliases. The file is there now; keep it.
- **Rewrite on copy-in** (the `uiComponents.test.js` guard fails otherwise): lucide imports to
  `Icon.vue` + `lib/icons.js`; any Tailwind v4 syntax (`w-(--x)`, `size-*` inside arbitrary
  selectors) to v3; `dark:` variants dropped (the portal has no dark mode); any opacity step on a mapped colour (`bg-muted/50`,
  `bg-background/20`) to a solid Signal step — the mapped names are hex variables and the modifier
  generates nothing.

**`tailwind-merge` must stay on 2.x.** 3.x understands only Tailwind v4 class names, so on this
app's Tailwind 3 it would silently mis-merge (or fail to merge) classes `cn()` is asked to
combine. `package.json` declares `^2.6.1`; `uiComponents.test.js` fails on an installed 3.x, so
a bump to 3 is refused, not merged.

**Yarn 1 does not dedupe reka-ui by itself.** Declaring `reka-ui ^2.10.4` next to frappe-ui's own
`^2.5.0` made Yarn 1 resolve a second, newer copy instead of reusing the installed one. Two copies
are a bundle-size cost and a correctness risk: reka-ui's components find each other through
provide/inject keys created per copy, so a Command from one copy and a `ListboxFilter` from the
other would not connect. Merge the entries by hand in `yarn.lock` into one block
(`reka-ui@^2.10.4, reka-ui@^2.5.0:`) resolving to the version already installed, then `yarn
install --frozen-lockfile` to prove it holds. `uiComponents.test.js` asserts exactly one installed
copy. `@vueuse/core` is the opposite case: its two majors (10 for frappe-ui, 14 for reka-ui)
coexist by design, and a copied file may only use APIs that exist in 10.11.

## Re-running the `/impeccable` UI audit

The pass that produced the contrast/touch/focus corrections used a throwaway Playwright probe
rather than a saved script -- it logs in as both fixture users, loads all ten routes at 1440px
and at 360px with `hasTouch: true` (without that, `pointer: coarse` never matches and every
touch-target check silently passes), and reads back computed contrast ratios, target sizes,
focus-ring styles, heading order and console errors in one render. Screenshots land in
`frontend/test-results/audit/` (gitignored).

Two things it gets wrong unless you account for them, both of which cost real time here:

- **Disabled controls are exempt.** WCAG 1.4.3 does not apply to disabled elements. The three
  hits that survive on the Timesheet page are the `Select`s for an already-approved week; they
  report `disabled: true`. Do not "fix" them.
- **`<label for>` is not the only way to name a control.** A naive probe that checks only
  `aria-label`/`textContent` reports all 18 frappe-ui `FormControl` inputs as unnamed. They are
  correctly associated via `label[for]` + generated `id`.

Run `node .claude/skills/impeccable/scripts/detect.mjs --json frontend/src` for the mechanical
slop checks; it is fast and catches things like the thick coloured `border-l-4` the unread
notification rows used to carry.

## Three bugs the e2e suite could not see, and why

All three shipped green. Each is the same shape: a test asserted that a *label* appeared and never
that the thing behind it worked.

- **Sign out dumped users on a Frappe "Not permitted" page.** `logout` is POST-only; `call('logout')`
  sent a GET because `call()` only upgrades to POST when given params. Frappe refused with
  `PermissionError`, a bare `.catch(() => {})` swallowed the 403, and the redirect ran with the
  session still alive -- at which point `/login` 301s a logged-in user to their Desk home page,
  which an Employee Self Service user cannot open. No test clicked Sign out.
- **`attendance_this_month` never worked, for anyone, ever.** `_get_attendance_summary` passed the
  `datetime.date` objects `get_first_day()`/`get_last_day()` return to
  `hrms.api.get_attendance_calendar_events`, which is annotated `from_date: str`; Frappe's typing
  validation raised `FrappeTypeError` and `_safe` turned it into `null`. The card rendered "Nothing
  recorded yet" regardless of real attendance -- a type error wearing a plausible empty state, which
  is the failure mode that hides longest. Any call into an `hrms.api` method must stringify dates.
- **An employee could never see why their timesheet was sent back.** `Timesheet.vue` read the
  manager's comment with `frappe.client.get_list` on `Comment`, a doctype the Employee Self Service
  role cannot read, so the call 403'd on every rejected week. `timesheet-approval.spec.ts` asserted
  only that the text "Sent back" was visible, never the reason, so the flow passed for months. The
  comment now ships inside `get_my_week`'s payload, resolved server-side, and both the Python and
  e2e tests assert the reason text itself.

**The pattern worth remembering:** assert the payload, not the chrome. "Sent back is visible" and
"the employee can read why" are different claims, and only the second one is the feature.

## Attendance exceptions are dormant until a check-in device exists (R16)

No attendance device is configured, so the Attendance page's exceptions strip needs a rule that
does not turn every past day red the moment it ships. `helixhr.api.get_my_attendance` only counts
a day as **missing** when it is:

- on or after `tracking_since` — the employee's **first ever** submitted Attendance record. Before
  that date the company simply was not recording, so nothing can be absent from it. With no records
  at all, `tracked` is false and `missing` is always empty;
- strictly before today (today is not late yet);
- not already recorded, not a holiday on the employee's holiday list, and not covered by approved leave.

If the employee has no resolvable holiday list, working days are unknowable, so `working_days_known`
comes back false and `missing` stays empty rather than being guessed.

**This needs no code change when the device arrives.** The first real Attendance record sets
`tracking_since` and the feature starts working from that date forward. `late` reads Attendance's
own `late_entry` flag, which only a device (or HR) sets, so it stays at zero until then too.

`helixhr/tests/test_api_attendance.py` covers the no-data case first, because that is the one that
ships today.

## The check-in button is invisible until three things are true (P3-U4)

The Today strip on Attendance offers a punch only when **all** of these hold, and the reason it
shows names the one that does not:

1. HR Settings → **Allow Employee Checkin From Mobile App** is on. Off, and the strip reads
   "Check-in isn't set up for you yet" — the same sentence as no shift at all, because from the
   employee's side they are the same situation.
2. The employee has a submitted, Active **Shift Assignment** whose Shift Type window (grace
   periods included) contains *now*. This is HRMS's own rule: `fetch_shift` resolves a punch to a
   shift by timestamp, and a punch outside the window is stored `offshift`, never becomes
   Attendance, and later reads as a missing day. Inside an assignment but outside the window, the
   strip says when check-in opens.
3. The browser gives a location. There is no coordinate-less punch from the portal, whatever HR
   Settings' `allow_geolocation_tracking` says — the sheet's fallback is Fix a day.

**A fresh site has no Shift Type at all**, so the button never appears until somebody creates one.
`preflight.check_shift_types` warns about that, and about a Shift Type whose `last_sync_of_checkin`
has stalled (punches pile up as bare Employee Checkin rows that never become Attendance).

Debugging "why is the button missing": read `checkin` out of the API rather than the DOM.

```bash
bench --site <site> console
# >>> frappe.set_user("someone@example.com")
# >>> helixhr.api.get_my_attendance("2026-09-01", "2026-09-30")["checkin"]
```

The seeders `helixhr.tests.utils.ensure_test_shift_type` / `assign_test_shift` create a window that
covers the whole site day, which is what makes the Python and Playwright check-in suites runnable at
any hour. HRMS refuses a Shift Type whose window *plus grace* overlaps itself across midnight, so
that seeded window has zero grace on both sides.

## Roster: end vs cancel, the nightly Inactive job, and check-ins (plan 2026-09-30-001)

**End, don't cancel.** "End it" sets `end_date` on the submitted Shift Assignment; the record and
every check-in matched to it stay intact. "Cancel it" cancels the document (docstatus 2) and HRMS
refuses it once any Employee Checkin or Attendance references the assignment
(`validate_employee_checkin` / `validate_attendance`). The portal shows that refusal as "This shift
can't be cancelled because check-ins or attendance are already recorded against it. End it on a
date instead." Cancel is for an assignment made by mistake, before anyone worked it.

**Stock HR User has no cancel on Shift Assignment.** Only HR Manager (and System Manager) can
cancel; an HR User gets "You don't have permission to do that." This is accepted on purpose (plan
Open Questions) -- end-dating covers the real need -- so there is no DocPerm delta for it. If HR
asks for it, the place is `patches/v1_0/apply_permission_deltas.py`, not a permission bypass.

**A nightly HRMS job flips ended assignments to `Inactive`.**
`mark_expired_shift_assignments_as_inactive` (daily, `hrms/hooks.py`) sets `status = Inactive` on
every assignment whose `end_date` is past. Cancel sets `Inactive` too. So `status` cannot tell a
finished shift from a cancelled one, and a roster that filtered on `status = Active` would show last
month's weeks empty. `get_roster_week` therefore reads **`docstatus = 1` plus the date range**
(`start_date <= Sunday`, `end_date` unset or `>= Monday`) and ignores `status`; a past-week test in
`test_api_roster` pins it. Check-in is different: HRMS resolves a punch only against **Active**
assignments, which is why the check-in rules above still say "submitted, Active".

**Editing today's shift while someone is checked in.** A punch is matched to a shift window when it
is recorded (`fetch_shift`). End or change an assignment on today and the punch already made stays
on the old shift; the next punch is matched against whatever covers *now*, and if nothing does, it
is stored `offshift` and never becomes Attendance (see "Punches that exist but never become
Attendance"). The roster sheet warns whenever the edited date is today. Prefer changing from
tomorrow; if today must change, check the person's punches for the day afterwards and fix the day
through an Attendance Request if needed.

**Roster change requests use a coverage snapshot, not `modified`** (plan 2026-10-31-001). A
manager's request stores, per employee, the window it touches and the submitted assignments
overlapping it. Approval compares that snapshot again; `status` and `modified` are ignored because
the nightly Inactive job rewrites them, and names are ignored because HR's "change from date"
creates new records. A mismatch sends the request back to the manager with the employee named --
that is the expected outcome when HR edited the same person directly, not a bug. Requests only
accept dates from tomorrow in the employee's company time zone, which also keeps them clear of the
"editing today's shift" problem above.

**Skipped off days have no assignment, so punches fall back to `default_shift`** (plan
2026-11-03-001). A request with "Skip weekly offs and holidays" creates one Shift Assignment per
working run and none on the off days. A check-in on such a day attaches to the Employee's
`default_shift` (or is `offshift` if there is none). That is expected; fix a real off-day shift
with an Assign on that day.

**Run-aware edits are a portal behaviour, not a Desk one.** Change or End in a request acts on the
whole run of blocks separated by off days (later blocks are cancelled or recreated). Desk edits one
Shift Assignment. If HR edits a run in Desk, end or cancel each block by hand. Requests sent before
the skip feature (snapshot without `v: 2`) keep the single-block rules. A request returned as
"shifts changed after this request was sent" may now mean the recomputed create / end / cancel
steps differ from the stored ones (holiday list edited, for example), not only coverage.

**Roster skip: which days are weekends** (plan 2026-11-06-002). "Skip weekends" uses the person's
holiday-list weekly-off rows when the list has any, else Saturday and Sunday; "Skip holidays" uses
the list's other rows. HRMS stores weekly offs as Holiday rows only after HR presses "Add to
Holidays", so a list of public holidays alone gets Saturday + Sunday. Preflight "Holiday list
weekly offs" names lists with no weekly-off rows or rows that stop before the list ends. Check a
site from `bench --site <site> console`:

```python
from frappe.utils import today
from hrms.utils.holiday_list import get_holiday_list_for_employee as hl_for
used = {}
for e in frappe.get_all("Employee", filters={"status": "Active"}, pluck="name"): hl = hl_for(e, raise_exception=False, as_on=today()) or "(none)"; used[hl] = used.get(hl, 0) + 1

for hl, n in used.items(): print(hl, n, "employees, weekly_off rows:", frappe.db.count("Holiday", {"parent": hl, "weekly_off": 1}), "list:", frappe.db.get_value("Holiday List", hl, ["from_date", "to_date"]))
```

- Weekends skipped on a 6-day or weekend-working site: the lead unticks Skip weekends, or HR adds
  the right weekly-off rows (Holiday List -> Weekly Off -> Add to Holidays, once per day off) for
  the whole period.
- Weekends kept after some month: the list's weekly-off rows stop early; add them to the end.
- "Their weekends/holidays can't be worked out": no list, or the range runs past the list's end.
- A pending request comes back "days off or shifts changed after this request was sent" after this
  change or a holiday-list edit: the lead reopens and resends.

One-day "No shift that day" leaves no assignment, so a punch that day falls back to
`default_shift`, as skipped days do.

## Bank and ID history is masked, and fills need a password

`events.version_before_insert` masks bank and ID values in every new Employee Version; patch
`v1_0.mask_employee_identifier_history` masked older rows (idempotent, re-run with
`bench --site <site> execute helixhr.patches.v1_0.mask_employee_identifier_history.execute`).
If an Employee save fails with an error from that hook, the mask failed and the save was blocked on
purpose: fix the cause, never bypass the hook. `personal_email` stays unmasked.

A first-time fill of Bank & IDs asks for the employee's password. On a site with
`disable_user_pass_login` (Microsoft sign-in only) there is no password to re-check, so the fill
goes through without it; the timeline comment and HR alert below are the only controls there. Self-filled details carry an Info Comment "Self-filled by the employee, not
verified by HR" on the Employee timeline, and HR Managers get an alert for bank fills.

A group counts as blank (fills instantly) or filled (goes to HR) by its identity fields only;
`salary_mode` never decides it, so HR pre-setting salary mode does not block a first fill. A
`salary_mode` already on file and different from the one submitted goes to HR as its own row. An HR
Manager's own fill alerts the other in-scope HR Managers; a sole in-scope HR Manager alerts nobody.
If Bank & IDs shows no Edit button, `get_my_profile` listed `groups` in `failed_sections`: check the
Error Log for "HelixHR profile section failed: groups".

Preflight "Bank & IDs fields" (`check_profile_change_fields`) confirms every Employee field behind
the self-edit exists. A missing standard field (`salary_mode`, `bank_name`, `bank_ac_no`, `iban`,
the passport and health-insurance fields) FAILs: the portal would silently drop that value. A
missing India regional field (`ifsc_code`, `micr_code`, `pan_number`, `provident_fund_account`) only
WARNs, and the first-fill core-field rule skips it; `test_site` WARNs on those by design.

## Punch coordinates are erased on a schedule, and the period is unset by default (P3-R28)

`helixhr.tasks.null_stale_checkin_coordinates` runs daily and does nothing at all until an operator
sets the period:

```bash
bench --site <site> set-config helixhr_checkin_location_retention_days 90
```

It nulls `latitude`, `longitude` and `geolocation` on Employee Checkin rows older than that **and**
strips the same three fields out of their `tabVersion` rows — Employee Checkin has `track_changes`,
so erasing the row alone erases nothing. `events.employee_on_update` does the same immediately when
an Employee's status becomes `Left`. Both paths are idempotent: an erased row no longer matches the
`is set` filter that selects them.

Two things to know before changing it:

- The job never restores anything. A period set too short is a one-way loss, which is why it is
  unset until HR and legal choose a number (`preflight.check_checkin_location_retention` warns
  while it is).
- It writes with `frappe.db.set_value(..., update_modified=False)` rather than saving the document.
  A save would rerun HRMS's `validate`, which refuses a coordinate-less punch while geolocation
  tracking is on — that is, it would refuse to erase anything.
- "Erased" is `latitude = 0`, `longitude = 0`, `geolocation = ""`. Frappe's Float columns are
  `NOT NULL`, so zeroed is as empty as the column gets, and the selection filter is
  `or_filters` on `is set`, which is what makes a second pass over the same rows a no-op.

## "Location denied" and "the site is not allowed location" look identical (P3-KTD12)

The Geolocation API reports a `Permissions-Policy` block and a person tapping **Block** the same
way: `PERMISSION_DENIED`, code 1, with no prompt. `lib/geolocation.js` classifies that as
`denied`, and the sheet shows browser-setting advice — which is unfixable advice when the real
cause is a header. Two things separate them, in this order:

1. **How many people see it.** One employee → their own choice, and the padlock advice in the
   sheet is right. *Everybody*, including someone who has never used the portal before → it is the
   origin, not a person.
2. **Read the effective header, which is the deterministic answer:**

   ```bash
   curl -sI https://<host>/helixhr | grep -i permissions-policy
   ```

   It must contain `geolocation=(self)`. The app sends it with `setdefault`, so a reverse proxy
   that sets its own `Permissions-Policy` wins — `geolocation=()` from nginx disables the API for
   the whole origin and no browser setting can undo it. `preflight.check_public_endpoint` FAILs on
   exactly this once `helixhr_public_url` is set, and CI greps for the value on the built shell, so
   both halves have a standing guard. `docs/deployment.md` carries the nginx rule.

A **third** cause never reaches the `denied` copy at all, and that is deliberate: on a plain-`http`
origin `window.isSecureContext` is false, `getPosition()` short-circuits to `insecure` before it
touches the API, and the sheet says "Location needs a secure connection". So a dev bench reached
over `http://<LAN IP>:8000` always shows *that* sentence, never the padlock one. If somebody
reports the padlock copy on a plain-HTTP bench, the browser is lying about the secure context (a
`localhost` alias) and the header is still worth checking.

Chrome's console prints a `Permissions-Policy` violation warning when the header is the cause,
which is the fastest confirmation with a phone on the desk and DevTools attached.

## Punches that exist but never become Attendance

The punch succeeded, the day sheet lists it, and the calendar still says **No record** a week
later. This is HRMS's own pipeline, not the portal's, and it has exactly two causes.

**The punch was `offshift`.** `EmployeeCheckin.fetch_shift` resolves a punch to a shift by
timestamp inside the shift's window *plus grace*; a punch outside every window is stored with
`offshift = 1` and no `shift`, and HRMS's auto-attendance job only ever marks attendance for
punches that carry a shift. The portal refuses such a punch up front — `_shift_window` makes the
same HRMS call and the strip says when check-in opens instead — so an `offshift` row from the
portal means the assignment or the shift timings changed between the page load and the tap. Check
one:

```bash
bench --site <site> execute frappe.client.get_list \
  --args '["Employee Checkin", {"employee": "<EMP>"}, ["name","time","shift","offshift","log_type"]]'
```

**The shift's sync never advances.** HRMS marks attendance only for punches *older* than the Shift
Type's `last_sync_of_checkin`, and it only advances that field by itself when **Auto Update Last
Sync** is on. A shift with the flag off and a stale (or empty) `last_sync_of_checkin` collects
punches for ever: every one of them stays a bare Employee Checkin row, and each of those days later
reads as a missing day in the exceptions strip. `Process Attendance After` being empty has the same
end effect from the other direction — HRMS has no start point. `preflight.check_shift_types` WARNs
on all three (empty `process_attendance_after`; and, with auto-update off, an empty
`last_sync_of_checkin` or one older than two days), which is why the shift lines in a preflight run
are worth reading even though none of them FAIL.

The day sheet is honest about the intermediate state on purpose: a day with punches and no
Attendance row reads **"Checked in, attendance not marked yet"**, never "No record". If that
sentence is still there the next morning, it is one of the two causes above.

## Frappe caches "this doctype has no workflow", and only a save or a cache clear moves it

`frappe.model.workflow.get_workflow_name(doctype)` is cached, **including the negative answer**. A
site that had no Attendance Request workflow before the fixture landed can therefore go on
believing it: `get_transitions` returns nothing, the manager's Approve does nothing visible, and
`act_on_approval` refuses as though the request were already decided.

Nothing special is needed on a normal deploy — `Workflow.on_update` calls
`frappe.clear_cache(doctype=document_type)` every time the fixture is imported, which is what
`bench migrate` does, and `install-app` clears the cache anyway. That is exactly why no cache patch
ships with P3-U5. Two situations still bite:

- A long-running worker on a site where somebody edited the Workflow **row** through SQL rather
  than a save. Then: `bench --site <site> clear-cache` (and `bench restart` if the worker is old).
- Somebody deactivating the workflow in Desk to "turn the feature off". The next `bench migrate`
  re-imports the fixture with `is_active: 1` and turns it back on. Rolling the feature back is a
  code change — `docs/deployment.md` has the procedure.

`test_attendance_request_workflow.TestAttendanceRequestWorkflow.test_the_workflow_is_installed_and_active`
asserts through `get_workflow_name` rather than `frappe.db.exists`, so a fresh install that leaves
the cache wrong fails in CI rather than in production.

## Profile photos: the `user_image` sync, the dev-server cache, and Desk uploads

**ERPNext copies `Employee.image` into `User.user_image` on every Employee save.**
`Employee.on_update` calls `update_user`, which sets `user_image` and inserts a second File row that
attaches the image to the User. Anyone with User read could then download the private photo through
that row (R6). For a private **JPEG** the save also crashes, because Frappe re-reads the private
file as text while stripping EXIF, so the whole Employee save fails. HR's `save_person`,
`update_my_profile` and a Desk edit are all Employee saves.

The guard is in `events.py`. `employee_before_save` takes a portal photo URL out of `doc.image`
before the write, and `employee_on_update` puts it back with `db_set` after `update_user` has run,
inside the same transaction. The upload method itself never saves the Employee. If `user_image`
ever shows a `/private/files/...-photo` path, or a File row attached to User points at a photo,
something is saving Employee outside those hooks. Start with a new doc event or a script that calls
`db_update` directly.

**The dev server sends `no-cache` on everything.** `bench start`'s development server overrides
caching headers, so on the dev bench the browser re-fetches every avatar and DevTools never shows
`private, max-age=300`. That does not mean caching is broken. It is pinned by a response-header
test (`test_api_profile.py`, `test_the_owner_gets_inline_jpeg_bytes_with_a_private_cache`) that
reads what the method sets. Check it by hand only behind nginx on a production-mode bench.

**A photo set in Desk is checked, not re-encoded.** `events.file_before_insert` applies to every
File attached to (Employee, `image`), whichever path created it. A public one is refused (`A profile
photo must be private.`), and the PNG/JPEG type, size and signature policy applies. Only the portal's
`upload_my_photo` re-encodes, though, so a Desk upload keeps its EXIF (including GPS) and its full
size. Tell HR to have employees set their own photo from Profile, or accept that trade-off for
Desk-set photos. Photos that were already public before this shipped are not migrated (plan:
Deferred).

## HR's half of the attendance approval is in the portal now (P4-U1)

This section used to say the opposite, and the change is the thing to remember: in phase 3 an
attendance request needed **two** approvals, the manager's save and then HR's submit in Desk, and
the portal deliberately showed only the first. P4-R6 collapsed that. **The reports-to manager's
`Approve` is now the submit** — it writes the Attendance rows — and HR is involved only where a
manager handed a request over with `Send to HR`, or where HR raised one itself.

So there is no longer an HR step to look up. What is worth knowing:

1. A request handed over sits at **Pending HR**, the employee's screen reads "Waiting for HR", and
   it appears in the **HR queue on the portal's Approvals page** for every HR Manager, tagged with
   an "HR" chip and the sender's note. HR Managers are also emailed, by the fixture Notification
   `HelixHR Attendance Request Sent To HR`. Desk still works, but nobody has to go there.
2. Deciding needs the **HR Manager** role. `events._is_hr` is `Administrator`, HR Manager or System
   Manager — HR User is outside it, on purpose. An HR Manager cannot decide their *own* request at
   any step: the fixture condition refuses it and `attendance_request_before_submit` refuses the raw
   route.
3. **Approve** is the submit that writes the Attendance, whoever presses it. A *manager's* Approve
   is refused when any day in the range has picked up real attendance since the request was sent —
   "Some of those days now have attendance; send this to HR instead" — because a line manager cannot
   read Attendance and cannot weigh an overwrite. HR is not gated for that reason.
4. **Send back** and **Reject** both require a reason, and the reason goes on the record
   (`helixhr_decision_reason`), not into a Comment. A decision taken in Desk through the Actions
   menu carries none, and the employee then reads the fallback "No reason was given, ask your
   manager or HR for details" — which tells them nothing. **If you decide one in Desk, fill in
   Decision Reason.**
5. **Rejected is terminal and the employee removes the row.** There is no `Edit` transition off it.
   That is deliberate: a Workflow cannot move a document from docstatus 0 to 2, and HRMS's
   `validate_request_overlap` refuses a new request over any existing one below docstatus 2, so a
   terminal row left in place would block those dates for ever. The employee's action is worded
   **Remove**, the reason survives into the Deleted Document snapshot, and the dates are then free.

Two failure modes to expect at the submit, both of them HRMS's `validate` rerunning:

- **Approved leave landed after the request was sent.** HRMS refuses the submit. Send it back with
  a reason; the day is already covered by leave.
- **Overlap with another Attendance Request**, which arrives as an HTML `msgprint`. The portal
  flattens those to one sentence (`toPlainMessage` in `frontend/src/lib/errorMap.js`); in Desk you
  see the table.

And one thing nobody must do: **never cancel an approved request to correct a day.** HRMS cancels
the Attendance rows the request wrote, including a row it had rewritten in place, so a day that was
Present ends with no attendance at all. Re-mark the day by hand instead. The portal refuses a
request over a day that already carries real attendance for this exact reason (P3-KTD14), and the
manager's Approve re-checks it at decision time (P4-KTD5).

## Two reminder emails for one birthday: what the refusal and the FAIL say

Frappe merges `scheduler_events` across installed apps and offers no way to remove another app's
job, so HRMS's stock birthday and anniversary emails keep going out for as long as HRMS's own
checkboxes are ticked, and HelixHR's branded one goes out for as long as HR has picked a template
(P4-KTD10). Both at once is two emails to everybody, every morning — and the first sign of it is
usually somebody forwarding you both.

There are two guards, and the words are worth recognising because they name the same two fields
each time.

**At the point HR creates it.** `events.hr_settings_validate` refuses the HR Settings save:

```
HRMS and HelixHR would both send the birthday email: untick 'Birthdays' in
HR Settings > Reminders, or clear 'HelixHR Birthday Template'.
```

The anniversary wording is the same shape — "the work anniversary email", `'Work Anniversaries'`,
`'HelixHR Work Anniversary Template'`. Both strings come from `reminders.EVENTS`, which is also
where the preflight line reads them, so a form label and a message can never drift apart.

**After the fact.** `helixhr.preflight.run`'s `Celebration reminders` line, for the routes that
never reach a `validate` — a fixture import, a raw `db_set`, a restored site:

```
FAIL  Celebration reminders  Birthday: both HRMS and HelixHR would send -- untick
      'Birthdays' in HR Settings or clear 'HelixHR Birthday Template'
```

The same check FAILs for a different reason worth telling apart: a picked template that has since
been **deleted** ("… names Email Template 'X', which does not exist -- nothing is sent"). That one
is quiet in production — the job logs it and sends nothing, so the event simply goes silent — which
is why it is a FAIL and not a WARN. Neither sender on for an event is a WARN, not a FAIL: a site
may not want the email at all.

**Disabled in the portal, still sent.** HRMS ships `send_work_anniversary_reminders` **on**, and
P8-KTD8 made both HRMS checkboxes read-only in Desk. So a site where HR only ever disabled the
anniversary on Settings > Celebrations kept getting HRMS's stock email, with no Desk control to stop
it — the portal toggle only governs HelixHR's sender. Fixed by `turn_off_hrms_celebration_senders`
(patch + `after_install`) and by `save_celebration_reminder` unticking the HRMS box on every save, so
the portal toggle is the only switch. HRMS sending on its own is now a preflight **FAIL**:

```
FAIL  Celebration reminders  Work anniversary: HRMS still sends its stock email and its
      checkbox is read-only in Desk -- run `bench migrate` (turn_off_hrms_celebration_senders)
```

Save-time refusal *and* preflight, rather than one of them, because preflight is an operator
command: between HR's save and the next run of it there is a morning's worth of duplicate mail.


## Two test-isolation traps this phase found, and what they look like next time

Both are the same shape — a side effect that escapes the per-test transaction while its restore
does not — and both cost real time before they were understood. Recognise them rather than
re-diagnosing them.

**ERPNext disables the linked User when an Employee goes to Left.** `Employee.on_update` does it,
so `employee.save()` with `status = "Left"` locks that person out of signing in. A test rollback
does not undo it (the user row was written through a different path than the test's own
transaction), so a suite that borrowed the shared fixture identity to test the Left-employee path
left `employee@helixhr.test` disabled for **every later Playwright run in that session** — which
then failed at the login step with no connection to the test that caused it. Two fixes, both
shipped:

- the coordinate-scrub test uses a **throwaway employee with no login**
  (`leaving_employee_fixture()`), so nothing shared needs restoring
  (`helixhr/tests/test_api_checkin.py`);
- `test_portal_landing.py` sets the status with `frappe.db.set_value` (which runs no hooks) *and*
  registers `addCleanup(frappe.db.set_value, "User", EMPLOYEE_USER, "enabled", 1)` anyway, so the
  order the suites happen to run in stops deciding whether Playwright can sign in.

If Playwright suddenly cannot log in as a fixture user, check `User.enabled` before anything else.

**Committed Employee Checkin rows collide on HRMS's same-timestamp rule.** `validate_duplicate_log`
refuses a punch that matches an existing one exactly, and the check-in scoping test commits its
rows on purpose. A run interrupted between the insert and a hand-written cleanup left a punch
behind, and the *next* run failed on the duplicate rather than on anything real — a failure that
reads like a product bug and is not one. `test_api_attendance.py::test_checkins_are_scoped_to_the_caller`
now clears those rows **twice**: once before the first insert and once through `addCleanup`, so
neither an interrupted run nor a re-run inherits state.

The general rule, already in this runbook for other reasons: a Python test here never assumes an
empty baseline, and anything it commits it must be able to clear on the way in as well as on the
way out.

## Performance baseline (P2-U0)

`frontend/tests/e2e/performance.spec.ts` is the frozen measurement protocol behind P2-R21..P2-R24.
It is a Playwright project of its own, and it only exists when `BASELINE_MODE` is set, so a plain
`yarn test:e2e` can never pick it up: it throttles CPU 4x and the network to
1.6Mbps/750Kbps/150ms, so it takes minutes and would only make the other specs flaky.

Seed the volume profile first. `setup_playwright_fixtures` gives the happy path three rows;
`setup_baseline_fixtures` gives one employee a year of real history (365 Attendance, 260 check-ins,
52 Timesheets, 40 Leave Applications, 100 HR Requests, 250 Notification Logs), 200 Employees across
two companies, 75 mixed-company document links, and the manager 20 reports with 25 mixed pending
approvals. Same `allow_tests` gate as every other fixture entry point, so it cannot run on a real
site. It takes about a minute the first time and is idempotent afterwards (a second call is ~1s and
must report identical counts).

```bash
# in the bench container
bench --site test_site execute helixhr.tests.utils.setup_baseline_fixtures   # seed (idempotent)
bench --site test_site execute helixhr.tests.utils.baseline_fixture_counts   # expected vs actual
bench --site test_site execute helixhr.tests.utils.teardown_baseline_fixtures  # reset

# on the host, after a production build of the exact commit under test
cd frontend && yarn build
BASELINE_MODE=full BASE_URL=http://localhost:8000 SITE_HOST=test_site \
  yarn test:e2e -- --project=baseline --workers=1
```

**Tear the baseline down before `bench run-tests`.** The seed is not test-suite-neutral: with
it in place five `test_api_dashboard_week` queue tests fail, because `_get_needs_you` picks up
the 100 seeded "Baseline request" rows. Run `teardown_baseline_fixtures` first and the suite is
back to one failure (the leave-balance baseline documented in `CLAUDE.md`) instead of six.

`BASELINE_MODE=lightweight` runs the same protocol with 3 cold loads and 6 interactions instead of
10 and 20 — that is the after-each-unit regression run; the full protocol is for U0 and U9.

The reset that is always honest is a fresh site. `teardown_baseline_fixtures` exists for a
long-lived local site: it cancels submitted Leave Applications before deleting them so HRMS unwinds
its own Leave Ledger Entries, and removes the manager DocShares the seeded pending timesheets
created. It deliberately leaves the two fixture identities and their allocations alone.

Results, screenshots and the environment pin land in `.impeccable/review/baseline/`, which is
gitignored along with the rest of `.impeccable/review/` — nothing from a run is committed, and the
run records only URLs (query strings stripped), byte counts and timings, never record content. The
numbers that matter are quoted in a plan/change record by their **result identifier**, which is what
each run prints and writes into its own JSON.

A run refuses to produce a number it cannot trust and fails instead: any console/page error, any
request that fails or returns >= 400, a missing metric (no LCP, no event-timing entry, an
unsupported PerformanceObserver type), a fixture count that differs from `BASELINE_PROFILE`, a
`frontend/src` file newer than the built entry chunk (stale build), or an environment that differs
from `environment-pin.json` (browser version, viewport, throttling, site, fixture anchor). Delete
that pin only when you mean to re-baseline. Cold and warm runs are labelled separately and only the
cold runs feed the accepted numbers; the warm sample is one extra load in an already-populated
context and is reported for context only.

### The first baseline: `P2-U0-full-20260904T2020-ded07d7`

Chromium 151.0.7922.34, 360x800 @3x, CPU 4x, 1.6Mbps/750Kbps/150ms, 10 cold Dashboard loads plus 20
scripted interactions (Leave, Timesheet, Requests, More sheet, Attendance, Home — repeated),
75th percentile by nearest rank, `test_site` on the local bench.

| Metric | p75 (cold) | Target |
|---|---|---|
| LCP | 3936 ms | P2-R23: <= 2500 ms |
| CLS | 0.8431 | P2-R23: <= 0.1 |
| Interaction latency (event timing) | 24 ms | P2-R23: <= 200 ms |
| Requests | 15 | — |
| Application data requests on Dashboard | 4 (`hrms.api.get_current_employee_info`, `frappe.client.get_list`, `frappe.client.get_count`, `helixhr.api.get_dashboard`) | P2-R21: <= 2 |
| Transferred, whole page | 826,220 B | — |
| Transferred JavaScript | 354,014 B | P2-R24: -20% |
| Transferred CSS | 162,906 B | P2-R24: no regression |
| Remote font requests | 2 (`fonts.googleapis.com`, `fonts.gstatic.com`) | P2-R24: 0 |
| Public source maps | yes (`index-*.js.map` returns 200) | P2-R24: none |

Server time at p75: `get_dashboard` 195ms, `frappe.client.get_count` 192ms, `frappe.client.get_list`
189ms, `get_current_employee_info` 162ms. Warm load for comparison: LCP 752ms, 8,174 B transferred.

Two honest caveats, both machine-recorded in every result file rather than argued in prose:

- **No HTTPS staging host exists yet**, so this is the local bench. `asset_content_encoding` reads
  `identity`: the bench dev server serves JavaScript and CSS uncompressed, so the transfer numbers
  above are raw bytes, not gzip. A before/after comparison is only valid between runs with the same
  encoding — compare local to local, or re-baseline on staging before quoting a gzip figure.
- The pre-U0 estimates in the plan (~133KB gzip JS, ~22KB gzip CSS) are superseded by this result
  identifier, per P2-R24.

### The P2-U9 result: `P2-U0-full-20260905T0806-f5aef9f`

Same protocol, same pin, same seeded fixture set, one commit later. This is the number P2-R21..R24
are argued from.

| Metric | U0 (`...20260904T2020-ded07d7`) | U9 (`...20260905T0806-f5aef9f`) | Target | Verdict |
|---|---|---|---|---|
| Application data requests on Dashboard | 4 | **2** (`get_portal_bootstrap`, `get_dashboard`) | P2-R21: ≤ 2 | **pass** |
| Requests, whole page | 15 | **13** | — | pass |
| LCP p75 | 3936 ms | **2860 ms** | P2-R23: ≤ 2500 ms | **fail here, staging gate** |
| CLS p75 | 0.8431 | **0** | P2-R23: ≤ 0.1 | **pass** |
| Interaction latency p75 | 24 ms | **32 ms** | P2-R23: ≤ 200 ms | **pass** |
| Transferred JavaScript | 354,014 B | **277,088 B** (−21.7%) | P2-R24: −20% | **pass** |
| Transferred CSS | 162,906 B | **78,983 B** (−51.5%) | P2-R24: no regression | **pass** |
| Remote font requests | 2 | **0** | P2-R24: 0 | **pass** |
| Public source maps | yes | **no** (`.map` returns 404, none built) | P2-R24: none | **pass** |
| Transferred, whole page | 826,220 B | **404,182 B** | — | pass |

Server time at p75: `get_dashboard` 196 ms, `get_portal_bootstrap` 159 ms. Warm load: LCP 708 ms,
12,811 B.

The harness now prints and records these verdicts itself (`gates` in the result JSON) instead of
leaving them to prose, and an enforced gate that fails invalidates the run. **`P2-R23-lcp` is the
one gate that is measured but not enforced locally**, and the reason is in the same result file:
`asset_content_encoding: identity`. This bench serves JavaScript and CSS uncompressed, so the
emulated 1.6 Mbps link carries about 356 KB that a real proxy would have gzipped to roughly a
third of that. R23 is written against "representative staging"; run the protocol there with
`PERF_GATE=staging` and the gate becomes a hard failure. **Until that run exists on an HTTPS
staging host, R23's LCP clause is unproven, not passed.** CLS and interaction latency are
environment-robust and pass here.

Where the JavaScript went, for anyone re-doing this:

- `feather-icons` is aliased to a stub in `vite.config.js` (−96,010 B raw). frappe-ui's `Button`
  and `Dialog` import `FeatherIcon` unconditionally, and the package is one un-tree-shakeable
  module holding every glyph. Nothing here passes a Feather icon name; a vitest guard fails if
  anything starts to.
- Production source maps are off (no transfer effect, but they were public).
- CSS: `tailwind.config.cjs` scans a named list of frappe-ui components rather than all of them,
  and `src/index.css` expands frappe-ui's three `@tailwind` directives inline instead of importing
  its stylesheet — which also drops the two Inter variable fonts (about 600 KB of assets no rule
  ever referenced).

### Running the whole release set

```bash
# in the bench container
bench --site test_site run-tests --app helixhr
bench --site <site> execute helixhr.preflight.run

# on the host, from frontend/
npx eslint src && npx vitest run && npx vite build
BASE_URL=http://localhost:8000 SITE_HOST=test_site npx playwright test \
  -c tests/playwright.config.ts --workers=1
```

The Playwright run includes the **employee-mobile-webkit** project (P2-U9 step 9): the critical employee
flows on the only engine iOS has, under a coarse pointer. It needs WebKit's system libraries:

```bash
npx playwright install --with-deps webkit     # needs root
```

On a host that cannot install them the browser downloads but refuses to launch
(`browserType.launch` fails immediately). CI installs them; this repo's dev VM cannot, so
**employee-mobile-webkit is a CI-only gate here** and a local run must select the projects explicitly:

```bash
npx playwright test -c tests/playwright.config.ts \
  --project=setup --project=employee --project=manager --workers=1
```

### Rate limits are off on a site with `allow_tests`, on purpose

`helixhr.utils.rate_limits_enforced()` returns false when the site has `allow_tests`. Without that,
the two suites and the limits are mutually exclusive: the Python suite creates far more than ten HR
Requests as one user in one run (the `create_my_request` bound is 10/hour), and running the
Playwright suite twice inside a minute re-trips the 30/minute timesheet bound.

It is safe because `preflight.check_test_mode` **FAILs** any site with `allow_tests` on, and
preflight exits non-zero — so no production site can reach that branch. The bound itself is proved
by `helixhr/tests/test_upload_security.py::TestPerUserRateLimits`, which sets
`frappe.flags.helixhr_enforce_rate_limits` and asserts the eleventh request in an hour is refused.

A site may tighten a bound without a release:

```bash
bench --site <site> set-config helixhr_rate_limits '{"create_my_request": [5, 3600]}'
```

Loosening one is a policy decision, and `preflight.check_rate_limits` FAILs until
`RATE_LIMIT_POLICY` in `helixhr/utils.py` is edited to match.

## Reports: PDF engine, Letter Heads, prepared reports, stuck exports (plan 2026-10-04-001)

**PDF exports need wkhtmltopdf with patched Qt.** The unpatched build ignores
`--header-html`/`--footer-*` and page breaks, so PDFs come out without a
letter head or page numbers rather than failing. Check inside the bench
container: `wkhtmltopdf --version` must print `0.12.6.1 (with patched qt)`
(or similar "with patched qt"). Preflight's `PDF generator` only checks the
binary is on PATH, not that it is the patched build.

**A Letter Head image does not appear in the PDF.** Images are inlined as
data URIs (KTD9) and the PDF makes no fetches, so an image appears only when
its `src` is a site `File` row (`/files/...` or `/private/files/...`) with an
image extension and readable content. An external URL, a deleted File, or a
path with no image extension is silently dropped. Re-upload the image to the
Letter Head (or Company logo) in Desk. A Letter Head whose header or footer
contains Jinja (`{{` or `{%`) is never evaluated: that header falls back to the
Company logo plus company name, that footer to nothing. Replace the Jinja
with static HTML if the Letter Head should appear as designed.

**Preflight WARNs "prepared_report is on".** Someone ran the report in Desk
and it took over 15s, so Frappe flipped it to prepared mode. The portal calls
the report module directly and still gets rows, so this is a WARN, not a
FAIL; Desk users of that report now get queued jobs. Turn it off in Desk
(Report > Prepared Report unchecked) if that is not wanted.

**Exports stuck at Queued.** Background exports run on the `long` RQ queue.
With no worker on `long` (dev bench without `bench start`, a production
stack missing `queue-long`) the row stays Queued forever, and a user with two
Queued/Running exports is refused further ones. Check `bench doctor` / the
RQ Job list, start a worker, and the queued jobs run. A job that failed sets
the row to Failed with an `error`; nothing re-queues it automatically.

**Employee hours utilization errors with "standard working hours".** HRMS's
`Employee Hours Utilization Based On Timesheet` refuses to run until
**HR Settings → Standard Working Hours** is set. Set it; nothing in the
portal can default it.

## Approvers follow Reports to: after deploying (plan 2026-10-07-001)

Leave, expense and shift approvers are now always the person's Reports to
manager. They are recalculated on every Employee save, but records saved before
this change keep their old values until something saves them. After deploying:

1. Run preflight. `Approvers follow Reports to` FAILs while anyone is out of line.
2. Sign in to the portal as a Portal Admin (or System Manager) and open
   **Settings > Approvers**. "Will change" lists who would change and how many
   waiting requests move with them. Select everyone and apply. Only the new
   approvers are notified. A row that fails keeps its message and stays selected;
   apply again.
3. "Needs HR attention" lists people nobody can approve for:
   - `No manager set`: set Reports to.
   - `Manager not active`: pick an active manager, or reactivate the manager.
   - `Manager has no login`: link a User to the manager's Employee record.

   Their waiting requests keep their current approver, so HR can still decide
   them. New leave falls back to the Department approver. If
   `leave_approver_mandatory_in_leave_application` is on, new leave from these
   people is refused.

The one-department-per-manager workaround is no longer needed for routing.
Departments are untouched. Restructuring them is separate work.

## "A manager sees a timesheet but can't approve it" (plan 2026-10-18-001 R1)

Three causes were confirmed in code; Release 1 fixes all three. To find which
one hit a person, run these in `bench --site <site> mariadb` with the manager's
login in `@u` and the report's Employee id in `@e`:

```sql
-- 1. More than one Employee row for the manager's login. Before the fix the
--    workflow condition picked the newest, often a Left row.
SELECT name, company, status, creation FROM tabEmployee WHERE user_id = @u ORDER BY creation DESC;

-- 2. Manager and report in different companies, and the manager holds HR
--    Manager: the portal refused them as HR outside their company and never
--    tried the line-manager rule.
SELECT e.company AS report_company, m.company AS manager_company,
  (SELECT COUNT(*) FROM `tabHas Role` WHERE parent = @u AND role = 'HR Manager') AS is_hr
FROM tabEmployee e JOIN tabEmployee m ON m.name = e.reports_to WHERE e.name = @e;

-- 3. A missing permission layer: the Employee role, the approver share, or the
--    manager's own User Permission (hide_descendants = 1 stops it at them).
SELECT role FROM `tabHas Role` WHERE parent = @u AND role = 'Employee';
SELECT share_name, `read`, `write`, submit FROM tabDocShare
  WHERE user = @u AND share_doctype = 'Timesheet'
  AND share_name IN (SELECT name FROM tabTimesheet WHERE employee = @e AND docstatus = 0);
SELECT for_value, hide_descendants FROM `tabUser Permission` WHERE user = @u AND allow = 'Employee';
```

After Release 1, cause 3 shows on the row itself: "View only:" and the missing
piece in words. Causes 1 and 2 need no data fix. If the report's `reports_to`
still names the manager's *old* (Left) Employee id after a transfer, point it at
the Active one; that is data, not this bug.

## Onboarding and leaving in the portal (plan 2026-10-22-001)

HR Manager adds and relieves people from People; Desk is the fallback for rehires and for
linking an existing or privileged account ([deployment.md](deployment.md), "Adding an employee").

**The welcome email is held until Microsoft sign-in is on.** A portal-made login holds only
Employee and Employee Self Service and has no password, so `create_employee_login` sends the
`employee_welcome` email only while an Office 365 Social Login Key is enabled
(`utils.microsoft_sign_in_enabled`). Otherwise the response says "held" and nothing is sent.
Preflight **Welcome emails** WARNs and lists who is waiting. Enable the key, then **Resend
welcome** on each person page (`send_employee_welcome`). A template switched Off in Email
templates, or a failed send, returns "not_sent" ("HelixHR employee_welcome mail failed" in Error
Log); the login stays either way.

**A failed leaving.** The person page shows a Failed banner with the reason and **Try again**
(`retry_leaving`); the employee stays Active, login on, until it applies. Error Log title
**HelixHR leaving failed**, once per row per company-local day. The job retries Failed rows every
tick, so fixing the cause (usually the new manager left or is leaving first) is enough. Preflight
**Scheduled leavings** FAILs on any Failed row and WARNs on a Pending one past its date (the
scheduler is not running). The rows are `HelixHR Leaving` in Desk, read-only, System Manager only.

**No scheduler on the dev bench, so a scheduled leaving never applies locally.** Apply what is due
by hand:

```bash
bench --site test_site execute helixhr.tasks.apply_due_leavings
```

It applies only rows whose date has come on the company's clock; e2e uses today-dated relieves.

Two side effects that look like bugs and are not:

- **A scheduled leaving writes `relieving_date` (and `reason_for_leaving`) ahead on an Active
  Employee.** Headcount, leavers and employment span already read it. Cancel clears both.
- **Moving a report re-saves that Employee.** ERPNext's `on_update` re-syncs the login
  (`update_user_status`): an Active report whose User was disabled by hand comes back enabled.
  Disable it again, or set the report Inactive first.

## Access assignments: dry-run, deploy and rollback (plan 2026-10-19-001)

Every elevated permission is an assignment: a person, a role, and the orgs it
covers ("All orgs" or named orgs). It never follows the person's own employee
company, and no Desk User Permission is needed. Release B switches every scope
to assignments in one deploy. Release A (HR decides from All pending) changes
nobody's access.

### The dry-run

```
bench --site <site> execute helixhr.access_migration.dry_run
```

It reads only, and prints the two files it wrote under
`sites/<site>/private/access_migration/` (mode 0600, bench user only):

- `dry_run-<stamp>.json`: per person, the assignment rows migration would
  write and their outcomes. **widened** lists each gain with a key, the scope
  answers it moves and a sentence (a Portal Admin's second org, a Delivery
  Manager's "N projects today, M after", an HR User or Portal Admin with no
  Employee, a System Manager with an Employee becoming unscoped, a System
  Manager with no Employee who holds IT Team gaining every org's IT queue).
  **narrowed_by_design** names a security fix from
  `access_migration.SECURITY_FIXES` (a disabled login or an all-Left person,
  a Left Portal Admin or System Manager included, reaching nothing; a named-org Portal Admin
  losing the global matrix, email theme and templates; an IT Admin with no
  Employee losing an empty request page), never anything else. **unchanged**
  is the rest. One person can be both widened and narrowed. Rows for a
  disabled user or a Left person are listed too: the switch keeps them so
  reactivation restores access, as it does today.
- `snapshot-<stamp>.json`: every user's scope answers today (admin, read,
  project, Portal Admin, reports, IT, oversight, People & access reach and the
  bootstrap flags) plus the HR and IT mail recipients per org. The parity
  check compares against it, so keep the file from the run you pass to it.

The files name people and their access: do not paste them into chat or
tickets, and delete old ones once the switch is verified.

### Release B deploy checklist

Steps 1 and 3 must run with Release A's code deployed: the snapshot records
what Release A's resolvers answer, and that is the baseline the parity check
compares against. A snapshot taken on Release B code over an unmigrated site
is meaningless.

1. With Release A deployed, run
   `bench --site <site> execute helixhr.access_migration.dry_run` on
   production. Review the per-person report with the owner.
2. Freeze access edits. Turn on maintenance mode and run `bench backup`.
3. Still on Release A code, re-run the dry-run. Check its report matches the
   reviewed one, and note its snapshot path.
4. Deploy Release B code without migrating: pull the code and build
   (`git pull` in `apps/helixhr`, then `cd apps/helixhr/frontend && yarn build`).
   Do not use `bench update` or a deploy flow that migrates for you: it runs
   step 5 before you can check step 3's snapshot was taken on Release A.
5. Run `bench --site <site> migrate`. The patch writes the assignments.
6. Run
   `bench --site <site> execute helixhr.access_migration.parity_check --args '["<snapshot path>"]'`
   with the snapshot path from step 3. Zero undeclared differences are
   required, or restore the backup before reopening.
7. Turn off maintenance mode. A System Manager gives the access owner Manage
   access in People & access.
8. Run `bench --site <site> execute helixhr.preflight.run` and confirm it is
   clean.

`parity_check` re-reads the legacy state (the patch never changes it), works
out what each person's answers should now be, and labels each difference
"declared widening", "security fix", "declared recipient change" or
"undeclared". A difference counts as a declared widening only when the new
answer is wider than the old one, and as a security fix only when it is
narrower; a narrowing under a widening note, or a mix of both, is undeclared.
Flags are compared one by one (`flags.<name>`). It also checks every migrated
person's rows equal the plan. It
writes a 0600 `parity-<stamp>.json` and returns the counts; only undeclared
blocks. If a person was changed through People & access since the switch, they
are listed under `changed_through_save`, not compared.

Before the first Manage access holder exists, the "Manage access holders"
preflight check WARNs (FAILs once assignments exist and nobody who can sign in
holds it). A System Manager can still change access in the meantime.

### Rollback

Before reopening, restore the backup from step 2. After reopening, roll back
by code revert only; do not restore the backup, which would drop every change
made since. What to expect:

- HR assignments made after the switch revert to home-company reach, because
  the old code reads each HR Manager's own Employee company.
- Removing a migrated Org viewer or Reports row disabled the legacy
  `HelixHR Company Access` grant it came from (an "All data" grant for Org
  viewer, "Reports only" for Reports, naming that org), so the old code does
  not bring that access back. A grant the removed row did not come from is
  left on.
- Turning export off on a migrated Org viewer or Reports row turned the
  export of the grant it came from off too. The grant has one export flag
  for all its orgs, so a rollback also loses export on that grant's other
  orgs.
- Export turned off on a Reports row that came from the Report Manager role
  (the person's own org, export on) comes back under the old code: the role
  still gives it. Remove the role in Desk after the rollback if that export
  must stay off.
- Org viewer and Reports rows added after the switch have no legacy grant, so
  that access disappears on rollback.

### Before Release B only: giving an Org B Portal Admin Org A

*Before Release B only -- remove after the switch.* Until assignments ship, a
Portal Admin reaches another company only through a Desk User Permission. In
Desk add one for that person: Allow `Company`, For Value = Org A,
**Applicable For = Company** (Apply To All Document Types off: an apply-to-all
row does not count, and it would also narrow that person's own reads of every
company-linked doctype). Remove it after the switch: assignments never read it,
and the migration has already turned each such Company-only permission into a
Portal Admin row for that org.

### Giving access: People & access

Settings → **People & access**. Elevated access is first (everyone in your reach
who holds an assignment or a managed Frappe role, problems first), then All
employees with search by name or ID and an org filter. An employee with no login
is listed and marked "No login", and has no add-role control: create the login
first. Open a person to see a plain summary, edit role rows with org chips, and
review gains and losses before saving.

**Give someone access in two orgs.** Open the person, **Add role**, pick the role
(for example HR Manager), then add both orgs as chips (a new role starts on their
own org). The role appears as "HR Manager · Org A, Org B". Nothing is needed in
Desk: HelixHR adds the Frappe role for you. To widen later, add an org chip and
save; to narrow, use the chip's remove button. Their own employee company does
not matter: reach follows the chips. If the same person must hold different
roles in different orgs, add each role with its own orgs (Portal Admin in Org A,
Org viewer in Org B).

**Leadership.** "Apply Leadership" is a preset, not a role: it sets HR Manager on
All orgs and leaves every other row alone, and so covers orgs created later. It
is high-risk (a reason is required, and every System Manager and Manage access
holder gets a notification). Only System Manager and Manage access can give it.

**Manage access.** The role that lets someone change other people's access. It
exists only on All orgs. Only a System Manager or another Manage access holder
gives it. Nobody but a System Manager can remove the last holder who can sign
in ("This would leave nobody who can manage access."). After the switch, a
System Manager must give it to the access owner (deploy checklist step 6).

**The review step and the reason.** A save that adds All orgs, Manage access,
export, or an HR Manager or HR User row is high-risk: the review dialog marks it
"High risk" and needs a plain-text reason of 500 characters or fewer. The reason
is stored with the change, shown in the person's history, and sent in the
notification.

**What each warning means, and how to fix it.** Elevated access shows these. The
banner counts people with a problem; "Needs attention" filters to them.

| Warning | Means | Fix |
|---|---|---|
| Employee record Left or Inactive | Their Active Employee is gone; they reach nothing in the portal | Remove their rows, or rehire/reactivate them (reach comes back) |
| User disabled | Login disabled; they reach nothing | Remove the rows, or enable the User |
| No login | An employee in All employees has no User | **Create login** on their People page (needs a company email), or in Desk |
| Role set outside HelixHR | A managed Frappe role is held with no assignment (someone edited Roles in Desk). It gives no portal reach | **Give orgs** (add the role's orgs and save) or **Remove role** |
| Role missing in Frappe | An assignment whose Frappe role was removed. For HR Manager, HR User and IT Admin the row then reaches nothing | **Restore role** (saves the row again) or **Remove role** |
| Own org not covered by their roles | Their employee company is in none of their rows (often a transfer). Informational in effect: reach stays as assigned | Add their org if they should still act there, or leave it |
| Can manage access | Holds Manage access | Check it is intended |
| Export on | A Reports or Org viewer row allows export | Check it is intended |

For a Left, disabled or no-login person the editor only allows removing rows.
A person whose roles come from a Role Profile is read-only here ("Change it in
Desk"): the profile would rewrite the roles on save.

**HR roles reach every org in Desk, by decision.** HR Manager and HR User are
Frappe roles, and HRMS's Desk permissions read every org's records for them no
matter which orgs the assignment names. The portal limits HR to the assigned
orgs; Desk does not. Every HR person is trusted with both orgs (decided
2026-10-21), so there is no Desk lock-down and no warning for it. Giving an HR
role stays with System Manager and Manage access, and still needs a reason.

**Preflight** reports the same drift site-wide. `Access drift` WARNs for either
direction, `Access on inactive people` WARNs for rows nobody can use, and `Org
access coverage` WARNs when an org has no HR Manager or no IT Admin. Each is put
right in People & access.

## Go-live checklist

How the portal is exposed, which host names serve what, how employees are kept
out of Desk, and how a new employee is onboarded are in
[deployment.md](deployment.md). This section is the per-site settings check.


Most of this is checked by one command. Run it on staging, then again on production, after
every deploy; it exits non-zero on any FAIL so a deploy script can gate on it:

```bash
bench --site <site> execute helixhr.preflight.run
```

It reports PASS/WARN/FAIL for: Apply Strict User Permissions, every linked employee having a
User Permission on their own Employee, Custom DocPerm coverage, the two HR Settings behind R14
and self-approval, the legacy approved-but-unsubmitted leave backlog, Disable Signup, the
sign-in phase, password policy, the **exact** upload policy, **every named per-user write
bound**, site `rate_limit`, **test mode**, **CSRF**, the **HTTPS header and cookie probe**, the
HR contact address, the five fixtures the app cannot work without, and the frontend being built.
The checks and their rationale live in `helixhr/preflight.py`.

Four more arrived with phase 3. Three can only **WARN** — each is a setup choice a site is allowed
to make, and the portal tells the employee the truth either way: `Check-in settings` (the two HR
Settings flags, with geolocation tracking reported rather than judged), `Shift Types` (auto
attendance, `Process Attendance After`, and a `last_sync_of_checkin` that is actually advancing)
and `Check-in location retention` (the site config key).

`Holiday list coverage` **FAILs** and names the people: it walks every active employee and asks
HRMS which list resolves for them today, through their own Holiday List Assignment or their
company's. A missing list is the quietest setting in the phase and it reaches furthest — the
Holidays page can only say it cannot tell, the attendance calendar cannot name working days, and
the Fix a day preview cannot separate a holiday from a working day, so it refuses to send. The
other phase 3 FAIL lives inside the HTTPS probe: the effective `Permissions-Policy` must allow
`geolocation=(self)`, and a proxy that appends a second `geolocation=()` fails it too.

Three more arrived with phase 4. `Celebration reminders` **FAILs** when HRMS and HelixHR would
both send for one event, or when a picked Email Template has been deleted, and WARNs when nobody
sends — see "Two reminder emails for one birthday" above for the exact words. `Outgoing email`
**WARNs** when the site has no default outgoing Email Account: the HR-queue notifications send from
inside the save that escalates a request, so without one a Send to HR fails at the moment a manager
presses it. `HR queue scoping` **WARNs** when an HR Manager has a User Permission on their own
Employee record, which silently empties their HR queue — the one case where the self-scoping that
`Employee User Permissions` demands of everybody else is wrong, and the reason that check now
exempts HR Manager logins. `Fixtures installed` and `Portal landing` both grew: the first covers
the `Sent Back` Workflow State, the two new Workflow Action Masters and the four HR-queue
Notifications; the second now names HR Managers among the users whose pinned `default_workspace`
would keep them out of the portal.

Six more arrived with phase 5 (routed requests, the `IT Team` role, and the
portal's own configuration surface). `IT Team role` **FAILs** if the role
ever gains `desk_access`, or if a new field
lands at permlevel 1 on `HR Request` without being added to the reviewed
inventory it checks against -- each of those would hand `IT Team` more than
the routed categories it is meant to see. `Message template tokens` and
`Configuration field sets` FAIL if `helixhr/utils.py`'s `TEMPLATE_TOKENS` or
`*_EDITABLE_FIELDS` promise something the code no longer supplies or an HRMS
upgrade no longer has -- both are drift guards, not deploy blockers on a
healthy site. The three genuinely new failure modes this release found:

- **An Employee field an employee can write.** `Employee field locks` FAILs and names every
  Employee value field left at permlevel 0 outside the seven contact fields (and the tree
  bookkeeping `lft` / `rgt` / `old_parent`). The India payroll fields HRMS adds with an Indian
  company (`pan_number`, `ifsc_code`, `micr_code`, `provident_fund_account`) are locked by
  fixture Property Setters, so this names what is left -- usually a site's own Custom Field.
  **Fix**: Desk → Customize Form → Employee → set the field's Perm Level (1 read-only, 2
  HR-only). If the field genuinely should be employee-writable through the API, list it in site
  config instead: `bench --site <site> set-config --parse helixhr_employee_open_fields_exempt
  '["custom_field_name"]'`. Exempting it does not put it on the portal's edit form. Deleting and re-creating a Custom Field also deletes its Property Setters
  (`CustomField.on_trash`); `bench migrate` re-imports the fixture ones.
- **The Profile correction category is missing or retired.** `Profile correction category`
  WARNs. Profile still shows everything, but its "Request a correction" buttons become one
  "contact HR" banner. **Fix**: re-activate it in Settings → Categories, or run
  `helixhr.patches.v1_0.seed_profile_correction_category`.
- **A category whose routed role has no enabled holder.** `Request category
  routes` WARNs and names it. The runtime fallback (route to HR Manager and
  log it) means no request is ever lost, but a category nobody is actually
  working is exactly the "I file one and cannot find it" complaint this
  plan exists to close, and it is silent until someone happens to notice a
  stuck queue. **Fix**: assign the category's role to at least one enabled
  User, or re-route it to a role that already has one, from Settings.
- **The `HR Request Handling` workflow's first state is not `Open`.**
  `HR Request workflow state order` FAILs. `HR Request.status` defaults to
  `Open`, and `validate_workflow` has no prior version to compare against on
  insert, so it takes `states[0]` as ground truth -- if a Desk edit or a
  later fixture patch reorders the states, **every new request throws** at
  the moment of filing, not at the moment of the edit. **Fix**: reorder the
  Workflow's states in Desk so `Open` is first, or re-run
  `bench migrate` to restore the shipped fixture.
- **A queue emptied by the `_is_hr` gate.** Not a preflight check --there is
  no site-config value to inspect for it -- but a code-shape trap worth
  knowing if `_approval_summaries` is ever touched again: it used to gate
  the whole HR half of the queue on `_is_hr()`, which an `IT Team` holder is
  never true for. The fix (`_holds_routed_role`, alongside `_is_hr`) is
  regression-tested directly (`test_an_it_team_holders_queue_is_populated`),
  because this class of bug looks like "the queue is just empty today," not
  like an error.

`Retired request notifications` **FAILs** if either of the two Notification
fixtures phase 5 retired (`HelixHR New Request For HR`,
`HelixHR Request Status Changed`) comes back enabled -- on a site that had
already installed one before the routing release, a Desk re-enable or a
fixture-sync regression would otherwise double an employee's notification
on every status change, silently.

Three of those are new in P2-U9 and judge *values*, not presence:

- **Upload policy** FAILs unless System Settings lists only PDF/PNG/JPG/JPEG/DOCX/XLSX/PPTX, Max File
  Size is at most 20 MB (HR-published documents are the widest portal policy; Frappe's own File
  checks apply underneath, so a site set to 10 MB or without PPTX refuses those uploads), guests cannot upload, and public uploads are restricted to System
  Managers. The app's own `validate_portal_upload` already refuses anything else on an HR Request;
  this is about every *other* upload the site accepts.
- **Per-user write limits** re-derives every effective bound, `helixhr_rate_limits` site config
  included, and FAILs on anything looser than `helixhr.utils.RATE_LIMIT_POLICY`.
- **Test mode off** FAILs on `allow_tests`. That flag both exposes the fixture entry points and
  disables the per-user write limiter, so it is the one setting that must never survive to
  production. On a *test* site this FAIL is expected and correct.

Sign-in is phase-aware through site config rather than a code comment:

```bash
bench --site <site> set-config helixhr_auth_phase entra   # default: "local"
```

In the `local` phase password login must stay on (turning it off with no enabled Social Login Key
locks everyone out) and the Office 365 key is a WARN. In the `entra` phase both flip: a missing or
disabled key is a FAIL, and password login still being enabled is a FAIL.

### Host-only sign-offs

These live outside the site. Two of them are now **machine-detectable** — point preflight at the
real hostname and it fetches the portal over HTTPS and inspects what came back:

```bash
bench --site <site> set-config helixhr_public_url https://<host>/helixhr
bench --site <site> execute helixhr.preflight.run
```

The `HTTPS headers and cookies` check then FAILs unless the response carries
`Strict-Transport-Security`, a `Content-Security-Policy` with `frame-ancestors`,
`X-Content-Type-Options: nosniff`, `Referrer-Policy` and `Permissions-Policy`, and unless the `sid`
cookie is set with `Secure`, `HttpOnly` and a `SameSite` attribute. Unset, it is a WARN that names
this section — never a PASS.

The app sets those headers itself (`helixhr.utils.set_security_headers`, registered as an
`after_request` hook), with `setdefault`, so a proxy that sets a stricter value keeps it. HSTS is
sent only when the request arrived over HTTPS, which is exactly why the proxy item below still
has to be checked by a person the first time.

- [ ] **`X-Forwarded-Proto` reaches Frappe behind the real proxy.** Everything else follows from
      it: Frappe marks the `sid` cookie `Secure` only when `request.scheme == "https"`, and this
      app sends HSTS on the same condition. Confirm with the preflight probe above, and look at
      the cookie in the browser after the first HTTPS login.
- [ ] **Hashed assets are served immutably and compressed.** `/assets/helixhr/helixhr/assets/*`
      filenames all carry a content hash (the CI `Asset, cache and header policy` step asserts
      that), so the proxy should serve them
      `Cache-Control: public, max-age=31536000, immutable` with gzip or brotli on. The bench dev
      server serves `max-age=43200, public` and **no compression at all**, which is why every
      transfer figure above is raw bytes. The portal shell must stay uncached —
      `helixhr/www/helixhr.py` sets `no_cache = 1` and Frappe answers
      `no-store,no-cache,must-revalidate,max-age=0`; do not let a proxy override that.
- [ ] **Re-run the performance protocol on staging with `PERF_GATE=staging`.** R23's LCP clause is
      unproven until that run exists (see the P2-U9 result above).
- [ ] **One screen-reader pass** over navigation, error states, dialogs, status changes, and both
      primary mobile workflows (send a week for approval; send a request with an attachment).
      Everything deterministic is already measured by `visual-foundation.spec.ts` and
      `hardening.spec.ts` — 320px reflow, 200% text zoom, coarse-pointer target sizes, focus
      trapping, dialog close labels, reduced motion. What a machine cannot judge is whether the
      announced order and wording make sense, and that is what this pass is for.
- [ ] **The Entra OAuth round trip**, end to end, including the `redirect-to` behavior above,
      before flipping `helixhr_auth_phase` to `entra`.
- [ ] A Lighthouse accessibility run against Dashboard/Leave at 360px. Optional, and a second
      opinion rather than a gate; it needs the `lighthouse` package, which is not a dependency
      here.

What each preflight line means, for whoever has to fix one:

- **Apply Strict User Permissions** (System Settings) must be on. Without it, a User
      Permission on Employee only directly restricts the *Employee* doctype's own records --
      it does **not** by itself stop an unrelated user from reading a *different* doctype's
      document just because that document has a Link field pointing to Employee (e.g. a
      manager reading a report's pending Timesheet by name, confirmed while writing U8's
      tests). This app's *write* paths don't depend on this setting (Timesheet approval is
      independently enforced by the workflow condition and the `before_submit` guard, not by
      User Permission), but plain reads do -- turn this on before go-live, and re-check HR's
      own Desk views afterwards in case it over-restricts a legitimate cross-employee report
      they rely on.
- **Employee User Permissions**: every active Employee with a `user_id` must have a User
      Permission (`allow = Employee`, `for_value` = their own record). Creating the Employee
      with "Create User Permission" checked does this; the check exists because one missed
      checkbox means that user can read every employee.
- **Document link URLs**: every stored `HelixHR Document Link` must be a plain `http(s)`
      address. The doctype validates on save and nothing revalidates a row that is never saved
      again, so a `javascript:` or `data:` link written before that rule still renders into an
      `:href`. Fix or delete each named row in Desk.
- **Upload policy**: System Settings **Allowed File Extensions** (PDF, PNG, JPG, JPEG, DOCX,
      XLSX -- one per line), **Max File Size** 10, **Allow Guests to Upload Files** off, and
      **Only allow System Managers to upload public files** on. All four are core Frappe
      settings and all four are unset or wrong by default on a fresh site.

      Separately from them, `helixhr.utils.validate_portal_upload` is what actually governs an
      HR Request attachment, and it does not depend on any of the above: private, at most 10MB,
      and PDF/PNG/JPEG/DOCX/XLSX only, checked by extension **and** by leading signature. The two
      OOXML types are opened as zip containers, so a `.docm` renamed to `.docx` (it still carries
      `vbaProject.bin`) and a truncated archive are both refused, as are SVG, HTML, the legacy
      `.doc`/`.xls` formats and anything whose bytes disagree with its name. It runs in
      `api.attach_to_my_request` and again in the `File.before_insert` hook, so a File written by
      any other path gets the same answer. Files attached to an HR Request are additionally
      served with `Content-Disposition: attachment`, so an uploaded document can never render in
      the site's own origin.
- **Site rate_limit**: `bench --site <site> set-config rate_limit '{"limit": 600, "window": 60}'`
      (tune to real traffic). Frappe's site-wide request limiter, separate from and in addition
      to this app's own per-user limiter (`helixhr.utils.rate_limit_per_user`), which since
      P2-U9 covers every sensitive write:

      | Action | Bound |
      |---|---|
      | `update_my_profile` | 20 / minute |
      | `save_my_week`, `submit_my_week` | 30 / minute |
      | `act_on_approval` | 30 / minute |
      | `mark_my_request_read` | 60 / minute |
      | `apply_for_leave`, `withdraw_my_leave` | 20 / hour |
      | `attach_to_my_request` | 20 / hour |
      | `create_my_request` | 10 / hour |

      Buckets are keyed by session user and site, never by IP -- one office behind one address
      would otherwise share one bucket. See "Rate limits are off on a site with `allow_tests`"
      above before wondering why the suites do not trip them.
- **HR contact address**: `bench --site <site> set-config helixhr_hr_contact hr@example.com`.
      Shown as a mailto link on the not-linked page (`frontend/src/pages/NotLinked.vue`), which
      reads it from the `window.helixhr_hr_contact` global that `helixhr/www/helixhr.py` injects
      through the shell's `boot`. Unset, the page says "Contact HR" with no address; nothing is
      hardcoded. Site config is cached 60s per web process, so no restart is needed.
- **Frontend built**: `cd frontend && yarn build` (or inside the bench container:
      `cd apps/helixhr/frontend && yarn build`). This regenerates `helixhr/public/helixhr/` and
      `helixhr/www/helixhr.html` from source; both are gitignored, so every deploy rebuilds.
      Rerun after any `frappe-ui` version bump. On a bench that has never served this app's
      assets before, also run `bench build --app helixhr` once -- `yarn build` alone does not
      create the `sites/assets/helixhr` symlink the server actually serves static assets from;
      see the CI root-cause writeup above for what happens when it's missing.

Not a check, but part of going live: to surface a document on the Documents page, create a
**HelixHR Document Link** (Desk list, HR Manager/System Manager only) with `title`, `url`,
optional `company` (scopes it to one company; leave blank for all) and `description`. No app
code change is needed for a new link.

## "Where did the traceback go?" Portal errors are logged, not sent

Portal API calls never put `exc` or a traceback in their JSON, even with System Settings
`allow_error_traceback` on. `utils.suppress_portal_tracebacks` (a `before_request` hook) sets
Frappe's per-request `disable_traceback` flag for paths starting `/api/method/helixhr.`. To see why a
call failed, open **Error Log** in Desk: the full trace is there, and `bulk approve` and celebration
template failures log a titled row of their own. A `bench serve` dev server forces tracebacks on
whatever this flag says (`frappe._dev_server`), so e2e cannot show the suppression: it is a Python
test (`TestPortalTracebackSuppression`) plus a production check. On each production site, trigger one
refused portal call and confirm its JSON has no `exc`. Desk is unchanged; `preflight` WARNs
(`Error tracebacks`) while the setting is on.

## Documents: uploads, the default-Company trap, and Desk edits

- HR publishes from Portal -> Documents -> Upload document. On a site whose System Settings still
  say 10 MB / no PPTX (the pre-Documents preflight policy), a 20 MB file or a `.pptx` is refused by
  Frappe's File controller with its own message. Raise Max File Size to 20 and add `PPTX`.
- A link created in Desk (or by `frappe.client.insert`) with the Company left empty is pre-filled
  with the site's **default Company**, so "for everyone" quietly becomes one company's. This is
  what hid the `P2-U8 handbook` e2e row once a test set a default Company. Clear the field in Desk,
  or publish from the portal, which always sends it.
- An uploaded document is a private File attached to its link. Deleting the link from the portal
  deletes the file; replacing the file or switching to a URL deletes the old one.

## Request ID prefixes: what HR can set, and what it changes (plan 2026-10-04-002)

Each request category carries an **ID prefix** (Settings → Categories → Edit →
"ID prefix"), and new requests are numbered from it: `IT-REQ-2026-00001` for an
IT / Asset category, `HR-REQ-…` when the prefix is blank. Facts operators need:

- **Format**: 2–10 uppercase letters, digits or hyphens, no trailing hyphen
  (`HelixHRRequestCategory.validate` upper-cases and checks; `it-req` saves as
  `IT-REQ`, `IT REQ!` or `IT-` is refused). The validation keeps a prefix from
  ever containing the `-.` year/counter separators a naming series needs.
- **Counters are per prefix, per year.** Two categories with the same prefix
  share one counter — names stay unique, the numbers just interleave. This is
  documented behaviour, not a defect.
- **Existing request IDs never change.** Re-pointing a category or editing its
  prefix changes where the *next* request is numbered, never a request already
  filed (naming happens once, in `HRRequest.before_insert`).
- **Migrated sites**: `helixhr.patches.v1_0.seed_request_category_prefixes`
  fills every *empty* prefix (`IT-REQ` on the seeded IT / Asset category,
  `HR-REQ` elsewhere) and never overwrites an HR edit; a fresh install gets the
  same answer through `install.after_install`. An empty prefix in Desk is not a
  bug — it means the `HR-REQ` fallback.

## Cancelled weeks, change requests and the invoice lock (plan 2026-10-04-003)

- **Cancelling an approved week** moves it to the workflow's `Cancelled`
  state (docstatus 2), which also hides Desk's raw Cancel button
  (`can_cancel_document` is false the moment a docstatus-2 state is
  reachable). ERPNext's own `on_cancel` unwinds the Task/Project hours it
  added at submit; the amended copy's resubmit puts them back. Reports that
  count approved hours read `docstatus = 1`, so a cancelled week drops out
  on its own.
- **A week inside payroll or billing cannot be reopened.** A submitted
  Sales Invoice carrying the week (`Sales Invoice Timesheet.time_sheet`),
  the week's own `salary_slip` link, or a submitted Salary Slip over the
  week's dates all lock it (KTD5). There is no HR override — that is the
  plan's recorded scope boundary. The employee sees the reason before they
  write a change request; the accept path re-checks the same locks under a
  row lock, so an invoice submitted between the raise and the accept
  refuses the accept and the request stays Open.
- **Accepting a change request cancels and amends in one transaction.** If
  it fails part-way (a Desk edit moved the week, the invoice landed), the
  whole accept rolls back: the request stays Open and the week stays
  Approved. The amended copy is owned by the *employee* — if a week is
  stuck "Approved" after an accept, look for a failed partial accept in the
  Error Log, never for a state to fix by hand.
- **The queue's "hours" flag is off until HR Settings has Standard Working
  Hours.** Without it the other flags still work; the preflight WARN names
  it. Set the hours, and the flag appears on the next queue load — no
  migrate needed.
- **A change request to an approver who also holds HR Manager or System
  Manager used to show in neither queue half** (fixed in plan 2026-10-05-001
  U2). `_change_request_summaries` returned nothing for any HR caller, while
  `_hr_change_request_summaries` skips rows addressed to the caller. The
  email link still opened the request, because `get_approval_detail` only
  checks `_assert_may_act_on`. If an approver reports "the email works but
  Approvals is empty", check their roles first. Queue tests now cover an
  HR-role and a System Manager approver.
- **"Declined, but the employee could resubmit": cause unconfirmed** (plan
  2026-10-05-001 U1). No `HelixHR Timesheet Change` rows existed on any local
  site to read. Leading hypothesis: an Accept misfire. Decline's first click
  only opens the reason box, and Accept sat beside it and fired with no
  confirm. Accept cancels the week and returns an editable Draft. U3 added a
  confirm and hides Accept while the Decline reason is open. If it happens
  again, read the row's `status`, `decided_by`, `decision_note` and
  `amended_timesheet`. Accepted with an amended copy means Accept fired.
  Declined with a Draft means look for a Send back or a second request.

### Reminder button disabled

On Approvals → Timesheets → All pending timesheets, each approver group shows
why it has no live **Send reminder**, as text under the button:

1. **"Reminded recently. Next reminder allowed …"** -- a reminder went to this
   approver about this company in the last 24 hours, from any HR user. The
   claim is the Redis key `helixhr-timesheet-reminder|<company>|<approver>`;
   it expires on its own. Deleting it by hand allows one more reminder.
2. **"Approver has left; set a new Reports to"** (`inactive`) or **"No approver
   set"** (`no_approver`) -- no button. Fix Reports to in Settings → Approvers
   (linked from the group).
3. **"Approver has no portal login"** (`no_login`: no User, or a disabled one)
   or **"…no email address"** (`unmailable`) -- no button. Fix the User.
4. **"HR is the approver for these"** -- Pending HR timesheets group under
   HR Manager and never get a reminder.

If the button was pressed and the message says the mail is switched off,
`timesheet_approval_reminder` is Off in Email templates (or the mail failed:
see Error Log, "HelixHR timesheet_approval_reminder mail failed"). Nothing was
sent and the 24h claim was released.

### HR User can't see Approvals

Approvals appears for an HR User only when the bootstrap's
`can_oversee_timesheets` is true (`api._oversight_scope`):

1. The User holds **HR User** (HR Manager takes the HR Manager path instead).
2. They hold an **HR User** assignment covering at least one org (People &
   access), and pass the person gate: an enabled login, and an Active
   Employee if they have any Employee record. A Frappe HR User role with no
   assignment, or a Left Employee, means no flag and no nav item.
3. The bootstrap is read once per page load: reload the portal after
   changing the role or the Employee.

An HR User with only oversight sees one tab (Timesheets), so the tab bar is
hidden. They can open a pending timesheet in their orgs read-only
("View only"); any other kind or company is refused as not found.

### Employee can't comment on a request

1. **Status is Done or Rejected.** Comments are only allowed on Open, In
   Progress and Waiting on Employee. The thread is read-only. The employee
   sees a "Start a new request" link.
2. **Status is In Progress or Open.** The employee's comment stays in the
   thread but does not change status. The comment box shows "Add a comment",
   not "Reply".
3. **An HR or IT handler updated the request.** Reload to see the latest
   state.
4. **Handler has no box.** `can_comment` is false when the handler lacks the
   request's routed role, is not an Active Employee in the employee's company
   (non-HR roles), or the request is closed.

### Comment refused: account number

On a bank-detail correction request, comments are checked for
account-number-shaped text. The refusal names the reason:

- **Employee:** "Don't put account numbers in comments. Use the bank detail fields on this request."
- **Handler:** "Don't put account numbers in comments. Ask the employee to use the bank detail fields."

The guard catches full-width digits, IBANs (compact or grouped), and 8+
digits joined only by single spaces, dots, hyphens or slashes. Dates and
references with a letter touching the digits ("INV12345678") pass. A phone
number of 8+ digits is refused on these requests; ask for it outside the
comment.

### Need info button missing from Open

Run `bench migrate` to reload the workflow fixtures, which add the
Open -> Waiting on Employee transitions. Verify:

    bench console --site <site>
    >>> frappe.get_all("Workflow Transition", filters={"parent": "HR Request Handling", "state": "Open", "action": "Need info"}, pluck="allowed")
    ['HR Manager', 'IT Team']

### Project report missing hours from the other company

A combined run covers every company the caller's assignments allow, but an
incorrect filter scope or a missing SQL condition can silently drop rows.

1. Check the result's ``columns`` for a ``company`` field. Without it,
   the scope was single-company, not combined.
2. Check ``result.filters.company`` for ``__all`` (the sentinel). If it is
   a named company, the resolver was given a specific company, not the
   combined option.
3. A single-company caller sees only their own company's hours on another
   company's project -- by design (R4). Hours from the other company need an
   assignment over it (Delivery Manager, Reports, Org viewer, or an HR role in
   that org), then "All my companies".
4. "All my companies" missing from the picker: the caller has fewer than
   two run-capable companies for this report, or it is not a project report.
5. An unknown scope kind reaching `_timesheet_scope_conditions` raises
   "Unsupported report scope." rather than returning nothing.

### Who can change what (People & access)

Reach is the orgs the caller's Portal Admin rows name; Manage access holders and
System Managers reach everything. What the caller may change within it:

| Caller | May assign | In orgs |
|---|---|---|
| System Manager | Everything | Any |
| Manage access (All orgs) | Everything | Any |
| Portal Admin | Delivery Manager, IT Admin, Reports, Org viewer | Only its orgs |

A person is editable only when every role they hold is one the caller may assign
in every org it covers. Otherwise the whole person is read-only with the reason.

| What you see | Why | Fix |
|---|---|---|
| "You can't change your own access." | Nobody edits themselves | Ask another Manage access holder or a System Manager |
| "You can't change this person's access: they hold a role you can't assign." | The person holds a role, or an org, beyond the caller's authority (for a Portal Admin: HR, Portal Admin, Manage access, or a role in another org) | A System Manager or Manage access holder makes the change |
| "Only Manage access can give HR roles." | HR roles are Manage access and System Manager only | Ask one of them |
| "You can't give X on All orgs." / "...in Org B." | The row is outside the caller's orgs. Even an All-orgs Portal Admin cannot give All orgs | Ask Manage access |
| "This person's roles come from a role profile. Change it in Desk." | A Role Profile rewrites roles on save | Change the profile in Desk, not here |
| "Someone changed this person's access. Reload and re-apply." | Another save landed first (any row, not only the newest) | Reload; your draft is kept |
| "This would leave nobody who can manage access." | Removing the last All-orgs Manage access holder who can sign in | A System Manager gives it to someone first |
| "This change gives high-risk access: give a reason." | High-risk save with no reason | Enter a reason (500 characters or fewer) |
| Person not found / "not authorised to see this person" | Outside the caller's reach. Same message whether or not they exist | A caller with the right orgs, or Manage access |
| Matrix, email theme or message templates refused | Global settings need All-orgs authority (an All-orgs Portal Admin, Manage access, or System Manager) | Ask one of them |

### Request not in Approvals (Plan 2026-10-16-001 U3 / KTD1)

Requests are tickets needing conversations, not yes/no decisions. They live exclusively
in Requests → Team inbox (`/requests?tab=work`).

1. `get_my_approvals` deliberately excludes `request` rows, categories, and the `it` lane.
   `?kind=request` returns an empty list without error.
2. Old bookmarks or links `/approvals/request/:name` and `/approvals?kind=request|category=`
   redirect permanently to the Team inbox.
3. If an HR Manager or IT Team user does not see requests in Approvals, that is correct:
   direct them to the Team inbox tab on the Requests page.

### Handler bell opens the wrong view (Plan 2026-10-16-001 U3, U6 / KTD8)

Previously, clicking a request notification as a handler opened the employee view `/requests/:name`,
refusing with "That request isn't yours".

1. The server provides `helixhr.api.get_request_view(name)` which checks whether the caller is
   the `employee`, a `handler`, or `none`.
2. `Notifications.vue` uses this resolver to route handlers to `/requests/:name?tab=work`
   and employees to `/requests/:name`.
3. If a handler loses their routed role or moves company, the resolver answers `none` and
   the notification gracefully opens the general Requests list rather than throwing a refusal.

### Stuck waiting request (Plan 2026-10-16-001 U2 / KTD3)

Previously, when a request moved to "Waiting on Employee" via "Need info" and the employee
never replied, handlers had no exit transition, leaving the ticket open indefinitely.

1. Workflow "HR Request Handling" carries two transitions from "Waiting on Employee":
   - **Mark done** (`Done` action -> `Done` status)
   - **Decline** (`Reject` action -> `Rejected` status with reason required)
2. Transitions are imported by fixture and ensured idempotently by patch
   `helixhr.patches.v1_0.ensure_close_from_waiting`.
3. Handlers can now cleanly close abandoned waiting requests from the Team inbox detail.

## Open-to-everyone projects refused on a timesheet row (plan 2026-10-31-001)

If an employee who should be able to book an open project gets a permission error when the week
is saved, check that the two property setters `Timesheet Detail-project-ignore_user_permissions`
and `Timesheet Detail-task-ignore_user_permissions` are on the site (`bench migrate` syncs them).
Without them, any User Permission on Project -- strict mode or not -- makes Frappe's link check
refuse a project outside that user's permitted set, even though `_validate_rows` allows it.
`test_project_open_to_all` fails in both strict modes when they are missing.

## Timesheet "Not permitted" after the ERPNext v16.60 upgrade

**Symptom.** Saving, sending, recalling, approving or accepting a change on a week answers with a
bare "Not permitted" and no project or task named. Weeks written before the upgrade are fine.

**Cause.** ERPNext `e034f8ce77` (first released in v16.60.0) added
`Timesheet.check_task_and_project_access`. `validate`, `before_update_after_submit` and
`before_cancel` call `erpnext.require_permission(Project | Task, ..., "select")` for every row, and
only `doc.flags.ignore_permissions` skips it. Two things of ours make it refuse:

- `helixhr/project_permissions.py` denies Project and Task to admin scope `none` (every plain
  employee and line manager) so project costing stays off the generic REST routes.
- Every portal login carries a Company User Permission, so a project of another company (an
  Open-to-everyone one, or a cross-company approval) is refused by Frappe's own User Permission check.

`erpnext._refuse` disables the traceback and throws a constant message, so the response names
nothing.

**Why the hook and the User Permission are not the place to fix it.** Hooks can only deny in Frappe
v16.65, so no hook change can clear the User Permission case. Letting the hook allow `select`
would open `frappe.desk.search.get_link_title` (project name) and
`erpnext...project.get_cost_center_name` (cost centre) to every Employee.

**The fix.** `helixhr.api._timesheet_step` runs Frappe's own Timesheet permission check
(`create`, `write`, `submit` or `cancel`) and then the step with `ignore_permissions` set. All six
portal write points go through it. A raw `apply_workflow` / `frappe.client.save` on a Timesheet by a
plain user (Desk, REST) is still refused by ERPNext's probe; that is by design, the portal is the
supported path.

**If it still happens.** When an upstream check refuses a portal timesheet write, the person reads
a sentence naming the project or task and a six-character reference. Search Error Log for
`HelixHR timesheet refused upstream <reference>`: it holds the user, the Timesheet and the traceback.

**Not the same as** the POST-only "Not permitted" above (`logout` sent as a GET): that one is a
`PermissionError` from Frappe's method-allow check, happens on a screen action that was never sent
as POST, and has nothing to do with Timesheet.

**Related, found while fixing it.** ERPNext v16.62 refuses to submit a Timesheet whose currency
differs from its company's unless a Currency Exchange record exists, and a new Timesheet takes the
site's default currency. A company whose currency is not the site default needs an exchange record
(rate 1 is what the error asks for) or its weeks fail at the manager's Approve. Test sites need the
same record: `helixhr.tests.utils.ensure_test_currency_exchange`.

## Preflight FAIL "Employee field locks" after an HRMS upgrade

**Symptom.** `helixhr.preflight.run` (and the two preflight tests in CI) fail with
`employee-writable at permlevel 0: <field names>`.

**Cause.** HRMS adds Employee fields at permlevel 0, and role Employee can write permlevel 0 on its
own record. HRMS v16.60 added `documents` (Employee Document, whose `status` says whether HR
verified a file) and `profile_sections`. An employee could have marked their own document Verified
through a raw save. HRMS's own profile page saves those two with `ignore_permissions`, so locking
them does not stop it. `job_offer` was the same case earlier.

**Fix.** Read what the field stores, then lock it: a Property Setter (`permlevel` 1) in
`helixhr/fixtures/property_setter.json` for new sites, plus a patch under `helixhr/patches/v1_0/`
for sites that already exist (`lock_employee_job_offer`, `lock_hrms_employee_profile_fields`). List a
field in site config `helixhr_employee_open_fields_exempt` only when the employee really should
edit it. Never edit the HRMS doctype.
