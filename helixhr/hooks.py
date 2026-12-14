app_name = "helixhr"
app_title = "HelixHR"
app_publisher = "Nitco Inc"
app_description = "HelixHR Employee Portal"
app_email = "dev@nitcoinc.ai"
app_license = "GNU Affero General Public License v3"

# Apps
# ------------------

required_apps = ["hrms"]

# Each item in the list will be shown as an app in the apps page
# add_to_apps_screen = [
# 	{
# 		"name": "helixhr",
# 		"logo": "/assets/helixhr/logo.png",
# 		"title": "HelixHR",
# 		"route": "/helixhr",
# 		"has_permission": "helixhr.api.permission.has_app_permission"
# 	}
# ]

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
# app_include_css = "/assets/helixhr/css/helixhr.css"
# app_include_js = "/assets/helixhr/js/helixhr.js"

# include js, css files in header of web template
# web_include_css = "/assets/helixhr/css/helixhr.css"
# web_include_js = "/assets/helixhr/js/helixhr.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "helixhr/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
# doctype_js = {"doctype" : "public/js/doctype.js"}
# doctype_list_js = {"doctype" : "public/js/doctype_list.js"}
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Svg Icons
# ------------------
# include app icons in desk
# app_include_icons = "helixhr/public/icons.svg"

# Home Pages
# ----------

# application home page (will override Website Settings)
# home_page = "login"

# website user home page (by Role)
# role_home_page = {
# 	"Role": "home_page"
# }

# Website Route Rules
# --------------------
# Serves the built Vue single-page app for every /helixhr/* path. (KTD1, U2)

# An employee signing in lands on the portal, not on Desk. Frappe consults
# this before role_home_page and before Website Settings; returning None for
# HR and System Managers leaves their Desk landing untouched. Blocking Desk
# outright is a proxy concern -- see docs/deployment.md.
get_website_user_home_page = "helixhr.utils.portal_home_page"

website_route_rules = [
	{"from_route": "/helixhr/<path:app_path>", "to_route": "helixhr"},
]

# Fixtures
# --------
# Configuration shipped as data, not code, per KTD15 -- filtered to this
# app's own records so `bench migrate` never exports another app's Property
# Setters or permission rows.

fixtures = [
	{"dt": "Property Setter", "filters": [["module", "=", "HelixHR"]]},
	# P5-U2 / P7-U1 / plan 2026-10-02-001 U7 / plan 2026-10-04-001 U1: all portal roles, so their
	# fixtures pin desk_access=0 rather than inheriting Frappe's Desk-user default.
	{
		"dt": "Role",
		"filters": [
			[
				"name",
				"in",
				[
					"IT Team",
					"HelixHR Delivery Manager",
					"HelixHR Notification Manager",
					"HelixHR Report Manager",
					"HelixHR Portal Admin",
					# Plan 2026-10-19-001 U1: assignable roles new in that plan.
					"HelixHR Org Viewer",
					"HelixHR Access Admin",
				],
			]
		],
	},
	# Custom DocPerm is deliberately NOT a fixture. Frappe *replaces* a
	# doctype's standard DocPerm rows with its Custom DocPerm rows rather than
	# merging them (frappe.permissions.get_valid_perms), so shipping a partial
	# set of roles removes every other role's access on a fresh site -- and
	# widening the filters would freeze this machine's Frappe/ERPNext/HRMS
	# permission rows into the app. helixhr.patches.v1_0.apply_permission_deltas
	# snapshots each site's own standard rows and applies only this app's
	# deltas on top. (P2-U1)
	{
		# "Approved" and "Rejected" already exist as shared Workflow State
		# records (HRMS's own Leave Application workflow uses them) --
		# reused by name on the transitions below, not exported here, so
		# this app never claims ownership of another app's record. "Draft"
		# and "Pending Approval" are the Timesheet workflow's; "Pending
		# Manager" and "Pending HR" are the attendance request's two
		# pending steps (P3-KTD6). "Sent Back" is P4-KTD1: it carries the
		# recoverable meaning "Rejected" used to carry on both workflows,
		# which frees "Rejected" to mean a final no. "Cancelled" is plan
		# 2026-10-04-003 KTD2: HR's exit from an Approved week, the one
		# docstatus-2 state on the Timesheet workflow. States before the
		# Workflows that link to them.
		"dt": "Workflow State",
		"filters": [
			[
				"name",
				"in",
				[
					"Draft",
					"Pending Approval",
					"Pending Manager",
					"Pending HR",
					"Sent Back",
					"Waiting on Employee",
					"Cancelled",
				],
			]
		],
	},
	# Timesheet Approval (KTD7) and Attendance Request Approval (P3-KTD6),
	# each carrying the four outcomes of P4-KTD1 (Timesheet has three --
	# P4-KTD2), plus Recall and Cancel on the timesheet (plan
	# 2026-10-04-003 U1).
	#
	# Why every HR Manager transition keeps `allow_self_approval: 1` and a
	# `user_id != frappe.session.user` condition instead (P4-R8): Frappe's
	# own self-approval check is `user != doc.owner`
	# (`frappe.model.workflow.has_approval_access`), and `owner` is the login
	# that *created* the record -- which for a request or a week HR raised on
	# somebody's behalf is HR itself. With `allow_self_approval: 0` an HR
	# Manager could not decide any record they had filed for someone else.
	# The condition asks the question the rule actually means -- is this the
	# requester's own record -- and `events.timesheet_before_submit` and
	# `events.attendance_request_before_submit` ask it again on the raw
	# `frappe.client.submit` route the fixture never sees. The Employee-role
	# (line manager) transitions keep `allow_self_approval: 0`, where `owner`
	# genuinely is the employee -- with one exception, `Recall`, where
	# `allow_self_approval: 1` is what lets the employee move their own week
	# and the condition is what keeps it from anybody else (KTD1).
	{
		"dt": "Workflow",
		"filters": [["document_type", "in", ["Timesheet", "Attendance Request", "HR Request"]]],
	},
	{
		# Likewise "Approve" and "Reject" already exist as shared Workflow
		# Action Master records; "Submit", "Edit", "Send Back" and
		# "Send to HR" are this app's own. "Recall" and "Cancel" are plan
		# 2026-10-04-003 U1 (R5, KTD2).
		"dt": "Workflow Action Master",
		"filters": [
			[
				"name",
				"in",
				["Submit", "Edit", "Send Back", "Send to HR", "Pick up", "Need info", "Done", "Recall", "Cancel"],
			]
		],
	},
	# P4-KTD7a: `helixhr_decision_reason` on the two workflow kinds, at
	# permlevel 1 so only the roles `apply_permission_deltas` names can read
	# or write it. Module-scoped like every other fixture here.
	{"dt": "Custom Field", "filters": [["module", "=", "HelixHR"]]},
	{
		# ERPNext's Timesheet requires Activity Type on every row at
		# submit time (erpnext/projects/doctype/timesheet/timesheet.py),
		# but a headless install seeds none (same class of gap as Gender
		# and Warehouse Type -- see docs/runbook.md) and R17 doesn't ask
		# the portal to expose the field at all. save_my_week always uses
		# this one fixed value.
		"dt": "Activity Type",
		"filters": [["name", "=", "General"]],
	},
	{"dt": "Notification", "filters": [["module", "=", "HelixHR"]]},
]

# Document Events
# ---------------

doc_events = {
	"Timesheet": {
		"on_update": "helixhr.events.timesheet_on_update",
		"before_submit": "helixhr.events.timesheet_before_submit",
		# Plan 2026-10-02-001 U4: `helixhr_pending_since`, on save and db_set.
		"on_change": "helixhr.events.stamp_pending_since",
	},
	# Plan 2026-10-04-003 U3: the change request's arrival notice, and the
	# same pending-since stamp the other approval kinds carry.
	"HelixHR Timesheet Change": {
		"after_insert": "helixhr.events.timesheet_change_after_insert",
		"on_change": "helixhr.events.stamp_pending_since",
	},
	# Plan 2026-10-31-001 U8: HR hears a roster request arrive and the
	# manager hears how it ended; pending-since like every approval kind.
	"HelixHR Roster Change": {
		"on_change": [
			"helixhr.events.stamp_pending_since",
			"helixhr.events.roster_change_on_change",
		],
	},
	"File": {
		"before_insert": "helixhr.events.file_before_insert",
	},
	# Plan 2026-11-03-001 R19 / review B2: an Employee's history never holds
	# a full bank or ID value. Fails closed.
	"Version": {
		"before_insert": "helixhr.events.version_before_insert",
	},
	# Plan 2026-11-01-001 U1 (R2): billable and "Open to everyone" never
	# become true together, Desk included.
	"Project": {
		"validate": "helixhr.events.project_validate",
	},
	# P2-U7 step 6. A pending Timesheet is reachable by its approver through
	# a DocShare, and `reports_to` is what decides who the approver is -- so
	# a reassignment that does not move the share leaves the old manager
	# holding write and submit on a week that is no longer theirs.
	# Plan 2026-09-30-001 R6: `before_save` hides a private photo from
	# ERPNext's Employee -> User image sync; `on_update` puts it back.
	# Plan 2026-10-07-001: `validate` derives the three approver fields from
	# `reports_to`, so leave, shift and expense follow the same manager.
	# Plan 2026-10-08-001 U1: a company's own time zone must be a real one.
	"Company": {
		"validate": "helixhr.events.company_validate",
		# Plan 2026-10-19-001 KTD1: assignment rows' scope_key follows a rename.
		"after_rename": "helixhr.events.company_after_rename",
	},
	"Employee": {
		"validate": "helixhr.events.employee_validate",
		"before_save": "helixhr.events.employee_before_save",
		"on_update": "helixhr.events.employee_on_update",
		"after_insert": "helixhr.events.employee_after_insert",
	},
	# Plan 2026-10-19-001 R4: a disabled login reaches nothing, so disabling
	# one expires the exports it could no longer request.
	"User": {
		"on_update": "helixhr.events.user_on_update",
	},
	# P2-U4 / P2-KTD6. The employee-facing "HR replied" event. A fixture
	# Notification watches one field on a Value Change and the existing one
	# watches `status`, so a reply written without a status change produced
	# no notification and therefore no obligation the employee could clear.
	"HR Request": {
		"after_insert": "helixhr.events.hr_request_after_insert",
		"validate": "helixhr.events.hr_request_validate",
		"on_update": "helixhr.events.hr_request_on_update",
	},
	# P4-U2 / P4-R8, P4-R8a. Leave has no Workflow, so the only guard on the
	# raw submit route -- Desk, `frappe.client.submit`, the `submit=1`
	# DocShare HRMS grants the approver -- is this hook: nobody approves their
	# own leave, and nobody but HR approves one that is in the HR stage.
	# `validate` is the same rule on the route that never submits: a send back
	# is `status = "Rejected"` at docstatus 0, which is a save.
	"Leave Application": {
		"validate": "helixhr.events.leave_application_validate",
		"before_submit": "helixhr.events.leave_application_before_submit",
		# P5-U10. The manager's arrival notice -- unlike Timesheet and
		# Attendance Request, filing a leave application is the insert
		# itself, not a later workflow-state move.
		"after_insert": "helixhr.events.leave_application_after_insert",
		# Plan 2026-10-02-001 U9 / KTD8a: the templated leave emails. Send to
		# HR is a `db_set`, which runs only `on_change`.
		"on_update": "helixhr.events.leave_application_on_update",
		"on_submit": "helixhr.events.leave_application_on_submit",
		"on_cancel": "helixhr.events.leave_application_on_cancel",
		"on_change": [
			"helixhr.events.stamp_pending_since",
			"helixhr.events.leave_application_on_change",
		],
	},
	# P3-KTD8 / P4-KTD5. Frappe does not enforce a workflow state's
	# `allow_edit` on the server, so the attendance approval carries its
	# rules as doc events: a field freeze outside Draft, the manager's
	# DocShare (with `submit`, since P4 made their Approve the submit) while
	# Pending Manager, who may submit and from which stored state, and a
	# delete that follows the same states as the portal's withdraw.
	# P4-U6 / P4-R18 / P4-KTD10. Frappe cannot unregister HRMS's daily
	# reminder job, so a HelixHR template picked while the matching HRMS
	# checkbox is still ticked means two emails for the same event, every
	# morning. Refused here, where HR creates it; preflight is the backstop.
	"HR Settings": {
		"validate": "helixhr.events.hr_settings_validate",
	},
	"Attendance Request": {
		"validate": "helixhr.events.attendance_request_validate",
		"on_update": "helixhr.events.attendance_request_on_update",
		"before_submit": "helixhr.events.attendance_request_before_submit",
		"on_trash": "helixhr.events.attendance_request_on_trash",
		"on_change": "helixhr.events.stamp_pending_since",
	},
}

# Generators
# ----------

# automatically create page for each record of this doctype
# website_generators = ["Web Page"]

# automatically load and sync documents of this doctype from downstream apps
# importable_doctypes = [doctype_1]

# Jinja
# ----------

# add methods and filters to jinja environment
# Plan 2026-10-17-001 U12: the HelixHR Notification fixture's dates and state words.
jinja = {
	"methods": ["helixhr.events.helixhr_date", "helixhr.events.helixhr_state_words"],
}

# Installation
# ------------

# before_install = "helixhr.install.before_install"

# `bench new-site --install-app` marks every patch as already applied
# without running it (frappe.installer.set_all_patches_as_completed), so a
# fresh install never runs patches/v1_0/apply_permission_deltas or
# report_unsubmitted_approved_leave -- both mutate data, not schema, and
# `bench migrate` is the only other place either would run. See
# helixhr/install.py for the full account; this is the fix for CI's first
# real failure (P2-R26/P2-AE9 across the whole suite on a site nothing had
# ever migrated).
after_install = "helixhr.install.after_install"

# Uninstallation
# ------------

# before_uninstall = "helixhr.uninstall.before_uninstall"
# after_uninstall = "helixhr.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "helixhr.utils.before_app_install"
# after_app_install = "helixhr.utils.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

# before_app_uninstall = "helixhr.utils.before_app_uninstall"
# after_app_uninstall = "helixhr.utils.after_app_uninstall"

# Build
# ------------------
# To hook into the build process

# after_build = "helixhr.build.after_build"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "helixhr.notifications.get_notification_config"

# Permissions
# -----------
# Permissions evaluated in scripted ways.
#
# P2-R19 / P2-AE2: HelixHR Document Link is scoped to global links plus the
# reader's own company, and both halves are registered -- the query
# condition covers every list-shaped route (frappe.client.get_list,
# /api/resource, report view, export) and the controller check covers every
# single-document route (frappe.client.get, print, the Desk form). A
# browser-side filter is not a boundary; these are.

# P7-U1: Project and Task carry a plain DocPerm grant for HelixHR Delivery
# Manager and no scope of their own -- ERPNext ships no permission-query-conditions
# for either doctype, so an unpaired grant would be unscoped over every REST
# route (KTD8). Both point at the same module because the rule -- "which
# projects does this caller administer" -- is one definition, not two.
permission_query_conditions = {
	"HR Request": "helixhr.helixhr.doctype.hr_request.hr_request.get_permission_query_conditions",
	"HelixHR Document Link": (
		"helixhr.helixhr.doctype.helixhr_document_link.helixhr_document_link"
		".get_permission_query_conditions"
	),
	"Project": "helixhr.project_permissions.get_permission_query_conditions",
	"Task": "helixhr.project_permissions.get_permission_query_conditions",
}

has_permission = {
	"HR Request": "helixhr.helixhr.doctype.hr_request.hr_request.has_permission",
	"HelixHR Document Link": (
		"helixhr.helixhr.doctype.helixhr_document_link.helixhr_document_link.has_permission"
	),
	"Project": "helixhr.project_permissions.has_permission",
	"Task": "helixhr.project_permissions.has_permission",
}

# Document Events
# ---------------
# Hook on document methods and events

# doc_events = {
# 	"*": {
# 		"on_update": "method",
# 		"on_cancel": "method",
# 		"on_trash": "method"
# 	}
# }

# Scheduled Tasks
# ---------------

# P3-U4 step 2a / P3-KTD15 / P3-R28. Punch coordinates have a retention
# period, and this is what enforces it. The job is idle until the site config
# key `helixhr_checkin_location_retention_days` is set; preflight warns while
# it is unset. Daily rather than hourly: the period is measured in days, so
# an hourly pass would do the same work 24 times.
# P4-U6 / P4-KTD10 / P4-R15. The birthday and work-anniversary emails HR
# words themselves, from an Email Template. Idle until HR picks a template on
# HR Settings, and it runs *beside* HRMS's own daily reminder job rather than
# replacing it -- Frappe merges scheduler hooks across apps and offers no
# removal, so having both senders on for one event is the thing
# `events.hr_settings_validate` and preflight guard against.
# Plan 2026-10-02-001 U11 / KTD13: the overdue digest's dated rerun guard
# (per company since 2026-10-29) must survive `clear-cache` and `bench
# migrate`; it expires on its own.
# Plan 2026-10-04-004 U1: the same guard, per (event, company, day), for
# the celebration senders -- per-company settings multiply the blast radius
# of a hand-run `bench execute`. Plan 2026-10-15-002 KTD6: the manual
# timesheet reminder's 24h per-(approver, company) claim too.
persistent_cache_keys = [
	"helixhr-overdue-digest|*",
	"helixhr-celebration|*",
	"helixhr-timesheet-reminder|*",
	"helixhr-leave-today|*",
]

scheduler_events = {
	"daily": [
		"helixhr.tasks.null_stale_checkin_coordinates",
	],
	# Plan 2026-10-08-001 U2: on the hour and half hour, so each company is
	# mailed at *its own* midnight (whole- and half-hour zones: Chicago, IST)
	# and a failed send retries 30 minutes later. A tick with nobody due is
	# one small query (`reminders._due`); each send is claimed once per
	# company-local day on the reminder row.
	"cron": {
		"0,30 * * * *": [
			"helixhr.reminders.send_celebration_reminders",
			"helixhr.reminders.send_holiday_reminders",
			# Plan 2026-10-22-001 U3 (KTD6): a leaving applies at its own
			# company's midnight, and a failed one retries every tick.
			"helixhr.tasks.apply_due_leavings",
			# Since 2026-10-29: each company's overdue digest at its own
			# midnight, guarded per (company, local day).
			"helixhr.reminders.send_overdue_digests",
			# Each company's who-is-on-leave email to HR Managers at its own
			# midnight, off until HR switches it on in Email templates.
			"helixhr.reminders.send_leave_today_digests",
		],
	},
	# Off by default -- helixhr.telemetry.send_ping is a no-op until an
	# operator sets both helixhr_telemetry_enabled and helixhr_telemetry_url
	# (docs/deployment.md).
	"weekly": [
		"helixhr.telemetry.send_ping",
	],
}

# scheduler_events = {
# 	"all": [
# 		"helixhr.tasks.all"
# 	],
# 	"daily": [
# 		"helixhr.tasks.daily"
# 	],
# 	"hourly": [
# 		"helixhr.tasks.hourly"
# 	],
# 	"weekly": [
# 		"helixhr.tasks.weekly"
# 	],
# 	"monthly": [
# 		"helixhr.tasks.monthly"
# 	],
# }

# Testing
# -------

# before_tests = "helixhr.install.before_tests"

# Extend DocType Class
# ------------------------------
#
# Specify custom mixins to extend the standard doctype controller.
# extend_doctype_class = {
# 	"Task": "helixhr.custom.task.CustomTaskMixin"
# }

# Overriding Methods
# ------------------------------
#
# The Microsoft Entra ID callback: Frappe's own login, then the portal's
# landing rule -- Frappe's OAuth path skips `get_website_user_home_page`
# and drops employees on Desk. Same URL, so the Azure redirect URI is
# unchanged. See `helixhr.api.login_via_office365`.
override_whitelisted_methods = {
	"frappe.integrations.oauth2_logins.login_via_office365": "helixhr.api.login_via_office365",
}

# override_whitelisted_methods = {
# 	"frappe.desk.doctype.event.event.get_events": "helixhr.event.get_events"
# }
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
# override_doctype_dashboards = {
# 	"Task": "helixhr.task.get_dashboard_data"
# }

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

# Ignore links to specified DocTypes when deleting documents
# -----------------------------------------------------------

# ignore_links_on_delete = ["Communication", "ToDo"]

# Request Events
# ----------------
# P2-U9 steps 5 and 8. Frappe version-16 sets no security headers of its own
# (the only Content-Security-Policy in the framework is the Web Form's
# frame-ancestors header), so nosniff, Referrer-Policy, Permissions-Policy,
# frame-ancestors and -- over HTTPS only -- HSTS are set here, for every
# response this site serves rather than only the portal's own routes. The
# same hook forces a download disposition (and `Cache-Control: no-store`) on
# files attached to an HR Request or a HelixHR Document Link, which is the one
# thing that cannot be done from `helixhr.api`: a `/private/files/...` request
# is served before any whitelisted method runs. It also adds the portal shell's
# Report-Only Content-Security-Policy (see docs/architecture.md, "Portal shell
# policy"); the `before_request` hook below keeps tracebacks out of portal API
# responses.
#
# Every header is set with `setdefault`, so a reverse proxy that already sets
# a stricter value keeps it.

after_request = ["helixhr.utils.set_security_headers"]

before_request = ["helixhr.utils.suppress_portal_tracebacks"]

# Job Events
# ----------
# before_job = ["helixhr.utils.before_job"]
# after_job = ["helixhr.utils.after_job"]

# User Data Protection
# --------------------

# user_data_fields = [
# 	{
# 		"doctype": "{doctype_1}",
# 		"filter_by": "{filter_by}",
# 		"redact_fields": ["{field_1}", "{field_2}"],
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_2}",
# 		"filter_by": "{filter_by}",
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_3}",
# 		"strict": False,
# 	},
# 	{
# 		"doctype": "{doctype_4}"
# 	}
# ]

# Authentication and authorization
# --------------------------------

# auth_hooks = [
# 	"helixhr.auth.validate"
# ]

# Automatically update python controller files with type annotations for this app.
# export_python_type_annotations = True

# Plan 2026-10-04-001 KTD10 / resolved decision 4: report export audit rows
# are kept a year; their files only 7 days (`HelixHRReportExport.clear_old_logs`).
default_log_clearing_doctypes = {"HelixHR Report Export": 365}

# Translation
# ------------
# List of apps whose translatable strings should be excluded from this app's translations.
# ignore_translatable_strings_from = []

