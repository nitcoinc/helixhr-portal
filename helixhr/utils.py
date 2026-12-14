import io
import os
import re
import zipfile
from contextlib import contextmanager
from urllib.parse import quote

import frappe
from frappe import _

# The request category the Profile page files corrections under. Seeded by
# `patches/v1_0/seed_profile_correction_category`; HR may reroute or retire it.
PROFILE_CORRECTION_CATEGORY = "Profile correction"

# The only Employee fields the portal lets an employee change themselves
# (R9). Everything else on Employee sits behind permlevel 1 or 2 (U5
# fixtures) -- this list is a second, independent gate in front of
# `update_my_profile` so a caller can never widen what gets written just by
# adding another keyword argument.
PROFILE_EDITABLE_FIELDS = (
	"cell_number",
	"personal_email",
	"current_address",
	"permanent_address",
	"person_to_be_contacted",
	"emergency_phone_number",
	"relation",
)

# Plan 2026-10-02-001 U13 / KTD14: the HR-locked Employee fields an employee
# may *propose* a new value for through a "Profile correction" request, with
# the plain-language label the notices and refusals use. Bank details only;
# each further field is an HR policy call, not an implementation choice.
PROFILE_CORRECTABLE_FIELDS = {
	"bank_name": "bank name",
	"bank_ac_no": "bank account number",
	"iban": "IBAN",
}
# R30: Done on a correction is refused this long after a personal email change.
CORRECTION_EMAIL_HOLD_HOURS = 72


# --- The employee's own profile (plan 2026-09-29-001, U3) -----------------
#
# Everything `api.get_my_profile` may return, by tab, named field by field.
# The projection reads HR-only (permlevel 2) fields on the owner's behalf, so
# this allow-list and `PROFILE_MASKED_FIELDS` are the whole boundary: a field
# is on the page only if it is named here. Fields a site does not have (the
# India payroll fields, say) are skipped. Never here: `ctc`, salary currency,
# payroll cost center, advance accounts, health details, exit fields.
PROFILE_SECTION_FIELDS = {
	"personal": (
		"salutation",
		"first_name",
		"middle_name",
		"last_name",
		"employee_number",
		"gender",
		"date_of_birth",
		"marital_status",
		"blood_group",
		"date_of_joining",
		"status",
	),
	"job": (
		"company",
		"department",
		"designation",
		"grade",
		"employment_type",
		"branch",
		"reports_to",
		"final_confirmation_date",
		"contract_end_date",
		"notice_number_of_days",
		"date_of_retirement",
		"default_shift",
		"holiday_list",
		"leave_approver",
		"expense_approver",
		"shift_request_approver",
	),
	"contact": (
		*PROFILE_EDITABLE_FIELDS,
		"company_email",
		"prefered_contact_email",
		"current_accommodation_type",
		"permanent_accommodation_type",
	),
	"history": ("family_background",),
	"bank": (
		"salary_mode",
		"bank_name",
		"bank_ac_no",
		"ifsc_code",
		"micr_code",
		"iban",
		"pan_number",
		"provident_fund_account",
		"passport_number",
		"date_of_issue",
		"valid_upto",
		"place_of_issue",
		"health_insurance_provider",
		"health_insurance_no",
	),
}

# Plan 2026-11-03-001 KTD11/KTD12: every Bank & IDs field an employee may
# change from the Profile page, as one batch. A first-time fill writes them
# elevated, so this is the whole allow-list -- `PROFILE_EDITABLE_FIELDS` is not
# widened and no permlevel is lowered.
PROFILE_SELF_SERVICE_FIELDS = PROFILE_SECTION_FIELDS["bank"]

# KTD11: routing is per group. A group with any field on file goes to HR
# whole, so a new bank name is never paired with an old account number.
PROFILE_CHANGE_GROUPS = {
	"bank": ("salary_mode", "bank_name", "bank_ac_no", "ifsc_code", "micr_code", "iban"),
	"pan": ("pan_number",),
	"pf": ("provident_fund_account",),
	"passport": ("passport_number", "date_of_issue", "valid_upto", "place_of_issue"),
	"insurance": ("health_insurance_provider", "health_insurance_no"),
}
# Fix plan 2026-11-04-001 KTD6: India-only Employee fields a site may not
# have. Preflight only WARNs on a missing one -- the Bank & IDs first-fill
# core-field rule already skips fields the site lacks.
PROFILE_REGIONAL_FIELDS = frozenset({"ifsc_code", "micr_code", "pan_number", "provident_fund_account"})
# Fix plan 2026-11-04-001 KTD1: a payroll preference, not an identifier. HR
# pre-setting it says nothing about whether the group's details exist, so it
# never makes a group "filled".
PROFILE_STATE_EXCLUDED_FIELDS = frozenset({"salary_mode"})
PROFILE_CHANGE_GROUP_LABELS = {
	"bank": "Bank details",
	"pan": "PAN",
	"pf": "PF account",
	"passport": "Passport",
	"insurance": "Health insurance",
}
# Review B6: a partial first-time fill must carry these (those the site has).
PROFILE_FILL_CORE_FIELDS = {
	"bank": ("bank_name", "bank_ac_no", "ifsc_code"),
	"passport": PROFILE_CHANGE_GROUPS["passport"],
}
PROFILE_CHANGE_VALUE_MAX = 140


# Child tables, by the tab they render on, with the columns that may leave
# the server. External Work History's `salary` and `contact` are deliberately
# absent.
PROFILE_SECTION_TABLES = {
	"job": {"internal_work_history": ("branch", "department", "designation", "from_date", "to_date")},
	"history": {
		"education": ("school_univ", "qualification", "level", "year_of_passing", "class_per", "maj_opt_subj"),
		"external_work_history": ("company_name", "designation", "address", "total_experience"),
	},
}

# Link-to-User fields, shown by the person's name rather than their login.
PROFILE_USER_LINK_FIELDS = frozenset({"leave_approver", "expense_approver", "shift_request_approver"})

# Identifiers that reach the browser only as their last four characters.
PROFILE_MASKED_FIELDS = frozenset(
	{"bank_ac_no", "iban", "pan_number", "provident_fund_account", "passport_number", "health_insurance_no"}
)

# Plain-language labels where Frappe's own reads as Frappe (design-system
# copy rule) or is simply unclear to an employee.
PROFILE_LABELS = {
	"branch": "Location",
	"bank_ac_no": "Bank account",
	"prefered_contact_email": "Preferred contact email",
	"current_accommodation_type": "Current address is",
	"permanent_accommodation_type": "Permanent address is",
	"valid_upto": "Valid until",
	"notice_number_of_days": "Notice period (days)",
	"final_confirmation_date": "Confirmation date",
	"school_univ": "School / university",
	"class_per": "Grade / percentage",
	"maj_opt_subj": "Subjects",
	"company_name": "Company",
	"health_insurance_no": "Health insurance number",
}


def mask_identifier(value):
	"""`••••1234` for an identifier, never more than its last four
	characters; one of four characters or fewer is masked whole. None stays
	None so the page can say "Not recorded"."""
	text = "" if value is None else str(value).strip()
	if not text:
		return None
	return "••••" if len(text) <= 4 else f"••••{text[-4:]}"


def profile_display_value(field, value):
	"""What a screen, notice or response may show of a Bank & IDs value:
	masked for an identifier, the value itself for the rest (KTD9)."""
	if field in PROFILE_MASKED_FIELDS:
		return mask_identifier(value)
	text = "" if value is None else str(value).strip()
	return text or None


def profile_field_label(field):
	"""The label a profile change row, notice and refusal use for `field`."""
	return PROFILE_LABELS.get(field) or frappe.get_meta("Employee").get_label(field) or field


# --- Portal email events and the HelixHR template sandbox (plan 2026-10-02-001 U8) ---
#
# KTD6: `frappe.render_template(restrict_globals=True)` is not a sandbox -- its
# safe globals still read any record, it prints unknown names literally
# (`DebugUndefined`), and `guess_is_path` loads a one-line `*.html` string as
# a file. Every editable email therefore renders through the environment
# below: jinja2's `ImmutableSandboxedEnvironment` (jinja2 ships with Frappe),
# empty globals, `StrictUndefined`, no loader, `from_string` only, and a
# context holding nothing but the event's declared variables as plain values.
#
# KTD7: event definitions live here; a `HelixHR Message Template` row exists
# only for a customised (`is_enabled=1`) or switched-off (`is_enabled=0`)
# event. No row means the default below. Locked events ignore Off, keep their
# developer-owned subject and core sentence, and use the row's body only as an
# optional extra paragraph.

SHARED_TEMPLATE_VARIABLES = {
	"company": ("Your company's name", "HelixHR Demo Ltd"),
	"portal_url": ("Link to the portal", "https://hr.example.com/helixhr"),
	"logo_url": ("Company logo address (may be empty)", "https://hr.example.com/files/logo.png"),
	"recipient_first_name": ("First name of the person receiving the email", "Priya"),
}

_LEAVE_VARIABLES = {
	"employee_name": ("Who asked for the leave", "Arjun Rao"),
	"leave_type": ("Leave type", "Casual Leave"),
	"from_date": ("First day", "12-10-2026"),
	"to_date": ("Last day", "14-10-2026"),
	"days": ("Number of days", 3),
	"half_day": ("Whether it is a half day", False),
	"reason": ("The employee's reason (may be empty)", "Family function"),
	"balance_after": ("Balance left if approved", 9),
	"action_url": ("Link to open the request", "https://hr.example.com/helixhr/approvals"),
}
_DECISION = {
	"approver_name": ("Who decided", "Meera Shah"),
	"decision_note": ("The approver's note (may be empty)", "Enjoy the break"),
}
_DATES = {key: _LEAVE_VARIABLES[key] for key in ("leave_type", "from_date", "to_date")}
# Plan 2026-11-03-001 KTD14: the bank notices list every detail of a
# multi-field change; one detail keeps the original single sentence.
_SAMPLE_PROFILE_CHANGES = [{"label": "Bank account number", "masked_new_value": "••••1234", "state": "sent to HR"}]
_PROFILE_CHANGES_CORE = (
	"{% if changes|length > 1 %}:</p><ul>{% for change in changes %}"
	"<li>{{ change.label }}: {{ change.masked_new_value }} ({{ change.state }})</li>"
	"{% endfor %}</ul><p>{% else %} to {{ masked_new_value }}.{% endif %}"
)
_SAMPLE_ITEMS = [
	{
		"kind": "Leave",
		"title": "Casual Leave, 12-10-2026",
		"employee_name": "Arjun Rao",
		"age_days": 3,
		"url": "https://hr.example.com/helixhr/approvals",
	},
]

# Event key -> label, audience, variables {name: (description, sample)},
# default subject and body, optional action label, locked flag and (locked
# only) the developer-owned core sentence. The appendix of the plan is the
# catalog; U9/U11/U13 wire the sends.
NOTIFICATION_EVENTS = {
	"leave_submitted": {
		"label": "New leave request",
		"audience": "Approver",
		"variables": _LEAVE_VARIABLES,
		"subject": "Leave request from {{ employee_name }}: {{ leave_type }}",
		"body": (
			"<p>Hi {{ recipient_first_name }},</p>"
			"<p>{{ employee_name }} asked for {{ leave_type }}: {{ days }} day(s),"
			" {{ from_date }} to {{ to_date }}{% if half_day %} (half day){% endif %}.</p>"
			"{% if reason %}<p>Reason: {{ reason }}</p>{% endif %}"
			"{% if balance_after %}<p>Balance after approval: {{ balance_after }}</p>{% endif %}"
		),
		"action_label": "Review request",
	},
	"leave_for_hr": {
		"label": "Leave waiting for HR",
		"audience": "HR",
		"variables": {**_LEAVE_VARIABLES, "manager_name": ("The employee's manager", "Meera Shah")},
		"subject": "Leave for HR: {{ employee_name }}, {{ leave_type }}",
		"body": (
			"<p>Hi {{ recipient_first_name }},</p>"
			"<p>{{ employee_name }}'s {{ leave_type }} ({{ days }} day(s), {{ from_date }} to {{ to_date }})"
			" is waiting for HR.{% if manager_name %} Manager: {{ manager_name }}.{% endif %}</p>"
			"{% if reason %}<p>Reason: {{ reason }}</p>{% endif %}"
		),
		"action_label": "Review request",
	},
	"leave_approved": {
		"label": "Leave approved",
		"audience": "Employee",
		"variables": {
			**_DATES,
			"days": _LEAVE_VARIABLES["days"],
			**_DECISION,
			"balance_after": _LEAVE_VARIABLES["balance_after"],
		},
		"subject": "Your {{ leave_type }} was approved",
		"body": (
			"<p>Hi {{ recipient_first_name }},</p>"
			"<p>{{ approver_name }} approved your {{ leave_type }}: {{ days }} day(s),"
			" {{ from_date }} to {{ to_date }}.</p>"
			"{% if decision_note %}<p>Note: {{ decision_note }}</p>{% endif %}"
			"{% if balance_after %}<p>Balance after: {{ balance_after }}</p>{% endif %}"
		),
	},
	"leave_rejected": {
		"label": "Leave declined",
		"audience": "Employee",
		"variables": {**_DATES, **_DECISION},
		"subject": "Your {{ leave_type }} was declined",
		"body": (
			"<p>Hi {{ recipient_first_name }},</p>"
			"<p>{{ approver_name }} declined your {{ leave_type }} for {{ from_date }} to {{ to_date }}.</p>"
			"{% if decision_note %}<p>Note: {{ decision_note }}</p>{% endif %}"
		),
	},
	"leave_sent_back": {
		"label": "Leave sent back",
		"audience": "Employee",
		"variables": {**_DATES, **_DECISION, "action_url": _LEAVE_VARIABLES["action_url"]},
		"subject": "Your {{ leave_type }} needs a change",
		"body": (
			"<p>Hi {{ recipient_first_name }},</p>"
			"<p>{{ approver_name }} sent back your {{ leave_type }} for {{ from_date }} to {{ to_date }}.</p>"
			"{% if decision_note %}<p>Note: {{ decision_note }}</p>{% endif %}"
		),
		"action_label": "Open request",
	},
	"leave_cancelled": {
		"label": "Leave cancelled",
		"audience": "Employee",
		"variables": {
			**_DATES,
			"days": _LEAVE_VARIABLES["days"],
			"cancelled_by": ("Who cancelled it", "Meera Shah"),
		},
		"subject": "Your {{ leave_type }} was cancelled",
		"body": (
			"<p>Hi {{ recipient_first_name }},</p>"
			"<p>{{ cancelled_by }} cancelled your {{ leave_type }}: {{ days }} day(s),"
			" {{ from_date }} to {{ to_date }}.</p>"
		),
	},
	"timesheet_for_hr": {
		"label": "Timesheet waiting for HR",
		"audience": "HR",
		"variables": {
			"employee_name": _LEAVE_VARIABLES["employee_name"],
			"week_label": ("The week", "5 to 11 Oct 2026"),
			"total_hours": ("Hours on the timesheet", 40),
			"action_url": _LEAVE_VARIABLES["action_url"],
		},
		"subject": "Timesheet for HR: {{ employee_name }}, {{ week_label }}",
		"body": (
			"<p>Hi {{ recipient_first_name }},</p>"
			"<p>{{ employee_name }}'s timesheet for {{ week_label }} ({{ total_hours }} hours) is waiting for HR.</p>"
		),
		"action_label": "Review timesheet",
	},
	"timesheet_decided": {
		"label": "Timesheet decided",
		"audience": "Employee",
		"variables": {
			"week_label": ("The week", "5 to 11 Oct 2026"),
			"total_hours": ("Hours on the timesheet", 40),
			"state": ("What happened to it", "approved"),
			**_DECISION,
		},
		"subject": "Your timesheet for {{ week_label }} was {{ state }}",
		"body": (
			"<p>Hi {{ recipient_first_name }},</p>"
			"<p>{{ approver_name }} {{ state }} your timesheet for {{ week_label }} ({{ total_hours }} hours).</p>"
			"{% if decision_note %}<p>Note: {{ decision_note }}</p>{% endif %}"
		),
	},
	"timesheet_recalled": {
		"label": "Week recalled",
		"audience": "Approver",
		"variables": {
			"employee_name": _LEAVE_VARIABLES["employee_name"],
			"week_label": ("The week", "5 to 11 Oct 2026"),
		},
		"subject": "{{ employee_name }} recalled their week: {{ week_label }}",
		"body": (
			"<p>Hi {{ recipient_first_name }},</p>"
			"<p>{{ employee_name }} took back their timesheet for {{ week_label }} before you decided it."
			" It is no longer waiting for you.</p>"
		),
	},
	"timesheet_change_requested": {
		"label": "Change request on an approved week",
		"audience": "Approver",
		"variables": {
			"employee_name": _LEAVE_VARIABLES["employee_name"],
			"week_label": ("The week", "5 to 11 Oct 2026"),
			"comment": ("What the employee asked to change", "Tuesday should be 6 hours, not 2"),
			"action_url": _LEAVE_VARIABLES["action_url"],
		},
		"subject": "Change request: {{ employee_name }}, {{ week_label }}",
		"body": (
			"<p>Hi {{ recipient_first_name }},</p>"
			"<p>{{ employee_name }} asked to change their approved timesheet for {{ week_label }}:</p>"
			"<p>“{{ comment }}”</p>"
		),
		"action_label": "Review request",
	},
	"timesheet_change_decided": {
		"label": "Change request decided",
		"audience": "Employee",
		"variables": {
			"week_label": ("The week", "5 to 11 Oct 2026"),
			"state": ("What happened to it", "accepted"),
			**_DECISION,
		},
		"subject": "Your change request for {{ week_label }} was {{ state }}",
		"body": (
			"<p>Hi {{ recipient_first_name }},</p>"
			"{% if state == 'accepted' %}"
			"<p>{{ approver_name }} accepted your change request for {{ week_label }}."
			" The week is back with you as a draft -- edit it and send it again.</p>"
			"{% else %}"
			"<p>{{ approver_name }} declined your change request for {{ week_label }}."
			" The week stays as it was.</p>"
			"{% if decision_note %}<p>Note: {{ decision_note }}</p>{% endif %}"
			"{% endif %}"
		),
	},
	# Plan 2026-10-31-001 U8 / R20: a manager's roster request reaches the HR
	# Managers of its company, and its outcome reaches the manager.
	"roster_change_submitted": {
		"label": "Roster change request",
		"audience": "HR",
		"variables": {
			"manager_name": ("The manager who asked", "Meera Shah"),
			"people": ("Who the changes are for", "Arjun Rao, Priya Nair"),
			"change_count": ("How many shift changes", 3),
			"note": ("The manager's note (may be empty)", "Cover for the holiday week"),
			"action_url": _LEAVE_VARIABLES["action_url"],
		},
		"subject": "Roster change request from {{ manager_name }}",
		"body": (
			"<p>Hi {{ recipient_first_name }},</p>"
			"<p>{{ manager_name }} asked for {{ change_count }} shift change(s) for {{ people }}."
			" It is waiting for HR.</p>"
			"{% if note %}<p>Note: {{ note }}</p>{% endif %}"
		),
		"action_label": "Review request",
	},
	"roster_change_decided": {
		"label": "Roster change request decided",
		"audience": "Manager",
		"variables": {
			"people": ("Who the changes are for", "Arjun Rao, Priya Nair"),
			"state": ("What happened to it", "approved"),
			"approver_name": ("Who decided (empty when it was withdrawn automatically)", "Meera Shah"),
			"decision_note": ("HR's note, or why it came back (may be empty)", "Arjun's shift changed first"),
			"action_url": ("Link to the roster", "https://hr.example.com/helixhr/roster"),
		},
		"subject": "Your roster change request was {{ state }}",
		"body": (
			"<p>Hi {{ recipient_first_name }},</p>"
			"{% if approver_name %}"
			"<p>{{ approver_name }} {{ state }} your roster change request for {{ people }}.</p>"
			"{% else %}"
			"<p>Your roster change request for {{ people }} was {{ state }}.</p>"
			"{% endif %}"
			"{% if state == 'sent back' %}"
			"<p>Reopen it as a draft on the roster, fix it and send it again.</p>"
			"{% endif %}"
			"{% if decision_note %}<p>Note: {{ decision_note }}</p>{% endif %}"
		),
		"action_label": "Open roster",
	},
	"attendance_for_hr": {
		"label": "Attendance request waiting for HR",
		"audience": "HR",
		"variables": {
			"employee_name": _LEAVE_VARIABLES["employee_name"],
			"date_range": ("The dates", "12-10-2026 to 13-10-2026"),
			"reason": ("The employee's reason (may be empty)", "On a client visit"),
			"action_url": _LEAVE_VARIABLES["action_url"],
		},
		"subject": "Attendance request for HR: {{ employee_name }}, {{ date_range }}",
		"body": (
			"<p>Hi {{ recipient_first_name }},</p>"
			"<p>{{ employee_name }}'s attendance request for {{ date_range }} is waiting for HR.</p>"
			"{% if reason %}<p>Reason: {{ reason }}</p>{% endif %}"
		),
		"action_label": "Review request",
	},
	"attendance_decided": {
		"label": "Attendance request decided",
		"audience": "Employee",
		"variables": {
			"date_range": ("The dates", "12-10-2026 to 13-10-2026"),
			"state": ("What happened to it", "approved"),
			**_DECISION,
		},
		"subject": "Your attendance request for {{ date_range }} was {{ state }}",
		"body": (
			"<p>Hi {{ recipient_first_name }},</p>"
			"<p>{{ approver_name }} {{ state }} your attendance request for {{ date_range }}.</p>"
			"{% if decision_note %}<p>Note: {{ decision_note }}</p>{% endif %}"
		),
	},
	"request_arrival": {
		"label": "New request",
		"audience": "Route role",
		"variables": {
			"employee_name": _LEAVE_VARIABLES["employee_name"],
			"category": ("Request category", "IT / Asset"),
			"subject": ("The request's subject", "Laptop replacement"),
			"action_url": ("Link to the requests queue", "https://hr.example.com/helixhr/requests"),
		},
		"subject": "New {{ category }} request: {{ subject }}",
		"body": "<p>A new {{ category }} request, “{{ subject }}”, is waiting for you.</p>",
		"action_label": "Open requests",
	},
	"request_status_changed": {
		"label": "Request status changed",
		"audience": "Employee",
		"variables": {
			"category": ("Request category", "IT / Asset"),
			"subject": ("The request's subject", "Laptop replacement"),
			"state": ("What happened to it", "is done"),
			"reason": ("HR's reason (may be empty)", "Replaced under warranty"),
		},
		"subject": "Your request {{ state }}: {{ subject }}",
		"body": "{% if reason %}{{ reason }}{% endif %}",
	},
	"request_reply": {
		"label": "Reply on a request",
		"audience": "Route role",
		"variables": {
			"employee_name": _LEAVE_VARIABLES["employee_name"],
			"category": ("Request category", "IT / Asset"),
			"subject": ("The request's subject", "Laptop replacement"),
			"reply_excerpt": ("The start of the reply", "Thanks, the old one is in the drawer."),
			"action_url": ("Link to the request", "https://hr.example.com/helixhr/requests/REQ-2026-00001?tab=work"),
		},
		"subject": "{{ employee_name }} replied: {{ subject }}",
		"body": (
			"<p>Hi {{ recipient_first_name }},</p>"
			"<p>{{ employee_name }} replied on their {{ category }} request “{{ subject }}”:</p>"
			"<blockquote>{{ reply_excerpt }}</blockquote>"
		),
		"action_label": "Open request",
	},
	# Plan 2026-10-15-003 KTD6: a comment on an open request, either way --
	# a handler to the employee, or the employee to the picker / handlers.
	# Correction requests send an empty excerpt (R11).
	"request_comment": {
		"label": "Comment on a request",
		"audience": "Employee or route role",
		"variables": {
			"author_name": ("Who commented", "Jane HR"),
			"category": ("Request category", "IT / Asset"),
			"subject": ("The request's subject", "Laptop replacement"),
			"comment_excerpt": ("The start of the comment (may be empty)", "I've checked this with finance."),
			"action_url": ("Link to the request", "https://hr.example.com/helixhr/requests/REQ-2026-00001?tab=work"),
		},
		"subject": "{{ author_name }} commented: {{ subject }}",
		"body": (
			"<p>Hi {{ recipient_first_name }},</p>"
			"<p>{{ author_name }} commented on the {{ category }} request “{{ subject }}”.</p>"
			"{% if comment_excerpt %}<blockquote>{{ comment_excerpt }}</blockquote>{% endif %}"
		),
		"action_label": "Open request",
	},
	"approval_overdue_digest": {
		"label": "Overdue approvals digest",
		"audience": "Approver",
		"variables": {
			"items": ("Overdue items: kind, title, employee_name, age_days, url", _SAMPLE_ITEMS),
			"count": ("How many items are overdue", 1),
		},
		"subject": "{{ count }} approval(s) waiting on you",
		"body": (
			"<p>Hi {{ recipient_first_name }},</p>"
			"<p>These are waiting on you longer than they should:</p><ul>"
			'{% for item in items %}<li>{{ item.kind }}: <a href="{{ item.url }}">{{ item.title }}</a>'
			" ({{ item.employee_name }}, {{ item.age_days }} day(s))</li>{% endfor %}</ul>"
		),
	},
	"hr_overdue_summary": {
		"label": "Overdue summary for HR",
		"audience": "HR",
		"variables": {
			"owners": (
				"Approvers with overdue items: owner_name, inactive, items",
				[{"owner_name": "Meera Shah", "inactive": False, "items": _SAMPLE_ITEMS}],
			),
			"count": ("How many items are overdue", 1),
		},
		"subject": "{{ count }} overdue approval(s) across the company",
		"body": (
			"<p>Hi {{ recipient_first_name }},</p>"
			"{% for owner in owners %}<p><strong>{{ owner.owner_name }}</strong>"
			"{% if owner.inactive %} (inactive){% endif %}</p><ul>"
			"{% for item in owner.items %}<li>{{ item.kind }}: {{ item.title }}"
			" ({{ item.age_days }} day(s))</li>{% endfor %}</ul>{% endfor %}"
		),
	},
	"hr_leave_today": {
		"label": "Who is on leave today (HR)",
		"audience": "HR",
		"default_enabled": False,
		"variables": {
			"company": ("The company these people work in", "Helix Inc"),
			"day": ("The day, written the way the portal writes dates", "14 Dec 2026"),
			"count": ("How many people are on leave", 1),
			"people": (
				"People on leave: employee_name, department, leave_type, half_day, to_date",
				[
					{
						"employee_name": "Arjun Rao",
						"department": "Support",
						"leave_type": "Casual Leave",
						"half_day": False,
						"to_date": "16 Dec 2026",
					}
				],
			),
		},
		"subject": "{{ count }} on leave in {{ company }} on {{ day }}",
		"body": (
			"<p>Hi {{ recipient_first_name }},</p>"
			"<p>These people are on leave in {{ company }} on {{ day }}:</p><ul>"
			"{% for person in people %}<li>{{ person.employee_name }}"
			"{% if person.department %} ({{ person.department }}){% endif %}: {{ person.leave_type }}"
			"{% if person.half_day %}, half day{% endif %}, until {{ person.to_date }}</li>{% endfor %}</ul>"
		),
	},
	# Plan 2026-10-15-002 U3 (R9, R13): HR's manual nudge about one
	# approver's pending timesheets, sent from the Timesheets tab.
	"timesheet_approval_reminder": {
		"label": "Timesheet approval reminder",
		"audience": "Approver",
		"variables": {
			"items": (
				"Pending timesheets: employee_name, week, age_days, url",
				[
					{
						"employee_name": "Arjun Rao",
						"week": "12 Oct 2026",
						"age_days": 4,
						"url": "https://hr.example.com/helixhr/approvals/timesheet/TS-2026-00001",
					}
				],
			),
			"count": ("How many timesheets are waiting", 1),
			"company": ("The company the timesheets belong to", "Helix Inc"),
			"sender_name": ("Who in HR sent the reminder", "Meera Shah"),
		},
		"subject": "{{ count }} timesheet(s) waiting for your approval",
		"body": (
			"<p>Hi {{ recipient_first_name }},</p>"
			"<p>{{ sender_name }} in HR asked us to remind you that these timesheets"
			" are waiting for your approval:</p><ul>"
			'{% for item in items %}<li><a href="{{ item.url }}">{{ item.employee_name }}, week of {{ item.week }}</a>'
			"{% if item.age_days is not none %} ({{ item.age_days }} day(s)){% endif %}</li>{% endfor %}</ul>"
		),
		"action_label": "Open approvals",
	},
	# Plan 2026-10-22-001 U1 (R7, KTD8): a new login's welcome, sent to the
	# company email. First name and company come in the context: the address
	# may not resolve through `session_company` yet.
	"employee_welcome": {
		"label": "Welcome to HelixHR",
		"audience": "Employee",
		"variables": {
			"login_email": ("The address they sign in with", "priya.sharma@example.com"),
			"action_url": ("Link to sign in", "https://hr.example.com/helixhr"),
		},
		"subject": "Welcome to {{ company }}: your HelixHR login is ready",
		"body": (
			"<p>Hi {{ recipient_first_name }},</p>"
			"<p>Your HelixHR account is ready. Sign in with your Microsoft work account,"
			" {{ login_email }}, to see your leave, timesheets and payslips.</p>"
		),
		"action_label": "Sign in to HelixHR",
	},
	"bank_change_requested": {
		"label": "Bank detail change requested",
		"audience": "Security",
		"locked": True,
		"variables": {
			"field_label": ("Which details, joined", "Bank account number"),
			"masked_new_value": ("The first new value, masked", "••••1234"),
			"changes": ("Each detail: label, masked_new_value, state", _SAMPLE_PROFILE_CHANGES),
			"requested_on": ("When it was requested", "12-10-2026 10:30"),
		},
		"subject": "Security notice: a change to your {{ field_label }} was requested",
		"core": (
			"<p>Hi {{ recipient_first_name }},</p>"
			"<p>On {{ requested_on }} someone asked to change your {{ field_label }}"
			+ _PROFILE_CHANGES_CORE
			+ " If this was not you, contact HR immediately.</p>"
		),
		"body": "",
	},
	"bank_change_applied": {
		"label": "Bank detail change applied",
		"audience": "Security",
		"locked": True,
		"variables": {
			"field_label": ("Which details, joined", "Bank account number"),
			"masked_new_value": ("The first new value, masked", "••••1234"),
			"changes": ("Each detail: label, masked_new_value, state", _SAMPLE_PROFILE_CHANGES),
			"applied_by": ("Who applied it", "Meera Shah"),
			"applied_on": ("When it was applied", "13-10-2026 09:00"),
		},
		"subject": "Security notice: your {{ field_label }} was changed",
		"core": (
			"<p>Hi {{ recipient_first_name }},</p>"
			"<p>On {{ applied_on }} {{ applied_by }} changed your {{ field_label }}"
			+ _PROFILE_CHANGES_CORE
			+ " If you did not ask for this, contact HR immediately.</p>"
		),
		"body": "",
	},
}

# Hard caps on what a template may cost, enforced on every compile and render:
# the Notification Manager edits these, and a template is not allowed to
# become a CPU or memory bomb through nested loops, repetition or padding.
_TEMPLATE_OUTPUT_MAX = 200_000
_TEMPLATE_LOOP_DEPTH_MAX = 3
_TEMPLATE_REPEAT_MAX = 100
# Only filters that cannot grow output much beyond their input. Notably
# absent: center/indent/wordwrap/format (padding to any width), replace
# (exponential when chained), safe/xmlattr/attr, and anything callable.
_TEMPLATE_FILTERS = frozenset(
	(
		"abs", "capitalize", "count", "d", "default", "e", "escape", "first", "float", "int",
		"join", "last", "length", "lower", "max", "min", "round", "sort", "string", "striptags",
		"sum", "title", "trim", "truncate", "unique", "upper", "urlencode", "wordcount",
	)
)  # fmt: skip


class TemplateRejected(Exception):
	"""A template that may not be saved or rendered; the message names why."""


def _template_envs():
	"""The (body, subject) sandbox environments, built once per process.

	Body: autoescape on. Subject: plain text (an email header, never HTML).
	Neither has a loader, so `{% include %}`/`{% extends %}`/`{% import %}`
	cannot reach a file, and both start with *empty* globals -- no `range`,
	`cycler`, `joiner`, `namespace`, `lipsum` or `dict`, let alone `frappe`.
	"""
	envs = getattr(_template_envs, "cached", None)
	if envs:
		return envs
	from jinja2 import StrictUndefined
	from jinja2.exceptions import SecurityError
	from jinja2.sandbox import ImmutableSandboxedEnvironment

	class _Env(ImmutableSandboxedEnvironment):
		intercepted_binops = frozenset(("*", "**"))

		def getattr(self, obj, attribute):
			# Context dicts are data: `owner.items` is the key, never the
			# `dict.items` method, and no dict method is reachable at all.
			if isinstance(obj, dict):
				if attribute in obj:
					return obj[attribute]
				return self.undefined(obj=obj, name=attribute)
			return super().getattr(obj, attribute)

		def call_binop(self, context, operator, left, right):
			if operator == "**":
				raise SecurityError("'**' is not allowed in a message template")
			if isinstance(left, int | float) and isinstance(right, int | float):
				return left * right
			if max(abs(left) if isinstance(left, int) else 0, abs(right) if isinstance(right, int) else 0) > (
				_TEMPLATE_REPEAT_MAX
			):
				raise SecurityError("repetition is limited in a message template")
			return left * right

	def build(autoescape):
		# `finalize`: an empty variable prints nothing, never "None".
		env = _Env(
			undefined=StrictUndefined,
			autoescape=autoescape,
			loader=None,
			finalize=lambda value: "" if value is None else value,
		)
		env.globals.clear()
		env.filters = {name: env.filters[name] for name in _TEMPLATE_FILTERS}
		return env

	_template_envs.cached = (build(True), build(False))
	return _template_envs.cached


def event_variables(event_key):
	"""Every variable `event_key`'s template may name: the shared four first."""
	return {**SHARED_TEMPLATE_VARIABLES, **NOTIFICATION_EVENTS[event_key]["variables"]}


def sample_context(event_key):
	return {name: sample for name, (_description, sample) in event_variables(event_key).items()}


def _plain(value):
	"""A context value as plain data: str/number/bool/None, lists and dicts of
	those. Dates and Decimals become strings; anything else -- a Document, an
	object with methods -- is refused so a template can never reach a record."""
	if value is None or isinstance(value, bool | int | float | str):
		return value
	if isinstance(value, list | tuple):
		return [_plain(item) for item in value]
	if type(value) is dict or isinstance(value, frappe._dict):
		return {str(key): _plain(item) for key, item in value.items()}
	import datetime
	import decimal

	if isinstance(value, datetime.date | datetime.time | decimal.Decimal):
		return str(value)
	raise TypeError(f"{type(value).__name__} is not allowed in a message template context")


def _escape_values(value):
	"""Recursively HTML-escape every string (body context), as `Markup` so
	autoescape does not escape it twice and `|e` is a no-op."""
	from markupsafe import escape

	if isinstance(value, str):
		return escape(value)
	if isinstance(value, list):
		return [_escape_values(item) for item in value]
	if isinstance(value, dict):
		return {key: _escape_values(item) for key, item in value.items()}
	return value


def _subject_values(value):
	"""Subject context: raw text with line breaks removed (a header)."""
	if isinstance(value, str):
		return " ".join(value.splitlines())
	if isinstance(value, list):
		return [_subject_values(item) for item in value]
	if isinstance(value, dict):
		return {key: _subject_values(item) for key, item in value.items()}
	return value


def _build_context(event_key, context, for_subject):
	declared = event_variables(event_key)
	plain = {name: _plain((context or {}).get(name)) for name in declared}
	if for_subject:
		return _subject_values(plain)
	return _escape_values(plain)


def _check_template_shape(env, source):
	"""Parse `source` and refuse every construct this engine does not need:
	function/method calls, macros, `set`, includes/imports/extends, filter
	blocks, recursive loops, loops over anything but a context value, and
	loops nested deeper than `_TEMPLATE_LOOP_DEPTH_MAX`. Returns the AST."""
	from jinja2 import nodes

	ast = env.parse(source)
	allowed_statements = (nodes.Output, nodes.If, nodes.For)

	def walk(node, depth):
		if isinstance(node, nodes.Stmt) and not isinstance(node, allowed_statements):
			raise TemplateRejected(
				_("Line {0}: only {{% if %}} and {{% for %}} blocks are allowed.").format(node.lineno)
			)
		if isinstance(node, nodes.Call):
			raise TemplateRejected(_("Line {0}: calling functions is not allowed.").format(node.lineno))
		if isinstance(node, nodes.Filter) and node.name not in _TEMPLATE_FILTERS:
			raise TemplateRejected(
				_("Line {0}: the filter “{1}” is not allowed.").format(node.lineno, node.name)
			)
		if isinstance(node, nodes.For):
			iterable = node.iter
			while isinstance(iterable, nodes.Getattr | nodes.Getitem):
				iterable = iterable.node
			if node.recursive or not isinstance(iterable, nodes.Name):
				raise TemplateRejected(
					_("Line {0}: a loop can only go over one of this message's lists.").format(node.lineno)
				)
			depth += 1
			if depth > _TEMPLATE_LOOP_DEPTH_MAX:
				raise TemplateRejected(_("Line {0}: loops are nested too deeply.").format(node.lineno))
		for child in node.iter_child_nodes():
			walk(child, depth)

	walk(ast, 0)
	return ast


def _compile(env, source):
	_check_template_shape(env, source)
	return env.from_string(source)


def _run(template, context):
	"""Render with an output cap, so a loop cannot produce an unbounded email."""
	out, size = [], 0
	for chunk in template.generate(context):
		size += len(chunk)
		if size > _TEMPLATE_OUTPUT_MAX:
			raise TemplateRejected(_("This message is too long."))
		out.append(chunk)
	return "".join(out)


def _error_line(exc):
	import traceback

	lineno = getattr(exc, "lineno", None)
	if lineno:
		return lineno
	for frame in reversed(traceback.extract_tb(exc.__traceback__)):
		if frame.filename == "<template>":
			return frame.lineno
	return None


def validate_message_template(event_key, subject, body):
	"""Refuse a template that may not be saved (R17): an unknown event, a
	construct outside the allowed shape, a syntax error (with its line), a
	variable outside the event's list (named), or one that errors against the
	event's sample data (with its line). Raises `TemplateRejected`."""
	from jinja2 import TemplateSyntaxError, meta

	if event_key not in NOTIFICATION_EVENTS:
		raise TemplateRejected(_("Not a valid message."))
	declared = set(event_variables(event_key))
	body_env, subject_env = _template_envs()
	samples = sample_context(event_key)
	for label, env, source, for_subject in (
		(_("Subject"), subject_env, subject, True),
		(_("Body"), body_env, body, False),
	):
		if not source:
			continue
		try:
			ast = _check_template_shape(env, source)
		except TemplateSyntaxError as exc:
			raise TemplateRejected(_("{0}, line {1}: {2}").format(label, exc.lineno, exc.message)) from exc
		except TemplateRejected as exc:
			raise TemplateRejected(f"{label}: {exc}") from exc
		unknown = sorted(meta.find_undeclared_variables(ast) - declared)
		if unknown:
			raise TemplateRejected(
				_("{0}: “{1}” is not a variable this message has.").format(label, ", ".join(unknown))
			)
		try:
			_run(env.from_string(source), _build_context(event_key, samples, for_subject))
		except Exception as exc:
			raise TemplateRejected(
				_("{0}, line {1}: {2}").format(label, _error_line(exc) or "?", exc)
			) from exc


_EMAIL_TEMPLATE_DIR = ("templates", "emails")


def _layout_template(name="helixhr_layout.html"):
	"""A developer-owned email template file (R19) -- the default theme
	(`helixhr_layout.html`) or the inner content block
	(`helixhr_content.html`) -- compiled once by the same sandbox (autoescape
	on) so nothing it prints escapes unescaped."""
	cache = _layout_template.__dict__.setdefault("cache", {})
	if name not in cache:
		with open(frappe.get_app_path("helixhr", *_EMAIL_TEMPLATE_DIR, name), encoding="utf-8") as handle:
			cache[name] = _template_envs()[0].from_string(handle.read())
	return cache[name]


# The email header strip's background: `HelixHR Email Theme.brand_color`,
# a `#RRGGBB` hex or empty (white). Checked on save and again at render, so
# a value written past the endpoint never reaches a `style` attribute.
EMAIL_HEADER_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
EMAIL_HEADER_DEFAULT_BG = "#ffffff"
EMAIL_HEADER_DARK_FG = "#1f2328"


def valid_email_header_color(color):
	"""`color` normalised to lower-case `#rrggbb`, or "" for empty/invalid."""
	color = (color or "").strip()
	return color.lower() if EMAIL_HEADER_COLOR_RE.match(color) else ""


def _relative_luminance(color):
	"""WCAG 2.x relative luminance of a valid `#rrggbb`."""

	def channel(hex_pair):
		value = int(hex_pair, 16) / 255
		return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4

	r, g, b = (channel(color[i : i + 2]) for i in (1, 3, 5))
	return 0.2126 * r + 0.7152 * g + 0.0722 * b


def email_header_colors(color):
	"""`{"header_bg", "header_fg"}` for the layout: the saved colour (white
	when empty or invalid) and whichever of white / #1f2328 has the higher
	WCAG contrast ratio against it."""
	bg = valid_email_header_color(color) or EMAIL_HEADER_DEFAULT_BG
	lum = _relative_luminance(bg)
	white_contrast = 1.05 / (lum + 0.05)
	dark_contrast = (lum + 0.05) / (_relative_luminance(EMAIL_HEADER_DARK_FG) + 0.05)
	return {
		"header_bg": bg,
		"header_fg": "#ffffff" if white_contrast > dark_contrast else EMAIL_HEADER_DARK_FG,
	}


# --- The shared email theme (`HelixHR Email Theme`, a Single) ---------------
#
# One look for every email the portal sends: message templates, celebration
# and holiday mail. The simple fields drive the default theme
# (`helixhr_layout.html`); `use_custom_code` swaps in admin-written HTML,
# rendered by the same sandbox as every template here, never
# `frappe.render_template`.

EMAIL_THEME = "HelixHR Email Theme"
THEME_PLACEHOLDERS = ("content", "logo", "company", "subject", "portal_url", "brand_color")
FOOTER_PLACEHOLDERS = ("company", "portal_url")
_THEME_FIELDS = ("logo", "brand_color", "footer_text", "use_custom_code", "theme_code")


def valid_theme_logo(path):
	"""A public `/files/...` path, or "". Only public files: the in-portal
	preview loads the logo by URL, and Frappe's `embed=` reader resolves
	exactly this prefix (`email_body.get_filecontent_from_path`)."""
	path = (path or "").strip()
	return path if path.startswith("/files/") and ".." not in path and '"' not in path else ""


def email_theme(draft=None):
	"""The saved theme as a `frappe._dict` of `_THEME_FIELDS`; `draft`
	(unsaved editor values) overrides field by field."""
	saved = frappe.db.get_singles_dict(EMAIL_THEME) if frappe.db else {}
	theme = frappe._dict({field: saved.get(field) or "" for field in _THEME_FIELDS})
	for field, value in (draft or {}).items():
		if field in _THEME_FIELDS and value is not None:
			theme[field] = value
	theme.use_custom_code = frappe.utils.cint(theme.use_custom_code)
	return theme


def theme_logo_url(theme=None):
	"""The theme logo as an absolute URL -- the `logo_url` template variable
	(a self-branded body prints it). Empty when there is no logo."""
	logo = valid_theme_logo((theme or email_theme()).logo)
	return frappe.utils.get_url(logo) if logo else ""


def _logo_markup(logo, company, fg, embed):
	"""The `{{ logo }}` placeholder: an `<img>` -- `embed=` for a real send,
	so Frappe attaches the file inline (cid:) and no mail client has to reach
	this site; `src=` for the in-portal preview -- or the company name."""
	from markupsafe import Markup

	name = company or "HelixHR"
	if logo:
		return Markup('<img {0}="{1}" alt="{2}" style="max-height:36px;">').format(
			Markup("embed" if embed else "src"), logo, name
		)
	return Markup('<strong style="font-size:16px;color:{0};">{1}</strong>').format(fg, name)


def _theme_sample(content="<p>Sample message.</p>"):
	from markupsafe import Markup

	return {
		"content": Markup(content),
		"logo": Markup("<strong>Sample Co</strong>"),
		"company": "Sample Co",
		"subject": "Sample subject",
		"portal_url": "https://example.com/helixhr",
		"brand_color": EMAIL_HEADER_DEFAULT_BG,
	}


def _validate_theme_source(label, source, allowed, require_content):
	from jinja2 import TemplateSyntaxError, meta

	env = _template_envs()[0]
	try:
		ast = _check_template_shape(env, source)
	except TemplateSyntaxError as exc:
		raise TemplateRejected(_("{0}, line {1}: {2}").format(label, exc.lineno, exc.message)) from exc
	except TemplateRejected as exc:
		raise TemplateRejected(f"{label}: {exc}") from exc
	names = meta.find_undeclared_variables(ast)
	if require_content and "content" not in names:
		raise TemplateRejected(_("{0}: add {{{{ content }}}} where the email's message goes.").format(label))
	unknown = sorted(names - set(allowed))
	if unknown:
		raise TemplateRejected(
			_("{0}: “{1}” is not a placeholder the theme has.").format(label, ", ".join(unknown))
		)
	try:
		_run(env.from_string(source), {name: _theme_sample()[name] for name in allowed})
	except Exception as exc:
		raise TemplateRejected(_("{0}, line {1}: {2}").format(label, _error_line(exc) or "?", exc)) from exc


def validate_email_theme(theme):
	"""Refuse a theme that may not be saved: a bad colour, a non-public logo
	path, a footer or theme code outside the sandbox's rules, or theme code
	without `{{ content }}`. Raises `TemplateRejected`."""
	if (theme.brand_color or "").strip() and not valid_email_header_color(theme.brand_color):
		raise TemplateRejected(_("Enter the brand colour as a hex code like #0B2545."))
	if (theme.logo or "").strip() and not valid_theme_logo(theme.logo):
		raise TemplateRejected(_("The logo must be a public file uploaded from this page."))
	if (theme.footer_text or "").strip():
		_validate_theme_source(_("Footer"), theme.footer_text, FOOTER_PLACEHOLDERS, require_content=False)
	if theme.use_custom_code:
		if not (theme.theme_code or "").strip():
			raise TemplateRejected(_("Theme code: paste the HTML, or untick custom code."))
		_validate_theme_source(_("Theme code"), theme.theme_code, THEME_PLACEHOLDERS, require_content=True)


def wrap_in_theme(subject, content, company, portal_url, include_logo=True, embed_logo=True, theme=None):
	"""`content` (already rendered and escaped HTML) inside the shared email
	theme. `include_logo=False` is a template's `hide_logo`: `{{ logo }}`
	prints the company name. `embed_logo=False` is the in-portal preview.

	Custom theme code that fails here (it was valid when saved) is logged and
	the default theme renders instead -- the mail still goes out."""
	from markupsafe import Markup

	theme = theme or email_theme()
	env = _template_envs()[0]
	colors = email_header_colors(theme.brand_color)
	logo = valid_theme_logo(theme.logo) if include_logo else ""
	values = {
		"subject": subject,
		"company": company or "",
		"portal_url": portal_url or "",
		"brand_color": colors["header_bg"],
		"content": Markup(content),
		"logo": _logo_markup(logo, company, colors["header_fg"], embed_logo),
	}
	if theme.use_custom_code and (theme.theme_code or "").strip():
		try:
			return _run(_compile(env, theme.theme_code), values)
		except Exception:
			frappe.log_error(frappe.get_traceback(), "HelixHR email theme failed")
	footer = None
	if (theme.footer_text or "").strip():
		try:
			footer = Markup(
				_run(_compile(env, theme.footer_text), {name: values[name] for name in FOOTER_PLACEHOLDERS})
			)
		except Exception:
			frappe.log_error(frappe.get_traceback(), "HelixHR email theme footer failed")
	return _run(_layout_template(), {**values, **colors, "footer": footer})


def _default_context():
	company = frappe.defaults.get_global_default("company") or ""
	return {
		"company": company,
		"portal_url": frappe.utils.get_url("/helixhr"),
		"logo_url": theme_logo_url(),
	}


def render_message(event_key, context, source=None, embed_logo=True, theme=None):
	"""Render `event_key` for one send: `{"subject", "content", "html"}`, or
	`None` when the event is switched off (and not locked).

	`source` (`{"subject", "body"}`) stands in for the saved row -- the
	Email templates preview and test send (U10) render an unsaved draft. The
	caller validates it first, so the default fallback below never hides it.

	The saved template is used when there is one; if it fails on real data the
	default renders instead, the failure goes to the Error Log, and nothing is
	left in `message_log` for the user whose action triggered the send (R17).
	`html` is `content` wrapped in the shared email theme; `embed_logo=False`
	(the in-portal preview) links the logo instead of embedding it; `theme`
	(an `email_theme(draft)`) stands in for the saved theme."""
	from markupsafe import Markup

	event = NOTIFICATION_EVENTS[event_key]
	locked = bool(event.get("locked"))
	context = {**_default_context(), **(context or {})}
	if source is not None:
		row = frappe._dict(
			subject=source.get("subject"),
			body=source.get("body"),
			is_enabled=1,
			hide_logo=frappe.utils.cint(source.get("hide_logo")),
		)
	else:
		row = frappe.db.get_value(
			"HelixHR Message Template",
			event_key,
			["subject", "body", "is_enabled", "hide_logo"],
			as_dict=True,
		)
	if not locked and not event_is_enabled(event, row):
		return None
	if row and row.hide_logo:
		# The per-template opt-out: the layout prints the company name instead.
		context["logo_url"] = ""

	body_env, subject_env = _template_envs()
	body_ctx = _build_context(event_key, context, for_subject=False)
	subject_ctx = _build_context(event_key, context, for_subject=True)

	def render(subject_source, body_source):
		return (
			" ".join(_run(_compile(subject_env, subject_source), subject_ctx).split()),
			_run(_compile(body_env, body_source), body_ctx) if body_source else "",
		)

	subject, content = None, None
	# A row with no wording only carries `hide_logo`: default wording.
	if row and row.is_enabled and has_custom_wording(row):
		messages = len(frappe.local.message_log or [])
		try:
			subject, content = render(event["subject"] if locked else row.subject, row.body or "")
		except Exception:
			frappe.log_error(frappe.get_traceback(), f"HelixHR message template {event_key} failed")
			while len(frappe.local.message_log or []) > messages:
				frappe.clear_last_message()
			subject = None
	if subject is None:
		subject, content = render(event["subject"], "" if locked else event["body"])

	core = Markup(_run(_compile(body_env, event["core"]), body_ctx)) if locked else None
	inner = _run(
		_layout_template("helixhr_content.html"),
		{
			"core": core,
			"content": Markup(content),
			"action_url": context.get("action_url"),
			"action_label": event.get("action_label") or _("Open HelixHR"),
		},
	)
	html = wrap_in_theme(
		subject,
		inner,
		context.get("company"),
		context.get("portal_url"),
		include_logo=not (row and row.hide_logo),
		embed_logo=embed_logo,
		theme=theme,
	)
	return {"subject": subject, "content": content, "html": html}


def event_is_enabled(event, row):
	"""Whether an email event sends: its template row's switch, else the
	event's own default (on unless it says `default_enabled: False`)."""
	return bool(row.is_enabled) if row else event.get("default_enabled", True)


def has_custom_wording(row):
	"""A `HelixHR Message Template` row customises the wording only when it
	carries a subject or body; an empty enabled row exists just to keep the
	per-template `hide_logo` opt-out for a message on the default wording."""
	return bool((row.get("subject") or "").strip() or (row.get("body") or "").strip())


def _self_branded(body):
	"""KTD11 + review fold-in: a body that is already a whole document, or
	that prints the logo itself (the P4 seeded templates and HR edits of
	them), is not wrapped in the layout again -- one logo, never two."""
	lowered = (body or "").lower()
	return "<html" in lowered or "<body" in lowered or "logo_url" in lowered


def render_celebration_email(subject, body, context, include_logo=True, embed_logo=True):
	"""Celebration and holiday mail (plan 2026-10-05-001 U11): HR's Email
	Template subject and body through the same sandbox as the portal's
	message templates -- empty globals, StrictUndefined, plain-data context
	-- so a template can neither call `frappe.*` nor read another record.
	A body-only template is wrapped in the shared email theme (KTD11).

	`include_logo=False` is the reminder row's `hide_logo`: `logo_url` is
	blanked, so the theme (and a self-branded default, which guards on
	it) prints the company name instead. `embed_logo=False` is the
	in-portal preview: the logo is linked, not embedded.

	Returns `{"subject", "message"}`. Raises on a bad template; callers
	decide whether that is a refusal (save, preview) or a logged skip (send).
	"""
	from markupsafe import Markup, escape

	body_env, subject_env = _template_envs()
	plain = {str(key): _plain(value) for key, value in (context or {}).items()}
	if not include_logo:
		plain["logo_url"] = ""
	rendered_subject = " ".join(_run(_compile(subject_env, subject or ""), _subject_values(plain)).split())
	content = _run(_compile(body_env, body or ""), _escape_values(plain)) if body else ""
	if _self_branded(body):
		# A self-branded body prints `<img src="{{ logo_url }}">` itself: an
		# absolute URL a mail client may not reach. On a real send it becomes
		# the same inline attachment the theme uses.
		logo = valid_theme_logo(email_theme().logo)
		if embed_logo and logo and plain.get("logo_url"):
			content = content.replace(f'src="{escape(plain["logo_url"])}"', f'embed="{escape(logo)}"')
		return {"subject": rendered_subject, "message": content}
	inner = _run(
		_layout_template("helixhr_content.html"),
		{"core": None, "content": Markup(content), "action_url": plain.get("portal_url"), "action_label": _("Open HelixHR")},
	)
	html = wrap_in_theme(
		rendered_subject,
		inner,
		plain.get("company"),
		plain.get("portal_url"),
		include_logo=include_logo,
		embed_logo=embed_logo,
	)
	return {"subject": rendered_subject, "message": html}


def _recipient_brand(user):
	"""Plan 2026-10-05-001 U12 (KTD10): the recipient's own company, so a
	mail to company B's employee names B while the default company is A.
	Empty -- the default company's -- for a user with no active Employee.
	The logo is the shared theme's, whatever the company."""
	company = session_company(user)
	return {"company": company} if company else {}


def message_brand(user):
	"""`{"company", "logo_url"}` a message to `user` carries: what
	`send_notification` resolves (their company, else the default's)."""
	default = _default_context()
	return {"company": default["company"], "logo_url": default["logo_url"], **_recipient_brand(user)}


def send_notification(event_key, recipients, context, reference_doctype=None, reference_name=None):
	"""Render and queue `event_key` to each recipient (KTD8). One mail per
	recipient so `recipient_first_name` is theirs. Never raises: a mail
	failure must not fail the write that triggered it (P5-KTD9). Returns how
	many mails were queued (0 when the event is switched off)."""
	queued = 0
	for recipient in recipients or ():
		try:
			first_name = frappe.db.get_value("User", recipient, "first_name")
			message = render_message(
				event_key,
				{"recipient_first_name": first_name, **_recipient_brand(recipient), **(context or {})},
			)
			if message is None:
				return queued
			frappe.sendmail(
				recipients=[recipient],
				subject=message["subject"],
				message=message["html"],
				reference_doctype=reference_doctype,
				reference_name=reference_name,
			)
			queued += 1
		except Exception:
			frappe.log_error(frappe.get_traceback(), f"HelixHR {event_key} mail failed")
	return queued


def microsoft_sign_in_enabled():
	"""Whether an Office 365 Social Login Key is enabled. A login HelixHR
	creates has no password, so until this is true its holder cannot sign
	in, and the welcome email is held (plan 2026-10-22-001 R7)."""
	return bool(
		frappe.db.exists(
			"Social Login Key", {"social_login_provider": "Office 365", "enable_social_login": 1}
		)
	)


# Plan 2026-10-22-001 U1 (R17): the Info comments a portal-made login leaves
# on its Employee carry one of these in `subject`, so "is the welcome still
# held" is read from the audit trail itself, never from translated wording.
LOGIN_CREATED_MARK = "helixhr:login_created"
WELCOME_SENT_MARK = "helixhr:welcome_sent"
# Plan 2026-11-03-001 review B5: an employee filled a blank Bank & IDs group
# themselves; HR sees the mark on the Employee timeline until it verifies.
SELF_FILLED_MARK = "helixhr:self_filled_unverified"


def _employee_note(employee, mark, content):
	"""An Info comment on the Employee (R17), keyed by ``mark`` in `subject`
	so `held_welcome_employees` can read the trail back. Inserted with
	`ignore_permissions`: the caller's scope gate has already run, and the
	comment is the audit trail, not a user's edit."""
	frappe.get_doc(
		{
			"doctype": "Comment",
			"comment_type": "Info",
			"reference_doctype": "Employee",
			"reference_name": employee,
			"subject": mark,
			"content": content,
		}
	).insert(ignore_permissions=True)


def held_welcome_employees(employees=None):
	"""The employees, of ``employees`` or of all, whose login was made in
	HelixHR and who have had no welcome email yet. A login made in Desk has
	no mark, so it is never reported held."""
	filters = {"reference_doctype": "Employee", "comment_type": "Info"}
	if employees is not None:
		filters["reference_name"] = ["in", list(employees) or [""]]
	marks = frappe.get_all(
		"Comment",
		filters={**filters, "subject": ["in", (LOGIN_CREATED_MARK, WELCOME_SENT_MARK)]},
		fields=["reference_name", "subject"],
	)
	created = {row.reference_name for row in marks if row.subject == LOGIN_CREATED_MARK}
	sent = {row.reference_name for row in marks if row.subject == WELCOME_SENT_MARK}
	return created - sent


# Plan 2026-10-08-001 U1: a company's own clock. A server whose System
# Settings zone is America/Chicago can run a company in Asia/Kolkata, and that
# company's reminders and backdated-leave grace must follow *its* midnight.
# These three helpers are the only place a company's date is worked out, so
# the reminder jobs and the grace rule cannot disagree -- and the one seam a
# test freezes.


def is_time_zone(value):
	"""True for an IANA zone name Python can load (`Asia/Kolkata`)."""
	from zoneinfo import available_timezones

	return bool(value) and value in available_timezones()


def company_time_zone(company):
	"""`Company.helixhr_time_zone`, else the System Settings zone. A value
	written behind `company_validate` that does not load falls back too;
	preflight WARNs about it."""
	from frappe.utils import get_system_timezone

	zone = (frappe.db.get_value("Company", company, "helixhr_time_zone") or "").strip() if company else ""
	return zone if is_time_zone(zone) else get_system_timezone()


def company_today(company):
	"""Today's date on `company`'s own clock."""
	from frappe.utils import get_datetime_in_timezone

	return get_datetime_in_timezone(company_time_zone(company)).date()


def employee_company_today(employee):
	"""Today's date on the clock of `employee`'s company; the system date for
	an employee with no company."""
	company = frappe.db.get_value("Employee", employee, "company") if employee else None
	return company_today(company)


# Plan 2026-10-06-001 U1: the backdated grace rule's default, in one place.
# The Single's JSON field carries `"default": "1"` for Frappe's own form
# rendering; this constant is what `events.backdated_grace_days` and the
# doctype's `validate()` both read, so a future default change is made once.
GRACE_DEFAULT = 1

# The named, deliberately short field sets P5-KTD12 hands to the portal's
# configuration screens -- not every permlevel-0 field the underlying HRMS
# doctype ships. Each is written into the plan itself; this is not an
# implementation choice.
LEAVE_TYPE_EDITABLE_FIELDS = (
	"leave_type_name",
	"max_leaves_allowed",
	# U2 / KTD2: the limit HRMS actually enforces on one request, and its
	# overdraw switch. Widens P5-KTD12's list on purpose.
	"max_continuous_days_allowed",
	"allow_negative",
	"is_carry_forward",
	"is_lwp",
	"helixhr_hr_approves",
)

HOLIDAY_LIST_EDITABLE_FIELDS = (
	"holiday_list_name",
	"from_date",
	"to_date",
	"weekly_off",
	"holidays",
)

# Shift Type is prompt-autonamed (`name` is set once, at creation, and is not
# itself a field) -- the "name" in P5-KTD12's list is the identifier a create
# call supplies, not something `save_shift_type` rewrites on an existing row.
SHIFT_TYPE_EDITABLE_FIELDS = (
	"start_time",
	"end_time",
	"begin_check_in_before_shift_start_time",
	"allow_check_out_after_shift_end_time",
)


# P8-U7/U8/U9. What `save_person` may write on Employee, grouped the same
# way the person view's own edit cards are grouped -- every field here is
# permlevel 0, verified against ERPNext's `employee.json` and HRMS's own
# `hrms/setup.py` custom fields (P8-U7's own research note). This reverses
# P6-R3's "read-only" posture deliberately (KTD3): the write surface is
# exactly as wide as the read surface `get_person` already grants.
PERSON_EDITABLE_FIELDS = {
	"overview": ("designation", "department", "branch", "company_email"),
	"joining": (
		"date_of_joining",
		"employment_type",
		"grade",
		"scheduled_confirmation_date",
		"final_confirmation_date",
		"status",
	),
	# Plan 2026-10-07-001: only `reports_to`. The three HRMS approver
	# fields follow it in `events.employee_validate` and are never typed.
	"approvers": ("reports_to",),
	# `default_shift` (KTD4): a dated Shift Assignment is Desk-only, on
	# purpose -- this is the one field HRMS's own `get_employee_shift`
	# falls back to, so the change is visible everywhere the portal
	# resolves a shift without this app modelling scheduling itself.
	"shift": ("default_shift", "holiday_list"),
}


def get_week_bounds(any_date):
	"""Monday..Sunday for the week containing `any_date` (KTD10 -- one
	week equals one Timesheet, always Monday to Sunday regardless of the
	site's own week-start setting, so week identity never depends on
	site config)."""
	from frappe.utils import add_days, getdate

	date = getdate(any_date)
	monday = add_days(date, -date.weekday())
	sunday = add_days(monday, 6)
	return monday, sunday


def get_manager_user(employee):
	"""The Frappe User of `employee`'s manager (Employee.reports_to), or
	None if there isn't one. Two hops: reports_to is an Employee id, not a
	User -- the share/guard/approvals code all needs the User."""
	reports_to = frappe.db.get_value("Employee", employee, "reports_to")
	if not reports_to:
		return None
	return frappe.db.get_value("Employee", reports_to, "user_id")


# --- per-user write limits (P2-U9 step 6, P2-R28) ---------------------------

# The policy, in one table, because three separate readers need the same
# numbers: `rate_limit_per_user` enforces them, `helixhr.preflight` checks
# that the running site has not been loosened below them, and the runbook
# quotes them. `(limit, seconds)`.
#
# These are the plan's numbers. Tighten freely; loosening one is a policy
# decision that preflight will FAIL on until this table is edited too.
PORTAL_HOME_PAGE = "helixhr"


def session_company(user):
	"""Return the active Employee's company for ``user``, if any."""
	return frappe.db.get_value("Employee", {"user_id": user, "status": "Active"}, "company")


def active_employee_for_user(user):
	"""``user``'s Active Employee, as ``{state, name, company}`` (plan
	2026-10-18-001 R9, KTD8).

	``state`` keeps the three answers apart, because callers treat them
	differently: ``"active"`` (``name`` and ``company`` set), ``"inactive"``
	(the login has Employee rows, none Active) and ``"none"`` (no rows at
	all). An unfiltered ``{"user_id": user}`` lookup returns whichever row
	sorts first -- for a rehired or transferred login, often a newer Left
	row -- which is the bug this replaces.

	ERPNext refuses a second Active row for one login, so the order only
	matters where that was bypassed; newest first keeps it deterministic.
	"""
	return active_employees_for_users([user])[user]


def active_employees_for_users(users):
	"""`active_employee_for_user` for many logins in one read: ``{user:
	answer}`` with every login in ``users`` present. Each answer also carries
	``employee_name`` for the screens that print it, and ``latest`` -- the
	newest row of any status -- for display-only lookups that still name a
	Left person. ``latest`` is never an anchor."""
	answers = {
		user: frappe._dict(state="none", name=None, company=None, employee_name=None, latest=None)
		for user in users
	}
	if not answers:
		return answers
	for row in frappe.get_all(
		"Employee",
		filters={"user_id": ["in", list(answers)]},
		fields=["name", "user_id", "company", "status", "employee_name"],
		order_by="creation desc, name desc",
	):
		answer = answers[row.user_id]
		latest = answer.latest or frappe._dict(name=row.name, employee_name=row.employee_name)
		if answer.state == "active":
			continue
		if row.status == "Active":
			answers[row.user_id] = frappe._dict(
				state="active",
				name=row.name,
				company=row.company,
				employee_name=row.employee_name,
				latest=latest,
			)
		else:
			answer.state = "inactive"
			answer.latest = latest
	return answers


# P6-R6, P6-R7. Every persona this app knows how to grant an administrative
# read to -- "HR Manager or System Manager" -- named once so U1's answer and
# `hr_request.py`'s own `_UNSCOPED_ROLES` describe the same set without one
# importing the other (that would cycle: `hr_request.py` already imports
# `session_company` from this module).
_ADMIN_UNSCOPED_ROLES = frozenset({"HR Manager", "System Manager"})


def resolve_admin_scope(user):
	"""Which employees ``user`` may administer -- one answer, in one place,
	so a list read (U2) and a single-record check (U3) consume the same
	result without re-deriving it.

	Since plan 2026-10-19-001 U3 the answer is the caller's HR Manager
	assignments (`role_scope`), behind the Frappe role, which stays Frappe's
	switch (KTD4):

	- ``"unscoped"`` -- every employee, on every company. Administrator, a
	  System Manager, and an HR Manager with an All-orgs row (the Leadership
	  preset, R6), which covers orgs created later too.
	- ``"company"`` / ``"companies"`` -- the orgs the HR Manager rows name,
	  whatever company the person's own Employee is in (KTD2).
	- ``"none"`` -- nobody. A plain employee, an `IT Team` holder, an HR
	  Manager role with no assignment (R3), or a holder who fails R4: a
	  disabled User, or one whose Employee records are all Left or Inactive.
	"""
	return dict(request_memo_get(_ADMIN_SCOPE_MEMO, user, lambda: _admin_scope(user)))


@contextmanager
def request_memo(flag):
	"""A memo dict at `frappe.local.flags[flag]` for the length of this
	block: request-local, never across requests, reset to None on the way
	out. A nested block reuses the outer memo. Read it with
	`request_memo_get`."""
	if frappe.local.flags.get(flag) is not None:
		yield
		return
	frappe.local.flags[flag] = {}
	try:
		yield
	finally:
		frappe.local.flags[flag] = None


def request_memo_get(flag, key, read):
	"""`read()`, answered once per `key` inside a `request_memo(flag)` block,
	and fresh on every call outside one."""
	memo = frappe.local.flags.get(flag)
	if memo is None:
		return read()
	if key not in memo:
		memo[key] = read()
	return memo[key]


_ADMIN_SCOPE_MEMO = "helixhr_admin_scope_memo"


def shared_admin_scope():
	"""Inside this block, `resolve_admin_scope` reads once per user instead of
	once per caller: a read that consults it and then lists a doctype whose
	permission hook consults it again pays for one anchor read, not two (plan
	2026-10-17-001 U5's query budget). Nothing it reads can change between
	two callers inside one block, and the memo lives only as long as the
	block, never across requests -- `api._shared_queue_reads`' rule."""
	return request_memo(_ADMIN_SCOPE_MEMO)


def _admin_scope(user):
	"""`resolve_admin_scope`'s answer, read fresh -- `role_scope` keeps its
	rows for the request, so this stays cheap for `events._is_hr`."""
	if user == "Administrator":
		return {"kind": "unscoped", "company": None}
	if set(frappe.get_roles(user)) & _ADMIN_UNSCOPED_ROLES:
		# A System Manager who passes R4 is unscoped here (R5).
		return role_scope(user, "HR Manager")
	return {"kind": "none", "company": None}


def admin_scope_employee_filters(scope):
	"""Turn `resolve_admin_scope`'s answer into an Employee filter dict for
	`frappe.get_all`, or ``None`` when the scope holds nobody -- the caller's
	cue to return an empty page rather than run a query at all."""
	if scope["kind"] == "unscoped":
		return {}
	if scope["kind"] == "company":
		return {"company": scope["company"]}
	if scope["kind"] == "companies":
		return {"company": ["in", scope["companies"]]}
	return None


def employee_in_admin_scope(employee, scope):
	"""Whether ``employee`` falls inside `resolve_admin_scope`'s answer --
	the single-record half U3 resolves *before* reading anything else, so a
	caller who may not administer this person is refused before any record
	is touched, not filtered afterwards."""
	if scope["kind"] == "unscoped":
		return bool(frappe.db.exists("Employee", employee))
	if scope["kind"] == "company":
		return bool(frappe.db.exists("Employee", {"name": employee, "company": scope["company"]}))
	if scope["kind"] == "companies":
		return bool(frappe.db.exists("Employee", {"name": employee, "company": ["in", scope["companies"]]}))
	return False


def company_role_holders(role, employee):
	"""Enabled holders of ``role`` who may hear about ``employee``'s request
	(plan 2026-10-15-003 KTD5, R9), resolved by `_company_role_holders` for
	the employee's company. Administrator is never a recipient. When nobody
	qualifies, HR Manager through the same rule is the fallback, so a company
	with no IT holder still reaches someone."""
	company = frappe.db.get_value("Employee", employee, "company") if employee else None
	holders = _company_role_holders(role, company)
	if not holders and role != "HR Manager":
		holders = _company_role_holders("HR Manager", company)
	return holders


def _company_role_holders(role, company):
	"""Who holds ``role`` in ``company``, for mail (plan 2026-10-19-001 U3):
	an enabled User holding the Frappe role, passing R4, with an assignment
	row on All orgs or on ``company``. A System Manager is never assigned
	(R5), so one who holds the Frappe role keeps today's rule: no Employee,
	or an Active one in ``company``. Administrator and Guest never are.
	A fixed handful of set reads, whatever the number of holders."""
	if not role or not company:
		return []
	assigned = set(
		frappe.get_all(
			"HelixHR Access Assignment",
			filters={"role": role},
			or_filters={"all_orgs": 1, "company": company},
			pluck="user",
			distinct=True,
		)
	)
	held = frappe.get_all(
		"Has Role",
		filters={"role": ["in", [role, "System Manager"]], "parenttype": "User"},
		fields=["parent", "role"],
	)
	system_managers = {row.parent for row in held if row.role == "System Manager"}
	candidates = {row.parent for row in held if row.role == role} & (assigned | system_managers)
	candidates -= {"Administrator", "Guest"}
	if not candidates:
		return []
	users = frappe.get_all("User", filters={"name": ["in", list(candidates)], "enabled": 1}, pluck="name")
	anchors = active_employees_for_users(users)
	result = []
	for user in users:
		anchor = anchors[user]
		if anchor.state == "inactive":
			continue
		if user in assigned or anchor.state == "none" or anchor.company == company:
			result.append(user)
	return result


# Plan 2026-10-15-003 KTD7: the bank-number guard, compiled once. Text is
# NFKC-normalised first, so full-width digits read as ASCII ones.
# Exactly the three date shapes KTD7 names -- YYYY-MM-DD, DD-MM-YYYY and
# DD/MM/YYYY -- and only when they are a real calendar date, so "1234-56-78"
# is still an 8-digit run.
_DATE_TOKEN_RE = re.compile(
	r"(?<![\d\-/])(?<!\d\.)(?:(?P<iso_y>\d{4})-(?P<iso_m>\d{2})-(?P<iso_d>\d{2})"
	r"|(?P<dmy_d>\d{2})(?P<sep>[-/])(?P<dmy_m>\d{2})(?P=sep)(?P<dmy_y>\d{4}))(?![\d\-/])(?!\.\d)"
)
# 8+ digits joined only by single separators. A letter touching either end
# makes it a reference code ("INV12345678"), not an account number.
_DIGIT_RUN_RE = re.compile(r"(?<![^\W\d_])\d(?:[ .\-/]?\d){7,}(?![^\W\d_])")
# IBAN: country code, check digits, then 10-30 alphanumerics, optionally in
# space-separated groups ("GB82 WEST 1234 5698 7654 32"). Case-insensitive:
# "gb82 west ..." is the same account; the 8-digit floor below keeps prose out.
_IBAN_RE = re.compile(r"(?<![A-Za-z0-9])[A-Z]{2}\d{2}(?: ?[A-Z0-9]){10,30}(?![A-Za-z0-9])", re.IGNORECASE)


def _date_break(match):
	"""A real calendar date becomes a hard break; anything else stays."""
	import datetime

	if match.group("iso_y"):
		parts = match.group("iso_y", "iso_m", "iso_d")
	else:
		parts = match.group("dmy_y", "dmy_m", "dmy_d")
	try:
		datetime.date(*(int(part) for part in parts))
	except ValueError:
		return match.group()
	return "|"


def has_bank_number(text):
	"""Whether ``text`` holds an account-number-shaped value (KTD7): a run of
	8+ digits joined only by single spaces, dots, hyphens or slashes, or an
	IBAN, after skipping real dates written YYYY-MM-DD, DD-MM-YYYY or
	DD/MM/YYYY. Callers apply it only to bank-detail correction requests."""
	import unicodedata

	normalised = unicodedata.normalize("NFKC", text or "")
	# A date becomes a hard break, so it neither matches nor joins a run.
	normalised = _DATE_TOKEN_RE.sub(_date_break, normalised)
	if _DIGIT_RUN_RE.search(normalised):
		return True
	for match in _IBAN_RE.finditer(normalised):
		if sum(char.isdigit() for char in match.group()) >= 8:
			return True
	return False


# P7-U2: the role this app grants an ability to administer a project, named
# once so `resolve_project_scope` and `project_permissions.py`'s hooks answer
# from the same constant (KTD8 -- every DocPerm this plan grants must be
# paired with a hook expressing the identical rule).
DELIVERY_MANAGER_ROLE = "HelixHR Delivery Manager"


def resolve_project_scope(user):
	"""Which projects ``user`` may administer -- one answer, in the same
	``{"kind": ..., ...}`` shape `resolve_admin_scope` returns, so every
	caller (`search_projects`, `get_project`, the project writes) branches on
	one vocabulary. The REST-route hooks in `project_permissions.py` do NOT
	use it: they read `resolve_admin_scope` only (plan 2026-10-19-001 KTD10).

	The union (R3) of the HR scope (Administrator, System Manager, HR
	Manager rows) and the caller's Delivery Manager rows (plan 2026-10-19-001
	U4): every project whose ``Project.company`` is in either's orgs --
	``"company"``, ``"companies"``, or ``"unscoped"`` when either is.
	Project membership no longer widens or narrows it. ``{"kind": "none"}``
	for anyone else, and for a holder who fails R4 (disabled, or every
	Employee row Left or Inactive) -- `role_scope` applies that gate.
	"""
	admin = resolve_admin_scope(user)
	delivery = portal_role_scope(user, DELIVERY_MANAGER_ROLE)
	if delivery["kind"] == "none":
		return admin if admin["kind"] != "none" else {"kind": "none"}
	if admin["kind"] == "none":
		return delivery
	return _widen_by_companies(admin, read_companies(delivery))


def project_scope_filters(scope):
	"""Turn `resolve_project_scope`'s answer into a Project filter dict for
	`frappe.get_all`, or ``None`` when the scope holds nobody -- the same
	"return an empty page rather than run a query" contract
	`admin_scope_employee_filters` uses."""
	if scope["kind"] == "unscoped":
		return {}
	if scope["kind"] == "company":
		return {"company": scope["company"]}
	if scope["kind"] == "companies":
		return {"company": ["in", scope["companies"]]}
	return None


def project_in_scope(project, scope):
	"""Whether ``project`` falls inside `resolve_project_scope`'s answer --
	the project-scope sibling of `employee_in_admin_scope` (U3): checked
	before any other field of the record is read, so a caller outside the
	scope is refused before the record is touched rather than after.

	Deliberately a fresh `frappe.db.exists` per kind, not a call into
	`project_scope_filters` plus a membership test against the result --
	that would mean pulling every project name the caller's scope covers
	just to answer one yes/no."""
	if scope["kind"] == "unscoped":
		return bool(frappe.db.exists("Project", project))
	if scope["kind"] == "company":
		return bool(frappe.db.exists("Project", {"name": project, "company": scope["company"]}))
	if scope["kind"] == "companies":
		return bool(frappe.db.exists("Project", {"name": project, "company": ["in", scope["companies"]]}))
	return False


# Plan 2026-10-04-001 U1: portal-only role that runs and exports every
# catalog report in its holder's company. Holds no DocPerm at all (resolved
# decision 1 replaces KTD15): wrapped HRMS reports run in `reports.elevated`.
REPORT_MANAGER_ROLE = "HelixHR Report Manager"
HR_USER_ROLE = "HR User"
# Plan 2026-10-15-001 R11/KTD9: the HR roles People & access shows, editable
# by a System Manager only.
HR_ROLES = (HR_USER_ROLE, "HR Manager")

# Portal-only administrator of the portal itself: edits the report access
# matrix, reads the export log, and grants the portal-only roles below. Holds
# no DocPerm and never passes `resolve_admin_scope` -- it sees no HR data.
PORTAL_ADMIN_ROLE = "HelixHR Portal Admin"


def resolve_portal_admin_scope(user):
	"""Which employees ``user`` may administer *portal settings* for -- the
	export log rows, the role holders, People & access edits -- in
	`resolve_admin_scope`'s shape: the orgs their Portal Admin rows name
	(plan 2026-10-19-001 U4), ``"unscoped"`` on All orgs. Administrator and a
	System Manager who passes R4 are unscoped; an HR role alone gives
	nothing."""
	return portal_role_scope(user, PORTAL_ADMIN_ROLE)


def can_admin_portal(user):
	"""Administrator, System Manager, or a Portal Admin row in force -- the
	callers of the access matrix (read), export log and portal-role
	endpoints. HR Manager and HR User are refused (plan 2026-10-06-001 U3):
	administering the portal is a portal-configuration job, not an HR-data
	one. Changing a global setting needs more (`has_all_orgs_authority`)."""
	if user == "Administrator" or "System Manager" in frappe.get_roles(user):
		return True
	return resolve_portal_admin_scope(user)["kind"] != "none"


# --- Access assignments (plan 2026-10-19-001) --------------------------------
#
# One `HelixHR Access Assignment` row per (user, role, org-or-All). R2's nine
# roles are the only assignable ones; System Manager and Administrator stay
# unscoped and are never assigned (R5).
ORG_VIEWER_ROLE = "HelixHR Org Viewer"
ACCESS_ADMIN_ROLE = "HelixHR Access Admin"
NOTIFICATION_MANAGER_ROLE = "HelixHR Notification Manager"
IT_TEAM_ROLE = "IT Team"
ASSIGNABLE_ROLES = (
	"HR Manager",
	HR_USER_ROLE,
	PORTAL_ADMIN_ROLE,
	IT_TEAM_ROLE,
	DELIVERY_MANAGER_ROLE,
	REPORT_MANAGER_ROLE,
	ORG_VIEWER_ROLE,
	NOTIFICATION_MANAGER_ROLE,
	ACCESS_ADMIN_ROLE,
)
# Message templates are global, and a named-org Manage access would overlap
# Portal Admin (KTD6): both exist only on All orgs.
ALL_ORGS_ONLY_ROLES = frozenset({NOTIFICATION_MANAGER_ROLE, ACCESS_ADMIN_ROLE})
# The roles whose rows may carry `allow_export` (R2 "export per assignment").
EXPORT_ROLES = frozenset({REPORT_MANAGER_ROLE, ORG_VIEWER_ROLE})
# `scope_key` of an All-orgs row; a named-org row's key is its company.
ALL_ORGS_SCOPE_KEY = "__all"

# `frappe.local` attribute holding `role_scope`'s per-user entries. It lives
# and dies with the request (or job); a rollback clears it, since rows read
# inside the transaction may be gone. Separate from `_ADMIN_SCOPE_MEMO`, which
# is block-scoped and memoises a resolver's answer, not the rows under it.
_ROLE_SCOPE_CACHE = "helixhr_role_scope"


def role_scope(user, role):
	"""Which orgs ``user`` holds ``role`` in, from their assignments (plan
	2026-10-19-001 KTD3), in the resolvers' vocabulary:

	- ``{"kind": "unscoped", "company": None}`` -- an All-orgs row, so orgs
	  created later are inside it too.
	- ``{"kind": "company", "company": X}`` -- exactly one named org.
	- ``{"kind": "companies", "companies": [...]}`` -- several, sorted.
	- ``{"kind": "none", "company": None}`` -- no row. A Frappe role with no
	  row gives nothing (R3).

	Administrator is unscoped. Everyone else passes R4 first: a disabled
	User, or one whose Employee records are all Left or Inactive, gets
	"none"; a login with no Employee keeps its rows. A System Manager who
	passes is unscoped whatever its rows (R5).

	One read of all of the user's rows, the gate and the System Manager check
	serves every role asked about for the rest of the request. Whoever writes
	rows, or changes a User's ``enabled`` or an Employee's status, and reads
	again in the same request calls `clear_role_scope_cache`."""
	return _role_rows_scope(user, role, "rows")


def role_export_scope(user, role):
	"""The part of `role_scope(user, role)` whose rows have ``allow_export``
	on (R2 "export per assignment"), in the same vocabulary: the orgs a
	Reports or Org viewer holder may export for. Same gate, same cache."""
	return _role_rows_scope(user, role, "export")


def _role_rows_scope(user, role, rows_key):
	if user == "Administrator":
		return {"kind": "unscoped", "company": None}
	entry = _role_scope_entry(user)
	if not entry["gate"]:
		return {"kind": "none", "company": None}
	if entry["system_manager"]:
		return {"kind": "unscoped", "company": None}
	scopes = entry[rows_key].get(role)
	if not scopes:
		return {"kind": "none", "company": None}
	if ALL_ORGS_SCOPE_KEY in scopes:
		return {"kind": "unscoped", "company": None}
	if len(scopes) == 1:
		return {"kind": "company", "company": next(iter(scopes))}
	return {"kind": "companies", "companies": sorted(scopes)}


# The portal-only roles (plan 2026-10-19-001 U4). HR Manager, HR User and IT
# Team need the Frappe role AND a row (U3), because that role drives HRMS
# DocPerms and workflow. These six carry no DocPerm that matters, and U8's
# migration writes Reports rows for "Reports only" grant holders without
# adding the Report Manager role (rollback safety): their reach is the rows
# alone, whatever Has Role says. The Frappe role is still kept in step by the
# save (R8) and drift still warns (R9); it just grants nothing here.
PORTAL_ONLY_ROLES = frozenset(
	{
		PORTAL_ADMIN_ROLE,
		REPORT_MANAGER_ROLE,
		ORG_VIEWER_ROLE,
		DELIVERY_MANAGER_ROLE,
		NOTIFICATION_MANAGER_ROLE,
		ACCESS_ADMIN_ROLE,
	}
)


def portal_role_scope(user, role):
	"""Which orgs ``user`` holds the portal-only ``role`` in: `role_scope`,
	with no Has Role check (see `PORTAL_ONLY_ROLES`). Refuses an HR or IT
	role, whose reach needs the Frappe role too."""
	if role not in PORTAL_ONLY_ROLES:
		raise ValueError(f"{role} is not a portal-only role")
	return role_scope(user, role)


def has_all_orgs_authority(user):
	"""R7: who may change the portal's global settings -- the report matrix,
	the email theme, the message and celebration templates. Administrator, a
	System Manager, an All-orgs Portal Admin, or a Manage access holder
	(which exists only on All orgs, KTD6)."""
	if user == "Administrator" or "System Manager" in frappe.get_roles(user):
		return True
	return (
		portal_role_scope(user, PORTAL_ADMIN_ROLE)["kind"] == "unscoped"
		or can_manage_access(user)
	)


def can_manage_access(user):
	"""Administrator, a System Manager, or a Manage access (HelixHR Access
	Admin) holder who passes R4: People & access reaches every org for them
	(R24)."""
	if user == "Administrator" or "System Manager" in frappe.get_roles(user):
		return True
	return portal_role_scope(user, ACCESS_ADMIN_ROLE)["kind"] != "none"


def clear_role_scope_cache(user=None):
	"""Drop `role_scope`'s cached rows and gate for ``user``, or for everyone."""
	cache = getattr(frappe.local, _ROLE_SCOPE_CACHE, None)
	if not cache:
		return
	if user is None:
		cache.clear()
	else:
		cache.pop(user, None)


def _role_scope_entry(user):
	cache = getattr(frappe.local, _ROLE_SCOPE_CACHE, None)
	if cache is None:
		cache = {}
		setattr(frappe.local, _ROLE_SCOPE_CACHE, cache)
	if user not in cache:
		cache[user] = _read_role_scope_entry(user)
		# A commit resets the rollback callbacks, so register per read: an
		# entry read after a commit still clears on the next rollback.
		frappe.db.after_rollback.add(clear_role_scope_cache)
	return cache[user]


def _read_role_scope_entry(user):
	"""``{gate, system_manager, rows: {role: {scope_key}}, export: {role:
	{scope_key}}}``, read fresh -- ``export`` holds the rows with
	``allow_export`` on. Rows are skipped when the gate is shut: nothing
	reads them then."""
	gate = bool(frappe.db.get_value("User", user, "enabled"))
	if gate:
		gate = active_employee_for_user(user).state != "inactive"
	entry = {"gate": gate, "system_manager": False, "rows": {}, "export": {}}
	if not gate:
		return entry
	entry["system_manager"] = "System Manager" in frappe.get_roles(user)
	for row in frappe.get_all(
		"HelixHR Access Assignment",
		filters={"user": user},
		fields=["role", "all_orgs", "company", "allow_export"],
	):
		key = ALL_ORGS_SCOPE_KEY if row.all_orgs else row.company
		entry["rows"].setdefault(row.role, set()).add(key)
		if row.allow_export:
			entry["export"].setdefault(row.role, set()).add(key)
	return entry


# --- Who may change whose access (plan 2026-10-19-001 R11-R13) --------------

# R2's labels, for refusals and notifications that name a role.
ROLE_LABELS = {
	"HR Manager": "HR Manager",
	HR_USER_ROLE: "HR User",
	PORTAL_ADMIN_ROLE: "Portal Admin",
	IT_TEAM_ROLE: "IT Admin",
	DELIVERY_MANAGER_ROLE: "Delivery Manager",
	REPORT_MANAGER_ROLE: "Reports",
	ORG_VIEWER_ROLE: "Org viewer",
	NOTIFICATION_MANAGER_ROLE: "Notification Manager",
	ACCESS_ADMIN_ROLE: "Manage access",
}
# R12: what a Portal Admin gives, in its own orgs only. HR roles stay with
# Manage access and System Manager until Desk lock-down ships (KTD12).
PORTAL_ADMIN_ASSIGNABLE_ROLES = frozenset(
	{DELIVERY_MANAGER_ROLE, IT_TEAM_ROLE, REPORT_MANAGER_ROLE, ORG_VIEWER_ROLE}
)
SELF_EDIT_REFUSAL = "You can't change your own access."
TARGET_LOCKED_REFUSAL = "You can't change this person's access: they hold a role you can't assign."


def assignable(caller):
	"""R12: what ``caller`` may assign, as ``{roles, companies, all_orgs}``.
	``companies`` is None for every named org; ``all_orgs`` says whether an
	All-orgs row is theirs to give or take. Administrator, System Manager and
	Manage access: everything. A Portal Admin: the four portal roles on its
	own named orgs, never All orgs -- not even an All-orgs Portal Admin (R7).
	Anyone else: nothing."""
	if can_manage_access(caller):
		return {"roles": frozenset(ASSIGNABLE_ROLES), "companies": None, "all_orgs": True}
	scope = portal_role_scope(caller, PORTAL_ADMIN_ROLE)
	if scope["kind"] == "none":
		return {"roles": frozenset(), "companies": [], "all_orgs": False}
	return {"roles": PORTAL_ADMIN_ASSIGNABLE_ROLES, "companies": read_companies(scope), "all_orgs": False}


def may_assign(authority, row):
	"""Whether `assignable`'s ``authority`` covers one assignment ``row``
	(``role``, ``all_orgs``, ``company``)."""
	if row["role"] not in authority["roles"]:
		return False
	if row["all_orgs"]:
		return authority["all_orgs"]
	return authority["companies"] is None or row["company"] in authority["companies"]


def may_edit_target(caller, target, rows, held_roles):
	"""R11 and R13: None when ``caller`` may change ``target``'s access, else
	the sentence saying why not. ``rows`` are the target's assignment rows,
	``held_roles`` their Frappe roles. Every row, and every managed role held
	in Frappe without a row, must be one the caller may assign; a System
	Manager or Administrator target needs full authority (R5)."""
	if caller == target:
		return SELF_EDIT_REFUSAL
	authority = assignable(caller)
	held_roles = set(held_roles)
	if (
		(held_roles & set(ASSIGNABLE_ROLES)) - authority["roles"]
		or (held_roles & {"System Manager", "Administrator"} and not authority["all_orgs"])
		or not all(may_assign(authority, row) for row in rows)
	):
		return TARGET_LOCKED_REFUSAL
	return None


# --- Read scope (plan 2026-10-19-001 KTD7) ------------------------------------
#
# Org viewer widens what its holder may READ, never what they may change. The
# two resolvers above stay the answer for every REST permission hook and
# every write or approve gate (KTD1 of plan 2026-10-14-001);
# `resolve_read_scope` and `resolve_project_read_scope` are called only by
# read sites, which must then read server-side (`frappe.get_all`, which
# ignores permissions) because the holder's own self User Permission still
# bounds a permission-aware read.


def _widen_by_companies(scope, companies):
	"""``scope`` plus read access to ``companies`` (None: every company). One
	company stays the ``"company"`` kind so single-company callers see no new
	shape; more become ``{"kind": "companies", "companies": [...]}``."""
	if companies is None:
		return {"kind": "unscoped", "company": None}
	if scope["kind"] == "unscoped" or not companies:
		return scope
	names = list(dict.fromkeys(read_companies(scope) + companies))
	if len(names) == 1:
		return {"kind": "company", "company": names[0]}
	return {"kind": "companies", "companies": names}


def resolve_read_scope(user):
	"""Which employees ``user`` may READ: `resolve_admin_scope` widened by
	their Org viewer rows (plan 2026-10-19-001 U4, KTD7). People,
	Organisation and photos use this; `can_edit` and every write keep using
	`resolve_admin_scope` (KTD4)."""
	return _widen_by_companies(
		resolve_admin_scope(user), read_companies(portal_role_scope(user, ORG_VIEWER_ROLE))
	)


def resolve_project_read_scope(user):
	"""Which projects ``user`` may READ: `resolve_project_scope` widened by
	their Org viewer rows -- every project their orgs own."""
	return _widen_by_companies(
		resolve_project_scope(user), read_companies(portal_role_scope(user, ORG_VIEWER_ROLE))
	)


# Every scope kind a resolver returns. `read_companies` raises on anything
# else, so a new kind can never be read as "every company" by a consumer
# that only knew the old ones (plan 2026-10-18-001 U11, KTD5).
_SCOPE_KINDS = frozenset({"unscoped", "company", "companies", "combined", "none"})


def read_companies(scope):
	"""The company names a scope covers, or None for every company. ``none``
	covers no company."""
	kind = scope["kind"]
	if kind not in _SCOPE_KINDS:
		frappe.throw(_("Unsupported access scope."))
	if kind == "unscoped":
		return None
	if kind == "company":
		return [scope["company"]] if scope.get("company") else []
	return list(scope.get("companies") or [])


def scope_covers(scope, company):
	"""Whether ``scope`` reaches ``company`` -- the single-company question
	every write gate asks, for every scope kind (plan 2026-10-18-001 U11)."""
	companies = read_companies(scope)
	return companies is None or company in companies


# Plan 2026-10-15-001 (KTD1): the "All my companies" company filter value.
SENTINEL_ALL = "__all"


# Widest first. `resolve_report_access` picks the widest scope among the
# tiers that grant a right on the report in question (resolved decision 2).
_SCOPE_RANK = {"unscoped": 3, "company": 2, "none": 0}


def _widest_tier(tiers):
	return max(tiers, key=lambda grant: _SCOPE_RANK[grant[1]["kind"]], default=None)


def _project_companies(by_company, names, export=False):
	"""Of ``names``, the orgs where a Delivery Manager tier runs (or, with
	``export``, exports): a project report there counts every hour on the
	org's own projects, whoever's staff logged it (plan 2026-10-19-001 R2),
	not only its own staff's (`reports._timesheet_scope_conditions`)."""
	return sorted(
		name
		for name in names
		if any(tier == "delivery_manager" and (can or not export) for tier, _scope, can in by_company[name])
	)


def _with_owned(scope, owned):
	"""``scope`` with ``project_companies`` when there are any: a scope with
	no Delivery Manager org keeps the shape it always had."""
	return {**scope, "project_companies": owned} if owned else scope


def _with_project_companies(scope, by_company, name, export=False):
	"""``scope`` for org ``name``, with ``project_companies`` when a
	Delivery Manager tier there covers it (`_project_companies`)."""
	return _with_owned(scope, _project_companies(by_company, [name], export))


def _combined_access(entry, by_company, unscoped):
	"""The combined ("All my companies") answer for one report, or None when
	the entry may not offer it (KTD3: "project" in scopes and two or more
	run-capable companies).

	Built company by company (KTD2): every run-capable company joins
	``companies``, and one whose export tier is missing or narrower than its
	run tier is a blocking company. An unscoped caller runs ``unscoped``;
	``companies`` still lists every company, which is the concrete set an
	export stores (R7)."""
	names = [name for name in by_company if name]
	if "project" not in entry["scopes"] or len(names) < 2:
		return None
	blocking = []
	for name in names:
		run_grant = _widest_tier(by_company[name])
		export_grant = _widest_tier([grant for grant in by_company[name] if grant[2]])
		if not export_grant or _SCOPE_RANK[export_grant[1]["kind"]] < _SCOPE_RANK[run_grant[1]["kind"]]:
			blocking.append(name)
	if unscoped:
		scope = {"kind": "unscoped", "combined": True}
	else:
		scope = {"kind": "combined", "combined": True, "companies": sorted(names)}
	export_scope = _with_owned(dict(scope), _project_companies(by_company, names, export=True))
	scope = _with_owned(scope, _project_companies(by_company, names))
	return {
		"scope": scope,
		"export_scope": export_scope if not blocking else {"kind": "none"},
		"companies": sorted(names),
		"blocking": sorted(blocking),
	}


def combined_export_scope(user, report_key, stored):
	"""The scope a stored combined export may still run over, or None (R7).

	``stored`` is the export's recorded company set. Every one of them must
	still be in the caller's combined set and exportable at full width;
	the answer is narrowed to ``stored`` and never widened to a company the
	set gained since. An empty set is refused, never re-resolved."""
	stored = sorted(set(stored or []))
	if not stored:
		return None
	access = resolve_report_access(user, report_key, SENTINEL_ALL)
	if access["company"] != SENTINEL_ALL:
		return None
	if not set(stored) <= set(access["combined_companies"]) or set(stored) & set(access["blocking_companies"]):
		return None
	scope = access["scope"]
	owned = [name for name in access["export_scope"].get("project_companies") or [] if name in stored]
	if scope["kind"] == "unscoped":
		return _with_owned({"kind": "combined", "combined": True, "companies": stored}, owned)
	return _with_owned(
		{
			"kind": "combined",
			"combined": True,
			"companies": [name for name in scope["companies"] if name in stored],
		},
		owned,
	)


def resolve_report_access(user, report_key, company=None):
	"""Who may run and export one catalog report, for which company, and over
	what (KTD5; per company since plan 2026-10-14-001 KTD6).

	Returns ``{"tier", "scope", "can_run", "can_export", "export_scope",
	"company", "companies", "company_removed", "combined_option",
	"combined_exportable", "blocking_companies"}``. Access is decided per
	company, and every tier comes from the caller's assignments (plan
	2026-10-19-001 U4): HR Manager (every report, export), Reports (every
	report, export per row), HR User and Delivery Manager (through the
	matrix; Delivery Manager on project-scoped entries only) and Org viewer
	(company-scoped entries, export per row), each at every org its rows
	name. ``company`` picks one of them; the other keys then describe that
	company alone, and every scope is single-company, so the engines never
	see more than one.

	When ``company`` is ``"__all"`` (the sentinel) and a combined run is
	available, the scope is widened across all run-capable companies. The
	sentinel is offered only for entries with ``"project"`` in ``scopes``
	and two or more run-capable companies (KTD3).

	``scope`` / ``export_scope`` use `resolve_admin_scope`'s vocabulary and
	are each the widest scope among the tiers granting that right on THIS
	report in THIS company -- an HR User + Delivery Manager running a
	Delivery-Manager-only report gets project scope, not company scope.
	Export callers must use ``export_scope``, which can be narrower.

	A ``company`` the caller may not use falls back to the default company
	with ``company_removed`` set (R14): the caller's own company when it is
	allowed, else the site default for a caller reaching every org, else the
	first allowed company.
	``companies`` lists ``{company, can_export}`` per allowed company.

	An unknown key and a denied key return the identical answer (R22).
	"""
	from helixhr.reports import get_entry

	denied = {
		"tier": None,
		"scope": {"kind": "none"},
		"can_run": False,
		"can_export": False,
		"export_scope": {"kind": "none"},
		"company": None,
		"companies": [],
		"company_removed": False,
		"combined_option": False,
		"combined_exportable": False,
		"blocking_companies": [],
		"combined_companies": [],
	}
	entry = get_entry(report_key)
	if not entry:
		return denied

	# Plan 2026-10-19-001 U4: every tier comes from the caller's rows, and
	# each splits into one single-company tier per org it covers (one company
	# per run, KTD11): ``{company: [(tier, scope, can_export), ...]}``.
	by_company = {}
	all_companies = []

	def add(tier, run_scope, export):
		"""``export``: a bool for the whole tier, or the scope it exports in."""
		companies = read_companies(run_scope)
		if companies is None:
			if not all_companies:
				all_companies.extend(frappe.get_all("Company", pluck="name", order_by="name asc"))
			companies = all_companies
		exportable = read_companies(export) if isinstance(export, dict) else None
		for name in companies:
			can = export if isinstance(export, bool) else exportable is None or name in exportable
			by_company.setdefault(name, []).append((tier, {"kind": "company", "company": name}, can))

	admin = resolve_admin_scope(user)
	if admin["kind"] != "none":
		add("admin", admin, True)

	reports = portal_role_scope(user, REPORT_MANAGER_ROLE)
	if reports["kind"] != "none":
		add("report_manager", reports, role_export_scope(user, REPORT_MANAGER_ROLE))

	# HR User is an HR role: its Frappe role is needed too (U3).
	hr_user = (
		role_scope(user, HR_USER_ROLE) if HR_USER_ROLE in frappe.get_roles(user) else {"kind": "none"}
	)
	delivery = (
		portal_role_scope(user, DELIVERY_MANAGER_ROLE) if "project" in entry["scopes"] else {"kind": "none"}
	)
	matrix = None
	if hr_user["kind"] != "none" or delivery["kind"] != "none":
		matrix = frappe.db.get_value(
			"HelixHR Report Access",
			report_key,
			["hr_user_run", "hr_user_export", "dm_run", "dm_export"],
			as_dict=True,
		)
	if matrix and matrix.hr_user_run and hr_user["kind"] != "none":
		add("hr_user", hr_user, bool(matrix.hr_user_export))
	# A company tier at each Delivery Manager org, for project-scoped
	# entries, through the matrix.
	if matrix and matrix.dm_run and delivery["kind"] != "none":
		add("delivery_manager", delivery, bool(matrix.dm_export))

	# Org viewer replaces the "All data" grant (KTD7): every company-scoped
	# catalog report in its orgs, export per row.
	if "company" in entry["scopes"]:
		viewer = portal_role_scope(user, ORG_VIEWER_ROLE)
		if viewer["kind"] != "none":
			add("org_viewer", viewer, role_export_scope(user, ORG_VIEWER_ROLE))
	if not by_company:
		return denied
	# A tier over every org runs as the unscoped caller did: the combined
	# scope is "unscoped", and the default may be the site's default company.
	unscoped = bool(all_companies)
	# Only the default pick reads the caller's own company, never the reach.
	home = active_employee_for_user(user).company

	# Plan 2026-10-15-001 (KTD1/KTD3): the "All my companies" option.
	combined = _combined_access(entry, by_company, unscoped)
	combined_keys = {
		"combined_option": bool(combined),
		"combined_exportable": bool(combined) and not combined["blocking"],
		# Only ever names companies from the caller's own run set.
		"blocking_companies": combined["blocking"] if combined else [],
		"combined_companies": combined["companies"] if combined else [],
	}

	if home in by_company:
		# R2: the sentinel is the default only when it is exportable in full.
		default = SENTINEL_ALL if combined_keys["combined_exportable"] else home
	elif unscoped and frappe.defaults.get_global_default("company") in by_company:
		default = frappe.defaults.get_global_default("company")
	else:
		default = next(iter(by_company))
	if company == SENTINEL_ALL:
		# KTD3: an entry that cannot combine falls back like a disallowed company.
		picked = SENTINEL_ALL if combined else default
	else:
		picked = company if isinstance(company, str) and company in by_company else default
	company_removed = company not in (None, "") and picked != company

	def answer(tiers):
		run_grant = _widest_tier(tiers)
		export_grant = _widest_tier([grant for grant in tiers if grant[2]])
		return run_grant, export_grant

	companies = []
	for name, tiers in by_company.items():
		if name:
			companies.append({"company": name, "can_export": answer(tiers)[1] is not None})

	if picked == SENTINEL_ALL:
		return {
			"tier": "combined",
			"scope": combined["scope"],
			"can_run": True,
			"can_export": combined_keys["combined_exportable"],
			"export_scope": combined["export_scope"],
			"company": SENTINEL_ALL,
			"companies": companies,
			"company_removed": False,
			**combined_keys,
		}

	run_grant, export_grant = answer(by_company[picked])
	return {
		"tier": run_grant[0],
		"scope": _with_project_companies(run_grant[1], by_company, picked),
		"can_run": True,
		"can_export": export_grant is not None,
		"export_scope": _with_project_companies(export_grant[1], by_company, picked, export=True)
		if export_grant
		else {"kind": "none"},
		"company": picked,
		"companies": companies,
		"company_removed": company_removed,
		**combined_keys,
	}


def can_export_report(user, report_key, company=None, access=None):
	"""Whether ``user`` may still export ``report_key`` for ``company`` --
	the re-check every deferred export action makes (R15): the background
	job, the download, and expiring files after a grant narrows. A company
	the caller may not use is a no, never the default company's yes.

	The combined sentinel answers for the full combined width (R5): every
	included company must export at the width it runs."""
	access = access or resolve_report_access(user, report_key, company)
	return access["can_export"] and not access["company_removed"]


def _join_orgs(companies):
	"""Org names in words: "Org A", "Org A and Org B", "Org A, Org B and Org C"."""
	if len(companies) < 2:
		return "".join(companies)
	return _("{0} and {1}").format(", ".join(companies[:-1]), companies[-1])


def access_summary(rows, held_roles, direct_reports=0, own_company=None, enabled=True, employee_state="none"):
	"""Plain-language sentences about one person's SAVED access (plan
	2026-10-19-001 U7 copy table): their assignment ``rows`` (``role``,
	``all_orgs``, ``company``, ``allow_export``), the Frappe roles they hold,
	how many people report to them, their Active Employee's company, and the
	R4 gate (``enabled``, ``employee_state`` as `active_employee_for_user`
	answers). Roles are named by R2's labels, never by Frappe role names."""
	sentences = []
	if not enabled:
		sentences.append(_("Their login is disabled, so none of this access applies."))
	elif employee_state == "inactive":
		sentences.append(_("Their employee record is not Active, so none of this access applies."))
	if "System Manager" in held_roles:
		sentences.append(_("System Manager: reaches every org. Set in Desk."))
	by_role = {}
	for row in rows:
		by_role.setdefault(row["role"], []).append(row)
	for role in ASSIGNABLE_ROLES:
		label = _(ROLE_LABELS[role])
		role_rows = by_role.get(role)
		if not role_rows:
			if role in held_roles:
				sentences.append(_("{0} is set outside HelixHR and gives no portal access.").format(label))
			continue
		all_orgs = any(row["all_orgs"] for row in role_rows)
		named = sorted(row["company"] for row in role_rows if not row["all_orgs"])
		if role == "HR Manager" and all_orgs:
			# R6: the Leadership preset.
			sentence = _("Acts as HR Manager in all orgs, including new ones")
		elif all_orgs:
			sentence = _("{0} in all orgs, including new ones").format(label)
		else:
			sentence = _("{0} in {1}").format(label, _join_orgs(named))
		exporting = [row for row in role_rows if row["allow_export"]]
		if exporting and len(exporting) == len(role_rows):
			sentence = _("{0}, with export").format(sentence)
		elif exporting:
			where = [_("all orgs") if row["all_orgs"] else row["company"] for row in exporting]
			sentence = _("{0}, with export in {1}").format(sentence, _join_orgs(sorted(where)))
		sentences.append(sentence + ".")
		if role not in PORTAL_ONLY_ROLES and role not in held_roles:
			# U3: HR and IT reach needs the Frappe role as well as the row.
			sentences.append(
				_("{0} is missing in Frappe, so it gives no access until restored.").format(label)
			)
	if (
		own_company
		and rows
		and "System Manager" not in held_roles
		and not any(row["all_orgs"] or row["company"] == own_company for row in rows)
	):
		sentences.append(_("Their own org, {0}, is not covered by these roles.").format(own_company))
	if not rows and not (set(held_roles) & {*ASSIGNABLE_ROLES, "System Manager"}):
		sentences.append(_("Employee access only."))
	if direct_reports == 1:
		sentences.append(_("Manages 1 person."))
	elif direct_reports:
		sentences.append(_("Manages {0} people.").format(direct_reports))
	return sentences


def stored_export_companies(export):
	"""The company set a combined export recorded (plan 2026-10-15-001 KTD5);
	empty for a single-company export."""
	return frappe.get_all(
		"HelixHR Report Export Company",
		filters={"parent": export, "parenttype": "HelixHR Report Export"},
		pluck="company",
	)


def stored_export_scope(user, report_key, company, stored):
	"""The scope a recorded export may still be built or downloaded over, or
	None (R7). The background job, the download and the expiry check all ask
	this. A row with a stored company set is combined and re-checks every
	company in it (`combined_export_scope`); any other row is the
	single-company check it always was."""
	if stored:
		return combined_export_scope(user, report_key, stored)
	access = resolve_report_access(user, report_key, company)
	return access["export_scope"] if can_export_report(user, report_key, access=access) else None


def portal_home_page(user=None):
	"""Where this user lands after signing in: the portal, for everyone.

	Registered as `get_website_user_home_page` in hooks.py, which Frappe calls
	with the user and consults before `role_home_page` and before Website
	Settings.

	Every signed-in user starts on /helixhr, Desk roles included (2026-09-29):
	one landing page is one thing to test, and HR, System Managers and
	Administrator reach Desk from the shell's Open Desk button or by typing
	/desk. The portal itself decides what each of them sees -- an employee's
	own pages, the desk-only admin pages for HR with no Employee record, or
	"not set up" for anyone else (`lib/session.js`).

	Two things still win over this, by Frappe's design, and both are in
	docs/deployment.md: a `home_page` set on the Role doctype, and a
	`default_workspace` set on the User.
	"""
	user = user or frappe.session.user
	if user == "Guest":
		return None
	return PORTAL_HOME_PAGE


RATE_LIMIT_POLICY = {
	"update_my_profile": (20, 60),
	"save_my_week": (30, 60),
	# Plan 2026-10-04-003 U2: recall is a rare correction, not a loop.
	"recall_my_week": (10, 60),
	# U3: a change request mails its approver, and a withdraw is rare.
	"raise_timesheet_change": (10, 3600),
	"withdraw_timesheet_change": (10, 3600),
	"act_on_approval": (30, 60),
	# Plan 2026-10-04-003 U6: one batch call stands in for up to 60 single
	# decisions, so it is bounded tighter than the per-item path, not looser.
	"approve_clean_items": (10, 60),
	"get_overdue_approvals": (60, 60),
	"apply_for_leave": (20, 3600),
	"withdraw_my_leave": (20, 3600),
	"create_my_request": (10, 3600),
	"attach_to_my_request": (20, 3600),
	# Both trigger mail to the routed role, so an unbounded reply or
	# attachment is mail amplification, not just a write to police (P5-U6).
	"reply_to_my_request": (20, 3600),
	# Plan 2026-10-15-003 KTD2: a handler comment mails the employee.
	"comment_on_request": (20, 3600),
	"attach_to_request_reply": (20, 3600),
	"get_request_view": (60, 60),
	"mark_notifications_read": (60, 60),
	# P3-U1 step 5 / P3-R25. Writes first; the two reads are bounded too
	# because each one fans out to a per-employee lookup.
	"punch_my_checkin": (12, 60),
	"create_my_attendance_request": (10, 60),
	"send_my_attendance_request": (10, 60),
	"withdraw_my_attendance_request": (10, 60),
	"get_attendance_request_preview": (30, 60),
	"download_my_payslip": (10, 60),
	"get_directory": (60, 60),
	"get_my_team_week": (60, 60),
	# Plan 2026-10-04-003 U4: the timesheets half of the Team page and the
	# one report's read-only week -- both fan out per report like the leave
	# week above, so they are bounded the same way.
	"get_my_team_timesheets": (60, 60),
	"get_team_member_week": (60, 60),
	"get_organisation_view": (60, 60),
	"search_people": (60, 60),
	# Plan 2026-10-17-001 U5 (KTD5): the command palette's one server read,
	# debounced 250 ms per keystroke pause like `search_people`, and bounded
	# the same. Its own bucket: it never spends a page's.
	"portal_search": (60, 60),
	"get_person": (60, 60),
	# Plan 2026-09-29-001 U3: the employee's own profile, read on every visit.
	"get_my_profile": (60, 60),
	"get_report_link": (60, 60),
	# P7-U3. Both fan out per project (tasks, members), the same reason
	# `search_people` / `get_person` are bounded above.
	"search_projects": (60, 60),
	"get_project": (60, 60),
	# P7-U4. Occasional administrative writes, not a per-keystroke path --
	# bounded like `save_request_category` and the other config writes above.
	"create_project": (20, 3600),
	"save_task": (30, 3600),
	"set_project_members": (20, 3600),
	# Plan 2026-10-31-001 U1/U4/U5: one call stands in for up to 100 tasks
	# or 500 people, so each is bounded like the single writes above.
	"add_tasks": (30, 3600),
	"set_project_open_to_all": (30, 3600),
	"add_project_members": (20, 3600),
	# Plan 2026-10-04-001 U2: one runner for every catalog report. Wrapped
	# HRMS reports are the heaviest read the portal makes, so it keeps
	# `run_portal_report`'s tighter bound.
	"run_report": (30, 60),
	# U3/U4: picker typeahead (debounced 250 ms client-side) and the catalog.
	"search_report_options": (60, 60),
	"get_report_catalog": (60, 60),
	# U5: an export runs the report and renders a file (wkhtmltopdf for PDF),
	# so it is bounded tighter than a screen run; the download only streams
	# cached bytes. The export log is a paginated HR read.
	"request_export": (10, 60),
	"download_export": (20, 60),
	"get_export_log": (60, 60),
	# U13: the "My exports" panel polls this while an export is preparing.
	"list_my_exports": (60, 60),
	# U12: saved views -- a read per report open, occasional writes.
	"list_report_views": (60, 60),
	"save_report_view": (60, 3600),
	"delete_report_view": (60, 3600),
	# U6: the access matrix -- a read, and an occasional administrative write.
	"get_report_access": (60, 60),
	"save_report_access": (30, 3600),
	# Plan 2026-10-15-002: timesheet oversight and reminders.
	"get_pending_by_approver": (60, 60),
	"send_timesheet_reminder": (20, 3600),
	# Plan 2026-10-15-001 U5, 2026-10-19-001 U6: People & access -- a read
	# per person open, occasional administrative writes, the Elevated table
	# and a paged search.
	"get_person_access": (60, 60),
	"save_person_access": (30, 3600),
	"get_elevated_access": (60, 60),
	"search_people_access": (60, 60),
	# Plan 2026-10-07-001 U4: the Approvers cleanup -- a preview read and a
	# rare batch apply.
	"get_approver_cleanup": (60, 60),
	"apply_approver_cleanup": (10, 3600),
	# Reads that fan out (the home page and the approvals queue each run
	# several queries) or that answer for one record by name -- bounded so
	# a scripted walk over sequential record ids is a flood the limiter
	# sees, not a free enumeration.
	"get_dashboard": (60, 60),
	"get_my_approvals": (60, 60),
	# Plan 2026-10-04-002 U3: the "To work on" tab polls like the queue.
	"get_request_work": (60, 60),
	"get_approval_detail": (60, 60),
	"get_leave_day_count": (60, 60),
	"get_my_leave_detail": (60, 60),
	"get_my_request": (60, 60),
	"get_my_attendance_request": (60, 60),
	"get_request_categories": (60, 60),
	# P5-U13 configuration writes. Reads (`get_portal_config`) are cheap and
	# server-scoped like `get_directory`; every write checks permission itself
	# and still deserves a bound against a scripted flood.
	"get_portal_config": (60, 60),
	"save_request_category": (30, 3600),
	"save_message_template": (30, 3600),
	# Plan 2026-10-02-001 U10: the Email templates page. Preview renders per
	# keystroke pause; a test send is real mail, so it gets a tight bound.
	"get_notification_setup": (60, 60),
	"preview_message_template": (60, 60),
	"reset_message_template": (30, 3600),
	"send_test_message": (5, 600),
	"save_leave_type": (30, 3600),
	"save_holiday_list": (30, 3600),
	"save_shift_type": (30, 3600),
	# Plan 2026-10-06-001 U2: the Leave rules tab. Same shape as the config
	# reads and saves above.
	"get_leave_rules": (60, 60),
	"save_leave_rules": (30, 3600),
	# P8-U7/U8/U9. `get_person_form_options` fans out across several Link
	# doctypes plus a scoped employee list, the same reason `get_person`
	# itself is bounded above; `save_person` is an occasional
	# administrative write like the config saves just above it.
	"get_person_form_options": (60, 60),
	"save_person": (30, 3600),
	# Plan 2026-10-22-001 U1: both can send a welcome email -- real mail to
	# an address HR typed -- so they are bounded like the reminder sends.
	"create_employee_login": (20, 3600),
	"send_employee_welcome": (10, 3600),
	# Plan 2026-10-22-001 U2: the add form's read, and the insert -- an
	# administrative write like `save_person`. Its login step spends
	# `create_employee_login`'s own bucket.
	"get_new_person_options": (60, 60),
	"create_employee": (30, 3600),
	# U3: relieving moves a team and turns off a login -- an occasional
	# administrative write, bounded like `save_person`.
	"relieve_employee": (20, 3600),
	"cancel_leaving": (20, 3600),
	"retry_leaving": (20, 3600),
	# P8-U12: an occasional administrative write, like the config saves above.
	# Plan 2026-10-04-004 U4: the Email Templates page's celebrations group --
	# the setup read fans out per (event, company); preview renders per
	# keystroke pause like the message-template preview; a test send is real
	# mail, so it gets `send_test_message`'s tight bound; the picker search
	# is a per-keystroke read like `search_people`.
	"save_celebration_reminder": (30, 3600),
	"get_celebration_setup": (60, 60),
	"preview_celebration": (60, 60),
	"send_test_celebration": (5, 600),
	"search_celebration_recipients": (60, 60),
	# Plan 2026-10-05-001 U11: an occasional administrative write, like the save.
	"reset_celebration_template": (30, 3600),
	# The shared email theme: occasional admin writes; the preview renders
	# per pause like the template previews; a test send is real mail.
	"get_email_theme": (60, 60),
	"save_email_theme": (30, 3600),
	"upload_email_theme_logo": (20, 3600),
	"reset_email_theme": (30, 3600),
	"preview_email_theme": (60, 60),
	"send_email_theme_test": (5, 600),
	# Documents: occasional HR writes; a save may carry a 20 MB upload.
	"save_document_link": (30, 3600),
	"delete_document_link": (30, 3600),
	# Plan 2026-09-30-001 U2. Each re-encodes an image, so bounded like the
	# attachment writes. The photo GET is deliberately not listed: a page
	# loads one per avatar.
	"upload_my_photo": (20, 3600),
	"remove_my_photo": (20, 3600),
	# Plan 2026-09-30-001 U7: fans out across up to 50 rows, like `get_my_team_week`.
	"get_roster_week": (60, 60),
	# U8: occasional administrative writes, bounded like the config saves above.
	"assign_shift": (30, 3600),
	"end_shift_assignment": (30, 3600),
	"change_shift_assignment": (30, 3600),
	"cancel_shift_assignment": (30, 3600),
	# Plan 2026-10-31-001 U8: a draft save follows each edit like a week
	# save; a submit mails HR, and withdraw and reopen are rare.
	"get_roster_draft": (60, 60),
	"save_roster_draft": (30, 60),
	"submit_roster_change": (10, 3600),
	"withdraw_roster_change": (10, 3600),
	"reopen_roster_change": (10, 3600),
	# Plan 2026-11-03-001 U3: one op for a whole team, a few times a session.
	"add_roster_ops_bulk": (20, 60),
	# Plan 2026-11-03-001 U6: a whole Bank & IDs batch per call; mails twice
	# and may write Employee, so bounded like a request filing.
	"submit_my_profile_changes": (10, 3600),
	# Plan 2026-10-02-001 U13: shows a full bank detail and writes an audit
	# comment each time, so it is bounded tightly.
	"reveal_correction_value": (20, 3600),
}


def rate_limit_bounds(action):
	"""The `(limit, seconds)` actually in force for `action` on this site.

	A site may tighten a bound through site config without a code change --

	    bench --site <site> set-config helixhr_rate_limits '{"create_my_request": [5, 3600]}'

	-- because "adjust only from measured legitimate use" (P2-U9 step 6) is an
	operational decision, not a release. It may also *loosen* one, which is
	why `helixhr.preflight.check_rate_limits` re-derives every effective bound
	and FAILs on anything looser than `RATE_LIMIT_POLICY`.
	"""
	if action not in RATE_LIMIT_POLICY:
		raise KeyError(f"no rate-limit policy for {action!r}")
	overrides = frappe.conf.get("helixhr_rate_limits") or {}
	configured = overrides.get(action)
	if not configured:
		return RATE_LIMIT_POLICY[action]
	try:
		limit, seconds = int(configured[0]), int(configured[1])
	except (TypeError, ValueError, IndexError):
		# A malformed override is not permission to run unlimited.
		return RATE_LIMIT_POLICY[action]
	if limit < 1 or seconds < 1:
		return RATE_LIMIT_POLICY[action]
	return limit, seconds


def rate_limits_enforced():
	"""Whether the per-user limiter is live on this site.

	It is, everywhere except a site that has declared itself a test site with
	`allow_tests`. That gate exists because the limits and the test suites are
	otherwise mutually exclusive: the Python suite creates well over ten HR
	Requests as one user inside one run, and a second full Playwright pass
	inside the same minute re-trips the timesheet write limit -- both would
	fail on a limit that is doing exactly its job.

	It is safe *because* it is the same switch preflight refuses to see on a
	production site: `helixhr.preflight.check_test_mode` FAILs on `allow_tests`
	and the deploy gate exits non-zero, so no production site can reach this
	branch. Nothing here reads `frappe.flags.in_test`, which would leave the
	limiter unexercised by the suite and therefore unproven.

	`frappe.flags.helixhr_enforce_rate_limits` forces the limiter back on
	inside a test, which is how `TestPerUserRateLimits` proves the bound is
	real rather than asserting the bypass (P2-U9 step 6).
	"""
	if frappe.flags.get("helixhr_enforce_rate_limits"):
		return True
	return not frappe.utils.cint(frappe.conf.get("allow_tests"))


def rate_limit_per_user(action):
	"""A small per-user rate limit, independent of Frappe's built-in
	`rate_limit` decorator -- that decorator's own per-user mode keys off a
	named form_dict argument, not the session user, so it doesn't fit a
	method whose only argument is **kwargs. Keyed by session user (not IP)
	deliberately: one office network sharing an IP would otherwise share one
	bucket (KTD16).

	The bound comes from `RATE_LIMIT_POLICY` rather than the call site, so
	preflight can check the same number the code enforces (P2-U9 step 6)."""
	limit, seconds = rate_limit_bounds(action)
	if not rate_limits_enforced():
		return
	cache_key = _rate_limit_key(action, frappe.session.user)
	count = frappe.cache.incrby(cache_key, 1)
	if count == 1:
		frappe.cache.expire(cache_key, seconds)
	if count > limit:
		frappe.throw(
			_("You're doing that too often. Please wait a bit and try again."),
			frappe.RateLimitExceededError,
		)


def _rate_limit_key(action, user):
	"""`incrby`/`expire` are raw Redis calls -- unlike `set_value`, they do
	not go through RedisWrapper's own key prefixing -- so the site name is
	part of the key here, and `reset_rate_limit` has to delete exactly this
	string rather than call `delete_value`."""
	return f"helixhr:rate-limit:{frappe.local.site}:{action}:{user}"


def reset_rate_limit(action, user=None):
	"""Drop one user's bucket. For tests that deliberately exercise the
	limiter and must not leak a full bucket into the next test method."""
	frappe.cache.delete(_rate_limit_key(action, user or frappe.session.user))


# --- portal upload policy (P2-U9 step 5, P2-R28) ---------------------------

# 10MB, private, and five content types. Everything else is refused, and
# refused by *content* as well as by name -- an `.svg` renamed to `.png` is
# the whole point of the signature column.
#
# Deliberately not `frappe.handler.ALLOWED_MIMETYPES`, which this replaces:
# that list is Frappe's site-wide default and includes SVG, plain text and
# the legacy Office formats. A portal attachment is a document an employee
# sends to HR; none of those five belong in it.
UPLOAD_MAX_BYTES = 10 * 1024 * 1024

_ZIP_MAGIC = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")

# extension -> (content type, accepted leading signatures, required OOXML part)
UPLOAD_POLICY = {
	".pdf": ("application/pdf", (b"%PDF-",), None),
	".png": ("image/png", (b"\x89PNG\r\n\x1a\n",), None),
	".jpg": ("image/jpeg", (b"\xff\xd8\xff",), None),
	".jpeg": ("image/jpeg", (b"\xff\xd8\xff",), None),
	".docx": (
		"application/vnd.openxmlformats-officedocument.wordprocessingml.document",
		_ZIP_MAGIC,
		"word/document.xml",
	),
	".xlsx": (
		"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
		_ZIP_MAGIC,
		"xl/workbook.xml",
	),
}

ALLOWED_UPLOAD_EXTENSIONS = tuple(sorted(UPLOAD_POLICY))
ALLOWED_UPLOAD_TYPES = tuple(sorted({content_type for content_type, _, _ in UPLOAD_POLICY.values()}))

# What the employee is told. One sentence, the same one for every refusal
# reason that is about the file's *kind*, so a probe learns nothing from the
# wording about which check it tripped.
_UPLOAD_KIND_MESSAGE = "You can attach a PDF, a PNG or JPEG image, or a Word or Excel document."


def upload_extension(file_name):
	"""The lower-cased final extension of `file_name`, path components and
	any Windows trailing dot/space stripped."""
	base = os.path.basename((file_name or "").replace("\\", "/")).strip().rstrip(". ")
	return os.path.splitext(base)[1].lower()


def validate_portal_upload(file_name, content, policy=None, max_bytes=UPLOAD_MAX_BYTES, kind_message=None):
	"""Refuse anything the portal upload policy does not allow, by name and
	by content (P2-U9 step 5).

	Order matters: size first (cheapest, and the only refusal an employee can
	act on by choosing a smaller file), then extension, then the leading
	signature, then -- for the two OOXML types -- the container itself.

	The OOXML pass is what makes `.docm` renamed to `.docx` fail: a
	macro-enabled document carries `vbaProject.bin` inside the same zip, and
	a truncated or hand-made zip raises `BadZipFile` rather than being
	accepted as "well, it starts with PK".

	Returns the policy's content type, which the caller stores rather than
	trusting the browser's `Content-Type`.

	`policy`, `max_bytes` and `kind_message` narrow the same checks for a
	stricter upload (the profile photo's PNG/JPEG and 5 MB); the default is
	the HR Request attachment policy, unchanged.
	"""
	policy = UPLOAD_POLICY if policy is None else policy
	kind_message = kind_message or _UPLOAD_KIND_MESSAGE
	if not isinstance(content, bytes | bytearray):
		frappe.throw(_("That file couldn't be read. Pick it again."))
	if not content:
		frappe.throw(_("That file is empty. Pick another one."))
	if len(content) > max_bytes:
		frappe.throw(
			_("That file is bigger than {0} MB. Send a smaller one.").format(max_bytes // (1024 * 1024))
		)

	extension = upload_extension(file_name)
	if extension not in policy:
		frappe.throw(_(kind_message))

	content_type, signatures, ooxml_part = policy[extension]
	if not any(bytes(content).startswith(signature) for signature in signatures):
		# The name says one thing and the bytes say another.
		frappe.throw(_(kind_message))

	if ooxml_part:
		try:
			with zipfile.ZipFile(io.BytesIO(bytes(content))) as archive:
				names = set(archive.namelist())
		except (zipfile.BadZipFile, OSError):
			frappe.throw(_(kind_message))
		if "[Content_Types].xml" not in names or ooxml_part not in names:
			frappe.throw(_(kind_message))
		if any(name.lower().endswith("vbaproject.bin") for name in names):
			frappe.throw(_("Macro-enabled documents can't be attached. Save it without macros and try again."))

	return content_type


# --- HR document policy (Documents: uploaded policies) ----------------------

# What HR may publish on the Documents page: the attachment policy plus
# PowerPoint, up to 20 MB. Private, attached to the HelixHR Document Link, so
# Frappe serves it only to someone who may read that link (its
# `has_permission` hook). Never SVG or HTML -- both execute in the site's
# origin -- and checked by signature, not by name.
DOCUMENT_POLICY = {
	**UPLOAD_POLICY,
	".pptx": (
		"application/vnd.openxmlformats-officedocument.presentationml.presentation",
		_ZIP_MAGIC,
		"ppt/presentation.xml",
	),
}
DOCUMENT_MAX_BYTES = 20 * 1024 * 1024
DOCUMENT_KIND_MESSAGE = "A document must be a PDF, a Word, Excel or PowerPoint file, or a PNG or JPEG image."


def validate_document_upload(file_name, content):
	"""Refuse anything outside `DOCUMENT_POLICY` (type by signature, 20 MB)."""
	return validate_portal_upload(
		file_name,
		content,
		policy=DOCUMENT_POLICY,
		max_bytes=DOCUMENT_MAX_BYTES,
		kind_message=DOCUMENT_KIND_MESSAGE,
	)


# --- profile photo policy (plan 2026-09-30-001, U1) ------------------------

# A photo is served inline to colleagues (U3), so it is narrower than an
# attachment: PNG or JPEG only, and re-encoded on the server so nothing the
# camera wrote (EXIF, GPS) and nothing a crafted file smuggled survives --
# only decoded pixels are written back out.
PHOTO_POLICY = {extension: UPLOAD_POLICY[extension] for extension in (".png", ".jpg", ".jpeg")}
PHOTO_MAX_BYTES = 5 * 1024 * 1024
PHOTO_MAX_SIDE = 512
# Checked from the header, before any pixel is decoded: a 5 MB file can
# still claim a 50,000 x 50,000 canvas (a decompression bomb). A 48 MP
# phone camera is comfortably inside this.
PHOTO_MAX_PIXELS = 64_000_000
PHOTO_KIND_MESSAGE = "Your photo must be a PNG or JPEG image."


# Plan 2026-10-05-001 U12: the company logo every email carries. Served
# publicly (mail clients fetch it without a session), so raster only --
# SVG can carry script -- and checked by signature, not by name. WebP's
# signature is "RIFF", four size bytes, then "WEBP"; `logo_upload_kind`
# checks the second half.
LOGO_POLICY = {
	**{extension: UPLOAD_POLICY[extension] for extension in (".png", ".jpg", ".jpeg")},
	".webp": ("image/webp", (b"RIFF",), None),
}
LOGO_MAX_BYTES = 2 * 1024 * 1024
LOGO_KIND_MESSAGE = "The logo must be a PNG, JPEG or WebP image."


def validate_logo_upload(file_name, content):
	"""Refuse anything but a PNG, JPEG or WebP of at most 2 MB whose bytes
	match its name. Returns the extension."""
	validate_portal_upload(
		file_name, content, policy=LOGO_POLICY, max_bytes=LOGO_MAX_BYTES, kind_message=LOGO_KIND_MESSAGE
	)
	extension = upload_extension(file_name)
	if extension == ".webp" and bytes(content[8:12]) != b"WEBP":
		frappe.throw(_(LOGO_KIND_MESSAGE))
	return extension


def photo_file_filters(**extra):
	"""`File` filters for an Employee photo attachment: (Employee, *, "image").
	One definition so the doc events and the API cannot disagree on it."""
	return {"attached_to_doctype": "Employee", "attached_to_field": "image", **extra}


_PHOTO_FORMATS = {"PNG": (".png", "image/png"), "JPEG": (".jpg", "image/jpeg")}


def is_photo_content(content):
	"""Whether `content` starts like a PNG or a JPEG -- the served-inline
	test for a photo this app did not re-encode itself (U3's legacy case)."""
	head = bytes(content or b"")[:8]
	return any(
		head.startswith(signature) for _type, signatures, _part in PHOTO_POLICY.values() for signature in signatures
	)


def prepare_profile_photo(file_name, content):
	"""Validate an uploaded photo and re-encode it (R1, R2).

	Returns `(content, extension, content_type)` of the re-encoded image:
	orientation applied, bounded to `PHOTO_MAX_SIDE`, saved with no EXIF or
	other metadata, in the same format it arrived in. Pillow directly rather
	than `frappe.utils.image`, whose helpers can carry EXIF through. Anything
	Pillow cannot fully decode -- truncated, corrupt, a bomb -- is the same
	plain refusal as a wrong type, never a PIL traceback.
	"""
	import warnings

	from PIL import Image, ImageFile, ImageOps

	validate_portal_upload(
		file_name, content, policy=PHOTO_POLICY, max_bytes=PHOTO_MAX_BYTES, kind_message=PHOTO_KIND_MESSAGE
	)
	# Frappe's File module turns on LOAD_TRUNCATED_IMAGES process-wide; a
	# half-uploaded photo must be refused here, not padded with grey.
	load_truncated = ImageFile.LOAD_TRUNCATED_IMAGES
	ImageFile.LOAD_TRUNCATED_IMAGES = False
	try:
		with warnings.catch_warnings():
			warnings.simplefilter("error", Image.DecompressionBombWarning)
			with Image.open(io.BytesIO(bytes(content))) as image:
				if image.format not in _PHOTO_FORMATS:
					raise ValueError("not a PNG or JPEG")
				if image.width * image.height > PHOTO_MAX_PIXELS:
					raise ValueError("too many pixels")
				extension, content_type = _PHOTO_FORMATS[image.format]
				if image.format == "JPEG":
					# Decode at a reduced scale where JPEG allows it: same
					# result after `thumbnail`, a fraction of the memory.
					image.draft("RGB", (PHOTO_MAX_SIDE * 2, PHOTO_MAX_SIDE * 2))
				image.load()
				photo = ImageOps.exif_transpose(image)
				photo.thumbnail((PHOTO_MAX_SIDE, PHOTO_MAX_SIDE))
				if extension == ".jpg" and photo.mode not in ("RGB", "L"):
					photo = photo.convert("RGB")
				elif extension == ".png" and photo.mode not in ("1", "L", "LA", "P", "RGB", "RGBA"):
					photo = photo.convert("RGBA")
				# Only pixels leave: no exif, icc, text chunks or comments.
				photo.info = {}
				out = io.BytesIO()
				if extension == ".jpg":
					photo.save(out, "JPEG", quality=85, optimize=True)
				else:
					photo.save(out, "PNG", optimize=True)
	except (Image.DecompressionBombError, Image.DecompressionBombWarning, OSError, ValueError, SyntaxError):
		frappe.throw(_(PHOTO_KIND_MESSAGE))
	finally:
		ImageFile.LOAD_TRUNCATED_IMAGES = load_truncated
	return out.getvalue(), extension, content_type


# --- response headers (P2-U9 steps 5 and 8) --------------------------------

# Frappe sets none of these itself (checked against frappe version-16: the
# only Content-Security-Policy in the codebase is the Web Form's own
# frame-ancestors header). They are set here rather than in the reverse
# proxy so that a site is not one nginx template away from having no
# security headers at all -- the proxy is welcome to set them too, and a
# proxy value wins because this hook never overwrites a header that is
# already present.
SECURITY_HEADERS = {
	"X-Content-Type-Options": "nosniff",
	"Referrer-Policy": "strict-origin-when-cross-origin",
	# P3-KTD12: geolocation is allowed for this origin only, because the
	# check-in button asks the browser for a position (P3-R6). Everything
	# else the portal never needs, and Frappe Desk sets its own where it
	# does; naming them denies them for this site's whole surface. A
	# reverse proxy that sets `geolocation=()` wins over this default and
	# makes every punch read as a user denial -- `preflight
	# .check_public_endpoint` asserts the effective value for that reason.
	"Permissions-Policy": "camera=(), microphone=(), geolocation=(self), payment=(), usb=()",
	# frame-ancestors, not X-Frame-Options: the portal is never framed, and
	# CSP's directive is the one modern browsers honour. Deliberately not a
	# full CSP -- `script-src` would have to allow Desk's own inline
	# bootstrap and would be a lie the moment it did.
	"Content-Security-Policy": "frame-ancestors 'none'",
}

# Two years, subdomains included. Only ever sent over HTTPS: sending it on a
# plain-HTTP dev bench would pin localhost to HTTPS in the developer's own
# browser and break every other bench on that machine.
HSTS_HEADER = "max-age=63072000; includeSubDomains"


def set_security_headers(response=None, request=None):
	"""`after_request` hook. Adds the headers above, and forces a download
	disposition on portal-uploaded attachments (P2-U9 steps 5 and 8).

	Registered in `hooks.py`. It runs for every response Frappe produces --
	including `/private/files/...`, which is served before any whitelisted
	method is reached and so cannot be covered from `helixhr.api`.
	"""
	if response is None:
		return

	for header, value in SECURITY_HEADERS.items():
		response.headers.setdefault(header, value)

	if request is not None and getattr(request, "scheme", None) == "https":
		response.headers.setdefault("Strict-Transport-Security", HSTS_HEADER)

	_force_download_portal_attachment(response, request)
	_harden_portal_shell(response, request)


# The portal shell's script-controlling policy, sent Report-Only: a violation
# is reported to the browser's console and its `securitypolicyviolation`
# event (which the e2e suite counts), nothing is blocked. Enforcing it waits
# on a production soak and a decision about a report receiver. `style-src`
# keeps 'unsafe-inline' and `img-src` allows https because the sandboxed
# `srcdoc` email previews inherit this policy. `frame-ancestors` is not
# repeated: the enforced header in SECURITY_HEADERS already carries it.
PORTAL_CSP_REPORT_ONLY = (
	"default-src 'self'; "
	"script-src 'nonce-{nonce}' 'strict-dynamic' 'report-sample'; "
	"style-src 'self' 'unsafe-inline'; "
	"img-src 'self' data: blob: https:; "
	"font-src 'self'; "
	"connect-src 'self'; "
	"frame-src 'self'; "
	"worker-src 'none'; "
	"manifest-src 'self'; "
	"object-src 'none'; "
	"base-uri 'none'; "
	"form-action 'self'"
)


_PORTAL_API_PREFIXES = tuple(f"/api{version}/method/helixhr." for version in ("", "/v1", "/v2"))


def suppress_portal_tracebacks():
	"""`before_request` hook. Frappe puts a full Python traceback in the JSON
	of any refused or failed call when System Settings `allow_error_traceback`
	is on (its default) and the caller is a System User -- which every portal
	employee is. That leaks file paths, code and exception text to a phone.

	Sets Frappe's own per-request `disable_traceback` flag (the one its CSRF
	and permission paths use) for portal API calls only. Desk keeps the site
	setting for administrators who debug there; `preflight` warns while it is
	on. The traceback still goes to the Error Log, not the browser.
	"""
	path = getattr(getattr(frappe.local, "request", None), "path", "") or ""
	# Frappe serves the same whitelisted methods under /api, /api/v1 and /api/v2.
	if path.startswith(_PORTAL_API_PREFIXES):
		frappe.local.flags.disable_traceback = True


def _harden_portal_shell(response, request):
	"""Headers only the portal's HTML shell gets: it carries the signed-in
	user's bootstrap and a per-request nonce, so no cache may keep it, and
	its scripts are held to a nonce-based Content-Security-Policy.

	Frappe already sends `no-store` on the shell; setting it here only covers
	a proxy that drops it, and never overwrites a stricter value one sets.
	Desk pages and every other response are left alone: Desk's own inline
	bootstrap would need `'unsafe-inline'`, which defeats the policy.
	"""
	path = getattr(request, "path", "") or ""
	if path != "/helixhr" and not path.startswith("/helixhr/"):
		return
	if (getattr(response, "mimetype", "") or "") != "text/html":
		return
	response.headers.setdefault("Cache-Control", "no-store")
	# `get_context` in `www/helixhr.py` sets the nonce when it renders the
	# page; without one there is no matching policy to write.
	nonce = getattr(frappe.local, "helixhr_csp_nonce", None)
	if nonce:
		response.headers.setdefault(
			"Content-Security-Policy-Report-Only", PORTAL_CSP_REPORT_ONLY.format(nonce=nonce)
		)


# Doctypes a portal user uploads files to: HR Request attachments, and the
# HR documents everyone in scope opens. Both are served as downloads that
# no cache keeps.
PORTAL_ATTACHMENT_DOCTYPES = frozenset({"HR Request", "HelixHR Document Link"})


def _force_download_portal_attachment(response, request):
	"""A file the portal serves from `/private/files/` -- an HR Request
	attachment or an HR document -- is a document to keep, never a page to
	render: served inline from the site's own origin, a crafted file would
	run in the site's security context. It is also never cached: Frappe's
	`send_private_file` has already allowed the browser to keep it for an
	hour, and a shared phone must not hold a payslip or a medical note after
	sign-out, so this *overwrites* that `Cache-Control` with
	`private, no-store`.

	Scoped to files attached to `PORTAL_ATTACHMENT_DOCTYPES` so Desk's own
	inline previews and cache rules for everything else are untouched.
	Frappe's `FORCE_DOWNLOAD_EXTENSIONS` already covers SVG, HTML and XML for
	every site; the upload policy refuses those outright, and this covers
	the types that policy does allow.
	"""
	path = getattr(request, "path", "") or ""
	if not path.startswith("/private/files/"):
		return
	try:
		# Every File row on this URL, not the first one Frappe happens to
		# return: Frappe reuses one `file_url` across rows with identical
		# content, so two employees uploading the same PDF share it and a
		# single-row read can answer with somebody else's attachment. Any
		# row saying a portal doctype is enough to force the download.
		attached = frappe.get_all("File", filters={"file_url": path}, pluck="attached_to_doctype")
	except Exception:
		# after_request runs outside the request's own error handling; a
		# lookup failure must never replace a served file with a 500.
		return
	if not PORTAL_ATTACHMENT_DOCTYPES.intersection(attached):
		return

	filename = os.path.basename(path)
	response.headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(filename)}"
	response.headers["Cache-Control"] = "private, no-store"


@contextmanager
def as_administrator():
	"""Run the wrapped block as Administrator, then restore the caller --
	without touching the live session (P8-U1 / P8-R1, KTD1).

	`frappe.set_user` is the wrong primitive for this: it does not just
	change *who* the current request acts as, it mutates
	`frappe.local.session` in place -- and `frappe.local.session` **is**
	`Session.data` (`Session.__init__` in frappe/sessions.py assigns
	`frappe.local.session = self.data`). `set_user` overwrites
	`session.sid` with the target username and replaces `session.data` with
	an empty dict, wiping `user`, `csrf_token` and `session_expiry`. At the
	end of the request `Session.update()` writes that gutted payload back
	into the Redis session cache under the *real* sid (the `Session`
	object's own `self.sid` slot, untouched by `set_user`), so the next
	request resumes a session with no `user` -- Guest -- and the caller is
	signed out. This was the actual cause of the "creating a project logs
	me out" defect: every call this helper replaces used to run through
	`frappe.set_user("Administrator")` for exactly the reason documented on
	`_write_project_users`.

	This changes only `frappe.local.session.user` (the in-memory attribute
	code reads to ask "who am I", not the session store) plus the two
	permission caches `set_user` also resets, so the target user's rights
	take effect immediately rather than the caller's stale ones:
	`frappe.local.role_permissions` and `frappe.local.user_perms`. It never
	touches `session.sid`, `session.data`, or `frappe.local.form_dict`.

	The escalation itself is not gratuitous and should not be "simplified"
	away: ERPNext's `Project.control_access_for_project_users` calls
	`frappe.share.add_docshare`, which checks the *session user's* `share`
	permission on Project regardless of `ignore_permissions` -- there is no
	flag ERPNext passes to skip that check, so something has to run as a
	user who already holds it. Administrator is that user. Upgrade path:
	if ERPNext ever grows a flag or hook for that side effect, drop the
	escalation entirely -- callers already remove the resulting `DocShare`
	rows immediately afterwards and rely on nothing else it grants.
	"""
	caller = frappe.session.user
	frappe.session.user = "Administrator"
	frappe.local.role_permissions = {}
	frappe.local.user_perms = None
	try:
		yield
	finally:
		frappe.session.user = caller
		frappe.local.role_permissions = {}
		frappe.local.user_perms = None
