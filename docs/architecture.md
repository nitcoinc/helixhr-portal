# Architecture

How a request travels, where permissions are enforced, and what each file owns.
Read this before changing `api.py` or adding a screen. Operational steps and
gotchas are in `runbook.md`; product intent is in `../PRODUCT.md`.

## One sentence

A Vue single-page app served by a Frappe `www` page calls a handful of
whitelisted Python methods as the logged-in user; Frappe's own permission
system, plus fixtures this app ships, decides what that user may see and do.

## Request path

```
browser  GET /helixhr/anything
   -> hooks.website_route_rules maps /helixhr/<path> to the www page "helixhr"
   -> www/helixhr.py get_context: CSRF token + boot (site config) into the HTML
   -> www/helixhr.html (built by Vite from frontend/index.html) loads the bundle
   -> Vue Router (frontend/src/router.js) owns the path from here

one hard load
   -> router.beforeEach awaits lib/session.ensureBootstrap()
   -> POST helixhr.api.get_portal_bootstrap  (once, P2-R20)
      no active Employee  -> /not-linked, no shell, HR contact
      no Employee, HR/SM  -> desk-only: shell, Home + role-scoped admin pages,
                             Open Desk (bootstrap `desk_url` set)
      request failed      -> /unavailable, no shell, Retry
      Employee            -> lib/session state filled, shell renders

every navigation after that
   -> reads lib/session; no identity or capability request at all
   -> an unknown path      -> /:pathMatch -> not found, with a way Home

page data
   -> frappe-ui createResource / lib/api.apiRequest
   -> POST /api/method/helixhr.api.<method> with the session cookie
   -> Frappe runs the method as frappe.session.user
```

`lib/api.js` wraps frappe-ui's `frappeRequest`: a 401, an `AuthenticationError`,
or a 403 whose message contains "Login to access" redirects to `/login`; a 417
CSRF error reloads; any other 403 is an in-app error and must stay one.

## Security model

There is no app-level auth code. Three Frappe mechanisms carry it:

1. **Session.** Every call is a browser session cookie; the SPA never holds a
   token. `allow_guest` is never set, so Guest gets `PermissionError`. The
   one exception is `helixhr.api.login_via_office365`: it overrides Frappe's
   own Microsoft Entra ID callback (which is `allow_guest` by necessity --
   the caller is not signed in yet), runs it unchanged, and only corrects
   the post-login redirect to the portal. It reads nothing and writes
   nothing of its own.
2. **User Permission on Employee.** Each portal user is scoped to their own
   Employee record. With System Settings "Apply Strict User Permissions" on,
   that scope also filters every doctype that links to Employee (Leave
   Application, Timesheet, Attendance, HR Request). This is the whole
   authorization boundary; `preflight.py` checks every linked employee has one.
3. **Permlevel lock on Employee.** `fixtures/property_setter.json` moves every
   Employee field an employee may not edit to permlevel 1 (HR-only fields such
   as bank details to permlevel 2), and `patches/v1_0/apply_permission_deltas.py`
   gives the Employee role read-only at level 1 and nothing at level 2. The seven editable
   fields (mobile, personal email, addresses, emergency contact) stay at level 0.
   `api.update_my_profile` also drops any field outside those seven before it
   touches the document, so the UI is never the only guard.

4. **Scoped controller permissions on this app's own doctypes.** HelixHR
   Document Link registers both `permission_query_conditions` and
   `has_permission` in `hooks.py`, so global-plus-own-company scoping applies
   to every route (portal method, `frappe.client.get_list`, `/api/resource`,
   report view, print, export), not only to the query the browser sends. Its
   `company` field is marked `ignore_user_permissions` deliberately: a Company
   User Permission would hide the *global* links too, because strict user
   permissions refuse a document whose scoped link field is empty. The scope
   is owned by the hooks instead, so it does not depend on which User
   Permissions a site happens to have created.

   HR Request's `employee` field is marked the same way, for the same reason
   from the other direction: `employee` is still empty when `insert()` checks
   create permission (`before_insert` runs after it), so under strict user
   permissions *every* create was refused. The read boundary for HR Request is
   `if_owner` plus `HRRequest.before_insert` resolving `employee` from the
   session.

5. **Profile photo writes (documented `ignore_permissions` exception).**
   `upload_my_photo` and `remove_my_photo` insert and delete the photo File
   with `ignore_permissions`, because strict user permissions refuse a File
   attached to Employee even for its own employee. The scope is carried by
   the method instead: the Employee is resolved from the session, never from
   an argument, so the bypass can only ever touch the caller's own photo.

6. **Notification and correction writes (documented `ignore_permissions`
   exceptions).** Each runs only after the method's own guard has decided:
   - `_record_hr_acting_for_approver` inserts a Notification Log for the
     approver. No role has `create` on Notification Log (it is system-written);
     the row is reached only after `act_on_approval` has accepted an HR
     decision, and its recipient is the document's `leave_approver`.
   - `reset_message_template` deletes the HelixHR Message Template row and
     writes the actor's Info Comment. HelixHR Notification Manager has no
     `delete` DocPerm on the template (Desk delete stays System Manager's) and
     no `create` on Comment; `_assert_can_manage_notifications` is the gate.
   - `events._attach_correction_proof` inserts the private proof File on the
     employee's own HR Request. The Employee role has no `write` on HR Request,
     which File creation checks; the File is attached only to the request
     being inserted, in the same transaction, after `_validate_new_correction`.
   - `comment_on_request` (plan 2026-10-15-003 KTD2) and the widened
     `reply_to_my_request` write their Comment through `add_comment`, which
     inserts with `ignore_permissions`, and one Notification Log per
     recipient. The gate runs first: `_assert_may_act_on` plus
     `_handler_comment_refusal` (routed role, Active Employee in the
     employee's company for non-HR handlers, open state) for handlers; the
     session-resolved ownership check for the employee.
   - `submit_my_profile_changes` (plan 2026-11-03-001 KTD12) saves the
     caller's own Employee with `ignore_permissions` for a first-time fill
     of a Bank & IDs group that is blank on file. The gate runs first, under
     the Employee row lock: fields narrowed to `PROFILE_SELF_SERVICE_FIELDS`
     (no permlevel lowered, `PROFILE_EDITABLE_FIELDS` not widened), the
     client's seen state re-checked, Select/Link/date values validated, core
     fields present, Active employee, no personal-email change in 72h, a
     non-login notice address, and a password re-check. Errors from the save
     are replaced with one sentence (`events.save_employee_values`). It also
     writes the "self-filled, unverified" Info Comment and HR's Notification
     Log alerts. The same call inserts the row HR Request with
     `ignore_permissions`, as `create_my_request` does.

7. **People administration writes (documented `ignore_permissions`
   exceptions, plan 2026-10-22-001).** Each runs after `resolve_admin_scope`
   / `employee_in_admin_scope` has passed for the employee:
   - `create_employee_login` inserts the User with `ignore_permissions`
     (KTD1). Only System Manager holds `create` on User, and a User DocPerm
     for HR would let HR edit any user's roles in Desk and bypass access
     assignments, so HR gets none. The roles are fixed in code
     (`_EMPLOYEE_LOGIN_ROLES`: Employee, Employee Self Service), nothing from
     the request reaches them, there is no password and no Frappe welcome
     mail. The Employee link (`user_id`, `create_user_permission = 1`) is a
     normal save with the caller's permissions.
   - `create_employee_login` then calls `add_user_permission` for Employee
     (that employee) and Company (their company) with `ignore_permissions`,
     for the new login only and only after the scope gate -- the pair
     ERPNext's own `create_user` adds; nothing from the request picks either
     value.
   - `utils._employee_note` inserts the Info Comment audit trail (login
     created, welcome sent, added, leaving scheduled / changed / cancelled /
     applied / closed) with `ignore_permissions`, after the same gate or
     from the job; the content is HelixHR's own wording.
   - `tasks.apply_leaving` saves each moved direct report with
     `ignore_permissions` (KTD7): a report in another company may sit outside
     the caller's User Permissions. Validation still runs; the leaver saves
     with the caller's own permissions (Administrator in the job).
   - `relieve_employee`, `cancel_leaving`, `retry_leaving` and the job write
     `HelixHR Leaving` rows with `ignore_permissions`; only System Manager
     reads that DocType in Desk.

8. **Portal timesheet writes (documented `ignore_permissions` exception,
   plan 2026-12-14-1949 KTD1).** `_timesheet_step` sets
   `doc.flags.ignore_permissions` for one Timesheet write and puts it back in
   a `finally`. All six portal Timesheet write points go through it, directly
   or via `_timesheet_workflow`:
   - the save in `_write_my_week` (`save_my_week`, `submit_my_week`);
   - its Sent Back -> Draft `Edit` step;
   - the `Submit` step in `submit_my_week`;
   - the `Recall` step in `recall_my_week`;
   - an approver's step through `_act_through_workflow`, the Timesheet
     `act` in the decision dispatch map that `_decide_one` uses;
   - the cancel in `_accept_timesheet_change`.
   - What runs first: Frappe's own `doc.check_permission(ptype)` (`create`,
     `write`, `submit` or `cancel`), and `write` too on a submit or cancel. The
     caller has already decided who may book which project: `_validate_rows`
     against the bookable set for the employee's own week, and the workflow's
     transition rules plus `_may_act_on_timesheet*` for an approver.
   - Why it is needed: ERPNext v16.60's `Timesheet.check_task_and_project_access`
     probes `select` on every Project and Task row, and only this flag skips
     it. `project_permissions` denies Project and Task to admin scope `none`
     on purpose, and the Company User Permission refuses another company's
     project. Loosening either would open `get_link_title` and
     `get_cost_center_name` to every Employee.
   - What else the flag skips: `validate_higher_perm_levels` (permlevel-1
     `helixhr_decision_reason`, set only by the portal's own code on an
     approver's step) and the second `has_permission` in
     `_check_transition_permission` on the row just checked. Validation still
     runs.
   - Guarded by
     `test_project_and_task_stay_closed_to_the_generic_routes_after_a_week_is_written`
     (`helixhr/tests/test_api_timesheet.py`). Runbook: "Timesheet "Not
     permitted" after the ERPNext v16.60 upgrade".

Writes the employee should not be able to make are refused server-side:

- `save_my_week` refuses a week that is not Draft or Sent Back, refuses projects
  the user is not assigned to, and is rate-limited per user.
- `act_on_approval` locks the native row (`SELECT ... FOR UPDATE` on
  `modified`), then re-checks that the caller is the approver (`reports_to`
  for timesheets, `leave_approver` for leave), then checks the record is still
  undecided and matches the caller's optional `expected_modified` token, and
  only then adds a comment or applies the transition. That order is the point:
  it used to comment first, so an unauthorized caller left a comment on
  somebody else's record.
- `events.timesheet_before_submit` refuses a submit by anyone but the approver
  or HR even if a Desk user finds another route to it, and refuses anybody
  submitting their own week (P4-R8).
- `events.leave_application_before_submit` and
  `events.attendance_request_before_submit` carry the same rule for the other
  two kinds, and the leave one also refuses a non-HR submitter on a request
  that is already with HR.
- `events.file_before_insert` refuses a public file attached to an HR Request.

### Profile photos: one scoped GET, never the file URL (plan 2026-09-30-001)

An employee's photo is a **private** File attached to (`Employee`, name, `image`). Nobody's browser
is ever given its `/private/files/...` path. Every projection that carries `initials` also carries
`photo_url` (`approver_photo_url` in `get_leave_form_context`), and that URL is the whitelisted GET
`helixhr.api.get_employee_photo?employee=<id>&v=<version>`.

- **Why not `/private/files`.** Frappe serves a private file to anyone who can *read the document it
  is attached to*. Colleagues have no Employee read (the Directory is a projection, not a
  permission), so the stock URL would refuse the people who should see the photo. Granting Employee
  read to make it work would publish the whole record. The method asks the photo's own question
  instead (`_may_see_photo`): the owner, HR within `resolve_admin_scope`, or an Active colleague in
  the caller's company, which is the Directory rule. Anyone else gets the same `DoesNotExistError`
  as "no photo" and no bytes, so a refusal and an absence look the same.
- **What it serves.** It finds the File by the attachment triple and never by a client path. It
  checks the bytes really start like a PNG or JPEG, then streams them `inline` with their real
  `Content-Type`. It does not use `type="binary"`, which forces an attachment and breaks `<img>`.
  `_force_download_portal_attachment` stays scoped to HR Request and does not touch this response.
- **Caching.** The header is `Cache-Control: private, max-age=300`, never `public`. `v` is the
  File's `content_hash`, so a replaced photo has a new URL and the old one is never asked for again.
  A removed photo has no URL at all, and five minutes bounds how long a cached copy can still show.
- **Writes.** `upload_my_photo` and `remove_my_photo` resolve the employee from the session, so there
  is no argument that names someone else. Uploads go through `prepare_profile_photo` (PNG/JPEG,
  5 MB, signature check, then re-encoded with orientation applied, EXIF stripped and at most 512 px).
  `Employee.image` is written with `db_set`, never `save()`, so ERPNext's `update_user` never copies
  it into `User.user_image` (R6; see `docs/runbook.md`).
- **The browser.** `components/Avatar.vue` draws the `<img>` and falls back to the monogram on
  `error`. A refusal, a missing photo and a broken URL therefore all render as initials.

### Documents: HR publishes, the link row is the permission (R19, P2-R19)

A HelixHR Document Link is either an uploaded **file** or a web **url** (the controller refuses
neither), with a `category` (Important / General) and a `published_on` date (defaults to today;
the `backfill_document_link_dates` patch gave older rows General and their creation date).

- **Who publishes.** `save_document_link` / `delete_document_link` gate on
  `_assert_can_manage_document`: HR only; an HR Manager for the orgs their HR Manager assignments name, never a
  global (blank-company) row; a System Manager for any. An edit checks the row's current company
  too, so a row can't be pulled across companies. The bootstrap's `can_manage_documents` only
  decides whether the controls render.
- **The file.** Multipart `file`, or `file_url` of a File the caller can already read (copied, not
  moved). `validate_document_upload` checks it by signature: PDF, DOCX, XLSX, PPTX, PNG, JPEG, at
  most 20 MB; SVG and HTML never. Stored **private** and attached to the row
  (`attached_to_field = "file"`), so Frappe's own File permission asks the row's `has_permission`
  hook: an employee in scope downloads it at `/private/files/...`, anyone else gets 403.
  `events.file_before_insert` applies the same policy and the private rule to any other path.
- **The page.** `get_my_documents` is newest first. `Documents.vue` splits it into Important |
  General tabs (`?tab=general`), and `lib/documentGroups.js` buckets each tab: last 30 days by day,
  earlier this year by month, older by year. The dashboard card puts Important first.
- **Default Company trap.** An omitted `company` on insert takes the site's default Company, which
  silently turns a "for everyone" link into one company's. The portal always sends it; seeds pass
  `company: ""`.

## Leave approval runs the native lifecycle

`act_on_approval` on a Leave Application **submits** it (`docstatus` 1). That
is what makes HRMS write the Leave Ledger Entry, consume balance and update
attendance; setting `status = "Approved"` alone does none of it, and the row it
leaves behind (`docstatus` 0, status Approved) is a defect state that
`preflight.check_unsubmitted_approved_leave` counts and
`patches/v1_0/report_unsubmitted_approved_leave` lists for HR to resolve in
Desk. A send-back stays unsubmitted, so it consumes nothing.

**One HRMS status, two meanings, told apart by `docstatus` (P4-KTD4).** HRMS
has one word for both kinds of no, so the portal reads the pair:
`status = "Rejected"` **saved** is the recoverable send-back the employee edits
and resends, and `status = "Rejected"` **submitted** is the final no. A
submitted Rejected application writes no Leave Ledger Entry — HRMS's `on_submit`
accepts Approved and Rejected and only Approved touches the ledger — and
`docstatus` 1 is what makes the row unresendable. `api._leave_state` reports
`sent_back` for the first and `rejected` for the second; `statusBadge.js` keys
the badge on the same pair.

**Leave page grouping keys on state, not only dates (plan 2026-10-05-001 U14).**
`rejected` and `cancelled` go under Past whatever their dates; everything else
is Past only once `to_date` has gone by, so a `sent_back` row still shows Edit
and resend under Coming up. A `rejected` card offers "Apply again": a new
application prefilled with type, dates and half-day (not the reason). The
rejected record stays final; reopening it would need HRMS cancel/amend.

### Leave has a stage, not a Workflow (P4-KTD4)

P2-KTD17 still stands: Leave Application gets no Workflow, because HRMS's own
lifecycle is the correct one. "Send to HR" and "HR approves" are therefore one
Custom Field, `helixhr_stage` (Select `Manager` / `HR`, default `Manager`), read
by the queue collectors and by `_may_act_on_leave`. `leave_approver` stays the
manager throughout, so HRMS's own validation and its `submit=1` DocShare keep
working; the stage is what takes the request out of the manager's hands.

Three things make that true outside the portal too, because role Employee has
write on its own open application and HRMS shares every one of them with its
approver at `submit=1`:

- The field sits at **permlevel 1**, with `apply_permission_deltas` giving HR
  Manager read/write there and nobody else. A generic save by the employee or
  the manager silently resets it — the same lock the Employee permlevel rows
  already use.
- The portal therefore writes it with **`db_set` after its own authorization**.
  A permlevel-1 field set through `doc.save()` by a permlevel-0 session is
  reverted on the way in, so `apply_for_leave` inserts and then sets the stage,
  and `Send to HR` authorizes and then sets it.
- `events.leave_application_before_submit` refuses a non-HR submitter while the
  **stored** stage is HR, and refuses anybody submitting their own application
  (Administrator exempt, as in the other two submit hooks). The stored value is
  what counts: an in-memory one from a non-HR session was already reset, and
  reading the row is also what makes a raw `frappe.client.submit` answerable.

`Leave Type.helixhr_hr_approves` is the other half: `apply_for_leave` reads it
and inserts the application straight into stage HR, so the manager never sees
it and the employee reads "Waiting for HR" from the moment they send it.

**Submit permission path (revised 2026-10-07, tested):** the portal writes the
decision with **`ignore_permissions`**, after `_decide_one` has locked,
authorized and state-checked the record. The native grant covers *submit* but
not the decision itself:

- HRMS's `status` is **permlevel 1**, writable only by Leave Approver, HR User
  and HR Manager. A write without that level is silently reset to the stored
  value (`Document.validate_higher_perm_levels`).
- HRMS auto-grants **Leave Approver** only when `Employee.leave_approver` is set
  through a real save. A **Department approver** — the fallback
  `get_employee_leave_approver` resolves — never gets the role, only the
  `submit=1` DocShare `hrms.hr.utils.share_doc_with_approver` creates.
- Without the bypass that approver's Approve/Reject reached HRMS's `on_submit`
  with `status` back at Open ("Only Leave Applications with status 'Approved'
  and 'Rejected' can be submitted"), and Send Back needed a write the share
  never gave.

The helixhr `before_submit` / `validate` guards and every HRMS validation still
run. `TestLeaveApprovalIsNative.test_an_approver_without_the_leave_approver_role_can_still_decide`
covers Approve, Reject and Send Back for an approver without the role.

Two HR Settings carry rules the portal must not re-implement, and
`preflight.py` FAILs without them: `leave_approver_mandatory_in_leave_application`
(no approver, no request) and `prevent_self_leave_approval`.

**Permission deltas are a patch, not a fixture.** Frappe *discards* a doctype's
standard `DocPerm` rows once that doctype has any `Custom DocPerm` row rather
than merging them (`frappe.permissions.get_valid_perms`). Shipping Custom
DocPerm rows as fixtures therefore removed every role the fixture filter did not
name — on a fresh site that cost Leave Application and Timesheet their HR
Manager, HR User, Leave Approver and Projects User rules entirely. Widening the
filters would have frozen this machine's Frappe/ERPNext/HRMS rows into the app,
so instead `patches/v1_0/apply_permission_deltas.py` calls
`frappe.permissions.setup_custom_perms` to snapshot **each site's own** standard
rows and then applies only this app's deltas on top: the Employee permlevel 1/2
rules, `if_owner` delete on Leave Application (KTD17), `submit` on Timesheet for
role Employee, and the removal of the Employee role's unused `share` on Leave
Application. P3-KTD13 added two more on the same mechanism: role Employee loses
`create`, `write` and `delete` on **Employee Checkin** (`read` stays) and loses
`share` on **Attendance Request**. Because Frappe skips a patch whose exact
line is already in the Patch Log, `patches.txt` carries a second, dated line
for the same module so a site that migrated before phase 3 applies the new
deltas — the module is idempotent by construction, every step being "make this
row look like this". `preflight.check_custom_docperm_coverage` is the standing
guard — it now walks the patch's own `DELTAS` keys rather than a hard-coded
list, and FAILs when a doctype named there has no Custom DocPerm row at all,
which is what a patch that never ran looks like. The patch runs once, so
anything that trims these rules later shows up there.
HRMS's own Employee Self Service rules are never touched; removing document
sharing site-wide is System Settings' "Disable Document Sharing", not a
permission rule.


## Portal bootstrap, and whose calendar it is (P2-U2)

`helixhr.api.get_portal_bootstrap` is the one session-scoped read the shell
makes per hard load: the active Employee, `can_approve`, the
initial unread count, and the calendar contract. It replaced a
`hrms.api.get_current_employee_info` call in the router guard that ran on
*every* navigation, plus the shell's separate `frappe.client.get_count` for
direct reports.

**It is not authorization.** `can_approve` decides whether the Approvals nav
item is drawn and nothing else.

**The approvals badge (plan 2026-10-17-001 KTD7, KTD8).** `stable_approver`
(reports, or `_is_hr`) swaps Approvals into the phone tab bar; it never
depends on the queue, so no tab comes and goes. `approvals_count` and
`approvals_count_capped` come from `_approval_summaries(...,
include_requests=False, count_only=True)`: every collector keeps its reads,
its Python subtractions and its bound and skips the enrichment, so the badge
is the Approvals page's own `total` / `total_is_capped`. The browser never
polls it: `lib/approvalsCount.js` is seeded here, set whenever Approvals
loads, and decremented after a decision (Approve all decrements by what was
approved). New arrivals show at the next hard load or Approvals visit; that
staleness is accepted, because polling the bootstrap would break the
one-call-per-hard-load rule (P2-R20) and a recurring count endpoint adds
steady load for a figure the Approvals page refreshes anyway. The
collectors' scope reads (`_line_manager_filter`, `_hr_queue_employee_filter`)
run once per queue read inside `_shared_queue_reads`.

The cost is real and was measured: `can_approve` used to short-circuit
approval work for managers and HR, so the count is new work on each of their
hard loads -- **+6 queries for a manager, +8 for an HR Manager** over `main`,
bounded by each collector's own cap (150/150/50). A collector that throws is
logged through `_safe` and the badge reads 0; the shell never breaks for it,
and the Error Log row is how it is noticed. Oversight-only HR Users and
request handlers with no decisions get 0 and no badge, because they decide
nothing. The bootstrap also carries `mobile_checkin`, which draws Home's
check-in chip (U6). Every domain method still resolves
`frappe.session.user` itself and is still refused by Frappe permissions —
see "Security model" above.

**Whose "today".** Server-derived dates come from `helixhr.api.user_today()`,
which reads `User.time_zone` for the authenticated user and falls back to the
site's System Settings timezone. `frappe.utils.today()` is the site's day, not
the user's, and is no longer used in `api.py` for anything user-facing. The
bootstrap returns `time_zone`, `system_time_zone`, `today`, `week_start` and
`week_end`, and `frontend/src/lib/session.js` hands the first three to
`configureCalendar()` in `lib/dates.js`.

**The two shapes.** `lib/dates.js` treats `"2026-09-03"` as a calendar value —
never parsed as an instant, never converted, so it cannot shift a day west of
UTC (it used to render as "2 Sep" in a Los Angeles browser, and `2026-01-01`
as "31 Dec 2025"). A real timestamp such as `"2026-09-03 18:47:46.417663"` is
a naive wall-clock reading in the *site's* zone, converted to the *user's*
zone for display. Week arithmetic is integer y/m/d, Monday..Sunday, matching
`helixhr.utils.get_week_bounds`. `frontend/src/lib/dates.test.js` pins all of
it across Asia/Kolkata, America/New_York and America/Los_Angeles.

## Exact-detail route convention (P2-R12)

Every queue row, notification, list item and approval opens an addressable
URL that survives refresh and browser Back. One convention, defined in
`frontend/src/router.js`:

| List | Detail | Parameter |
|---|---|---|
| `/leave` | `/leave/:name` | Leave Application name |
| `/requests` | `/requests/:name` | HR Request name |
| `/approvals` | `/approvals/:kind/:name` | `kind` is `leave`, `timesheet` or `attendance` (P3-U1) |
| `/timesheet` | `/timesheet/:weekStart` | the week's Monday, `YYYY-MM-DD` |
| `/payslips` | `/payslips/:name` | Salary Slip name (P3-U2) |
| `/attendance` | `/attendance/requests/:name` | Attendance Request name (P3-U6) |
| `/holidays` | — | the year is page state, not a parameter (P3-U3) |
| `/team` | — | the week is component state, deliberately neither a parameter nor a query (P3-U7) |
| `/directory` | — | department and the open person are page state (P3-U8); `?q=` seeds the search (plan 2026-10-17-001 U5) |
| `/notifications` | — | a row links to the target record's route above |

- The parameter is the record's real Frappe name, or for a week its Monday as
  a plain calendar date. Never an index and never an offset from "now": both
  change meaning on refresh, which is the thing P2-R12 forbids.
- `:weekStart` is constrained to `\d{4}-\d{2}-\d{2}`, so `/timesheet/history`
  stays its own route and a malformed week falls through to not-found rather
  than rendering an arbitrary week.
- Route names are stable PascalCase — `LeaveDetail`, `RequestDetail`,
  `ApprovalDetail`, `TimesheetWeek`. Link by name.
- Every detail route sets `props: true`; the page takes the id as a prop.
- **Three phase 3 screens deliberately carry no parameter**, and the reason is
  the same in each case: the convention addresses *records*, and a week, a year
  and a search are views. Team's week, Holidays' year and Directory's search,
  department and open person are component state, so a refresh returns to this
  week / this year / the unfiltered first page. Directory goes furthest on
  purpose — a person sheet has no URL at all, because an employee id in a
  shareable link is a leak with no upside. The one addition (plan
  2026-10-17-001 U5) is an *inbound* `?q=<name>` that seeds Directory's search
  so the command palette can open a colleague; typing does not write it back,
  and it carries a name the person typed, never an id.
- Attendance carries one non-record parameter, the query `?fix=<date>`, which
  opens the Fix a day sheet for that day. It is what lets the check-in sheet,
  Home and a notification point at "fix *this* day", and it is
  `router.replace`d away when the sheet closes so browser Back does not reopen
  it. Leave's `?ask=1` (plan 2026-10-17-001 U5, the palette's "Ask for leave")
  opens the ask sheet the same way and is replaced away on close by the same
  rule. Both deep links are additive (R2).
- A detail route renders the same page component as its list, which reads the
  id from its prop and asks the server for that one record
  (`get_my_leave_detail`, `get_my_request`, `get_approval_detail`,
  `get_my_week`). The list is context, not a prerequisite: the detail route
  is reachable directly, and refresh and browser Back both land on the same
  record.

Three routes are states rather than pages, all rendered by `NotLinked.vue`
with `meta.shell: false`: `/not-linked` (signed in, no Employee — shows the
site's HR contact), `/unavailable` (the bootstrap failed — Retry, and it
resumes the destination in `?retry-to=`), and the `/:pathMatch(.*)*` catch-all
(unknown URL — Home). A Guest never reaches any of them: `lib/api.js` sends
them to `/login?redirect-to=<the full portal path>`.

A `desk-only` session (HR Manager, HR User, System Manager or Administrator
with no Employee record — the bootstrap sets `desk_url` for those roles) is not
a state page. It gets the shell, but only the routes marked `meta.deskOnly`:
Home, Settings, Organisation, People, Reports and Projects, whose server
methods are scoped by role rather than by the caller's Employee. Every other
route redirects to Home, and Home renders links to those pages plus Open Desk
instead of calling `get_dashboard`. Directory and Organisation, which read "my
company", fall back to the site's default company for that persona only
(`api._caller_company`).


## Data flow per screen

| Screen | Reads | Writes | Backing records |
|---|---|---|---|
| Dashboard | `get_portal_bootstrap`, `get_dashboard` | `mark_record_notifications_read` (opening a collapsed queue row) | Timesheet, Leave Application, HR Request, Attendance, Notification Log |
| Leave | `get_my_leave`, `get_my_leave_detail`, `get_leave_form_context`, `get_leave_day_count` | `apply_for_leave`, `withdraw_my_leave` | Leave Application, Leave Allocation, Leave Ledger Entry |
| Attendance | `get_my_attendance` (now with `checkin`), `get_my_checkins`, `get_my_attendance_requests`, `get_my_attendance_request`, `get_attendance_request_preview` | `punch_my_checkin`, `create_my_attendance_request`, `send_my_attendance_request`, `withdraw_my_attendance_request` (a non-fixable problem still opens a prefilled HR Request) | Attendance, Employee Checkin, Holiday List, Leave Application, Attendance Request, Shift Type + Shift Assignment, Workflow "Attendance Request Approval", DocShare, Notification Log |
| Payslips | `get_my_payslips`, `get_my_payslip` | none (`download_my_payslip` is a GET that returns a PDF) | Salary Slip + its earnings and deductions rows, Print Format |
| Holidays | `get_my_holidays` | none | Holiday List, Holiday List Assignment |
| Team | `get_my_team_week` | none | Employee (`reports_to`), Leave Application, Holiday List |
| Directory | `get_directory` | none | Employee |
| Roster | `get_roster_week` (`mode` = `mine` / `team` / `hr`) | HR only: `assign_shift`, `end_shift_assignment`, `change_shift_assignment`, `cancel_shift_assignment` | Employee (`reports_to`, `default_shift`), Shift Assignment, Shift Type, Leave Application, Holiday List |
| Timesheet | `get_my_week` (`non_working` with `include_non_working=1`), `get_my_timesheet_history`, `get_timesheet_week_start`, `get_my_projects` | `save_my_week`, `submit_my_week` | Timesheet + Timesheet Detail, Workflow "Timesheet Approval" |
| Requests | `get_my_requests` (`q`, `unread_reply`), `get_my_request`; handlers: `get_request_work` (`q`, `sort`, `category`) | `create_my_request`, `attach_to_my_request`, `mark_my_request_read`; handlers: `act_on_approval` (Assign to me from the list) | HR Request, File, Notification Log |
| Documents | `get_my_documents` (`frappe.client.get_list` is scoped by the same hooks), `get_document_admin_options` (HR) | HR only: `save_document_link`, `delete_document_link` | HelixHR Document Link, File |
| Notifications | `get_my_notifications` (`unread_only`; uncached), `get_timesheet_week_start` and `get_request_view` to route a row | `notification_log.mark_all_as_read`, `notification_log.mark_as_read` (a one-log row), `mark_record_notifications_read` (a grouped row) | Notification Log, fed by the Notification fixtures and `events.hr_request_on_update` |
| Search (command palette, every page) | `portal_search`, `get_report_catalog` (once per palette session) | none | Employee, HR Request; pages and actions come from `lib/nav.js` |
| Approvals | `get_my_approvals`, `get_approval_detail` | `act_on_approval` | Leave Application, Timesheet, Attendance Request, Workflow actions, DocShare |
| Profile | `get_my_profile` (five tabs; the correction dialog files through `create_my_request`) | `update_my_profile`, `create_my_request` | Employee + its education and work-history tables, HR Request |

Every method in the first two columns without a package prefix is
`helixhr.api.<name>`. That is the point of the table: apart from Documents'
list route and the notification log, no screen reaches a generic
`frappe.client` route any more. Profile was the last: `frappe.client.get`
silently drops permission-locked fields, so the page showed half the record.
`get_my_profile` instead reads the caller's own Employee -- including
HR-only (permlevel 2) bank and ID fields -- through the named allow-lists in
`utils.PROFILE_SECTION_FIELDS` / `PROFILE_SECTION_TABLES`, and masks
`PROFILE_MASKED_FIELDS` to their last four characters before anything leaves
the server. The allow-list is the boundary there, so salary, CTC, payroll
accounts and External Work History's `salary` column are simply never named
(and `test_no_money_fields` forbids `ctc` and `salary` in app code).

### Why so many thin methods (P2-R27)

A generic `frappe.client.insert`/`get_list`/`delete` call is shaped by the
*caller*. That is fine for a read Frappe's own permissions fully constrain,
and wrong everywhere the rule is "your own record, your own company, this
field only, this state only, at most this often". Each method above exists
because a caller-controlled request could not enforce one of:

- **ownership** — `employee` comes from the session, never from a parameter
  (`apply_for_leave`, `create_my_request`, `save_my_week`);
- **a field allow-list** — `update_my_profile` writes seven fields whatever
  else it is handed; `apply_for_leave` derives `leave_approver` and
  `half_day_date` rather than accepting them;
- **expected-state validation in one transaction** — `submit_my_week` and
  `act_on_approval` lock the row and compare `modified`/workflow state, so a
  stale second tap is refused instead of committing twice;
- **an idempotency key** — `create_my_request` returns the existing request
  for a repeated `operation_key`, and `attach_to_my_request` is idempotent by
  (request, file name, uploader);
- **bounded input** — subject/details lengths, the attendance span, history
  page sizes, upload size and type;
- **a rate bound** — see "Per-user write limits" below.

The corollary is that role Employee deliberately has *no* create or write
DocPerm on HR Request and no delete on Leave Application: the method is the
create rule, and it is stricter than a DocPerm can be.

`get_dashboard` is one round trip that assembles the header, the leave
balances, this month's attendance, the week spine (`_get_week_spine`), the
action queue (`_get_needs_you`) and this month's celebrations
(`_get_celebrations`) -- and nothing else: the counts it used to
carry alongside them (`pending`, `unread_notifications`) cost a query each
and no screen read them, the badge being fed by the bootstrap and the poller.
Each sub-part runs through `_safe`, which turns an exception into `null` for
that block so one broken source never blanks the whole page, and names itself
in `failed_sections`; `_safe`'s `title` is the caller's own, so a bootstrap
failure no longer logs itself as a dashboard failure.
The cost of that choice is that a type error looks like an empty state; the
runbook records the time this hid a real bug, so any new block needs a Python
test that asserts real data comes back, not just that the key exists.

## Timesheet approval workflow

Shipped as a Workflow fixture on Timesheet with states Draft, Pending Approval,
Pending HR, Approved, Sent Back, Cancelled and actions Submit, Recall, Approve,
Send Back, Send to HR, Edit, Cancel (Recall and Cancelled are plan
2026-10-04-003; see that section below). The portal never shows those words;
`docs/design-system.md` maps them
("Waiting for Priya", "Sent back", "Waiting for HR").
`events.timesheet_on_update` shares a Pending Approval timesheet with the
approver's User via DocShare (`submit=1` — the Approve transition on this
workflow *is* the submit) so they can read and decide it, and removes the share
when it leaves that state. The manager's reason is written to
`helixhr_decision_reason` on the Timesheet itself and also added as a Comment
for the timeline; `get_my_week` reads the field, because the Employee role
cannot read Comment directly.

**There is no Reject on a timesheet (P4-KTD2).** A week is one Timesheet row
(`api._week_timesheet`), so a terminal state would lock that week while the
hours still have to be recorded. The workflow carries three outcomes —
Approve, Send Back, Send to HR — and no `Reject` transition on either pending
state, which is why `_allowed_actions` never offers the button: the list is
derived from the transitions, not written beside them.

**Sent Back is the state that used to be called Rejected.** P4-KTD1 gave
*Rejected* its literal meaning and moved the recoverable one to a new state,
**Sent Back** (docstatus 0, `Edit` → Draft).
`patches/v1_0/rename_sent_back_state.py` moves every docstatus-0 row on both
workflows across before `sync_fixtures` installs the new transitions, and every
server read of the literal `"Rejected"` on a workflow kind now reads `Sent
Back` — `_assert_week_is_still_sendable`, `_write_my_week`, `get_my_week`,
`get_my_timesheet_history`, `_decided_*` and `_request_projection.can_withdraw`.
Without that an employee could not resend a sent-back week at all.

**Pending HR is where a manager hands a week over, and it has no DocShare.**
`timesheet_on_update` removes approver shares outside Pending Approval, so HR's
Approve there relies on HR Manager's native `submit` on Timesheet — which
`events.timesheet_before_submit` has always assumed, and which now also refuses
an HR Manager submitting their *own* week.

**One week is one Timesheet, and the week is a range.** Every query for "this
employee's week" goes through `api._week_timesheet`, which matches
`start_date` **between** the Monday and the Sunday -- never `== monday`.
ERPNext's `Timesheet.set_dates` rewrites `start_date` to the earliest
`from_time` in the child table, so a week booked Tuesday-Friday (leave, a
holiday, or simply starting mid-week) persists with the Tuesday: matched by
equality, `get_my_week` read it back as an empty week and the next save hit
ERPNext's own `OverlapError` against the row nobody could see. For the same
reason the `weekStart` route parameter is always normalised through
`get_week_bounds` before it leaves the server. Both writers of a week
(`save_my_week`, `submit_my_week`) also take `api._lock_employee` -- a
`SELECT ... FOR UPDATE` only excludes writers that also take it, and the
lock used to sit in `submit_my_week` alone.

## Attendance requests: one step, one share, four guards (P3-U5, P3-U6, P4-U1)

Shipped as the Workflow fixture `Attendance Request Approval` on Attendance
Request, `workflow_state` as its state field, `send_email_alert` off. It was
the portal's first two-stage approval and P4-R6 collapsed it: **the reports-to
manager's Approve is the submit**, the one HRMS turns into Attendance rows.
Work From Home and On Duty need one decision, not two. HR is involved only
where a manager hands a request over, or where HR raised one itself.

| From | Action | To | Who | Notes |
|---|---|---|---|---|
| Draft | Submit | Pending Manager | Employee | self-approval allowed; it is their own request |
| Pending Manager | Approve | Approved | Employee role, conditioned on `reports_to` **and** the manager's Employee being Active | `doc_status` 1 — the submit that writes Attendance |
| Pending Manager | Send Back | Sent Back | same condition | reason on the record |
| Pending Manager | Reject | Rejected | same condition | terminal; reason on the record |
| Pending Manager | Send to HR | Pending HR | same condition | the hand-over; the manager's note is a Comment |
| Pending Manager / Pending HR | Approve / Send Back / Reject | Approved / Sent Back / Rejected | HR Manager, conditioned on the request not being the acting user's own | HR decides a hand-over, and anything still with a manager |
| Draft | Approve | Approved | HR Manager | so drafts that predate the fixture are not dead ends, and HR can raise-and-approve for somebody (P3-AE14) |
| Sent Back | Edit | Draft | Employee | the employee fixes and resends |

**Rejected is terminal, and the row is removable by its employee (P4-KTD3).**
There is deliberately **no** `Edit` transition off Rejected. But a Workflow
cannot move a document from docstatus 0 to 2, and HRMS's
`validate_request_overlap` refuses a new request over any existing one below
docstatus 2, so a terminal row left in place would block those dates for ever.
Rejected therefore joins `events.REQUEST_WITHDRAWABLE` and the portal words the
action **Remove**, not "Withdraw" — there is nothing left to withdraw from.
*Terminal* means terminal for the row, not for the dates.

**The approver's reason lives on the record, not in a Comment (P4-KTD7a).**
`helixhr_decision_reason` is a Custom Field at permlevel 1 on both Attendance
Request and Timesheet, written by `act_on_approval` at Send Back and Reject.
Deleting a document deletes its Comments, so a Comment could not survive the
removal above; a field travels into the Deleted Document snapshot Frappe keeps.
It also replaced the author-scoped comment scrape `_last_request_comment` as the
source of every employee-facing reason. A decision taken in Desk carries no
reason at all — only `act_on_approval` requires one — so
`_notify_attendance_request` falls back to "No reason was given, ask your
manager or HR for details", which is state-neutral because either outcome can
arrive from either decider.

**The state order in the fixture file is load-bearing.** Frappe backfills rows
that already exist by *state order*, not by name: docstatus 0 rows take the
first state, docstatus 1 rows the first state with `doc_status` 1, and
cancelled rows keep a null state. Draft, Pending Manager, Pending HR, Approved,
Sent Back, Rejected is the order that makes that backfill correct, so it must
never be reordered in a later edit. Every queue filter tolerates a null state
for the cancelled rows.

**The DocShare is load-bearing too, it exists in exactly one state, and it now
carries `submit` (P4-KTD5).** A manager's own User Permission is scoped to
their own Employee record and does not reach a report's Attendance Request at
all — without a share, Frappe's `get_transitions` fails on *read* before the
transition is even considered. Role Employee has no `submit` on Attendance
Request either, so once the manager's Approve became the submit the share is
the whole grant. `events.attendance_request_on_update` keeps one share,
`write=1` **and** `submit=1`, while the state is Pending Manager and `docstatus`
0, and removes it in every other state — including Pending HR, so a manager who
hands a request over cannot act on it afterwards.
`events._reconcile_share(doctype, name, employee, keep_user, submit=0)` is the
Timesheet reconcile generalised by doctype (both callers now pass `submit=1`),
and `employee_on_update` runs both doctypes through it, so a `reports_to` change
or a manager's Employee going inactive moves the share and the action rights
together (P3-R18).

**The overwrite gate moved to the moment of the submit.** HRMS's `on_submit`
rewrites existing Attendance in place, and the P3-U6 preview refuses an
overwrite at *send* time — but auto-attendance can mark a day Present between
the send and the decision, and the person now pressing submit is a line manager
who cannot read Attendance at all. So `_act_on_attendance_request` re-runs
`_attendance_request_preview` against the stored range for a non-HR Approve and
refuses when any day would be overwritten, pointing the manager at Send to HR.
HR is not gated: HR can read Attendance, and leaving the overwrite decision
with them is exactly what that sentence asks for.

**Frappe does not enforce a state's `allow_edit` on the server.** It is a Desk
form hint, and `/api/resource` PUT, `frappe.client.set_value` and
`apply_workflow` all bypass it. Four doc events carry the rules instead
(P3-KTD8), and each one is the same rule the portal enforces, restated where
every route has to pass:

- **`validate`** diffs the doctype's own fields against `get_doc_before_save()`
  and refuses any change other than `workflow_state`, `helixhr_decision_reason`
  and `shift` (HRMS fills `shift` in its own validate) once the request has left
  Draft, unless the caller is HR. The same hook refuses Submit when the employee
  has no active manager, so a raw `apply_workflow` refuses exactly where the
  portal does.
- **`on_update`** reconciles the share, then writes one Notification Log row
  per real state change.
- **`before_submit`** is a two-row table now that the manager's Approve is the
  submit: the reports-to approver from a **stored** Pending Manager, and
  `_is_hr` from Pending Manager, Pending HR or Draft. Anyone else is refused.
  Frappe has already flipped the in-memory field to Approved by then, so the
  stored state is the only evidence of where the request came from — which is
  what stops a raw `frappe.client.submit` jumping Sent Back, Rejected or Draft
  straight to Approved. The "nobody decides their own request" throw runs
  **before** the table, on both branches: it used to sit inside the HR branch
  alone, and a `reports_to` pointing at oneself now reaches the manager branch
  with only the `_approver_user` equality in the way. Administrator is exempt
  here and in the other two submit hooks — it is the migration and backfill
  account, not a person with requests of their own.
- **`on_trash`** allows a delete only for the request's own employee, matched
  by `Employee.user_id` and never by `owner` (the owner is the HR user when HR
  raised it), and only in Draft, Pending Manager, Sent Back or Rejected — the
  same states the portal's withdraw allows. Approved and Pending HR still
  refuse.

None of the four commits, so a throw in any of them rolls the transition and
the share back together.

"HR" here is `events._is_hr`: `Administrator`, or a holder of **HR Manager** or
**System Manager**. HR User is deliberately outside it.

**The portal acts on both steps now, and the queue tells them apart.** A
Pending HR request is in the portal — in the HR queue, tagged, with the sender
and their note (see *Who may act*, below) — rather than being a Desk-only
action as it was in P3. `events._approver_user` is still the single source for
who the manager is; it requires the manager's Employee to be Active, which is
the same assumption the DocShare makes.

**Notifications to the employee are code, not a fixture.**
`_notify_attendance_request` writes one Notification Log row per state change
addressed to the *employee's* `user_id`, because `owner` is the HR login
whenever HR raised the request and Attendance Request carries no user field.
`attendance_request_subject` has one plain sentence per state — "…is with
Priya", "…is with HR", "…counts", "…was sent back", "…was rejected" — and the
two negative ones carry `helixhr_decision_reason` as the body. Nobody is
notified about their own action. The *HR-facing* email was once a fixture
Notification on channel Email (P4-KTD9); plan 2026-10-02-001 reversed that --
it is now the `attendance_for_hr` / `attendance_decided` template sent from the
doc event (see *Portal email*, below).


## Who may act: one table

Four outcomes, three kinds, two roles, and one place that decides which of them
are legal right now. `api._allowed_actions(doc, user)` is that place:
`get_approval_detail` returns its answer as `actions` and `act_on_approval`
refuses anything absent from it, so there is no second copy of the rules on the
screen or in the act. `Approvals.vue` renders exactly `detail.actions` — a
button the server would refuse is not drawn, rather than drawn and disabled.

| Kind | State | Line manager | HR Manager |
|---|---|---|---|
| Leave | Open, stage Manager | Approve · Send back · Reject · Send to HR | Approve · Send back · Reject |
| Leave | Open, stage HR | — | Approve · Send back · Reject |
| Timesheet | Pending Approval | Approve · Send back · Send to HR | Approve · Send back |
| Timesheet | Pending HR | — | Approve · Send back |
| Attendance | Pending Manager | Approve · Send back · Reject · Send to HR | Approve · Send back · Reject |
| Attendance | Pending HR | — | Approve · Send back · Reject |

"Line manager" is the reports-to user with an **Active** Employee record
(`events._approver_user`), in any company — the reporting line, not the
company, decides it (plan 2026-10-18-001 R7). The Timesheet manager transitions
look up the caller's *Active* Employee too (KTD7); an unfiltered lookup matched
a newer Left row for a rehired or transferred login and hid the buttons.
`utils.active_employee_for_user` is the one helper for "this login's Employee".

"HR Manager" in the table means HR *for this employee*: HR, with the employee in
`resolve_admin_scope`. Outside that scope an HR user falls through to the
line-manager rule (`_assert_may_act_on`, `_decides_as_hr`) and gets only the
line manager's column — the HR-role transitions, and so every HR-stage action,
are dropped (R8). A routed request has no line manager, so out-of-scope HR stays
refused there. A manager who is also HR gets the union, minus Send to HR once a
request is already with HR — there is nowhere left to send it.

A line manager whose account cannot change the record — no Employee role, or no
write/submit through a share or their User Permission — gets the row and the
detail as view only, with the reason in words (`_approver_access_problem`,
R10), rather than buttons that fail with a raw PermissionError.
Own requests: nothing, at any step, on any route (P4-R8); the list is empty for
the requester and the three `before_submit` hooks refuse the raw routes.
Administrator is exempt everywhere, being the migration account.

**For the two workflow kinds this table is a description, not the
implementation (P4-KTD6).** `_workflow_allowed_actions` calls
`frappe.model.workflow.get_transitions(doc)` and filters it to the four action
names, so the roles and conditions `apply_workflow` will enforce are the only
rule there is: editing a transition in Desk moves the button row and the
server's answer together. Timesheets reach three outcomes and never Reject
because that workflow has no Reject transition (P4-KTD2), not because a rule
here says so. Only Leave, which has no Workflow, uses the explicit table —
`_leave_allowed_actions` is the table above, as code.

Reason and note follow the outcome: Send back and Reject require a reason
(`_REASON_REQUIRED`), written to `helixhr_decision_reason` on the two workflow
kinds and to a Comment on leave, *before* the transition so the employee's
notification carries it. Send to HR takes an optional note. Every outcome is
still refused if the record moved since the approver read it (the
`expected_modified` / `expected_state` contract).

### Approvers follow Reports to (plan 2026-10-07-001)

Leave, expense and shift requests use HRMS's own approver fields
(`Employee.leave_approver`, `expense_approver`, `shift_request_approver`), and
HRMS falls back to the first Department Approver when `leave_approver` is
empty. Department approvers never receive the Leave Approver role, which is the
root of the 2026-10-07 "Only Leave Applications with status 'Approved' and
'Rejected' can be submitted" bug. So the three fields are no longer typed:

- **Derived on every save.** `events.employee_validate` sets all three to
  `_manager_login(doc.reports_to)`, the same Active-manager rule as
  `_approver_user`, read from the unsaved doc so an insert works too. With no
  usable manager (none, not Active, or no `user_id`) all three are cleared.
  HRMS's `update_approver_role` runs at `on_update`, after `validate`, so the
  manager gets Leave Approver and Expense Approver. The fields are `read_only`
  in Desk (Property Setter) and absent from `save_person`. There is no override.
- **A manager's own change cascades.** When a manager's `user_id` or `status`
  changes, `employee_on_update` runs `rederive_approvers` on each direct report.
  It also runs for any report whose stored approvers don't match the manager's
  login, because ERPNext's Create User `db_set`s `user_id` before saving. It
  writes the fields and grants missing roles without saving the report: a full
  save reruns ERPNext's `update_user` / `update_user_status` (which can
  re-enable a disabled login), and one failing report would roll back the
  manager's save. ERPNext refuses `Left` while Active people report to someone,
  so the cascade in practice is Inactive, Suspended or a new login.
- **Pending requests move.** `_reconcile_pending_documents` now also covers
  Leave Applications (Open, `docstatus` 0, manager stage), Shift Requests
  (Draft) and Expense Claims (approval Draft). A row naming another approver is
  moved with `db_set` (a save would rerun balance, overlap and backdated
  checks), reshared with `submit=1` through `_reconcile_share`, and the new
  approver gets one Notification Log. With nobody to move to, nothing moves: HRMS refuses to decide a leave
  with no approver while "Leave Approver mandatory" is on, so the request keeps
  its approver and HR can still decide it. HR-stage leave never moves.
- **Cleanup and drift.** `events.approver_drift` lists Active employees whose
  stored approvers or pending requests disagree with Reports to, plus anyone
  with no usable manager. The Portal Admin's Settings > Approvers previews it
  in two groups ("Will change", "Needs HR attention") and applies
  `rederive_approvers` per person, scope-checked and committed per row
  (`get_approver_cleanup` / `apply_approver_cleanup`).
  `preflight.check_approvers_follow_reports_to` FAILs on drift and WARNs on
  people with no usable manager and on approvers missing their role.

### The fourth kind: routed requests

`HR Request` represents tickets needing conversation, not approval decisions.
Plan 2026-10-16-001 established **one home per kind of work**: decisions live
exclusively in Approvals, and requests live exclusively in Requests → Team inbox.
`get_my_approvals` stops serving request rows entirely (`?kind=request` returns
an empty list, `counts.categories` is empty, and the IT lane is removed).

Requests have a **routed role**, stamped onto the record at insert from
`HelixHR Request Category.route_to_role` and never re-resolved (re-pointing a
category changes where the *next* request goes, never a request already filed).
A worker holding that role picks the request up (`picked_up_by`, recorded, so a
second worker is told it is already taken), then moves it through `Need info` /
`Done` / `Reject` like any workflow kind -- `HR Request Handling`'s own
transitions are the rule.

Key architecture for routed requests:

- **Worked only from /requests (Team inbox) (Plan 2026-10-16-001 KTD1).**
  Handlers work requests from Requests → Team inbox (`/requests?tab=work`).
  The default Open view lists active requests in three groups: New, In progress,
  and Waiting on employee. Mine lists requests the caller picked up (including
  waiting ones). The tab badge count reflects requests needing team action
  (New + In progress), matching Home. All handler links (mail, digest, bell)
  point to `/requests/:name?tab=work`. Permanent redirects route old links
  `/approvals/request/:name` and `/approvals?kind=request|category=` to the
  Team inbox.
- **The resolver (Plan 2026-10-16-001 KTD8).** `helixhr.api.get_request_view(name)`
  returns `employee`, `handler` or `none` for a request name: ownership first, then
  the two rules that already exist -- `hr_request.has_permission` (read scope:
  company for a routed holder, `resolve_admin_scope` for HR) and
  `_assert_may_act_on` (stored route, not own request). `Notifications.vue`
  calls this resolver when opening a notification so handlers land on the Team
  inbox detail and employees land on My requests, preventing "That request isn't yours"
  refusals.
- **Handlers can close waiting requests (Plan 2026-10-16-001 U2, KTD3).**
  Two new workflow transitions per routed role allow handlers to close a request
  waiting on the employee: Waiting on Employee → Done (Mark done) and Waiting on
  Employee → Rejected (Decline with reason). This prevents requests from being
  stuck indefinitely if the employee never replies.
- **Thread kinds and comment markers (Plan 2026-10-16-001 KTD5).**
  Thread entries tell notes, questions, declines, and milestones apart.
  `_decide_one` prefixes comments with `Question:` for Need info and `Declined:`
  for Reject/Decline. `strip_request_comment_marker` reads and strips it in
  `_request_thread` (the only reader of request comments); mail and bells are
  built from the typed text, never from a stored comment. Typed notes and
  replies pass through `escape_request_comment`, so a note that starts with
  "Question:" stays a note. Old comments without markers render as notes. Milestones (Sent, Assigned to {name}, Closed) appear in-line in the thread.
- **Numbering is per category (plan 2026-10-04-002).** Each category carries
  an `ID prefix` (`HelixHR Request Category.name_prefix`, validated as 2-10
  uppercase letters/digits/hyphens, no trailing hyphen), and `HR Request`'s
  `before_insert` builds the naming series from it — so an IT / Asset request
  is `IT-REQ-2026-00001` while the others keep the `HR-REQ` counter they have
  always shared.
- **Surfaces name the picker and the team.** The employee's projections
  (`get_my_request`, `get_my_requests`) resolve `picked_up_by` server-side
  into `picked_up_by_name` (the user's full name; `None` for a request nobody
  picked up, the Administrator account, or a disabled user) and derive
  `handled_by_team` from the category's route (`HR` / `IT`) — the raw user id
  never crosses the boundary.
- **The employee's `Reply` is not a workflow transition.** Role `Employee`
  has no `write` on `HR Request` at all. `reply_to_my_request` checks ownership
  and stored status, then moves the state with `db_set` to `In Progress` when
  replying to a waiting request.
- **A worker can be `IT Team`, not only HR.** `IT Team` is a portal-only role
  (`desk_access: 0`) that works only the categories routed to it. HR Managers
  see HR requests only; IT requests belong to IT Team (R4). IT Team users with no
  decision-making responsibilities do not see the Approvals nav item (`can_approve`
  is false, `can_work_requests` is true).

### Approvals: decisions only, two tabs (Plan 2026-10-16-001 R16)

Approvals holds yes/no decisions only, organized into two tabs:
1. **Timesheets:** timesheets and timesheet changes.
2. **Leave & attendance:** leave and attendance decisions.
HR Managers also see **All pending** (non-timesheet decisions grouped by approver).
Tab labels carry counts, and the default tab is the first one with something waiting.
Decision action buttons use a single unified component (`DecisionActions.vue`, KTD9)
with a fixed order across both mobile and desktop: Primary -> Return -> Final no -> Hand-over.

### One queue, tagged

An HR Manager gets **one** oldest-first list, not a second backlog:
everything in the HR stage across the three kinds, plus anything waiting for
them as a line manager of their own reports. HR rows carry `for_hr`, the sender
and their note; the screen draws an "HR" chip and "Sent by … · '…'".

That scoping is deliberate and it is the non-obvious half. HR Manager has
native read on every Timesheet and Attendance Request in the company, so the
permission-scoped collectors would answer with the whole company's backlog;
`_line_manager_filter` narrows an HR caller's line-manager half by `reports_to`
explicitly. Leave needs no equivalent — HRMS already scopes it by
`leave_approver` — and `_leave_names_in_hr_stage` is what drops stage-HR rows
out of the manager's half.

The mirror image of that is a trap worth knowing: **an HR Manager must not have
a User Permission on their own Employee record.** It beats HR Manager's own read
inside `get_transitions`, which throws per row, and the Approvals page then
shows HR nothing but their own records — an empty queue rather than a permission
error. `preflight.check_hr_manager_self_scope` WARNs about exactly that, and
`check_employee_user_permissions` exempts HR Manager logins through the shared
`_hr_manager_users()` helper so the two checks can never disagree.

Every signed-in user **lands in the portal** (P4-KTD8 moved HR Manager there;
since 2026-09-29 HR User, System Manager and Administrator too -- `utils.DESK_ROLES`
is gone), and Desk roles reach Desk from Open Desk. A `default_workspace` pinned on the User still wins over
the hook, by Frappe's own precedence — `preflight.check_portal_landing` FAILs
and names those users. `IT Team` never reaches Desk at all: `desk_access: 0`
is stated verbatim on the fixture rather than defaulted, because `Role.on_update`
promotes any `desk_access: 1` holder to System User the moment the role is
saved, which is both a Desk door and a billable seat this role must not open.


## Recall, cancelled weeks and change requests (plan 2026-10-04-003)

The timesheet workflow gained two moves and one state, appended — never
reordered, because `Workflow.on_update` backfills a null `workflow_state` by
*state order* and preflight's `check_timesheet_workflow_state_order` holds
that line.

- **Recall** (`Pending Approval → Draft`, role Employee) is the employee's
  own move. The condition asks whether the week's Employee points at the
  session user; `allow_self_approval: 1` is needed only because Frappe's own
  check keys on `doc.owner` (KTD1). The portal wraps it in
  `recall_my_week` — employee-row lock, stored-state guard, the
  `expected_modified` token — and clears the manager's arrival bell on the
  way out. A manager deciding from a stale screen is told "the employee
  recalled this week", not "already decided" (`_assert_still_open`).
- **Cancelled** is the one docstatus-2 state, reached by an HR-only **Cancel**
  transition off Approved. Because a docstatus-2 state exists and a
  transition reaches it, `can_cancel_document` answers false: Desk's raw
  Cancel button disappears and the workflow is the one route. HRMS hands
  Employee Self Service `cancel` and `amend` on Timesheet, which
  `frappe.client.cancel` would honour behind the workflow's back —
  `apply_permission_deltas` removes both. A cancelled week reads
  **"Cancelled"** in the decided-list receipts, including weeks cancelled in
  Desk before the state existed (those keep `workflow_state = "Approved"` at
  docstatus 2; the receipt keys on docstatus).
- **Change requests** are their own DocType, `HelixHR Timesheet Change`
  (KTD3) — an approved week is docstatus 1 and immutable, so state on it
  would need allow-on-submit fields and could not keep the history of
  several requests. It carries no Employee DocPerm at all: every read and
  write is a projection that authorizes first, the app's "projections, not
  permissions" shape. Raise requires a comment of at least ten characters;
  at most one open request exists per week; the approver is the *stamped*
  `approver_user`, kept current by `employee_on_update` when `reports_to`
  changes, and an employee who has left auto-withdraws their open request
  (KTD10). With no manager the request routes to HR, scoped by
  `resolve_admin_scope` like every other administrative read.
- **Accept** (KTD4) runs inside one `as_administrator()` transaction after
  the HelixHR gate: lock the change row and the week, re-check the locks
  (KTD5: a submitted Sales Invoice carrying the week, the week's own
  `salary_slip`, or a submitted Salary Slip over its dates — the employee
  sees the reason *before* writing a comment), set the Cancelled state and
  cancel, then amend a Draft copy **owned by the employee** with the old
  decision reason cleared. An amend run as the manager would hand them a
  week they could never resend — the self-approval check keys on `owner`.
  Decline requires a reason and leaves the week Approved.
- **The queue is lanes, not a page** (KTD8, R19): timesheet and leave
  collectors read 150 deep, the 25-row page is gone for them, a 200 hard
  cap stands behind everything, and `get_my_approvals` returns `people` —
  one group per employee, oldest waiting first. Every pending timesheet and
  leave row ships `flags` and `needs_look` computed on the server (KTD7):
  the display and `approve_clean_items`' per-item re-check cannot disagree.
  Expected hours are `HR Settings.standard_working_hours` × working days
  (holiday-list days and approved leave removed); with no standard hours the
  hours flag stays off and preflight WARNs.
- **Bulk approval exists, guarded** (KTD6) — it reverses the documented
  no-bulk decision from P2-U7. `approve_clean_items` takes up to 60
  Timesheet/Leave items, re-authorizes each through the same `_decide_one`
  path as a single decision, re-checks each concurrency token, **recomputes
  the flags per item**, and refuses anything flagged. Each item commits on
  its own, so one refusal never undoes an approval (R18).

## Punch derivation, and why the portal method is the only create route

`punch_my_checkin(latitude, longitude, expected_log_type)` takes **no
timestamp and no employee**, which is the entire reason it exists rather than
HRMS's `add_log_based_on_employee_field` (that one trusts a caller-supplied
employee *and* a caller-supplied time). In order:

1. rate limit, then the employee from the session;
2. `expected_log_type` must be `IN` or `OUT`;
3. coordinates cast to float, both finite, latitude within 90, longitude within
   180, and not both zero;
4. HR Settings' mobile check-in flag, or the punch is refused as not set up;
5. `_lock_employee` — the same `SELECT … FOR UPDATE` on the Employee row that
   `submit_my_week` takes, so two taps that arrive together cannot both read
   "no punch yet";
6. server time, and the shift window HRMS resolves for that instant
   (`get_actual_start_end_datetime_of_shift`, grace periods included, default
   shift considered). No window, no punch;
7. the last punch **inside that window** — not inside a calendar day. A night
   shift spans two dates and a traveller's local day is a third answer again,
   and whatever HRMS would attach this punch to is what decides which punches
   are "the shift so far";
8. under 60 seconds since that punch, the existing row is **returned** rather
   than refused, which is what makes a retry after a timeout safe;
9. the type is derived (`IN` after nothing or after an `OUT`, otherwise `OUT`)
   and compared with `expected_log_type`, which is a staleness token and never
   an instruction: a strip left open on a phone since this morning is refused
   with "reload", not obeyed;
10. insert with server time and `device_id = "HelixHR Portal"`.

That insert passes `ignore_permissions=True`, and it has to: role Employee lost
`create`, `write` and `delete` on Employee Checkin in
`patches/v1_0/apply_permission_deltas.py` (P3-KTD13). With its shipped rights
an employee could insert a backdated punch with any coordinates, and edit or
delete punches until the nightly job linked them. `read` stays, so the day
sheet still lists them. **The method is the create rule**, exactly as
`create_my_request` is for HR Request — and the rule is stricter than a DocPerm
can express, which is the argument in "Why so many thin methods" applied to a
punch. HR keeps every Desk and device path.

Coordinates never travel back to a browser: `get_my_checkins` answers with
`has_location` as a boolean. Erasure is `helixhr/tasks.py` on a daily schedule
plus an immediate scrub when an Employee's status becomes Left, both including
the `tabVersion` rows (P3-R28); the period is a site config key, and
`docs/deployment.md` owns the operator half.

## Payslips answer one uniform not-found

`get_my_payslip` and `download_my_payslip` do **not** follow the leave
pattern of "not found" for a missing name and "permission denied" for somebody
else's. A Salary Slip's name embeds the employee id, so the pair of answers
would be an existence oracle: ask for `Sal Slip/HR-EMP-00042/00003` and the
difference between the two errors tells you whether employee 42 was paid that
month. Missing, foreign, draft and cancelled all answer `"That payslip isn't
here."` as a `DoesNotExistError`. Only after ownership is established does a
Withheld slip get its own sentence, because by then the caller is provably the
owner.

`download_my_payslip` is a **GET** so a phone browser saves the file itself
rather than a fetch buffering it, renders the doctype's own default print
format, and corrects Frappe's PDF response afterwards through
`frappe.local.response_headers` (`Content-Disposition: attachment` and
`Cache-Control: no-store`; Frappe writes `inline` and no cache directive). It
also sits behind `frappe.concurrent_limit()` on top of the per-user rate
bound, because PDF rendering spawns wkhtmltopdf and is CPU-bound.

## Projections, not permissions: Team and Directory

Both read Employee-linked data the caller has no Frappe-level right to list,
and both answer with a **server projection over an explicit field allow-list**
rather than by loosening a permission:

- `get_directory` reads active Employees in the caller's *own* company with
  `name, employee_name, designation, department, reports_to, company_email`,
  resolves manager names in one extra query, and emits `email` only when
  `company_email` is non-empty. `user_id` is never selected, so a login
  identifier cannot leave the server through the directory. Search is floored
  at two characters and capped at 60, and the page is 50.
- `get_my_team_week` derives the manager's active direct reports server-side
  and reads their overlapping Leave Applications with `employee, leave_type,
  from_date, to_date, half_day, half_day_date, status, docstatus`.
  `description` is never selected — a leave reason is not a manager's to read
  (P3-R21) — and `status`/`docstatus` are collapsed into one `waiting` flag
  before they leave the server. A caller with no active reports gets a
  `PermissionError`, so the page's `has_reports` gate is not the boundary.

Both read with `ignore_permissions=True` and both are safe *because* the scope
is a server-derived filter rather than a caller-supplied one. The reason it is
done this way rather than by granting the Employee role `report` on Employee is
P2-R26: the generic Employee list stays denied to employees (User Permissions
scope it to themselves), and `test_fixtures.py`'s strict-permission matrix
asserts that `frappe.client.get_list("Employee")` still returns only the
caller. Widening the DocPerm would have opened every Employee field to every
employee to serve six of them.

## Reminders: beside HRMS, not instead of it

HRMS already emails birthdays, work anniversaries and holidays, from a subject,
header and Jinja file hardcoded in `hrms/controllers/employee_reminders.py`,
gated only by HR Settings checkboxes. There is no Email Template record behind
it, so the copy cannot be changed without editing HRMS — which the next `bench
update` overwrites, and which P4-R20 forbids outright.

So `helixhr/reminders.py` registers its **own** jobs -- on the hour and
half hour in `scheduler_events.cron` since plan 2026-10-08-001 -- and runs beside HRMS's. Frappe merges scheduler hooks
across installed apps and offers no way to remove another app's job, which is
the whole shape of this design: HelixHR cannot switch HRMS off, so it has to be
switchable itself and the contradiction has to be refused somewhere.

- **The switch is one `HelixHR Celebration Reminder` row per (event,
  company)** — birthday, work anniversary and, since plan 2026-10-04-004, the
  holiday reminder HelixHR takes over from HRMS outright (R7/R8). A company
  with no row for an event sends nothing for it: absent means disabled. The
  row's `email_template` is a Link to Email Template, `recipient_mode` is "All
  employees" ("Everyone in the company") or "Selected employees", and a
  holiday row carries its own `frequency` (Weekly on Monday for Monday..Sunday,
  Monthly on the 1st for that month — exclusive bounds, so a boundary day is
  never listed twice). `reminders.EVENTS` is the one table pairing each event
  with the HRMS checkbox that would send the stock email for the same event,
  and both the save-time refusal and the preflight line quote from it. The
  rows are edited from the Email templates page's "Celebrations & holidays"
  group — Portal Admin or System Manager, for any company (the page is
  portal configuration; HR roles are refused).
- **Two senders for one event is refused where HR creates it.**
  `events.hr_settings_validate` throws on a save that enables a row while the
  matching HRMS checkbox is still ticked; the takeover patch unticks the
  checkboxes and the Property Setters leave them Desk-read-only (KTD7/P8-KTD8),
  so the affordance for the hazard is never offered. `preflight.check_
  celebration_reminders` FAILs on the same contradiction as the backstop for
  routes that never reach `validate` — a fixture import, a raw `db_set`, a
  restored site.
- **The cross-company guard is a set subtraction, not data hygiene** (R3, KTD4).
  ERPNext only blocks a duplicate `user_id`; `company_email` and
  `personal_email` can repeat, and a stale active duplicate in another company
  puts a person on the wrong list. Before sending, one query builds the map of
  every address an active employee resolves to, and any pool address that also
  belongs to another company's active employee is dropped and logged once per
  run, naming both Employee records. `preflight.check_cross_company_mailboxes`
  WARNs on the pairs themselves (R6) so HR can set the stale duplicate to Left.
  The celebrant's own announcement excludes both of HRMS's address fallback
  orders (KTD5), and employees with no company are never celebrated or mailed,
  only counted (R4).
- **Each company on its own clock** (plan 2026-10-08-001). `Company.helixhr_time_zone`
  (blank: the system zone) decides the company's date through
  `utils.company_today` -- the one resolver the reminders, the overdue
  digest, the leaving job and the backdated
  grace rule share. A half-hour tick lands on every company's own midnight
  (whole- and half-hour zones) and retries a failed send 30 minutes later; a
  tick with nobody due is one query (`_due`) and stops before reading any
  employee, and celebrants are selected for *its* date by
  `reminders._celebrants` (HRMS's rule, with the date as a parameter).
- **The send is idempotent per (event, company, local day)**: the row's
  `last_sent_on` is claimed by one conditional UPDATE before sending
  (`_claim`), so concurrent ticks, a hand-run, a Redis restart or
  `clear-cache` never mail a company twice. Released when nothing went out (a
  broken template fixed the same morning still delivers); kept once any mail
  did, because a retry would mail those people again. Failures are logged
  once per company per day (`_log_once`), not on every tick.
- **Who hears about it is HRMS's answer** (P4-KTD12); who is celebrating
  follows HRMS's rule on the company's date (above).
  `get_all_employee_emails`,
  `get_employee_email` and `get_sender_email` are imported, never
  re-implemented, so eligibility cannot drift from HRMS's. The holiday list
  resolution is HRMS's too (`get_holiday_list_for_employee`), which since
  HRMS 16.17 reads submitted `Holiday List Assignment` rows; the holiday rows
  themselves are queried here rather than through
  `get_holidays_for_employee`, because that helper's `weekly_off = False`
  filter matches nothing under this Frappe — HRMS's own holiday senders have
  been mailing nobody for a while.
- **The Jinja context is a small documented contract** (P4-KTD13):
  `persons`, `names`, `count`, `company`, `logo_url`, `date`, `portal_url` for
  the celebration events; `employee_name`, `holidays` (date, description),
  `company`, `logo_url`, `portal_url`, `date`, `frequency` for the holiday
  one. It is what HR writes templates against, so it lives in
  `docs/deployment.md` rather than only in the code.
- **The default templates are seeded by a patch, not shipped as fixtures**
  (P4-KTD11). Fixtures re-import on every migrate and would overwrite HR's
  edits; `patches/v1_0/seed_celebration_templates.py` inserts them only if
  absent and never enables a row — switching on is HR's act. It is also called
  from `after_install`, because `bench new-site --install-app` marks every
  patch complete without running it, exactly as `apply_permission_deltas` is.

The split from P8's global one-row-per-event model is
`patches/v1_0/split_celebration_reminders_by_company.py` (R14): every existing
setting copied to every company, Selected recipients only to the companies
they belong to, the global row deleted, idempotent.

Home's "Celebrating this month" card is the cheap half of the same feature and
shares none of the machinery: `api._get_celebrations` is a projection in the
same posture as `get_directory` (P4-KTD14). `Employee.date_of_birth` and
`date_of_joining` are at permlevel 1 by property setter and unreadable to the
Employee role by design, so the read runs server-side, company-scoped, and
projects only `day`, `month`, `is_today` and — for an anniversary — `years`.
No year of birth and no age is ever on the wire, which is why `lib/dates.js`
grew `formatDayMonth`: there is no date string to format. It is a section of
`get_dashboard`, so it rides Home's one request and its per-section failure
isolation.


## Attendance and the dormant device

No check-in device exists yet. `get_my_attendance` only flags a day as missing
when it falls on or after the employee's first-ever submitted Attendance record,
is before today, is a working day on their holiday list, and is not on leave.
With no records the strip shows a single placeholder line. Nothing changes when
a device arrives; the first record starts the clock.

Phase 3 gave the portal a punch source of its own, so the strip is no longer
dormant on a site that configures a shift — but the rule above is unchanged,
and one exemption was added to it. `get_my_attendance` selects
`Attendance.attendance_request` and carries it as `by_request` per day, and the
`absent`, `half_day` and `late` exception counts skip any day that flag is set
on (P3-R19). A day HR marked by confirming an attendance request has already
been fixed; counting it as an exception would send the employee back to HR
about the day they just had corrected. A half-day Work From Home request is the
case that makes this concrete — HRMS writes a `Half Day` row for it — and a
`missing` day cannot be affected either way, because a request-marked day has
an Attendance row by definition.

## Response headers, uploads and write limits (P2-U9)

**Security headers.** Frappe version-16 sets none of its own, so
`helixhr.utils.set_security_headers` is registered as an `after_request` hook
and adds `X-Content-Type-Options: nosniff`, `Referrer-Policy`,
`Permissions-Policy` and `Content-Security-Policy: frame-ancestors 'none'` to
every response the site serves — plus `Strict-Transport-Security`, but only
when the request arrived over HTTPS, so a plain-HTTP dev bench cannot pin
`localhost` in a developer's browser. Every header is set with `setdefault`:
a reverse proxy that already sets a stricter value keeps it.

**Upload policy.** `helixhr.utils.validate_portal_upload` is the single rule:
private, at most 10MB, and one of PDF, PNG, JPEG, DOCX or XLSX — checked by
extension *and* by leading signature, with the two OOXML types opened as zip
containers so a `.docm` renamed to `.docx` (it carries `vbaProject.bin`) and a
truncated archive are both refused. It is called from
`api.attach_to_my_request`, which is the portal's only upload path, and again
from `events.file_before_insert`, which is the chokepoint every other path
goes through. The same hook function forces `Content-Disposition: attachment`
on `/private/files/...` responses for files attached to an HR Request or a
HelixHR Document Link, so an uploaded document can never render in the site's
own origin, and overwrites Frappe's one-hour private `Cache-Control` with
`private, no-store` so a shared phone holds no payslip or HR document after
sign-out.

**Portal shell policy.** On `/helixhr` HTML only, the same hook adds
`Cache-Control: no-store` (when no proxy value is present) and a nonce-based
`Content-Security-Policy-Report-Only` (`PORTAL_CSP_REPORT_ONLY`): scripts only
by nonce plus `strict-dynamic`, no `eval`, no third-party origin, `object-src`
and `base-uri` closed. `www/helixhr.py` mints one nonce per rendered page; Vite's
`html.cspNonce` stamps it as a Jinja placeholder on every script, style and
preload tag, and the inline CSRF and boot scripts. The e2e suite counts
`securitypolicyviolation` events (`cspGuard` in `tests/e2e/fixtures.ts`) and
must see zero (Chromium evaluates a Report-Only policy that names no report
endpoint; WebKit logs that it ignores one, so the WebKit run proves only that
the page loads). The policy is **Report-Only** on purpose: enforcing it waits on
a production soak and on a decision between an `allow_guest` report receiver and
an external collector. `style-src` keeps `'unsafe-inline'` and `img-src` allows
`https:` because the sandboxed `srcdoc` email previews inherit the page policy;
Desk keeps only `frame-ancestors 'none'`.

**Per-user write limits.** `helixhr.utils.RATE_LIMIT_POLICY` is one table read
by three places: `rate_limit_per_user` enforces it, `preflight.check_rate_limits`
refuses a site that has loosened it through the optional `helixhr_rate_limits`
site config, and the runbook quotes it. The buckets are keyed by session user
and site, not by IP — one office behind one address would otherwise share a
bucket.

The limiter is **off on a site with `allow_tests`**, because the limits and
the test suites are otherwise mutually exclusive: the Python suite creates far
more than ten HR Requests as one user in one run, and a second Playwright pass
inside the same minute re-trips the timesheet bound. That is safe only because
`preflight.check_test_mode` FAILs a site with `allow_tests` on and the deploy
gate exits non-zero. `TestPerUserRateLimits` forces the limiter back on with
`frappe.flags.helixhr_enforce_rate_limits` and proves the eleventh request in
an hour is refused, so the bypass is never the thing under test.

## Notifications, leave rules, overdue and corrections (plan 2026-10-02-001)

### Who may act, additions

| Who | May | Where it is enforced |
|---|---|---|
| HR Manager | decide Manager-stage leave **in the approver's place** when the approver is on approved leave today or the request is overdue (admin scope only). Row tagged "Approver on leave" / "Overdue with approver". | `get_my_approvals` adds the rows with `hr_reason`; `_leave_allowed_actions` |
| HR Manager | see the **Overdue** tab (`get_overdue_approvals`), grouped by owner | same collector as the digest, `resolve_admin_scope` |
| HR Manager | review, Reveal (logged, comment written) and apply a bank-detail correction on Done | `reveal_correction_value`, `events` correction block |
| An All-orgs `HelixHR Portal Admin`, Manage access, or System Manager (R7) | everything on the Email templates page: the shared theme, message templates (edit, preview, test-send, switch off, reset) and celebration / holiday mail | `_assert_can_edit_email_templates`; bootstrap flag `can_edit_email_templates` |

The Portal Admin holds **no DocPerm** (preflight FAILs on one), so every
endpoint behind the page checks the role and then writes with
`ignore_permissions` while the doctype's own `validate()` still runs. HR
Manager, HR User and `HelixHR Notification Manager` are refused (the
Notification Manager role still exists, portal-only, but no longer opens the
page). A Portal Admin with no Employee lands on `/email-templates`.

When HR decides for the approver, the audit line is an **Info** comment
("Decided by HR for ...") plus a Notification Log to the approver. It is Info,
not Comment, because a Comment-type line was read back as the sent-back reason
on the employee's leave row (8fe512d).

### Leave rules

- **Pending-aware balance.** A new request is refused when it plus every open
  request of the same type exceeds the balance (unless `allow_negative`).
- **Max consecutive days** is HRMS's own Leave Type field, now editable in
  `/settings → Leave types`.
- **Backdated grace** replaces HRMS's `restrict_backdated_leave_application`:
  the `HelixHR Leave Rules` Single's grace days (working days, default 1),
  edited in `/settings → Leave rules`, exempt for HR Manager and the Single's
  optional role. Insert and From-date change only, so approvers are never
  blocked. The window counts back from the employee's company date
  (`utils.employee_company_today`, plan 2026-10-08-001 U3). HRMS's flag must stay **off**; preflight FAILs otherwise. Runbook
  has the troubleshooting.

### Portal email: one sandboxed template system (reverses P4-KTD9, reads P5-KTD11)

P5-KTD11 said a template must never be evaluated as code. Phase 5 met that
with `{token}` substitution. This plan keeps the *intent* and changes the
mechanism: templates are Jinja, rendered by `utils`' own
`jinja2.sandbox.ImmutableSandboxedEnvironment` -- empty globals,
`StrictUndefined`, no loader, `from_string` only, autoescape, and a context of
plain values for the event's declared variables only. No template can read a
record or call anything. `frappe.render_template(restrict_globals=True)` is
**not** a sandbox (its safe globals still read any record), so it is never
used here. Calls, `set`/`macro`/`include`, recursive loops, `**`, large
repetition and padding filters are refused at save time, which names the
unknown variable or failing line. A render failure at send time falls back to
the default wording and logs; it never fails the write. Patch
`migrate_message_templates_to_jinja` converted old `{token}` rows.

P4-KTD9 (HR-facing email as fixture `Notification`s) is reversed: the four HR
email fixtures were deleted by patch `retire_hr_email_notifications` and
preflight FAILs if they come back. Bell (Notification Log) fixtures stay.
HRMS's `send_leave_notification` is turned off by patch, refused on HR
Settings save, and FAILed by preflight -- otherwise every leave mails twice.

Sends live in doc events (`events.py`) through one helper, so Desk and portal
actions mail the same way. Recipients come from document fields
(`Employee.user_id`, `leave_approver`, enabled HR Managers), never `owner`, and
never the acting user. No row in `HelixHR Message Template` means the default
in `utils.NOTIFICATION_EVENTS`; a row is a customisation (`is_enabled 1`) or
an Off switch (`is_enabled 0`). Locked events (`bank_change_requested`,
`bank_change_applied`) ignore Off and keep their developer-owned subject and
core sentence; the row's body is only an extra paragraph. The preview renders
server-side with sample values into a sandboxed iframe (`srcdoc`, empty
`sandbox`), never `v-html`.

#### The shared email theme (`HelixHR Email Theme`)

One Single doctype wraps **every** email -- message templates, celebration and
holiday mail -- so the admin never restyles templates one by one. Edited on
the Email templates page's Theme tab (`get_email_theme`, `preview_email_theme`,
`save_email_theme`, `upload_email_theme_logo`, `reset_email_theme`,
`send_email_theme_test`). `utils.wrap_in_theme` does the wrapping:

- **Default theme** (`use_custom_code` off): `templates/emails/helixhr_layout.html`,
  driven by `logo`, `brand_color` (`^#[0-9A-Fa-f]{6}$`, empty = white; header
  text white or `#1f2328` by WCAG luminance, `email_header_colors`) and
  `footer_text` (may use `{{ company }}`, `{{ portal_url }}`; empty keeps the
  default line).
- **Custom theme code**: the admin's full HTML wrapper, rendered in the same
  sandbox as the templates (never `frappe.render_template`). Placeholders:
  `{{ content }}` (required -- the message, already rendered),
  `{{ logo }}` (the `<img>`, or the company name when a template opts out),
  `{{ company }}`, `{{ subject }}`, `{{ portal_url }}`, `{{ brand_color }}`.
  Anything else is refused at save, as are calls, `set`, includes. Validated
  on save by rendering sample data; if it still fails at send time the
  default theme renders and `HelixHR email theme failed` is logged.
- **Logo, embedded.** Sent mail carries `<img embed="/files/...">`; Frappe's
  `email_body.replace_filename_with_cid` turns it into an inline attachment
  (`Content-ID`, `src="cid:..."`). A linked logo (`get_url(...)`) used the
  site's internal host name, which mail clients could not reach. The preview
  (browser) gets `src="/files/..."` instead (`embed_logo=False`). The logo is
  stored public (`valid_theme_logo` accepts `/files/` only) so the preview can
  load it; a self-branded celebration body's `<img src="{{ logo_url }}">` is
  rewritten to `embed=` on send too.
- **Per template**, "Include company logo" (`hide_logo`) still applies:
  `{{ logo }}` prints the company name.

Patch `migrate_email_theme` replaced the per-company controls: a single
distinct `Company.helixhr_email_header_color` became `brand_color`, the
default company's public `company_logo` became `logo` (theme values are never
overwritten), and the Custom Field was deleted. `Company.company_logo` itself
is ERPNext's and is untouched.

#### Template variable reference

Every event also gets the shared variables:

| Variable | Meaning | Sample |
|---|---|---|
| `company` | company name | `HelixHR Demo Ltd` |
| `portal_url` | link to the portal | `https://hr.example.com/helixhr` |
| `logo_url` | the theme logo, absolute (may be empty) | `https://hr.example.com/files/logo.png` |
| `recipient_first_name` | first name of the recipient | `Priya` |

| Event key | Audience | Extra variables |
|---|---|---|
| `leave_submitted` | Approver | `employee_name`, `leave_type`, `from_date`, `to_date`, `days`, `half_day`, `reason`, `balance_after`, `action_url` |
| `leave_for_hr` | HR | as `leave_submitted`, plus `manager_name` |
| `leave_approved` | Employee | `leave_type`, `from_date`, `to_date`, `days`, `approver_name`, `decision_note`, `balance_after` |
| `leave_rejected` | Employee | `leave_type`, `from_date`, `to_date`, `approver_name`, `decision_note` |
| `leave_sent_back` | Employee | `leave_type`, `from_date`, `to_date`, `approver_name`, `decision_note`, `action_url` |
| `leave_cancelled` | Employee | `leave_type`, `from_date`, `to_date`, `days`, `cancelled_by` |
| `timesheet_for_hr` | HR | `employee_name`, `week_label`, `total_hours`, `action_url` |
| `timesheet_decided` | Employee | `week_label`, `total_hours`, `state`, `approver_name`, `decision_note` |
| `attendance_for_hr` | HR | `employee_name`, `date_range`, `reason`, `action_url` |
| `attendance_decided` | Employee | `date_range`, `state`, `approver_name`, `decision_note` |
| `request_arrival` | Route role | `employee_name`, `category`, `subject`, `action_url` |
| `request_status_changed` | Employee | `category`, `subject`, `state`, `reason` |
| `request_reply` | Route role | `employee_name`, `category`, `subject`, `reply_excerpt`, `action_url` |
| `approval_overdue_digest` | Approver | `count`, `items` (list of `kind`, `title`, `employee_name`, `age_days`, `url`) |
| `hr_overdue_summary` | HR | `count`, `owners` (list of `owner_name`, `inactive`, `items`) |
| `hr_leave_today` | HR (off by default) | `company`, `day`, `count`, `people` (list of `employee_name`, `department`, `leave_type`, `half_day`, `to_date`) |
| `bank_change_requested` | Security (locked) | `field_label`, `masked_new_value`, `requested_on` |
| `bank_change_applied` | Security (locked) | `field_label`, `masked_new_value`, `applied_on`, `applied_by` |

`utils.NOTIFICATION_EVENTS` is the source of truth; the Email templates page
shows the same list with descriptions. Examples:

```jinja
{# subject, leave_submitted #}
Leave request from {{ employee_name }}: {{ leave_type }} ({{ days }} day(s))

{# body: optional values guarded with if #}
<p>Hi {{ recipient_first_name }},</p>
<p>{{ employee_name }} asked for {{ leave_type }} from {{ from_date }} to {{ to_date }}
{%- if half_day %} (half day){% endif %}.</p>
{% if reason %}<p>Reason: {{ reason }}</p>{% endif %}
<p><a href="{{ action_url }}">Review it in {{ company }}'s portal</a></p>

{# approval_overdue_digest: loop over a list #}
<ul>{% for item in items %}
  <li>{{ item.kind }}: <a href="{{ item.url }}">{{ item.title }}</a>
      ({{ item.employee_name }}, {{ item.age_days }} day(s))</li>
{% endfor %}</ul>

{# hr_overdue_summary: nested list #}
{% for owner in owners %}<p><strong>{{ owner.owner_name }}</strong>
{%- if owner.inactive %} (inactive){% endif %}</p>
<ul>{% for item in owner.items %}<li>{{ item.title }}</li>{% endfor %}</ul>{% endfor %}
```

Refused: `{{ doc.employee_name }}` (no `doc`; unknown name), `{{ frappe.db... }}`,
`{% set %}`, `{% include %}`, calls like `{{ name.upper() }}` -- use filters
such as `{{ employee_name | upper }}`. Values are escaped; HTML in a variable
prints as text.

### Overdue: one predicate, one collector

`api.is_overdue` is the one rule: a request waiting at its current stage
longer than `helixhr_approval_overdue_days` calendar days (default 2), measured
from `helixhr_pending_since` (Datetime on Leave Application, Timesheet,
Attendance Request; stamped on entry to a new pending stage, backfilled from
`modified`). The HR queue calls `is_overdue` directly; the Overdue tab and
the daily digests both read `reminders.collect_overdue`, so tab and email
counts agree. The digest runs on the half-hour cron, once per company per
company-local day (`utils.company_today`, since 2026-10-29): each company's
items are collected with `companies=[company]` and aged against its own date,
then it sends one `approval_overdue_digest` per late approver and one
`hr_overdue_summary` per HR Manager whose admin scope reaches that company. A
person covering two companies gets one of each per company, each at that
company's midnight. The rerun guard `overdue_guard_key(company, day)` is set
**after** sending (a crash mid-run retries the next tick rather than skipping
the day), kept through `clear-cache` by `persistent_cache_keys`, expiring
after 36 h. The pre-2026-10-29 site-wide key is still honoured for the deploy
day only.

`hr_leave_today` is the same shape, simpler: `reminders.send_leave_today_digests`, on the same
half-hour cron, is due per company on its first tick of a new `company_today`, and sends each HR
Manager whose scope reaches the company one email listing everyone on approved leave that day
(`docstatus` 1, status Approved, `from_date <= day <= to_date`, half-day marked when
`half_day_date` is the day). A company with nobody on leave sends nothing. Its guard
`leave_today_guard_key(company, day)` is set whether or not mail went out, is persistent, and
expires after 36 h. Unlike every other event it is **off until HR switches it on**: the event
carries `default_enabled: False`, which `render_message` and `get_notification_setup` read where
"no template row" otherwise means on.

### Profile corrections for bank details

`bank_name`, `bank_ac_no` and `iban` corrections are structured: double entry,
required proof, Password fields (`correction_proposed`, `correction_current`)
with masked copies for every screen and the queue. They can be filed **only
through `create_my_request`**: the confirm value and proof arrive as
`doc.flags`, which a Desk insert cannot set, so Desk cannot file one.
Write-once on every route. HR's Done applies the value to Employee as HR
behind a stale check and a 72 h hold after a `personal_email` change, then
purges both secrets (also purged on Rejected). The locked
`bank_change_requested` / `bank_change_applied` notices go to the employee.

**Version log: resolved (plan 2026-11-03-001 KTD13, R19, review B2).** An
Employee's change history never holds a full bank or ID value.
`events.version_before_insert` (hooked on Version, not Employee: Frappe
writes the Version after `on_update`) masks every `PROFILE_MASKED_FIELDS`
entry in `changed` for `ref_doctype == "Employee"`. It fails closed: an
error blocks the Version insert and with it the Employee save.
`personal_email` is never masked, because the 72 h hold and
`previous_personal_email` read it. Patch
`v1_0.mask_employee_identifier_history` masks rows written before the hook;
it is idempotent (a masked value masks to itself) and deletes nothing.

### Bank & IDs self-edit (plan 2026-11-03-001 U5-U9, KTD9-KTD13)

The Profile page's Bank & IDs section has one Edit mode
(`components/profile/BankIdsEditor.vue`, `lib/profileChanges.js`) and one
submit: `submit_my_profile_changes(changes, seen, operation_key, password)`
plus an optional multipart `file`. `CorrectionDialog.vue` is gone; legacy
single-field requests (`correction_field`) still display and decide as before.

- **Fields and groups.** Only `PROFILE_SELF_SERVICE_FIELDS` (the bank
  section). Routing is per group (`PROFILE_CHANGE_GROUPS`: bank, pan, pf,
  passport, insurance), so a new bank name is never paired with an old
  account number.
- **Blank or filled: identity fields only (fix plan 2026-11-04-001 KTD1-3).**
  A group is filled iff one of its identity fields has a value; identity is
  the group's fields the site has, less `PROFILE_STATE_EXCLUDED_FIELDS`
  (`salary_mode`: a payroll preference HR may pre-set, not an identifier).
  `get_my_profile` returns `groups` = `{group: {state, core, identity}}` from
  `_profile_group_facts`, the same facts the submit decides by, so the
  browser never re-derives them. It is computed under `_safe`; on failure
  `groups` is null, listed in `failed_sections`, and the editor hides Edit.
- **Contract.** `changes` is `[{field, value, confirm}]`; `confirm` must
  equal `value` for masked fields (double entry). `seen` is
  `{group: "blank" | "filled"}`, what the page showed; a mismatch refuses the
  group ("updated since you opened this"). Blank values (clearing),
  over-long values, bad dates and unlisted Select/Link options are refused
  per field. A refusal writes nothing and returns
  `{status: "refused", errors: [{field, group, message}]}`; success returns
  `status` (`applied`, `requested` or `applied_and_requested`), `applied`
  (masked values only), `request`, `created`. `operation_key` makes a retry
  idempotent: the existing request is rebuilt, and a fill whose live values
  already equal the proposed ones reports as applied (review B4).
- **Filled group → HR.** The whole group's touched fields
  become one `HR Request` (Profile correction) with one `HelixHR Profile
  Change Row` per field (encrypted `current`/`proposed`, masked copies, frozen
  after insert). Proof is required. A field already in an open correction,
  or equal to the value on file, is refused. HR's Done applies every row as
  HR behind a per-row stale check (`events._apply_profile_rows`), then purges
  the secrets; Rejected purges too. A generic insert without
  `flags.helixhr_profile_changes` is refused, so Desk cannot file rows.
- **Blank group → first-time fill**, saved elevated (see the
  `ignore_permissions` exceptions above). Gates: core fields present
  (`PROFILE_FILL_CORE_FIELDS`: bank = `bank_name`, `bank_ac_no`,
  `ifsc_code`; passport = all four; only fields the site has), required only
  when an identity field is staged, so a `salary_mode`-only fill needs no
  core set; Active employee, no `personal_email`
  change in 72 h, a recipient for the notice (company, personal, or the
  personal email before the most recent change), and a **password
  re-entry** (`_check_step_up`).
- **Password-login-disabled sites skip the re-entry** (System Settings
  `disable_user_pass_login`, e.g. Microsoft sign-in only): there is no
  password to check, so the fill goes through on the self-filled mark and
  HR alert alone (decision 2026-11-04: onboarding must not stall on SSO
  sites). `get_my_profile` returns `fill_needs_password: false` and the
  editor hides the box.
- **`salary_mode` in a blank bank group** fills instantly only when it is
  empty on file. A different value on file goes to HR as its own row (proof
  required, as for a filled group) while the identity fields still fill; the
  same value reports as applied. The editor labels such a group "Part goes
  to HR". All fill gates (password unless SSO, Active, recipient) still
  apply, and a retry with the same `operation_key` gives one notice and one
  alert.
  The same-value answer is value-based idempotency (review C3): a fill
  stores no operation key, so a new key re-sending the value HR set also
  reports applied; upgrade path is storing the key with the self-filled mark.
- **After a fill:** an Info Comment "Self-filled by the employee, not
  verified by HR: <labels>" on the Employee, and for a bank fill a
  Notification Log alert to every HR Manager in scope (not the caller):
  "{name} filled in their own bank details", or "{name} set their own salary
  mode" when only `salary_mode` filled. An HR Manager filling their own
  group alerts the other in-scope HR Managers; only a sole in-scope HR
  Manager's fill alerts nobody (they can already edit these in Desk).
- **Notices (review B1, B3).** One per submit: `bank_change_requested` when
  any row went to HR, else `bank_change_applied`, each carrying a `changes`
  list (label, masked new value, "changed" / "sent to HR"). Fill notices also
  go to the previous personal email. HR's Done sends one more
  `bank_change_applied`.

### Navigation and filters

The sidebar is grouped: pinned Home/Notifications, My work, Pay & policies,
People & team, HR and Admin, pinned Profile. `lib/nav.js` holds the
destinations and the one gate predicate (`allowedNav`), shared by the rail,
the tab bar and the command palette. Since plan 2026-10-17-001 U4 the
session's own work group (HR; Admin for a Portal Admin who is not HR) sits
directly under the pinned items and starts open, every other collapsible
group starts collapsed (Pay & policies included, for those sessions only),
and a remembered state wins. State is per user and per device in
localStorage (`helixhr.nav.collapsed:<user>`, KTD13: cleared on sign-out,
other users' keys purged on bootstrap by `lib/viewerStorage.js`), and the
current route's section opens for that view only. Filter chips live in
the URL: Approvals `?kind=&category=`, Requests `?type=`, Notifications
`?unread=1`.

## `helixhr/api.py` is one module on purpose

It is about 4,600 lines after phase 3 (it was about 2,600 when this section was
written). Phase 2's plan carried a 1,500-line review threshold
(KTD4) that would have triggered a split into per-domain modules; that
threshold was reviewed once the file had actually grown and **dropped**
(decision taken 2026-09-05, after P2-U9). This is the recorded outcome, not
an outstanding to-do — nothing here is pending.

The reasoning, so it does not get re-litigated every time the file grows:

- Every whitelisted method's **dotted path is public API**. `helixhr.api.get_my_leave`
  is a string in `frontend/src/`, in `helixhr/tests/`, and potentially in any
  external caller. Moving the function renames the endpoint, so a split is not
  an internal refactor — it is an API migration that needs `helixhr/api.py` kept
  as a re-export shim (or `override_whitelisted_methods`) plus a pass over every
  `helixhr.api.<name>` string in the repo. The shim then reintroduces the single
  file the split was meant to remove.
- **Line count is a poor proxy for the risk here.** This is the app's one
  authorization boundary, and its value is that a reviewer can read every
  whitelisted entry point in one place and check that each resolves its
  employee from the session. Splitting it across eight files makes that audit
  harder, not easier.
- The file is already sectioned by domain and the sections share almost
  nothing but `get_current_employee`, `_as_date` and the rate limiter, so the
  navigability a split would buy is largely there already.

If it is ever split, the seams are the existing domain sections: dashboard,
leave, attendance (check-in and attendance requests included), payslips,
holidays, timesheet, approvals, requests, documents, directory, team, session.
Split
it because a concrete test seam cannot stay isolated — the other half of
KTD4 — not because of a line count.

## Frontend structure

- `App.vue` mounts `AppShell` for every route except the three state routes
  (`meta.shell: false`). The shell is a desktop sidebar at 1024px and up, and
  an app bar plus a five-item bottom tab bar below that, with a "More" dialog
  for the rest. The destinations and their gates live in `lib/nav.js`
  (`NAV`, `allowedNav`, `tabBar`), shared by the rail, the tab bar and the
  command palette. Approvals appears when the bootstrap says `can_approve`
  (reports, HR, or a decision waiting -- request rows no longer count, plan
  2026-10-16-001 KTD1) or `can_oversee_timesheets`;
  Settings appears on `can_configure` (HR sections) or `can_admin_portal`
  (Report access + People & access); Organisation only on
  `can_see_organisation` (HR Manager, Org viewer or System Manager, scoped to
  their assignment orgs, read-only). Every nav gate is a bootstrap boolean, never a role list --
  the frontend carries no role names of its own, and the server enforces the
  read or write independently of what the nav happens to show.
- `lib/session.js` owns the portal bootstrap (`ensureBootstrap`, at most once
  per hard load; `retryBootstrap` only on an explicit user retry), the
  `idle`/`loading`/`ready`/`not-linked`/`desk-only`/`unavailable` status the router and
  `NotLinked.vue` branch on, and `signOut` (an explicit POST to `logout`, then
  a hard redirect to `/login`).
- `lib/dates.js` is the local-calendar module — see "Portal bootstrap, and
  whose calendar it is" above. Nothing else in the frontend may parse a Frappe
  date or compute a week boundary.
- `lib/unread.js` is a module-scope resource for the notification badge. It
  makes no first fetch at all -- the bootstrap already carries the count -- and
  the 60s poll it does own exists only while the document is visible: hiding
  the tab clears the interval, and the hidden -> visible transition costs
  exactly one catch-up read however many of `visibilitychange` and `focus`
  the platform delivers.
- Stale answers. frappe-ui keeps whichever response landed last and cannot
  abort one, so pages never render `resource.data` for a period they can
  change. Week, month and year pages (Timesheet, Team, Attendance, Holidays)
  keep a page-local `accepted` ref set only when the payload's echoed period
  (`week_start`, `from_date`, `year`) is the one on screen; bindings,
  `expected_modified` and the Save/Submit gate read `accepted`. Lists that
  refetch on every search or chip (Directory, People, Roster) send one fetch
  at a time through `lib/serialReload.js`, which re-runs once with the latest
  params, as Approvals' `reloadQueue` does. `lib/useToday.js` is Home's
  `today` ref: it is re-read when the page becomes visible, so an installed
  app resumed the next morning shows the new day.
- Three small pure modules joined the `lib/` layer in phase 3, each with its
  own vitest file: `lib/statusBadge.js` holds the status word table
  `StatusBadge.vue` renders (a `<script setup>` component cannot export, so the
  mapping had to move out to be testable at all); `lib/money.js` formats one
  amount in one currency and returns an empty string rather than an unlabelled
  number, because nothing in the portal may sum money across currencies; and
  `lib/geolocation.js` is the only caller of the Geolocation API — one
  high-accuracy 10s attempt, one low-accuracy 5s retry, never on page load,
  with `insecure` and `unsupported` short-circuited before the API is touched
  so the sheet never gives browser-setting advice for a problem no setting
  fixes.
- `lib/dialogA11y.js` names frappe-ui's unlabelled dialog close button, once
  for the whole app, and `lib/featherIcons.js` is the stub the Feather icon
  set is aliased to. Both are there because the alternative was editing
  `node_modules`; both have a guard next to them that fails if the assumption
  they rest on stops being true.
- Plan 2026-10-17-001 added four small eager modules, each with a vitest
  file: `lib/approvalsCount.js` (the approvals badge, mirroring
  `lib/unread.js` but never polled -- see the bootstrap section),
  `lib/notify.js` (the toast queue; `Toaster.vue` renders it from a lazy
  chunk), `lib/viewerStorage.js` (the one list of per-user `localStorage`
  prefixes -- `helixhr.nav.collapsed:`, `helixhr.palette.recent:`,
  `helixhr.reports.recent:`, `helixhr.approvals.shortcuts:` -- cleared on
  sign-out and purged of other users' keys on bootstrap, KTD13), and
  `lib/nav.js`. `components/ui/` holds the copied shadcn-vue Command,
  reachable only through async components; the rules are in
  `design-system.md`.
- `index.css` is the design token layer. frappe-ui hard-codes `blue` as its
  primary palette, so `tailwind.config.cjs` retunes the `blue` scale to the
  brand green; read `blue` as "brand" throughout. The accent yellow may only
  appear on the deep green field (it is 1.2:1 on paper).
- Every page is one file in `src/pages/`; shared pieces live in
  `src/components/`. Copy is written in the file it appears in, not in a
  translation layer, because the vocabulary rule is a product decision, not a
  locale.
- **Browser floor: iOS 16.4 / Safari 16.4** (Chrome and Edge 111, Firefox 114).
  `vite.config.js` sets no `build.target`, so Vite 8's `baseline-widely-available`
  default applies; resolved, that is `chrome111, edge111, firefox114, safari16.4,
  ios16.4`, for JS and CSS alike (check with `resolveConfig` after a Vite bump,
  the list moves on each major). Vite lowers syntax only and polyfills no
  runtime API, so an API newer than the floor ships as written and throws on an
  older phone. `toSorted`, `findLast` and `.at()` are inside the floor and are
  used. `Promise.withResolvers`, `Object.groupBy`, `Map.groupBy` and
  `Array.fromAsync` need Safari 17.4 and are not used; `lib/browserFloor.test.js`
  fails when `src/` mentions one. Raising the floor means changing that list
  and this paragraph together.

## Fixtures

`hooks.py` lists them with filters scoped to this app's own records so
`bench export-fixtures` never captures another app's rows. Permission rows are
deliberately **not** among them — see "Permission deltas are a patch, not a
fixture" above. Fixtures are installed by `bench migrate`;
`preflight.check_fixtures` confirms every one the app cannot work without --
three Workflows (`HR Request Handling` since phase 5), their states and
action masters, and the request/leave/timesheet/attendance HR-facing
Notifications. `preflight.check_retired_request_notifications` is the
mirror image: the two request Notifications phase 5 retired
(`HelixHR New Request For HR`, `HelixHR Request Status Changed`) must never
come back enabled, on a site that had already installed them before the
routing release.

## Tests

- **Python** (`helixhr/tests/`, `bench run-tests --app helixhr`): one file per
  API area, all `IntegrationTestCase`. Fixture users come from `tests/utils.py`.
  Cleanup must be scoped to the fixture employees; a site-wide delete once
  emptied a dev database. Method rollback between tests is not reliable here;
  never assert against an assumed-empty baseline.
- **Vitest** (`frontend/src/**/*.test.js`): pure functions in `src/lib/`, plus
  static guards that read source and config rather than render anything --
  `tokenGuard.test.js` (colour classes that generate no CSS, signal yellow off
  the field), `uiComponents.test.js` (the copied shadcn-vue rules and the
  eager-graph boundary), `frappeUiComponents.test.js` and `icons.test.js`.
- **Playwright** (`frontend/tests/e2e/`): `setup` logs the four fixture users
  (`employee`, `manager`, `hr`, and `it` since phase 5's routed-role queue)
  in once and stores state; `employee` and `manager` reuse it on desktop
  Chromium; `employee-mobile-webkit` re-runs the critical flows on iOS's only engine
  under a coarse pointer; `baseline` exists only when `BASELINE_MODE` is set
  and runs the pinned performance protocol. `navigation.spec.ts` travels by
  clicking, not by URL, because a portal with no navigation once passed every
  URL-driven spec. `hardening.spec.ts` owns the P2-U9 gates that are cheap
  enough to run every pass: lazy route chunks, the visibility-aware poll,
  built-asset policy, no service worker, the security headers, and the two
  accessibility items.

**Load order.** `router.beforeEach` starts the matched page's lazy chunk before it
awaits the bootstrap (vue-router would otherwise load it only after every guard has
resolved), so on a cold load the chunk and the bootstrap download together; a failed
prefetch is swallowed there and reported by the router's own load. `index.html` preloads
the latin Archivo face (Vite rewrites the href to the hashed file the stylesheet names; the
latin-ext face loads on demand). Once the shell is idle, `AppShell` fetches the tab bar's page
chunks too, unless Data Saver is on. `useIsDesktop` reads `matchMedia` when the page is set
up, so a desktop first render is already the desktop layout. `main.js` does not install
frappe-ui's `resourcesPlugin`: the portal uses only `createResource`, and
`lib/frappeUiComponents.test.js` fails if an options-API `resources:` block returns.
`performance.spec.ts` (the `baseline` project) also holds the cold-Leave waterfall: the
page chunk must be requested before the bootstrap response ends.

## Extending

Adding a screen: a page in `src/pages/`, a route in `router.js`, a `NAV`
entry in `lib/nav.js` (the rail, the tab bar and the command palette all read
it, so a gate written there holds in all three), a whitelisted method in `api.py` if `frappe.client`
cannot express the read within the user's permissions, a Python test for that
method that asserts real data, and one clicked navigation in the e2e suite.

Adding a setting: an operator-owned value stays site config read in
`www/helixhr.py`'s `boot` (as `helixhr_hr_contact` is), with a line in
`preflight.py` so it is checked on every deploy -- `helixhr_approval_overdue_days`
(read in `utils.py`) is the current example. A value HR should edit without
bench access gets a Single and a Settings tab instead, validated on the
doctype: `HelixHR Leave Rules` (`/settings → Leave rules`) and
`HelixHR Email Theme` are the two.

Adding a portal email: an entry in `utils.NOTIFICATION_EVENTS` (variables with
description and sample, default subject and body), a send from the doc event
through `send_notification`, recipients from document fields. The Email
templates page and the variable reference pick it up with no frontend change.
Adding a role that may act: a portal-only fixture Role (`desk_access 0`), a
dated line in `apply_permission_deltas`, a preflight check, and a row in *Who
may act* or the table in *Portal email*. This is the rule for
a **scalar deploy-time flag** -- a threshold, a toggle, an address.

It is not the rule for something HR edits at runtime. This app's standing
position is that Desk owns HR administration and the portal does not
re-implement HRMS rules -- the routed-requests plan (phase 5) partly reverses
that, deliberately and within bounds: HR now configures request categories
and routing (`HelixHR Request Category`), the wording of the portal's own
notifications (`HelixHR Message Template` -- owned by the
`HelixHR Portal Admin` role (or System Manager), not HR, and rendered as Jinja in
HelixHR's own sandbox, **never** `frappe.render_template`; see *Portal email*),
and a
**named, deliberately short** field set on three HRMS masters (Leave Type,
Holiday List, Shift Type -- `helixhr/utils.py`'s `*_EDITABLE_FIELDS`
constants, not every field the doctype has). Everything else that changes
rarely -- payroll runs, salary structures, onboarding, recruitment, company
and department masters, role assignment -- stays in Desk; this plan does not
touch it. (Adding and relieving an employee moved to the portal in plan
2026-10-22-001; see *Adding and relieving employees* below.) A new HR-editable surface of this shape gets its own `save_*`
method in `api.py` (explicit permission check, an allow-listed field set,
`doc.save()` so the underlying doctype's own `validate` still runs -- never
`db_set`), not a site config value and not a new Single.

Phase 6 widens the reversal again, in the other direction: **reading** a
person, never computing one. HR can now find an employee (`search_people`)
and open a read-only projection of them (`get_person`) -- leave balance,
attendance, requests, shift, holiday list, manager, joining date and status,
all assembled from readers the portal already has, never a second
derivation. It writes nothing, and it discloses no more than HR already
reaches in Desk through the roles it holds (`resolve_admin_scope`,
`helixhr/utils.py`, is the one place "which employees may this caller
administer" is decided; every administrative read in this plan calls it).
Plan 2026-10-04-001 reverses the rest of P6-KTD2, which kept the portal a launcher into
Frappe's report engine. The portal now runs reports and
exports them itself (CSV, Excel, PDF), inside one bound and one access model:

- **The bound (KTD1).** HelixHR shapes and exports; HRMS still computes HR
  facts. Grouping, subtotals, totals, layout and export are HelixHR's, done by
  one server-side shaper every output renders (`helixhr/reports.py`). Leave
  balances, attendance status and ledger effects are never re-derived: they
  come from HRMS's own report modules. Anything over Timesheet is a HelixHR
  query with a named column list; the money-bearing Timesheet reports
  (`Timesheet Billing Summary`, `Project Profitability`, `Project-wise Stock
  Tracking`) are on `DENY_LIST`, which preflight enforces. Payroll reports
  stay out.
- **Catalog in code, access in data (KTD4).** Each report is a `CATALOG`
  entry in `helixhr/reports.py` (key, family, filters, group-by, totals,
  scopes, PDF layout); adding one is a release. Who may run or export it is
  one `HelixHR Report Access` record per report key (track_changes on),
  edited by HR in Settings; a missing record means deny.
- **One resolver (KTD5, KTD6).** `resolve_report_access(user, report_key,
  company=None)` returns tier, scope, `can_run`, `can_export` and
  `export_scope` for one company, plus `companies` (every company the caller
  may run it for, each with its own export right) and `company_removed`;
  every report endpoint consumes it, through `api._report_access`, and
  exports use `export_scope`. Access is decided per company (plan
  2026-10-14-001): each tier applies at every org the caller's assignments
  name, an All-orgs row gives every company one at a time (plan
  2026-10-19-001). A company the caller may not use falls back to the default
  with `company` in `filters_removed`; exports refuse it. The company rides
  in the result's filters, so export fingerprints, the background job, the
  download and saved views all re-check it. Scope is
  resolved per report from only the tiers that grant run/export on that key,
  reusing `resolve_admin_scope` and `resolve_project_scope`. Report Manager
  (Reports), HR User, Org viewer and Delivery Manager rows each give a tier at
  their orgs (Delivery Manager on project-scoped entries only). Entity filters must be plain in-scope
  strings: operator-shaped values are refused, an out-of-scope value empties
  the result with a `filters_removed` notice, never widens it. Saved views
  always run as the viewer.
- **Elevated execution (KTD2, as amended).** Wrapped HRMS reports run their
  own module via `Report.execute_module` -- never
  `frappe.desk.query_report.run` as the portal user, and never through the
  timing wrapper that flips a report to `prepared_report`. They run inside
  `helixhr.utils.as_administrator()` (never `frappe.set_user`), and only
  after `resolve_report_access` passed, company was forced and entity
  filters were validated; the original user is always restored. No read
  DocPerm is granted to HelixHR Report Manager for this. Every wrapped report
  has a two-company isolation test.
- **Exports (KTD10).** Every export writes a `HelixHR Report Export` audit
  row (owner-only DocPerm). Small exports stream inline through a one-time,
  user-bound token; larger ones are a deduplicated job on the `long` queue
  that attaches a private File; above the background cap the request is
  refused. Files expire after 7 days, audit rows after 365.

- **Portal Admin.** `HelixHR Portal Admin` is a portal-only role (fixture,
  desk_access 0, no DocPerm at all -- preflight "Portal Admin role" FAILs on
  desk access or any report/export/write/create grant, and the Timesheet
  report guard covers it as a fixture role). Its reach is its assignment
  rows (`resolve_portal_admin_scope`, plan 2026-10-19-001): the orgs they
  name, or every org on All orgs. It reads the export log and the access
  matrix, cleans up approvers, and gives the everyday roles in its orgs
  through People & access (see "Access assignments" below). Editing the
  matrix, the email theme and the message templates is global policy and needs
  All-orgs authority (`has_all_orgs_authority`: an All-orgs Portal Admin,
  Manage access, or System Manager); a named-org Portal Admin is refused.
  `can_admin_portal` is true for a Portal Admin row in force or a System
  Manager. A Portal Admin never passes `resolve_admin_scope` or
  `resolve_report_access` on that role alone: no People, no reports, unless
  it also holds a read role. Bootstrap flag `can_admin_portal` drives the
  Settings and Reports (Export log only) nav entries.

### Cross-company read (plan 2026-10-14-001, reshaped by 2026-10-19-001)

Every administrative read was scoped to one company: the caller's Active
Employee's. Plan 2026-10-14-001 added a per-user company access grant
(`HelixHR Company Access`) so a portal user could read other companies. Plan
2026-10-19-001 replaced the grant with **Org viewer** and **Reports**
assignments; the grant doctype is no longer read by any resolver and
survives only as migration input and as the switch the save turns off for a
removed migrated row (see "Access assignments"). What stayed from the grant
design:

- **A second resolver, never a wider first one.** `resolve_read_scope` and
  `resolve_project_read_scope` widen `resolve_admin_scope` /
  `resolve_project_scope` for read sites only, now by the caller's Org viewer
  rows, returning a `companies` kind when more than one company applies. The
  original two resolvers still answer every REST permission hook and every
  write, approve and roster gate, so an Org viewer reaches no `/api/resource`
  document and no write. Reads return `can_edit` (person, project) and
  `can_create` (projects) from the write resolvers. Roster's "Everyone" mode
  has its own bootstrap flag, `can_roster_everyone`.
- **Reads run server-side.** Holders keep their self User Permission under
  strict mode. That is still the boundary for every permission-aware read, so
  reads behind the read resolver use `frappe.get_all` (which ignores
  permissions). The person view's leave balances run inside
  `as_administrator()`, because HRMS's `get_leave_details` checks the session
  user.
- **Export follows the row.** A Reports or Org viewer row's `allow_export`
  decides export for its orgs, not the HelixHR Report Access matrix.
  Removing the row, or a login or Employee change that ends reach, expires
  the holder's Ready export files they can no longer request.

Desk access to HRMS reports is unchanged and still governed by Frappe's own
Report roles and DocPerms, not by this matrix: granting a report here gives
no Desk access, and a Desk role gives no portal report. A System User still
gets a secondary "Open in Frappe" link (`get_report_link`).

Plan 2026-09-30-001 (U7, U8) widens it once more, for **shifts**, and
reverses KTD4 of `docs/plans/2026-09-20-002-fix-portal-session-and-hr-controls-plan.md`
("Shift" means `Employee.default_shift`; dated Shift Assignments stay in Desk).
That plan's own Open Question anticipated this: "move this person to nights
from Monday" is a dated change, and `default_shift` cannot express it. The
roster keeps the same rules as every other HR surface here:

- **HelixHR's own methods over HRMS doctypes, never `hrms.api.roster`.** Its
  dotted paths are HRMS-internal and its writes assume stock HR DocPerms.
- **Scope is the server's.** `get_roster_week` returns the caller's own row
  (`mine`), the caller plus active direct reports (`team`, Team's rule), or
  every Active employee in `resolve_admin_scope` (`hr`). A mode the caller
  does not hold is a `PermissionError`, never a silent downgrade; the page
  offers only the modes the bootstrap flags say it holds (`hasReports`,
  `canRosterEveryone`), and `can_edit` is true only in `hr` mode with Shift
  Assignment `create`.
- **Writes run the doc lifecycle.** `assign_shift` inserts and submits
  through HRMS's controller, so its overlap and same-day validation run;
  `end_shift_assignment` sets `end_date` (`allow_on_submit`) and `save()`s;
  `change_shift_assignment` ends the current one the day before and assigns
  the new one in one savepoint (KTD9 -- `shift_type` is not
  `allow_on_submit`); `cancel_shift_assignment` calls `cancel()`, which HRMS
  refuses once check-ins or attendance exist. Each write checks
  `employee_in_admin_scope` and the caller's own DocPerm, has a
  `RATE_LIMIT_POLICY` entry, and returns one plain sentence on refusal. No
  `ignore_permissions` on a write, and nothing reaches `frappe.client`.
- Recurring schedules (Shift Schedule Assignment), swaps and employee
  shift requests stay out; Desk still owns them.

### Adding and relieving employees (plan 2026-10-22-001)

Reverses `docs/plans/2026-09-15-001-feat-portal-for-every-role-plan.md`'s
"creating and terminating employees" stay in Desk, for HR Manager only, the
way 2026-09-20-002 KTD3 reversed the read-only person page. Elevated access
does not move: it stays in People & access.

- **Add.** `create_employee` (gate `_can_add_people`: an admin scope *and*
  Frappe's own Employee `create`, which the insert runs under) takes only
  `_NEW_PERSON_FIELDS`, checks company and manager against the scope,
  refuses a likely duplicate (same name, date of birth and company, Active),
  and inserts with the caller's permissions, so ERPNext and HelixHR
  validation runs unchanged. `get_new_person_options` feeds the form;
  bootstrap flag `can_add_people` shows the button.
- **Login.** `create_employee_login` (bypass 7 above), alone or from
  `create_employee` in its own savepoint, so a refused login never takes
  the new employee with it. Refused: Left, no company email, an email held
  by any User or another Employee's `company_email` / `user_id` (the holder
  is named only when they are an Employee in the caller's admin scope, else
  "someone else"). Rehire and
  linking an existing or privileged account stay in Desk.
- **Welcome.** `NOTIFICATION_EVENTS["employee_welcome"]`, sent through
  `send_notification` to the company email, never raising. Held while
  `utils.microsoft_sign_in_enabled()` is false (no enabled Office 365
  Social Login Key): the login has no password. `held_welcome_employees`
  reads it back from the Info-comment marks (`LOGIN_CREATED_MARK`,
  `WELCOME_SENT_MARK`); `send_employee_welcome` resends.
- **Relieve.** `relieve_employee`, `cancel_leaving`, `retry_leaving`.
  `save_person` refuses `status = Left`; Relieve is the only portal path to
  it (Inactive and Suspended still save there). For someone already Left it
  refuses any status change ("Rehiring is done in Desk."); an unchanged
  Left, re-sent by the joining card, still saves. `relieve_employee` also
  refuses someone set as the new manager of another open leaving dated on
  or after theirs, naming that person: that leaving would fail on its day.
  `cancel_leaving` on someone set Left in Desk only closes the row; the
  Desk date and reason stay. `get_person.company_today` (editors only) is
  the company's own date for the relieve form. A date on or before the
  company's `company_today` applies at once; a later one writes
  `relieving_date` and `reason_for_leaving` ahead on the still-Active
  Employee (KTD3) and waits. HR cannot relieve themselves.
- **`HelixHR Leaving`.** One row per leaving: employee, company, leaving
  date, reason, new manager, status **Pending / Applied / Failed /
  Cancelled**, scheduled by, applied on, error. One open (Pending or
  Failed) row per employee, enforced in the controller; Applied and
  Cancelled are final. System Manager holds a read-only DocPerm and nothing
  else; every write is one of the four paths named in bypass 7.
- **Apply.** `tasks.apply_leaving`, shared by the endpoint, the retry and
  `tasks.apply_due_leavings` (`0,30 * * * *` cron, beside the reminders).
  Each tick applies open rows whose date has come on the company's own
  clock, so each company relieves at its own midnight. It re-resolves the
  Active direct reports *then* (KTD5), moves them to the new manager (that
  manager, if one of them, to the leaver's own manager, KTD4), then sets the
  leaver Left; ERPNext disables the login and HelixHR's Left hooks run, in
  one transaction. Per row: a savepoint, a commit outside tests, and on
  failure the row goes Failed with a plain message, the employee stays
  Active, and Error Log gets `LEAVING_LOG_TITLE` ("HelixHR leaving failed")
  once per row per company-local day. Failed rows retry every tick.
  `apply_leaving` locks the Employee, then the row (the endpoints' order),
  and re-checks the status under the lock; a row HR cancelled or applied
  after the job's snapshot is skipped, never marked Failed. A leaver
  already set Left in Desk closes the row as Cancelled with an Info note
  (`helixhr:leaving_closed`). A deadlock or lock timeout that takes the
  savepoint with it falls back to a full rollback and leaves the row for
  the next tick; anything else unexpected is logged and the job moves on.
- **Preflight.** `check_welcome_emails` WARNs on held welcomes;
  `check_leavings` FAILs on a Failed row and WARNs on a Pending row past its
  date.

### Approvals lanes and timesheet oversight (plan 2026-10-15-002)

The Approvals page has up to three tabs, each in the URL (`?view=`):

| Tab | Who | What |
|---|---|---|
| Approvals | `canApprove` or `canWorkRequests` | Every kind but timesheets, in lanes |
| Timesheets | `canApprove` or `canOverseeTimesheets` | Waiting on you, Waiting on HR, All pending timesheets |
| All pending | HR Manager (`canConfigure`) | Non-timesheet kinds by approver, Overdue-only toggle |

One visible tab hides the bar; a tab the caller lacks falls back to their
first. `?view=overdue` is an alias for All pending with Overdue only on.

- **Lane tags.** `_approval_summaries` tags every row `lane`: `team` from the
  line-manager collectors, `hr` from the HR collectors, and any routed request
  by its `routed_to_role` (`IT Team` → `it`, else `hr`) whichever half read it,
  so HR keeps its read-only view of IT rows in the IT lane. `counts.lanes`
  rides beside `counts.kinds`; Home's count is the same rows, unchanged.
  `frontend/src/lib/approvalLanes.js` only groups (`laneSections`,
  `laneSubsections`, `groupByPerson`).
- **Decided by me.** 14 days, 25 rows, timesheets excluded; a collapsed
  disclosure after My team (first when My team is empty). HR still sees only
  its own decisions (`modified_by`).
- **One collector.** `reminders.collect_overdue(today, cutoff, companies,
  kinds, resolve_owners, stats)`. The digest calls it once per company
  (overdue only, that company's date, owners resolved). `cutoff=ALL_PENDING` reads every
  pending item, including rows with no `helixhr_pending_since` (age `None`,
  shown "Since unknown"). `companies` filters by the employee's company in
  SQL, before the 500-per-doctype bound; `stats["capped"]` reports the bound.
  `get_pending_by_approver` and the `get_overdue_approvals` wrapper both read
  through it.
- **Approver resolver.** `reminders.resolve_approvers(items)` turns each raw
  approver (a user, the employee's `reports_to`, or a role) into
  `approver_user / approver_employee / approver_name / approver_role / reason`
  with one Employee read (a self-join on `reports_to`) and one User read per
  call. Reason precedence: `no_approver`, `inactive` (still returns the user,
  so HR sees whose queue it is), `no_login`, `unmailable`, else `none`.
  Groups key on user, then Employee, then role, then one no-approver bucket.
- **Oversight scope** (`api._oversight_scope`, also the bootstrap's
  `can_oversee_timesheets`). HR Manager: `resolve_admin_scope` -- the orgs
  their HR Manager assignments name, or every org on All orgs; an HR Manager
  who fails the person gate (R4) is refused, never widened. HR User: the orgs
  their HR User assignments name, timesheets only. Org viewer and Reports rows
  never widen it.
  Reads are `frappe.get_all` with explicit fields, so strict User Permissions
  do not empty them.
- **HR User detail.** `get_approval_detail` checks, from the row's columns
  before loading the document, that the timesheet is pending and in the HR
  User's orgs; it then returns the evidence with `actions: []` and
  `read_only: true` unless the HR User is that timesheet's own approver.
  Every other kind or company falls through to `_assert_may_act_on`'s
  not-found refusal; `act_on_approval` is untouched.
- **Reminders.** `send_timesheet_reminder(approver_user)` rebuilds the
  approver's pending timesheets in the caller's scope and refuses when there
  are none (not found) or the approver's reason is not `none`. Per company it
  claims `helixhr-timesheet-reminder|<company>|<approver>` with Redis `SET NX`
  for 24h (kept through `clear-cache` by `persistent_cache_keys`), sends one
  `timesheet_approval_reminder` mail through `send_notification` (editable in
  Email templates), inserts one Notification Log bell pointing at the oldest
  timesheet, and writes an Info comment on each listed timesheet (failures go
  to the Error Log). When `send_notification` queues nothing (event switched
  off, or the mail failed) the claim is released. A Redis loss allows at most
  one early reminder; the per-caller `RATE_LIMIT_POLICY` entry (20/hour)
  bounds that. The digest's guard and this one never touch each other.

### Request conversation (plan 2026-10-15-003)

Both the employee and the handling team can comment on a request while it is
Open, In Progress or Waiting on Employee. Comments are Frappe Comments,
projected by `_request_thread` and rendered everywhere by
`frontend/src/components/requests/RequestThread.vue`.

- **Employee comments.** `reply_to_my_request` is widened (KTD1) to the three
  open states. Only a comment while Waiting on Employee moves the status to
  In Progress, and only that case needs `expected_modified`. Payloads carry
  `can_comment` and `closed` (`can_reply` is gone).
- **Handler comments.** `comment_on_request` (KTD2) runs
  `_assert_may_act_on`, then `_handler_comment_refusal`: the caller holds the
  stored `routed_to_role` (Administrator exempt); a non-HR handler needs an
  Active Employee in the employee's company (no Employee means refused); the
  request is open. It writes a Comment and never changes status. Rate limit
  key `comment_on_request`. `_request_decision_detail` returns `can_comment`
  from the same function, so Approvals and Requests "To work on" show the box
  only when the server would accept it.
- **Author names.** `_request_thread` resolves every author with one batched
  User read. Administrator and system entries show "HR team" or "IT team" by
  routed role (R5).
- **Need info from Open.** Two fixture transitions (KTD3), one per routed
  role; the workflow's `modified` was bumped so `migrate` re-imports it.
  `hr_request.before_save` treats Waiting on Employee as a pick-up when
  nobody picked the request up yet (KTD4), so the asker is the picker.
- **Bank-number guard.** `utils.has_bank_number` (KTD7), applied only when
  `correction_field` is set: comments, replies, and Need info / Reject
  reasons in `_decide_one`. NFKC-normalised; date tokens (YYYY-MM-DD,
  DD/MM/YYYY and friends) are skipped; 8+ digits joined only by single
  spaces, dots, hyphens or slashes are refused unless a letter touches the
  run (a reference code); an IBAN, compact or grouped, is refused. Each side
  gets its own sentence.
- **Notifications.** `_notify_request_comment` sends one mail
  (`request_comment`, or `request_reply` when the status moves) and one
  Notification Log per recipient, never to the author. A handler comment
  goes to the employee with the `HR_REPLY_SUBJECT_PREFIX` bell, so Home's
  Needs-you and `mark_my_request_read` pick it up. An employee comment goes
  to the picker when set, otherwise to `utils.company_role_holders`: enabled
  holders of the routed role with an Active Employee in the employee's
  company, plus unscoped HR/System Managers; HR Manager is the fallback when
  nobody qualifies. Correction requests send no message text (R11). Arrival
  mail still uses `_enabled_users_with_role` (deferred).
- **Desk comments.** Comments added from Desk already appear in the
  thread. Internal notes (deferred) would be a separate marker the portal
  projection skips.

### Cross-company project reports (plan 2026-10-15-001)

A combined run widens project-scoped reports across the caller's allowed
companies, reversing the "one company per run" decision (KTD11 of plan
2026-10-14-001) for project reports only.

- **Sentinel.** The ``"__all"`` company filter value ("All my companies")
  is offered only on entries with ``"project"`` in ``scopes`` and two or
  more run-capable companies (an unscoped HR caller counts). The resolver
  builds it company by company: a company-wide tier joins ``companies``, an
  assigned-only company contributes the Delivery Manager's projects
  (``user``). The export scope is built the same way from export tiers; a
  company whose export tier is missing or narrower than its run tier blocks
  combined export and is named. Saved views and fingerprints carry the
  sentinel verbatim and re-resolve it per viewer.
- **Company column.** Combined runs add ``ts.company`` to the result set
  so each row shows its data company.
- **Logged-by pickers (R4).** Every report picker, single-company runs
  included, lists projects owned by a scope company *or* carrying submitted
  or pending hours from its staff (``reports.report_projects``). On a
  project reached only through logged hours, the task and employee pickers
  list only tasks and employees with hours from the scope companies.
  ``project_scope_filters`` / ``project_in_scope`` are untouched, so the
  Projects pages and write gates are not widened (KTD4).
- **Holidays.** A single-company run shades the run company's holidays; a
  combined run shades the project company's, labelled with it.
- **Export stored set.** Combined exports keep the home company (or the
  site default) in ``company`` and store the concrete company set in a
  child table (``HelixHR Report Export Company``). The background job, the
  download and the expiry check all ask ``utils.stored_export_scope``: every
  stored company must still be in the caller's combined set and not
  blocking, and the job runs over the stored set, never a re-resolved one
  (R7). A combined row with an empty set is refused. Single-company rows
  (empty child table) behave as before. The export log shows a combined row
  to a Portal Admin whose reach touches its stored set.
- **Export gate.** A combined export is refused when any company in the
  set lacks export rights. The reason names the blocking company.

### Access assignments (plan 2026-10-19-001)

Every elevated permission is one **assignment**: a person, a role, and the
orgs it covers (one or more named orgs, or "All orgs"). The orgs are explicit
and never follow the person's own employee company. HelixHR is the only place
assignments are set; no Desk User Permission is needed. People & access shows
**Elevated access** first, with plain warnings, then **All employees** with
search. This replaces the anchor model and the cross-company grant (see
"Reversals" below).

#### The model

- **One row per (user, role, org-or-All).** Doctype `HelixHR Access
  Assignment`: `user`, `role`, `all_orgs`, `company`, `allow_export`, `origin`
  (`manual` or `migrated`) and a hidden `scope_key` (the company, or
  `__all`) under a unique index on (user, role, `scope_key`), because MariaDB
  treats NULLs as distinct. System Manager has read-only DocPerm on it and on
  `HelixHR Access Change`; writes go through `save_person_access` and the
  migration only, with `ignore_permissions`. Preflight FAILs on any create,
  write or delete DocPerm for either.
- **No anchor, no enabled flag.** A row that exists is in force; removing it
  deletes it. Reach follows the row's orgs. The one person-level gate is
  **R4**: an enabled User, and an Active Employee when the person has any
  Employee record (a person with none is fine). A transfer cannot silently
  move access; the Elevated table shows "Own org not covered".
- **One resolver input.** `utils.role_scope(user, role)` returns a scope dict
  in the existing vocabulary (`unscoped`, `company`, `companies`, `none`).
  It reads all of a user's rows in one query, applies R4, and caches them on
  `frappe.local` for the request (`clear_role_scope_cache` after a write).
  Administrator and a System Manager who passes R4 are unscoped, never
  assigned (R5). `role_export_scope` is the part whose rows have
  `allow_export`. Every resolver keeps its name and output shape, and the
  bootstrap flags keep theirs, plus a new `can_manage_access`.
- **`Has Role` stays Frappe's switch.** HR Manager, HR User and IT Team need
  the Frappe role **and** a row, because that role drives HRMS DocPerms and
  workflow. The six **portal-only** roles (`PORTAL_ONLY_ROLES`: Portal Admin,
  Reports, Org viewer, Delivery Manager, Notification Manager, Manage access)
  need only the row, read through `portal_role_scope`, which raises on an HR
  or IT role. A Frappe role with no row gives no portal reach (R3). A save
  adds or removes the Frappe role for the roles it touches, in the same
  transaction (R8); a role it did not touch is left alone, and drift shows as
  a warning that grants nothing extra (R9). System Managers and Administrator
  never get drift warnings.
- **Leadership is a preset, not a role.** HR Manager on All orgs (R6). HR
  Manager already runs every catalog report with export, so it needs nothing
  else. It covers orgs created later.
- **Delivery Manager's broader reach stays inside the portal (KTD10).**
  `project_permissions.py` builds its REST scope from `resolve_admin_scope`
  only, so a Delivery Manager reaches no `/api/resource` Project or Task.
  Line-manager rights still follow `reports_to`, not assignments.

#### Roles

| Role | UI label | Gives | Orgs |
|---|---|---|---|
| HR Manager | HR Manager | HR reads, approvals, person edits, roster in each covered org; global HR configuration | named or All |
| HR User | HR User | Timesheet oversight and matrix reports in each covered org, read-only | named or All |
| HelixHR Portal Admin | Portal Admin | Export log, approver cleanup, People & access, everyday-role grants in each covered org | named or All |
| IT Team | IT Admin | IT requests in each covered org | named or All |
| HelixHR Delivery Manager | Delivery Manager | Every project each covered org owns, with its logged hours | named or All |
| HelixHR Report Manager | Reports | Catalog reports in each covered org, export per assignment | named or All |
| HelixHR Org Viewer | Org viewer | Read people, org chart, projects and reports in each covered org, export per assignment | named or All |
| HelixHR Notification Manager | Notification Manager | Message templates, which are global | All only |
| HelixHR Access Admin | Manage access | Change other people's access | All only |

`HelixHR Org Viewer` and `HelixHR Access Admin` are new fixture roles
(`desk_access 0`, no DocPerm). Manage access exists only on All orgs (KTD6): a
named-org version would differ from Portal Admin by one role. Export is
allowed only on Reports and Org viewer rows. System Manager and Administrator
are unscoped and not assignable.

Global portal settings -- the report matrix, the email theme and the message
and celebration templates -- need All-orgs authority (R7): an All-orgs Portal
Admin, Manage access, or a System Manager (`has_all_orgs_authority`).

Where each role is read: HR Manager and HR User in `_admin_scope`,
`_oversight_scope` and the HR/IT mail recipients (`_company_role_holders`,
one query per role and org); IT Team in the IT worker scope of `hr_request`
and in routing; Portal Admin in `resolve_portal_admin_scope` and
`can_admin_portal`; Org viewer in `resolve_read_scope` /
`resolve_project_read_scope`; Reports, HR User, Org viewer and Delivery
Manager each as a per-org tier in `resolve_report_access`; Delivery Manager in
`resolve_project_scope` (every project whose `Project.company` is in its
orgs; membership no longer widens or narrows it).

#### Who may change access

Nobody changes their own access (R11).

| Caller | May assign | In orgs |
|---|---|---|
| System Manager | Everything | Any |
| Manage access (All orgs) | Everything | Any |
| Portal Admin | Delivery Manager, IT Admin, Reports, Org viewer | Only its orgs |

`utils.assignable(caller)` returns this as `{roles, companies, all_orgs}`;
`may_assign` tests one row against it. An All-orgs Portal Admin still cannot
give All orgs (R7). HR roles are assignable only by System Manager and Manage
access (KTD12; kept after the Desk lock-down was skipped).

**Who may edit whom (R13).** `utils.may_edit_target(caller, target, rows,
held_roles)` returns None or the reason. A target is editable only when every
row they hold, and every managed role they hold in Frappe without a row, is
one the caller may assign in every org it covers. A System Manager or
Administrator target needs full authority. Otherwise the whole person is
read-only to that caller, with "You can't change this person's access: they
hold a role you can't assign."

**Reach (R24).** `people_access_reach(user)`: every company for Manage access
and System Manager, else the orgs their Portal Admin rows name. No Company
User Permission is read. An elevated person is reachable when any of their
rows names an org in the caller's reach, or their Active Employee's company
is in it; a person with only All-orgs rows and no Employee is reachable by
System Manager and Manage access holders only.

#### Warnings

`get_elevated_access` and `get_person_access` return these (R19), each a
`problem` or `info`. The banner counts people with any problem and sets the
"Needs attention" filter.

| Warning | Kind | Means |
|---|---|---|
| Employee record Left or Inactive | problem | No Active Employee; R4 gives them no reach |
| User disabled | problem | R4 gives them no reach |
| No login | problem | Shown per employee in All employees (`has_login`), not in Elevated access, where everyone is a User |
| Role set outside HelixHR | problem | A managed Frappe role held with no assignment: no portal reach |
| Role missing in Frappe | problem | A row whose Frappe role was removed; HR, HR User and IT rows then reach nothing |
| Own org not covered by their roles | problem | Their Active Employee's org is in none of their rows |
| Can manage access | info | Holds Manage access |
| Export on | info | A row has `allow_export` |

A migrated Org viewer or Reports row before its person's first save carries no
"Role missing in Frappe" warning: the migration deliberately writes those
without the Frappe role (rollback safety). After a first save, a gap is drift.
System Managers show as "System Manager · unscoped" with no drift warning.

#### The save path

`save_person_access(user, rows, token, reason=None, sync_roles=None)` is the
one write path, keyed by User. The payload is the target's full desired row
set. The server re-checks every rule (R16), in this order, writing nothing
until all pass:

1. Self-edit refused (R11).
2. The target is reachable, else the same "not authorised" refusal as a
   missing person.
3. The target is editable (R13).
4. Role Profile target refused with a plain reason (R10); Role Profiles stay
   outside the portal.
5. Stale token: a hash of the target's sorted row set (name and `modified`
   per row) plus `User.modified`, so any insert, delete or edit moves it.
6. Every added or changed row against R12 and R7. Rows the caller cannot
   assign are kept even if the payload omits them. New access for a disabled
   or Left person is refused; they can only lose rows.
7. High-risk (R15): the save adds All orgs, Manage access, export, or an HR
   Manager or HR User row. It needs a plain-text
   reason of at most 500 characters.
8. Last holder (R14): all All-orgs Manage access rows are locked (`FOR
   UPDATE`), then holders who remain and pass R4 are counted. Nobody but a
   System Manager can leave zero.

One savepoint then applies the row changes; the `Has Role` sync for touched
roles only (KTD4); the HR Manager self Employee User Permission rule (only
for a target with an Active Employee: adding HR Manager removes their
self-scoping, removing it restores it); one `HelixHR Access Change` row; and,
for a high-risk save, one in-app notification to every System Manager and
Manage access holder but the caller, with names and reason escaped. After
commit it clears the user's cache and expires Ready exports they can no
longer reach.

**Rollback safety.** Removing a migrated Org viewer or Reports row also
disables that user's legacy `HelixHR Company Access` grant, so a code
rollback cannot revive revoked access.

#### Audit

`HelixHR Access Change` is append-only, one row per save: target, caller,
reason, and the before and after row sets as JSON. It drives the person
view's history (last 20; reasons render as text), the "last change" column,
the stale-token's companions and the migration's re-run guard (a person with a
change row is never re-migrated).

#### Read endpoints

- `get_elevated_access()`: everyone in the caller's reach holding an
  assignment or a managed Frappe role, plus enabled System Managers. Problem
  rows first, then All-orgs and Manage access, then by name; `counts` drives
  the banner. Five set queries whatever the head count: assignments, Has
  Role, Employee, User, change log.
- `search_people_access(query, company, start, page_length)`: every Active
  employee in reach, with or without a login, by name, ID or email and org; a
  company outside reach is refused.
- `get_person_access(user)`: summary sentences, every row (a row outside the
  caller's authority is `editable` false, never dropped), roles held with no
  row, warnings, the lock and its reason, what the caller may assign, the
  Leadership preset, the stale token and history.

Removed with the anchor model: `save_company_access`, `set_portal_role`,
`get_portal_role_holders`, `list_people_access` and the per-person grant read.
Dotted paths are public API, so any external caller of them breaks.

#### Migration and parity

Release B ships as one branch and one deploy, behind
`access_migration.migrate()` (patch `migrate_access_assignments`,
`[post_model_sync]`). `plan_rows(state)` is the pure mapping, shared by
`dry_run`, the patch and the parity check:

| Today | Rows (all `origin=migrated`) |
|---|---|
| HR Manager / HR User with an Employee | that role at the person's company |
| HR Manager / HR User / Portal Admin, no Employee | that role, All orgs |
| Portal Admin with an Employee | its company plus its Company-only User Permission companies |
| Report Manager | Reports at the person's company, export on |
| Reports-only grant | Reports at the grant's companies, the grant's export flag |
| All-data grant | Org viewer at the grant's companies, the grant's export flag |
| Disabled grant, or a grant saved against another Employee | none |
| Delivery Manager | the person's company plus every org where they are a project member |
| IT Team | the person's company |
| Notification Manager | All orgs |
| System Manager | none; unscoped by role |

- **Keeps everyone's reach (R25).** Every widening is a structured record
  `{key, resolver_keys, text}` in the dry-run (for example a System Manager
  with an Employee becoming unscoped, an extra Portal Admin org from a Company
  User Permission, a Delivery Manager's org projects, an HR User or Portal
  Admin with no Employee). The only narrowings are `SECURITY_FIXES`:
  `person_gate` (a disabled login or an all-Left person reaches nothing),
  `global_settings` (a named-org Portal Admin loses the global matrix, theme
  and templates) and `empty_it_queue`. HR and IT mail moves are matched by
  `DECLARED_RECIPIENT_CHANGES` (`system_manager_elsewhere`,
  `unscoped_hr_not_it`).
- **Rows for inactive people are kept.** Reactivation restores reach, as it
  does today. A disabled grant produces no rows.
- **The patch** skips any user who already has rows or an Access Change row,
  writes with side effects off, expires no export, and adds `Has Role` only
  for `HelixHR Org Viewer`, which the old code ignores. Every other role is
  untouched. A re-run changes nothing.
- **Parity (R26, KTD9).** `parity_check(snapshot_path)` re-reads the legacy
  state, which the patch never changes, re-runs `plan_rows`, and compares the
  new resolvers' answers with the maintenance-mode snapshot for each key in
  `SNAPSHOT_KEYS` (admin, read, project, project_read, portal_admin,
  can_admin_portal, reports, it_scope, oversight, people_access_reach, flags),
  plus HR and IT recipients per org. A difference is "declared widening" or
  "security fix" only when the new answer follows from the plan and a note
  names that key; otherwise "undeclared". It also checks that every migrated
  person's rows equal their planned rows. Any undeclared difference blocks
  reopening the site. The report is a 0600 file under the site's private
  folder.

#### Preflight

New checks: **Manage access holders** FAILs when assignments exist but no
All-orgs Manage access holder passes R4 (WARN on a fresh site with none yet);
**Access assignment permissions** FAILs on any create/write/delete DocPerm on
the two doctypes; **Access drift** WARNs on either drift direction, ignoring
System Managers and Administrator; **Access on inactive people** WARNs on rows
for a disabled or all-Left person; **Org access coverage** WARNs on an org
with no HR Manager or IT Admin. The two new roles have no-grant role checks.
`check_company_access_grants` is retired.

#### Reversals

- **2026-10-14-001: grants are read-only; Portal Admin reach comes from
  Company User Permissions.** Reversed. A cross-org read is an Org viewer or
  Reports assignment, which Portal Admin may give within its orgs. Portal
  Admin reach is its own Portal Admin rows. A Company User Permission is
  never read, and no Desk setting is needed. `grantable_companies`,
  `active_company_grant` and `disable_company_access` are removed.
- **2026-10-15-001 KTD9: HR roles are System Manager only, and a Portal Admin
  edits targets in its home company.** Reversed in part. Manage access holders
  now give HR roles and Portal Admin too (a new role with its own authority, not
  a System Manager). A Portal Admin still never gives HR roles or Portal Admin,
  but its reach is its Portal Admin orgs, not its home company, and it edits a
  person only when it may assign every role they hold in every org it covers
  (R13). HR roles stay with System Manager and Manage access (KTD12).
- **2026-10-18-001 Releases 3, 3b and 4, and its anchor rules.** Replaced by
  this plan. Releases 1 and 2 stay (the line-manager rule and the dry-run). The
  anchor rules are gone: R6 (an assignment counts only while the Employee it
  was recorded against is still the person's Active one) and KTD14 (the
  fail-closed lifecycle: an enabled flag, disable hooks on Employee and User
  changes, a re-confirm notice). Reach follows the row's orgs, and R4 is the
  only person gate.
- **Skipped (2026-10-21).** Desk and REST lock-down (wildcard deny hooks,
  script-report company gate, Employee edit guards). Every HR person is trusted
  with both orgs, so a named-org HR role reading every org in Desk is accepted;
  org control lives in the portal. HR roles stay Manage-access-only and
  high-risk; the Desk warning was removed.

## Ease of use: search, the Home queue, the inbox and notifications (plan 2026-10-17-001)

Every server change in this round is a new read on an existing scope or an
additive key; nothing widens who may see or do anything (R5). Navigation
(`lib/nav.js`) is under "Navigation and filters" above, and the approvals
badge under "Portal bootstrap".

### Search: one read, `portal_search(q)` (U5, KTD5)

The command palette makes one server call per settled query. It never calls
the whitelisted page endpoints, because each of those spends its own page's
60/60s bucket and a palette keystroke would drain four of them.

- **One parameter.** `q`, trimmed, 2-60 characters, LIKE-escaped
  (`_request_search_pattern`); anything shorter answers empty groups without a
  query. Rate-limited as `portal_search` (60 per 60s, the same bound as
  `search_people`) in `RATE_LIMIT_POLICY`, so `preflight.check_rate_limits`
  covers it; without the entry `rate_limit_bounds` raises `KeyError`. The
  page endpoints keep their own buckets.
- **Groups are skipped, never refused.** Each runs only when the bootstrap
  flag that would draw it is true, so nothing is thrown or logged for a group
  the caller has no right to:
  - `people` -- for a caller `resolve_read_scope` admits (`can_see_people`):
    People's scope and projection. Everyone else with an Employee: the
    directory's own-company scope and projection. Neither (a Portal Admin with
    no Employee): nobody.
  - `requests` -- the caller's own, by subject; the employee is the session's.
  - `inbox` -- `_is_hr() or _holds_routed_role()` with an Employee:
    `_request_summaries_filters` with the routed roles the caller holds and
    their own requests excluded, read with `frappe.get_list` so
    `hr_request`'s permission query still scopes the company.
- **Rows are allow-listed and few.** At most 5 per group, no totals, facets
  or photos. People rows are cut to a subset of the projection they came
  from: the directory cut has no `employee_number`, `company` or `user_id`,
  and `email` only when HR published a `company_email`. Request rows are
  `name, subject, status, category` -- never `hr_note` or a `correction_*`
  field. Reports are matched in the browser from one `get_report_catalog`
  read per palette session.
- **One implementation per scope.** The groups read through private helpers
  pulled out of the page endpoints, and the endpoints were refactored onto the
  same helpers, so the colleague Directory finds and the one the palette finds
  are one set: `_directory_scope` (`get_directory`), `_people_search_scope`
  and `_people_search_projection` (`search_people`), `_own_requests_filters`
  (`_requests_summary`), and U8's `_request_summaries_filters` /
  `_request_search_pattern` (the inbox). Their existing tests stayed green
  unchanged.
- **A failing group** is named in `failed` (`get_dashboard`'s
  `failed_sections` shape) and the palette says "Couldn't search people and
  requests" beside its local matches.
- **Cost.** At most 8 queries for an HR Manager who handles requests; the
  groups run inside `shared_admin_scope()`, so People's scope and the inbox's
  permission hook resolve the admin scope once. **The people match is a LIKE
  scan, not index-backed**: `%term%` on name, employee number and work email
  cannot use an index. That is fine at the 200-staff baseline fixture set and
  is the thing to revisit if headcount grows by an order of magnitude; the
  upgrade path is a prefix match or a full-text index on Employee, not a
  cache.

### Home's queue: one row per record, Decided, one owed rule (U6, KTD10-KTD12)

`_get_needs_you` returns three lists, each with its "and N more" count:
`items`/`more` (Needs you), `waiting`/`waiting_more` and `decided`/
`decided_more`.

- **One row per record (KTD10).** `_collapse_by_record` folds each list by
  `(reference_doctype, reference_name)` *before* the sort and the slice, so
  the sort sees each group's oldest age and `more` counts records, not logs.
  Same kind: the first row seen (every source is read newest-first, so the
  newest text) carries a `count` and the group's oldest age. Different kinds
  on one record: the more urgent wins by `_URGENCY_RANK`. The row `id` is
  `kind:record`, so the Vue key survives a new reply. A collapsed HR reply
  reads "HR replied · 4 · <subject>", built from the reply subject the row
  already has. The queue's SQL count is unchanged (18).
- **Decided (KTD11).** A final rejection -- a leave submitted at Rejected, an
  attendance request at Rejected -- is nobody's move, so it left "Waiting on
  others" (it waits on nobody, EP-08) for the sibling `decided` list, with
  `owner: "nobody"`. **P4-R4 is kept: decided rows never drop off by time.**
  The list is bounded by count (`_QUEUE_LIMIT`, newest first) and
  `decided_more` counts the rest; a recency window would drop a rejection the
  employee never read, and the reason is the whole content of the row.
- **One owed rule (KTD12, R19).** A request is owed by the employee when it is
  Waiting on Employee or holds an unread message from the handling team (a
  Notification Log whose subject starts with `HR_REPLY_SUBJECT_PREFIX`) --
  P2-KTD6's Home rule, now also Requests' rule. An unread *status-only* log on
  the employee's own Done or Declined request is an update: on Home it is a
  Decided row, on Requests an unread dot in the request's Open or Closed group
  (`_requests_summary`'s `unread_reply` against `unread`; `lib/requests.js`
  `isOwed`). Both kinds come from one join on Notification Log and HR
  Request, and a request that is owed never also appears under Decided.
- **`mark_record_notifications_read(reference_doctype, reference_name)`**
  (POST, bucket `mark_notifications_read`) marks every unread log the
  *caller* holds about one record and returns `{cleared, unread}` so the badge
  moves in the same interaction. It asks nothing about who owns the record --
  a manager or handler can hold logs about a record that is not theirs -- and
  the scope is `for_user` alone, in the filter of the one write: another
  user's logs are never read or touched, and an unknown record clears
  nothing. `mark_my_request_read` could not serve here: it refuses anyone but
  the request's employee. Home and Notifications both call it.

### Notifications: `get_my_notifications` (U10)

`get_my_notifications(unread_only=0, limit=None)` returns the caller's logs
newest first plus the caller's `unread` total, 50 by default and at most 200.
It exists for two reasons. Frappe's `get_notification_logs` takes only a
count, so an Unread view over it was a client filter on the newest 50 rows
(60 unread showed as however many were in that page); `unread_only` here is a
server filter. And `get_notification_logs` carries a 60s private HTTP cache
on GET, which handed a reload the pre-mark-read answer; this read is
uncached. `for_user = session user` in the filter is the boundary:
`frappe.get_all` skips the doctype's permission query. Grouping by record and
the Today/Yesterday/This week/Older buckets are client-side
(`lib/notificationGroups.js`).

### Notification copy: `helixhr_date` and `helixhr_state_words` (U12)

The fixture Notifications' subjects and messages format dates and state
words through two Jinja methods registered in `hooks.jinja`
(`helixhr.events.helixhr_date`, `helixhr.events.helixhr_state_words`):
"Your timesheet for Mar 8 is waiting for your manager", not an ISO date and
"Pending Approval" (ED-03, EP-06). They are methods rather than inline Jinja
because `Notification.subject` is a 140-character Data column and the inline
mapping overflowed it. `helixhr_date` is "Mar 8", with the year only outside
the current year, whatever the site's date format; `helixhr_state_words`
maps a leave status or timesheet `workflow_state` to the status-badge word,
with a leave Rejected at docstatus 0 reading "Sent back" and a submitted one
"Rejected". Both are pure formatters that read nothing beyond the document
they are handed. Attendance request subjects, built in `events.py`, use the
same date format. The fixture is the source of the wording; patch
`v1_0/apply_notification_copy` copies its subject and message onto existing
rows (idempotent, never creates a missing Notification). Deploying it changes
live bell and email subjects.

### Team inbox triage: `get_request_work` additions (U8)

All additive; an older client ignores them.

- **`q`** matches subject or requester name (`_request_search_or_filters`).
  The name half is one bounded Employee read (at most 200) inside the caller's
  requester scope -- the same branches as `hr_request`'s permission query --
  turned into `employee in (...)` on the same permission-aware `get_list` the
  page and its count already run, so a name match can only narrow what the
  caller could already list. **`category`** names one category. Both narrow
  the page and `total`; `action_count`, the tab's badge, stays unfiltered.
- **`sort=sla`** puts rows past their category's SLA first, each half oldest
  first. `get_list` cannot order by a per-category date expression, so the
  count read (which already lists every matching row) carries `category`,
  `creation` and `status`, the rows are ordered in Python by the same
  predicate the row's pill uses (`_request_sla_overdue`), and the page is
  read by name -- no added query.
- **Rows carry `token_modified`, `sla_over_days` and `actions`.**
  `_request_row_actions` derives each row's actions from the `HR Request
  Handling` transitions (state, held role, self-approval) with no query per
  row; "Assign to me" shows only when Pick up is among them and sends the
  row's token, so a stale pick-up is refused. `act_on_approval` re-runs
  `_allowed_actions` on every click: a row button can be refused, never
  widened.
- `get_my_requests` gains `q` (subject) and each row `unread_reply` (KTD12).

### Timesheet: `get_my_week.non_working` (U9, KTD9)

`non_working` is `{date: bool}` for the week's seven days: true on a holiday,
approved leave, or a day outside joining..relieving. It is built from
`_working_days_index` clamped to the employment span exactly as
`get_my_month` clamps it -- the same index the approval flags (`hours_off`,
`missing_day`) read, so a copied week never raises those flags. A half-day
leave counts as non-working for that reason; the employee adds the half day
by hand. "Copy last week" (`lib/copyWeek.js`) skips those days and any row
whose project or task is no longer in `get_my_projects`, and says what it
skipped. The marker is opt-in (`include_non_working=1`): only the copy asks,
for both weeks, so an ordinary week load skips its reads.

## Projects workspace, roster requests and leave deciders (plan 2026-10-31-001)

### Open-to-everyone projects (U4, KTD6)

`Project.helixhr_open_to_all` lets every Active employee of the project's company book time on it
while it is Open, with no `Project User` row. The rule lives in one place: `_my_project_names`
adds flagged Open projects in the company of the user's *current* Active Employee, and every
booking caller (task picker, My projects, week reads, copy-last-week, `_validate_rows`) already
goes through it. Nothing else is widened: no DocShare, no User Permission, no DocPerm, and
`project_permissions.py` is untouched, so REST access to Project and Task is unchanged.

Frappe link validation would still refuse an open project for anyone holding a User Permission on
Project (strict mode or not), so `Timesheet Detail.project` and `.task` carry
`ignore_user_permissions` property setters, beside the existing `Timesheet.parent_project` one.
`_validate_rows` stays the booking allow-list. The "Missing timesheets" report filter and the
access-migration counts still read `Project User` rows only; open projects are excluded there by
design.

Bulk membership (`add_project_members`) appends through `_write_project_users`, sets
`welcome_email_sent = 1` so ERPNext sends no invitation mail, skips existing members and people
with no login by name, and reports out-of-scope ids as "not available" with no name.

### Open to more companies, multi-department add (plan 2026-11-01-001)

**Extra companies.** An open project can also cover other companies, stored in
`Project.helixhr_open_companies`. This is a Table MultiSelect of the `HelixHR Project Company`
child table. The project's own company is always covered and never stored.
- `_my_project_names` adds Open, flagged projects whose table holds the user's company.
- Only `set_project_open_to_all` writes the table. It writes the flag and the rows directly under
  a row lock, never as a document save, so ERPNext's Project validate (template tasks, status from
  progress, invitation mail, date checks) does not run on a toggle. Desk shows the table read-only,
  and `events.project_validate` refuses any document save (Desk or REST) that changes it.
- Each company must be inside the editor's project write scope.
- While on, an edit replaces only the rows the editor's scope covers. Rows outside it are kept, and
  `get_project` reports them as `fixed_open_companies`.
- Turning the switch off clears every row, so a later turn-on never brings back a grant nobody
  chose. A Desk save that turns the flag off clears them too.
- Hours from other companies land on the project. ERPNext's `total_costing_amount` then sums each
  timesheet's base currency, so mixed-currency costing totals are an accepted limitation. Named
  members from other companies already behave the same way.

**Billable and open.** A project is never made both billable and open. `events.project_validate`
refuses the transition on every save path: the portal refuses first, and this hook backs up Desk.
A legacy project that is already both still saves and still books, and can only be turned off.

**Covered people.** `_covered_companies` defines who is "covered": the project is Open, the flag
is on, and the employee's company is the project's own or a stored one.
- `add_project_members` skips covered people as "can already book".
- The picker hides covered people, departments and existing members, and says how many it hid.
- `add_project_members` also takes up to 50 `departments`, unioned and deduplicated.
  `_BULK_MEMBER_LIMIT` counts the people who would actually be added.

### Roster change requests (U7-U10, KTD7-KTD13)

A manager drafts shift operations (assign / change from / end on) for Active direct reports and
submits them as one `HelixHR Roster Change`, split into one request per company. HR Managers whose
scope covers the request's `company` decide it in Approvals (kind `roster`, HR lane); the
submitter never can. The record has no Employee DocPerm and HR Manager holds read only: every
write goes through the API with `flags.helixhr_roster_api`, and the controller refuses any status
change or decision-field edit without it.

The conflict token is a per-employee **coverage snapshot**: the `(shift_type, start_date,
end_date)` of submitted Shift Assignments overlapping the stored window, ignoring `status`,
`modified` and names (see the runbook roster section for why). Approval locks the request and the
Employee rows, re-derives the snapshot over the stored window and re-checks dates (tomorrow or
later in the company's time zone), the reporting line and the company. Any mismatch returns the
request to the manager with reasons and writes nothing. A clean request applies every operation in
order inside one savepoint through savepoint-free helpers the HR roster endpoints share; an HRMS
refusal rolls the whole batch back and returns the request. `helixhr/roster_ops.py` holds the pure
simulator; `frontend/src/lib/rosterDraft.js` mirrors it for the draft preview, and one duplicated
literal case table in both test suites keeps them equal.

### Roster draft controls: skip off days, runs, bulk (plan 2026-11-03-001 U1-U4, KTD1-KTD8)

- **Skip weekly offs and holidays.** A bounded Assign row may set
  `skip_off_days` (stored only for Assign with a `to_date`). The server
  expands it into one block per contiguous run of working days; the browser
  never expands, it shows the blocks the server preview returns. Refused when
  the span exceeds 92 days, when off days are unknown for any date in it
  (no holiday list, or past the list's end), or when no working day is left.
- **Off days** come from `_roster_off_days`: per employee, from the earliest
  operation date to the last date their operations or bounded shifts reach,
  never open-ended; days past the holiday list in force are unknown.
  `get_roster_week` returns `off_days` (holidays plus weekly offs) beside
  `holidays` (named only), so a skipped day reads "Off", not "no shift".
- **Run-aware Change / End.** Blocks of the same shift type separated only by
  known off days form a run. End cancels every later block of the run; Change
  ends the target and cancels and recreates later blocks on the new shift. A
  date on an off-day gap acts on the block after the gap; Change on a later
  block's start date recreates that block instead of refusing with
  `CHANGE_ON_START`. An unknown day breaks the run; with no holiday list,
  Change / End act on the covering block only.
- **Run notes (fix plan 2026-11-04-001 U2, KTD4-5).** When a run-aware
  Change / End stops at an unknown day before a later same-shift block, the
  simulator adds a note: "Later shifts were left as they are: their weekly
  offs and holidays can't be worked out past the last shift changed. Check
  the rest of the run." With no holiday list at all and a later same-shift
  block, it reads "Only the shift on that date was updated: ...". A break at
  a working day or a different shift gets none. Notes come through an
  optional `notes` list argument to `simulate` (`{index, employee,
  message}`, named and re-indexed like problems), never refuse, are not
  steps, and legacy (v1) mode emits none. `get_roster_draft` returns them;
  the draft bar shows each under its change, and a "N notes" line while
  collapsed.
- **One flag parser.** `skip_off_days` is read once, in
  `api._roster_draft_ops`, through `api._flag` (`frappe.utils.sbool`: 1/0,
  "true"/"false", bools; anything else is None, treated as off) and stored
  as 0/1. `roster_ops` and `rosterDraft.js` read that 0/1 and parse nothing.
- **Steps.** `simulate(coverage, ops, off_days)` returns
  `(coverage, problems, steps)`; `steps[i]` is the ordered `create` / `end` /
  `cancel` list for op `i`. New blocks are keyed `new-<op index>-<n>`.
  A request may take at most 1,000 steps (`_ROSTER_MAX_STEPS`).
- **Snapshot v2.** At submit the snapshot is `{v: 2, coverage, steps}`.
  Approval re-simulates and compares the steps as well as coverage; any
  difference returns the request as stale. Approval runs cancels before
  creates, through `_cancel_roster_assignment` and a simulator-key to Shift
  Assignment map. A snapshot without `v` is **v1 (legacy)**: skip is ignored
  and Change / End act on one block, at preview and approval alike.
- **Draft token.** `save_roster_draft` and `add_roster_ops_bulk` require
  `expected_modified` (the draft's `modified`, `""` for none); missing or
  different is refused, so two tabs cannot overwrite each other.
- **`add_roster_ops_bulk(op, employees, whole_team, expected_modified)`**
  appends one operation per Active direct report (`whole_team` is resolved on
  the server, since the roster pages at 50). People whose op would fail, who
  are in another Pending request, or who are not the caller's report are
  skipped with a reason (no name for a non-report); the rest are added, or the
  call is refused whole if they do not fit the 200-row draft cap. The
  picker's "Select all shown" stops at the loaded page; when the team is
  larger and no search is typed, it says "Showing N of M. To change
  everyone, choose Whole team above."

### Roster: weekend and holiday skips, one-day changes (plans 2026-11-05-001, 2026-11-06-002)

- **Weekends and holidays, two skips (plan 2026-11-06-002, supersedes the A1
  note).** Rows carry `skip_weekends` and `skip_holidays` (Assign with an end
  date only; `skip_off_days` stays read-only for history, and payloads echo it
  as 1 when both are on so an old-build tab keeps them). `_roster_off_sets` is
  the one rule the skip and the grid's "Off" share: weekends are the list's
  `weekly_off = 1` rows when the whole list has any, else Saturday and Sunday
  -- also with no list, and past the end of a list with none; holidays are the
  list's other rows, unknown with no list or past its end. A ticked set that
  is unknown for any day refuses (`WEEKENDS_UNKNOWN` / `HOLIDAYS_UNKNOWN`).
  Run-aware Change / End count a day off when either set has it. The list's
  own "Weekly Off" field is never read: it only feeds the button. Preflight
  "Holiday list weekly offs" warns for lists in use with no weekly-off rows or
  rows that stop before the list ends. A request sent under the old rule is
  returned at approval if its steps now differ.
- **Swap Day / Clear Day.** Row actions "Swap Day" (`shift_type`,
  `from_date`, `assignment`) and "Clear Day" (`from_date`, `assignment`) act on
  the block covering the date only, never a run: end it the day before (or
  cancel it when the date is its start), create the one-day shift (Swap),
  then recreate the old shift from the next day to its old end (open stays
  open). No covering block refuses `NO_SHIFT_ON_DATE`; a swap to the same shift
  refuses `SAME_SHIFT`. They are built from create / end / cancel, so
  approval and the step comparison are unchanged. Recreated blocks carry the
  shift type only, as other created blocks do.
- **Run split note.** A run-aware Change / End whose run ends where the same
  shift resumes after exactly one working day (empty, or one one-day block of
  another shift) notes `RUN_SPLIT`, so a later End after a one-day change does
  not silently leave the rest running.
- **Sheet.** In a lead's draft, an assigned cell offers "Change shift",
  "Different shift for one day", "No shift that day" and "End it"; an empty
  cell has "Just this day" (To = From, no skip). HR's direct-edit sheet is
  unchanged.
- **Draft days (plan 2026-11-06-002 U5).** A day the draft gives a shift
  offers the same two one-day actions, appended with `assignment: null` so
  they land on whichever draft block covers the date, plus "Edit whole line"
  / "Remove whole line". Removing an Assign line also removes the person's
  one-day changes dated inside it, in one save (the draft re-simulates whole,
  so a stranded one would refuse it); editing it refuses in the sheet while a
  one-day change would fall outside. A day with a one-day change offers that
  change's Edit / Remove; a day an End empties offers the whole-line actions
  only. Approval runs the create then the end / cancel through the existing
  `new-...` key map.

### Who decided a leave (U11-U13, KTD14-KTD15)

`Leave Application.helixhr_decided_by` and `helixhr_decided_as_hr` (permlevel 1) are stamped in
`events.leave_application_before_submit` on Approve or Reject, so Desk decisions are covered.
"As HR" is fixed at decision time, never re-derived from today's scope. Historical rows carry no
stamp and show no decider; `leave_approver` is never shown as the decider. HR sees every in-scope
manager-stage leave as `hr_reason: with_manager` with the approver's name; those rows never count
toward HR's badge.
