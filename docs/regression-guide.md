# Regression guide: every feature, and the test that proves it

Run this guide after every new development and after every upgrade (Frappe, ERPNext, HRMS,
Python, Node, a dependency). It answers three questions:

1. What does the portal do? (the feature list, section 4)
2. How do I know each feature still works? (the test cases, section 4, each tied to an automated
   suite and a manual check)
3. What do I run, in what order, and what counts as a pass? (sections 1 to 3 and 5 to 7)

Counts below were taken on 2026-12-14. They drift; the suites are the source of truth.

---

## 1. When to run what

| Trigger | Run | Time |
|---|---|---|
| Any code change, before commit | Lint, the suites for the area you touched (section 4), unit tests | minutes |
| Before opening a PR | Everything in "Pull request gate" (section 2) | about an hour |
| Any upgrade of Frappe, ERPNext or HRMS | The whole of section 5, then the full gate on a **fresh site** | half a day |
| Before a production deploy | Pull request gate, then the preflight and the go-live manual pass (section 6) | half a day |
| After a production deploy | Preflight on the live site, then the 15-minute smoke pass (section 3) | 30 minutes |

Why a fresh site: a long-lived local site accumulates fixture data and masked two real regressions
before. The final run is always on a new site with strict user permissions on. See
`README.md` > Verify and `docs/runbook.md` > Playwright > Fresh-site e2e.

---

## 2. The gates, with commands

Run from the bench root inside the container (`frappe_docker_dev-frappe-1`, at
`/workspace/development/frappe-bench`) unless noted. The repo is mounted at `apps/helixhr`.

### Pull request gate (all must pass)

| # | Gate | Command | Pass means |
|---|---|---|---|
| G1 | Python lint | `cd apps/helixhr && ruff check helixhr` | no findings |
| G2 | Frontend lint | `cd frontend && yarn lint` | no findings (never run prettier by hand) |
| G3 | Frontend unit | `cd frontend && yarn test` | all vitest tests pass (640 tests, 60 files today) |
| G4 | Frontend build | `cd frontend && yarn build && bench --site test_site clear-cache` | build succeeds |
| G5 | Python suite | `bench --site <fresh-site> run-tests --app helixhr` | no new failures versus the known list in section 7 (about 2,200 tests today) |
| G6 | Python, one area | `bench --site <site> run-tests --app helixhr --module helixhr.tests.<file>` | the file is green; use this while developing |
| G7 | End to end | `bench --site test_site execute helixhr.tests.utils.setup_playwright_fixtures`, then `cd frontend && BASE_URL=http://localhost:8000 SITE_HOST=test_site yarn test:e2e -- --workers=1` | desktop Chromium and mobile WebKit both green, apart from the known list |
| G8 | Preflight | `bench --site <site> execute helixhr.preflight.run` | no FAIL (non-zero exit on FAIL) |
| G9 | Review | `/code-review` against `main` | no open P0 or P1 |

Test sites need `allow_tests true`, and the Playwright e2e for a fresh site runs on the second
Host-routed server (runbook).

### Fast loop while developing

```bash
bench --site <site> run-tests --app helixhr --module helixhr.tests.test_api_timesheet
cd frontend && yarn test src/lib/errorMap.test.js
```

---

## 3. The 15-minute smoke pass (after any deploy or upgrade)

Do this by hand on the live or staging site, one person per role. If any step fails, stop and
use section 7 ("When it fails").

1. Sign in as an **employee**. Home loads, no red error banner, the browser console is clean.
2. **Timesheet**: open this week, add a row with a project and a task, enter hours, **Save**,
   then **Submit**. No "Not permitted". The week shows Pending Approval.
3. **Recall** that week. It returns to Draft.
4. **Leave**: open Apply, pick dates, see a day count and your balance, close without sending.
5. **Attendance** and **Payslips** open and show data.
6. Sign in as the **manager**. **Approvals** shows the employee's week. **Approve** it. No error.
7. Sign in as **HR**. **Approvals**, **People**, **Reports** open. Run one report.
8. **Team** (as a manager): open a report's week. The drawer names the project and the task, not
   only codes.
9. **Email templates** (HR): preview one template, send a test to yourself, see it arrive.
10. Run `bench --site <site> execute helixhr.preflight.run`. No FAIL.

---

## 4. Feature inventory and test cases

How to read the tables:

- **ID**: stable handle for a case; use it in bug reports and PR notes.
- **Auto**: the automated suite that covers it. `py:` is `helixhr/tests/`, `e2e:` is
  `frontend/tests/e2e/`. A case with no automated suite says **manual**.
- Roles: **Emp** employee, **Mgr** line manager (the reports-to user), **HR** HR Manager,
  **PA** Portal Admin, **IT** routed-role handler. Test users: `employee`, `manager`, `hr`, `it`
  (`helixhr/tests/utils.py`; the password constant is in that file).

### 4.1 Sign-in, session and access

Routes: `/login` (Frappe), `/not-linked`, `/unavailable`, any unknown path.

| ID | Role | Check | Expected | Auto |
|---|---|---|---|---|
| AUTH-01 | Emp | Sign in with local password | Lands on Home (desk users) or the portal landing page for their role | py:test_portal_landing, test_employee_login; e2e:login-dashboard |
| AUTH-02 | any | Open the portal signed out | Redirected to `/login`; after sign-in returns to the page asked for | e2e:login-dashboard, hardening |
| AUTH-03 | user with no Employee record | Sign in | `/not-linked` "Account not set up", no shell, no data | py:test_portal_landing; e2e:login-dashboard |
| AUTH-04 | any | A forbidden action (approve someone else's record) | An in-app message, **not** a forced logout | e2e:approvals, hardening |
| AUTH-05 | any | Unknown URL | "Page not found", no shell | e2e:navigation |
| AUTH-06 | Emp | Microsoft sign-in (only once a real host and Entra key exist) | Lands on the same page as local sign-in; Employee linked by email | manual (runbook: Entra ID) |
| AUTH-07 | desk-only page as Emp | Open `/roster`, `/people`, `/reports`, `/projects`, `/settings` | Hidden in the rail; direct URL shows a clear "no access", never data | e2e:navigation, people-access |

### 4.2 Home (dashboard)

| ID | Role | Check | Expected | Auto |
|---|---|---|---|---|
| HOME-01 | Emp | Open Home | Shows own queue, this week, upcoming holidays and celebrations | py:test_api_dashboard, test_api_dashboard_week; e2e:login-dashboard |
| HOME-02 | Mgr/HR | The queue | One row per record, with a Decided section; counts match Approvals | py:test_api_dashboard; e2e:action-queue-notifications |
| HOME-03 | any | Reload | Same data, no flash of another user's data | e2e:login-dashboard |

### 4.3 Leave

Routes: `/leave`, `/leave/:name`.

| ID | Role | Check | Expected | Auto |
|---|---|---|---|---|
| LV-01 | Emp | Apply for leave (one day, several days, half day) | Day count excludes weekly offs and holidays; balance shown; application created Open | py:test_leave_flow; e2e:leave |
| LV-02 | Emp | Apply for more than the balance, or overlapping dates | Refused with a plain sentence naming the reason | py:test_leave_flow |
| LV-03 | Emp | Backdated leave inside and outside the grace window | Inside: allowed. Outside: refused. Uses the portal's grace rule, not HRMS's | py:test_leave_flow; runbook "Backdated leave" |
| LV-04 | Emp | Withdraw an open application | Status Cancelled/withdrawn; balance restored | py:test_leave_flow; e2e:leave |
| LV-05 | Mgr | Approve, send back, reject, send to HR | Each outcome applies; reason required for send back and reject; employee is notified | py:test_api_approvals, test_leave_flow; e2e:approvals |
| LV-06 | HR | Approve at HR stage | Leave Application submitted; Leave Ledger updated | py:test_leave_flow, test_api_approvals |
| LV-07 | Emp | Approve own leave | Never possible, at any step | py:test_api_approvals |
| LV-08 | PA/HR | Leave rules (settings) | Rules save and are applied to the next application | py:test_api_config; e2e:settings |
| LV-09 | Mgr/HR | Who decided a leave | Decider name and time shown on the record | py:test_api_approvals |

Known: six leave e2e specs fail in mid-to-late December from date arithmetic near year end
(not a product fault). See section 7.

### 4.4 Attendance and check-in

Routes: `/attendance`, `/attendance/requests/:name`.

| ID | Role | Check | Expected | Auto |
|---|---|---|---|---|
| ATT-01 | Emp | Open Attendance | Month grid with correct statuses | py:test_api_attendance, test_attendance_read; e2e:attendance |
| ATT-02 | Emp | Punch in and out (when check-in is on) | One Employee Checkin per punch, local time, location rules honoured | py:test_api_checkin; e2e:checkin |
| ATT-03 | Emp | Create, send, withdraw an attendance request | Draft, then Pending Manager, then withdrawn | py:test_attendance_request_workflow; e2e:attendance-request |
| ATT-04 | Mgr/HR | Approve or reject an attendance request | Attendance created on approve; reason on reject | py:test_attendance_request_workflow, test_api_approvals |
| ATT-05 | system | Coordinates erased on schedule | Old punches lose lat/long after the retention period | py:test_telemetry; runbook "Punch coordinates" |
| ATT-06 | system | Check-in prerequisites | Preflight reports missing shift/flags | py:test_preflight |

### 4.5 Timesheet (the "Not permitted" area)

Routes: `/timesheet`, `/timesheet/:weekStart`, `/timesheet/history`.

This area broke after the ERPNext v16.60 upgrade. ERPNext added a project/task permission probe
to Timesheet save, submit and cancel; plain employees failed it with a bare "Not permitted". The
portal now runs Frappe's own Timesheet permission check itself and skips the probe for its six
write points. Run every case here after any ERPNext upgrade.

| ID | Role | Check | Expected | Auto |
|---|---|---|---|---|
| TS-01 | Emp | Save a draft week with project and task rows | Saves; reload shows the same rows and hours | py:test_api_timesheet; e2e:timesheet-entry |
| TS-02 | Emp | Submit the week | Becomes Pending Approval; no "Not permitted" | py:test_api_timesheet (class `TestTimesheetWritesPastTheProjectProbe`); e2e:timesheet-entry |
| TS-03 | Emp | Recall a submitted week | Back to Draft; rows intact | py:test_api_timesheet, test_timesheet_change |
| TS-04 | Emp | Row on an Open-to-everyone project from another company | Saves and submits | py:test_project_open_to_all, test_api_timesheet |
| TS-05 | Emp | Row on a project the person is not on | Refused with a sentence naming the project | py:test_api_projects, test_api_timesheet |
| TS-06 | Mgr | Approve a clean week | Timesheet submitted (docstatus 1); no error even on a cross-company project | py:test_api_approvals; e2e:timesheet-approval |
| TS-07 | Mgr | Send back with a reason | Back to Draft with the reason on the week | py:test_api_approvals |
| TS-08 | Mgr | Send to HR; HR then approves | Pending HR, then approved | py:test_api_approvals; e2e:timesheet-approval |
| TS-09 | Emp | Raise and withdraw a change request on an approved week | Request recorded; withdraw clears it | py:test_timesheet_change |
| TS-10 | Mgr/HR | Accept a change request | Week cancelled and rewritten cleanly | py:test_timesheet_change |
| TS-11 | Emp | An upstream refusal happens anyway | Message names the project or task and carries a six-character reference; Error Log row `HelixHR timesheet refused upstream <ref>` exists | py:test_api_timesheet (class `TestUpstreamTimesheetRefusalIsNamed`) |
| TS-12 | Emp | Raw route: `frappe.client.save` on a Timesheet as a plain user | Still refused (by design; the portal is the supported path) | py:test_api_timesheet |
| TS-13 | Emp | Raw REST read/list/write of **Project** or **Task** | Refused for every Employee, every route. **If this ever passes, stop and fix before anything else.** | py:test_api_projects, test_project_open_to_all |
| TS-14 | Emp | Non-working days (weekly off, holiday) in a week | Shown as non-working; not required | py:test_api_timesheet; e2e:timesheet-entry |
| TS-15 | Emp | Timesheet history and month view | Past weeks list with correct statuses | py:test_api_timesheet; e2e:timesheet-entry |
| TS-16 | Mgr | Reminder button for an overdue week | One reminder sent; button disabled when not allowed | py:test_timesheet_reminder; runbook "Reminder button disabled" |
| TS-17 | Mgr/HR | Oversight: see reports' weeks, overdue list | Correct people, correct statuses | py:test_approvals_lanes, test_pending_by_approver; e2e:timesheet-oversight |
| TS-18 | HR | Approve a week for a company whose currency differs from the site default | Works only if a Currency Exchange record exists (rate 1 is fine). If it fails at Approve with an exchange-rate error, add the record | py:test_api_timesheet (fixture `ensure_test_currency_exchange`); runbook |

### 4.6 Approvals

Routes: `/approvals`, `/approvals/:kind/:name`. Kinds: leave, timesheet, attendance, change, roster.

| ID | Role | Check | Expected | Auto |
|---|---|---|---|---|
| APR-01 | Mgr | Open the queue | Only records of direct reports, tagged by kind | py:test_api_approvals, test_approvers_follow_reports_to; e2e:approvals |
| APR-02 | HR | Queue scope | Only employees in the HR user's company scope | py:test_approvals_cross_company, test_scope_hardening |
| APR-03 | Mgr/HR | Buttons match the server | Buttons shown are exactly the actions the server allows | py:test_api_approvals |
| APR-04 | Mgr | Record changed since opened, then act | Refused as stale; page refreshes, no silent overwrite | py:test_api_approvals |
| APR-05 | Emp | Own request in the queue | Never listed; raw routes refuse | py:test_api_approvals |
| APR-06 | Mgr | Account cannot change the record | Row is view only, with the reason in words | py:test_api_approvals |
| APR-07 | Mgr | Approve all clean items | Only items without warnings approve; the rest stay | py:test_api_approvals |
| APR-08 | HR | Pending-by-approver and overdue views | Counts match the records | py:test_pending_by_approver; e2e:approvals |
| APR-09 | any | Notifications bell opens the right record | Deep link lands on the record | e2e:action-queue-notifications |

### 4.7 Team and projects

Routes: `/team`, `/my-projects`, `/projects`, `/projects/:project`.

| ID | Role | Check | Expected | Auto |
|---|---|---|---|---|
| TEAM-01 | Mgr | Team page lists direct reports with week status | Correct people and hours | py:test_api_team; e2e:team |
| TEAM-02 | Mgr | Open a report's week (drawer) | Rows show **project name and task subject**, falling back to the code when no name | py:test_api_team; e2e:team ("drawer names project and task") |
| TEAM-03 | Emp without reports | Team in the rail | Hidden; direct URL lands Home | e2e:navigation |
| PRJ-01 | Emp | My projects | Projects the person is a member of, with own tasks | py:test_api_projects; e2e:projects |
| PRJ-02 | HR/PA | Create project, add tasks, set members | Saved; members can log time | py:test_api_projects; e2e:projects |
| PRJ-03 | HR/PA | Open to everyone, and to more companies | Anyone in scope can log time on it | py:test_project_open_to_all, test_api_projects |
| PRJ-04 | HR/PA | Project report | Hours include other companies' people | py:test_reports_project_timesheet; runbook "Project report missing hours" |

### 4.8 Requests, documents, payslips

| ID | Role | Check | Expected | Auto |
|---|---|---|---|---|
| REQ-01 | Emp | Create a request in a category; attach a file | Created with an ID using the category prefix | py:test_hr_request; e2e:requests-documents |
| REQ-02 | Emp/HR | Conversation: reply, attach, comment, need-info | Each side sees the other's messages; routed roles see only theirs | py:test_hr_request; e2e:requests-conversation |
| REQ-03 | HR | Mark read; request leaves the queue when done | Counts update | py:test_hr_request |
| REQ-04 | Emp | Comment with an account number | Refused (masking rule) | py:test_hr_request; runbook "Comment refused: account number" |
| DOC-01 | Emp | Documents page | Sees only documents published to them | py:test_documents; e2e:requests-documents |
| DOC-02 | HR | Publish or delete a document link | Link row is the permission; others cannot open it | py:test_documents, test_upload_security |
| PAY-01 | Emp | Payslips list and detail | Own slips only; someone else's slip gives the same not-found as a missing one | py:test_api_payslips; e2e:payslips |
| PAY-02 | any | No money fields leak outside payslips | None in portal payloads | py:test_no_money_fields |

### 4.9 Holidays, celebrations, directory, search

| ID | Role | Check | Expected | Auto |
|---|---|---|---|---|
| HOL-01 | Emp | Holidays page | The employee's holiday list | py:test_api_holidays; e2e:holidays |
| CEL-01 | HR | Celebration reminders, templates, preview, test send | Preview renders; test send arrives; no duplicate birthday emails | py:test_api_celebrations, test_celebration_reminder_doctype |
| DIR-01 | Emp | Directory search | Name, department, role only; no private fields | py:test_api_directory; e2e:directory |
| SRCH-01 | any | Command palette (Cmd/Ctrl-K) and global search | Finds pages and people; keyboard navigable | py:test_portal_search; e2e:command-palette |

### 4.10 Profile

Routes: `/profile/:section` (personal, job, contact, history, bank).

| ID | Role | Check | Expected | Auto |
|---|---|---|---|---|
| PROF-01 | Emp | View all tabs | Own data only | py:test_api_profile; e2e:profile-tabs |
| PROF-02 | Emp | Edit allowed fields (contact etc.) | Saves; locked fields cannot be edited | py:test_api_profile, test_employee_permlevel; e2e:profile-lock |
| PROF-03 | Emp | Bank and ID self-edit, with password | Needs password; history masked; correction goes to HR | py:test_api_profile, test_employee_history_mask; e2e:profile-bank-edit |
| PROF-04 | Emp | Upload and remove photo | Photo shows everywhere; wrong file types refused | py:test_upload_security; e2e:profile-photo |
| PROF-05 | HR | Reveal correction value | Needs authority; logged | py:test_api_profile |

### 4.11 Notifications and email

| ID | Role | Check | Expected | Auto |
|---|---|---|---|---|
| NOT-01 | any | Bell and inbox | Unread count correct; opening marks read | py:test_notifications; e2e:action-queue-notifications |
| NOT-02 | HR | Email templates page: edit, preview, reset, send test | Wording saves; preview renders in a sandbox; reset restores default | py:test_api_config, test_notifications; e2e:email-templates |
| NOT-03 | HR | Email theme: colours, logo, preview, test | Applied to all portal emails | py:test_email_theme; e2e:email-templates |
| NOT-04 | system | Events that email by default | Leave, timesheet, attendance, request events email the right people | py:test_notifications |
| NOT-05 | HR | `hr_leave_today` | **Off** on a fresh site and listed in Email templates; saving wording does not switch it on | py:test_notifications, test_api_config |
| NOT-06 | HR | Turn `hr_leave_today` on | One email per company per day to its HR Managers, listing who is on leave; an empty day sends nothing | py:test_reminders (`TestLeaveTodayDigests`) |
| NOT-07 | system | Overdue digest | HR Managers get one overdue summary per day | py:test_reminders |
| NOT-08 | system | Timesheet and celebration reminders | Right people, right day, company time zone | py:test_reminders, test_timesheet_reminder, test_company_time_zone |
| NOT-09 | any | An action fails | Message shows the **last** refusal sentence from the server, never a code, "Failed to fetch", or a raw HTML tag | vitest `errorMap.test.js`; e2e:console-clean |

### 4.12 Roster

Route: `/roster`.

| ID | Role | Check | Expected | Auto |
|---|---|---|---|---|
| ROS-01 | HR | Week grid in the allowed modes | Shows shift assignments; employees asking for more get "forbidden" | py:test_api_roster; e2e:roster |
| ROS-02 | HR | Assign, change, end, cancel a shift | Correct Shift Assignment rows; overlaps refused | py:test_roster_ops, test_api_roster |
| ROS-03 | HR | Draft: save, bulk add, runs, skip weekends and holidays | Draft keeps changes; skips follow weekly off list, else Sat+Sun | py:test_roster_ops, test_roster_change |
| ROS-04 | HR/Mgr | Submit, withdraw, reopen a roster change request; approve | Pending, withdrawn, reopened, then applied on approval | py:test_roster_change, test_roster_change_doctype; e2e:approvals |
| ROS-05 | system | Nightly job marks relieved people Inactive | Roster ignores them | py:test_roster_ops; runbook "Roster: end vs cancel" |

### 4.13 People, onboarding, leaving, organisation

Routes: `/people`, `/people/new`, `/people/:employee`, `/organisation`.

| ID | Role | Check | Expected | Auto |
|---|---|---|---|---|
| PPL-01 | HR | People list and detail | Only people in the HR user's scope; no money fields | py:test_api_people, test_people_access_read; e2e:people |
| PPL-02 | HR | Add employee | Employee created; login created; welcome email held until sent | py:test_api_people, test_employee_login; e2e:people |
| PPL-03 | HR | Relieve an employee; cancel; retry | Leaving state tracked; access removed; cancel restores | py:test_leaving; e2e:people |
| PPL-04 | HR | Edit a person | Allowed fields save; locked fields do not | py:test_api_people, test_employee_permlevel |
| ORG-01 | HR | Organisation view | Tree matches Reports To; scoped to company access | py:test_api_organisation; e2e:organisation |

### 4.14 Reports

Routes: `/reports`, `/reports/:reportKey`.

| ID | Role | Check | Expected | Auto |
|---|---|---|---|---|
| REP-01 | HR | Catalog lists only reports the person may run | Per report-access settings | py:test_reports_catalog, test_reports_access; e2e:reports |
| REP-02 | HR | Run a report with filters | Rows scoped to company access; shapers format dates and hours | py:test_api_reports, test_reports_shaper; e2e:reports |
| REP-03 | HR | Export (CSV/XLSX/PDF) and export log | File downloads; entry in export log; stuck exports recover | py:test_reports_export; runbook "Reports: PDF engine" |
| REP-04 | HR | Saved views: save, apply, delete | Per person; not visible to others | py:test_report_views; e2e:reports |
| REP-05 | HR | Cross-company reports | A company the user lacks is absent, not an error | py:test_company_access_reports; e2e:reports-company |
| REP-06 | HR | Project timesheet report | Hours by project include other companies' people | py:test_reports_project_timesheet |

### 4.15 Settings and access control

Routes: `/settings/...` (categories, leave-types, holiday-lists, shift-types, leave-rules,
report-access, people-access, approvers, portal-roles, company-access, celebrations),
`/email-templates`.

| ID | Role | Check | Expected | Auto |
|---|---|---|---|---|
| SET-01 | PA/HR | Each settings section loads and saves | Saves; reload shows the value | py:test_api_config; e2e:settings |
| SET-02 | PA | People and access: grant, change, revoke | Takes effect on next request; Portal Admin grants only companies it holds | py:test_access_assignment, test_access_authority, test_people_access; e2e:people-access |
| SET-03 | PA | Company access | Users see only their companies' data everywhere | py:test_company_access, test_company_access_surfaces, test_scope_kinds, test_role_scope |
| SET-04 | HR | Approver clean-up | Dry run lists changes; apply changes only those | py:test_approvers_follow_reports_to, test_access_migration |
| SET-05 | PA | Portal roles | Role presets give the documented set of pages | py:test_portal_admin, test_access_resolvers |

### 4.16 Security and data protection (run after every upgrade)

| ID | Check | Expected | Auto |
|---|---|---|---|
| SEC-01 | Employee reads another employee's record through REST | Refused | py:test_people_access, test_scope_hardening |
| SEC-02 | Employee reads or lists **Project** or **Task** through REST or any whitelisted route | Refused (see TS-13) | py:test_api_projects, test_project_open_to_all |
| SEC-03 | Upload a disallowed type, an oversize file, a public file | Refused; files private | py:test_upload_security; e2e:hardening |
| SEC-04 | Response headers, cookie flags, no service worker, CSP report-only | As the policy says | e2e:hardening; py:test_preflight |
| SEC-05 | Rate limits on write endpoints | Bounded per user (off only where `allow_tests`) | py:test_preflight; runbook "Rate limits" |
| SEC-06 | Guest calls a whitelisted method | 403, never data | py:test_portal_landing, test_employee_login |
| SEC-07 | Permlevel on locked Employee fields | Employee cannot edit them by any route | py:test_employee_permlevel |
| SEC-08 | Bank and ID history masked | Masked for everyone without authority | py:test_employee_history_mask |
| SEC-09 | Frappe, ERPNext or HRMS core edited | Never; fixtures and hooks only | code review |

### 4.17 Platform, jobs and operations

| ID | Check | Expected | Auto |
|---|---|---|---|
| OPS-01 | Fresh install and migrate | App installs; patches run; fixtures load; permission deltas applied | py:test_install, test_fixtures; `bench migrate` |
| OPS-02 | Scheduler jobs | Cron `0,30 * * * *` runs overdue, leave-today and celebration digests; once per company per local day | py:test_reminders, test_celebration_reminder_doctype |
| OPS-03 | Persistent cache keys | Digest guards listed in `persistent_cache_keys` so a cache flush does not resend | py:test_reminders |
| OPS-04 | Queue flags and escalation | No `QueueOverloaded` on the dev bench; flags honoured | py:test_queue_flags |
| OPS-05 | Company time zone | Dates and "today" follow the company, not the server | py:test_company_time_zone |
| OPS-06 | Telemetry | Errors logged, never sent to the user | py:test_telemetry; runbook "Where did the traceback go" |
| OPS-07 | Preflight | Every host-side setting passes | py:test_preflight; `helixhr.preflight.run` |
| OPS-08 | Production versions equal local versions | Frappe v16.65.0, ERPNext v16.63.0, HRMS v16.60.3 today. Update when production upgrades | manual (`bench version`) |

### 4.18 UI foundations (every page)

| ID | Check | Expected | Auto |
|---|---|---|---|
| UI-01 | Click through every rail and tab-bar link | Each page opens without a console error | e2e:navigation, console-clean |
| UI-02 | Mobile WebKit (iOS engine) critical flows | Same results as desktop | e2e project `employee-mobile-webkit` |
| UI-03 | Accessibility basics: focus order, labels, 200% zoom, reduced motion | No loss of function | e2e:hardening, visual-foundation |
| UI-04 | Design tokens: no colour class that generates no CSS | Guard passes | vitest `tokenGuard.test.js`, `uiComponents.test.js` |
| UI-05 | Performance: lazy route chunks, cold Leave waterfall | Within baseline | e2e:performance, hardening |
| UI-06 | Error text | Plain words from the server; no `messages?.[0]` outside `errorMap.js` | `grep -rn "messages?.\[0\]" frontend/src` returns only `errorMap.js` |

---

## 5. Upgrade checklist (Frappe, ERPNext, HRMS)

Upgrades are where this portal has broken before: ERPNext v16.60 added the Timesheet project
probe, v16.62 added the exchange-rate check on Timesheet submit, and CI pulls unpinned upstream
`version-16`, so a CI-only failure usually means upstream moved.

**Before**

1. Record current versions: `bench version`. Record the production versions too.
2. Run the full gate (section 2) on a fresh site on the **current** versions. Save the failure
   list. This is your baseline; only differences matter.
3. Read the upstream release notes and diff for Timesheet, Project, Task, Leave Application,
   Attendance, Salary Slip, Workflow, Employee Checkin, Shift Assignment and Permission code.

**Upgrade (on the dev bench first)**

4. Pull, `bench migrate`, `yarn build`, `bench --site <site> clear-cache`.
5. Run the preflight (G8).

**After: always run these cases first**

6. TS-01 to TS-18, APR-01 to APR-07, LV-01 to LV-06, ATT-02 to ATT-04: the areas that call
   upstream validation.
7. SEC-01, SEC-02 (the REST refusal tests must pass **unchanged**).
8. NOT-02, NOT-06, NOT-07 and a test send: mail rendering depends on Frappe's email stack.
9. The full gate on a fresh site, then compare with the baseline from step 2.
10. For a failure that is not in the baseline, find the upstream commit
    (`git log` in the app under `apps/`), decide whether the portal or the test must change,
    and fix at the portal's write point. Never edit Frappe, ERPNext or HRMS core.

**Production**

11. Before deploying, check that every company whose currency differs from the site default has a
    Currency Exchange record (TS-18).
12. Deploy, run preflight on the live site, then the smoke pass (section 3).
13. Write the new versions into `OPS-08` and the memory note on the dev bench.

---

## 6. Go-live manual pass (before a release to people)

Do this on staging with real-shaped data. Each line is one role doing one real task end to end.

| Step | Role | Task | Pass |
|---|---|---|---|
| 1 | Emp | Apply for leave, withdraw one | Both complete, balance correct |
| 2 | Mgr | Approve a leave and send one to HR | Employee and HR are emailed |
| 3 | Emp | Fill, save, submit a week with two projects | Pending Approval |
| 4 | Mgr | Approve it; send another week back | Employee sees the reason |
| 5 | Emp | Raise a change request on an approved week | Manager can accept it |
| 6 | Emp | Raise an attendance request | Manager approves; attendance appears |
| 7 | Emp | Create an HR request with an attachment | HR sees it, replies, employee sees the reply |
| 8 | HR | Add an employee, send the welcome email | Login works, welcome arrives once |
| 9 | HR | Run and export two reports | Files open; the export log has entries |
| 10 | HR | Change an email wording, preview, test send | Test arrives with the new wording |
| 11 | PA | Grant a person one company, check they see nothing else | Other companies absent |
| 12 | Any | Phone (iOS Safari and Android Chrome): sign in, Home, Timesheet, Leave | No layout break, no horizontal scroll |

The host-only sign-offs (HTTPS, headers on the real host, Entra ID, mail relay) are in
`docs/runbook.md` > Go-live checklist.

---

## 7. When it fails

### Known failures (report, do not chase)

| Failure | Why | Action |
|---|---|---|
| Six leave e2e specs in mid-to-late December | Seed dates near year end | Ignore until January; the product is fine |
| Two tests on a long-lived site: leave-balance baseline, `timesheet-approval.spec.ts` | Fixture data from earlier runs | Recreate the site |
| `Unknown column 'pan_number'` across many tests | An earlier profile test adds the field to meta and the count varies with the random class order | Re-run the area alone; it is order-dependent pollution |
| On the **dev bench only**: the `hrms.page.employee-profile` and `erpnext.project_overview` island checks, and the `custom_helixhr_u3_leak_probe` column | The dev bench lacks those islands; CI has them | Compare with your baseline; CI is the judge |

A failure not on your saved baseline is new, however familiar it looks.

### First look by symptom

| Symptom | First look |
|---|---|
| "Not permitted" on a Timesheet save, submit, recall, approve or accept | `docs/runbook.md` > Timesheet "Not permitted"; search Error Log for `HelixHR timesheet refused upstream`; run TS-02 and TS-12 |
| "Not permitted" on a screen action only | A GET sent where POST is required (logout); not a Timesheet issue |
| Approve fails with an exchange-rate message | Missing Currency Exchange record (TS-18) |
| Manager sees a week but cannot approve | Runbook > "A manager sees a timesheet but can't approve it" |
| HR cannot see Approvals | Runbook > "HR User can't see Approvals" |
| No who-is-on-leave email | Event is **off** by default; turn it on in Email templates; one send per company per day; runbook entry |
| Employee not emailed | Default outgoing Email Account missing (preflight FAIL) |
| Test passes alone, fails in the full run | Test order or leftover rows; pin the clock and own the rows (runbook "Two test-isolation traps") |
| Fails in CI only | Upstream moved; check the upstream diff since the last green run |
| Preflight FAIL `Employee field locks` naming a field | An upgrade added an Employee field at permlevel 0. Look at what it stores. Lock it with a Property Setter (permlevel 1) in the fixture plus a patch, as `lock_hrms_employee_profile_fields` does; list it in `helixhr_employee_open_fields_exempt` only if the employee really should edit it |
| A test compares `allowed_http_methods_for_whitelisted_func` with a list | Frappe stores a tuple; compare `list(...)` |
| Raw "Failed to fetch" or a code in the UI | A page reads `error.message` instead of `toPlainError` |

---

## 8. Keeping this guide alive

- **New feature:** add a section 4 row for each behaviour, with at least one automated test and a
  manual check. A feature with no row is not done.
- **New bug fix:** add a regression test first, then a row (or extend one) naming it.
- **New upstream hazard found:** add it to the section 5 list and the runbook.
- **Dates:** a test that depends on today's date must pin the clock; a mid-December or year-end
  failure that goes away in January means the test, not the product, is wrong.
- **Counts:** do not hand-edit the numbers in section 2; refresh them when the suites change.
- **Never:** weaken or delete a test to pass a gate, skip G5 on a fresh site before a release, or
  mark a case passed from memory. Record the date, the site and the commit you ran it on.

### Sign-off sheet (copy per release)

```
Release / upgrade:      ______________   Commit: ________   Date: ________
Site (fresh):           ______________   Versions: Frappe ____ ERPNext ____ HRMS ____
G1 ruff   [ ]   G2 lint [ ]   G3 unit [ ]   G4 build [ ]   G5 python [ ]
G6 areas  [ ]   G7 e2e  [ ]   G8 preflight [ ]   G9 review [ ]
Smoke pass (section 3) [ ]    Go-live pass (section 6) [ ]
New failures vs baseline: ______________________________________
Known failures seen:      ______________________________________
Signed: ________________
```
