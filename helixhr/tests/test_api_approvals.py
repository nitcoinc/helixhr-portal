import hashlib
import json

import frappe
from frappe.model.workflow import apply_workflow
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, add_to_date, flt, getdate, now_datetime, today

from helixhr.api import (
	_allowed_actions,
	act_on_approval,
	approval_overdue_days,
	create_my_attendance_request,
	get_approval_detail,
	get_my_approvals,
	get_overdue_approvals,
	get_portal_bootstrap,
	is_overdue,
	save_my_week,
	send_my_attendance_request,
)
from helixhr.events import (
	DECISION_REASON_FIELD,
	PENDING_SINCE_FIELD,
	REQUEST_PENDING_HR,
	REQUEST_PENDING_MANAGER,
	REQUEST_REJECTED,
)
from helixhr.tests.utils import (
	EMPLOYEE_USER,
	MANAGER_USER,
	OTHER_MANAGER_USER,
	clear_open_leave,
	ensure_baseline_company,
	ensure_holiday_list_assignment,
	ensure_holiday_list_assignment_from,
	ensure_hr_manager_user,
	ensure_leave_allocation,
	ensure_leave_approver_role,
	ensure_test_email_account,
	make_assignment,
	make_test_employee_and_manager,
	make_test_hr_manager_employee,
	make_test_user,
	remove_assignment,
)
from helixhr.utils import get_week_bounds

DOCTYPE = "Attendance Request"


def token(doctype, name):
	"""The concurrency token the screen always sends (P2-U7 step 3):
	`get_approval_detail` hands the manager a `modified` and a state, and
	`act_on_approval` refuses a decision that does not carry them back."""
	field = "status" if doctype == "Leave Application" else "workflow_state"
	row = frappe.db.get_value(doctype, name, ["modified", field], as_dict=True)
	return {"expected_modified": str(row.modified), "expected_state": row.get(field)}


class TestApiApprovals(IntegrationTestCase):
	def setUp(self):
		self.employee_name, _, self.manager_name, _ = make_test_employee_and_manager()
		# Module discovery walks the filesystem unsorted (os.walk), so which
		# suites ran before this one differs per machine -- and suites that
		# file leave on the shared fixture employee leave Open requests
		# behind that the pending-aware rule then counts against this
		# class's inserts. Clear what they left (TestLeaveApprovalIsNative's
		# own setUp pattern) and let the class start from a clean balance.
		clear_open_leave(self.employee_name)
		frappe.db.set_value("Employee", self.employee_name, "reports_to", self.manager_name)
		frappe.db.set_value("Employee", self.employee_name, "leave_approver", MANAGER_USER)
		ensure_leave_approver_role(MANAGER_USER)
		# P4-R5: `Send to HR` is only offered while somebody could actually
		# take the hand-over, so the queue this class asserts on needs an
		# enabled HR Manager to exist.
		self.hr_user = ensure_hr_manager_user()

		# Hash the full test id (module+class+method), not just the bare
		# method name: two different test *files* each hashing their own
		# method names independently can still collide with each other on
		# the same week (confirmed directly against test_api_timesheet.py
		# -- two overlapping Timesheets landed in the same run). Also
		# widened from mod 5000 to mod 200000 for the same reason.
		digest = int(hashlib.md5(self.id().encode()).hexdigest(), 16)
		self.monday, _ = get_week_bounds(add_days(today(), (digest % 200000) * 7))
		# A separate, small offset for Leave Application dates -- ensure_
		# leave_allocation only covers the current calendar year, so the
		# wide multi-year spread used for self.monday (to keep Timesheet
		# weeks apart) would land outside the allocation for most test
		# methods. Capped well under a year so it can never cross into
		# next year's un-allocated range.
		self.leave_date = add_days(today(), digest % 100)

	def tearDown(self):
		frappe.set_user("Administrator")

	def _pending_leave(self):
		# self.monday is this test method's own unique week (see setUp) --
		# reused here too so different test methods never collide on the
		# same "tomorrow" date (state isn't rolled back between test
		# *methods* in this environment; see the runbook).
		ensure_leave_allocation(self.employee_name, "Casual Leave", 5)
		frappe.set_user(EMPLOYEE_USER)
		doc = frappe.get_doc(
			{
				"doctype": "Leave Application",
				"employee": self.employee_name,
				"leave_type": "Casual Leave",
				"from_date": str(self.leave_date),
				"to_date": str(self.leave_date),
				"description": "test",
				"leave_approver": MANAGER_USER,
			}
		)
		doc.insert()
		return doc

	def _make_project(self):
		from helixhr.tests.utils import TEST_COMPANY, ensure_test_company

		name = f"_Test Approval Project {self.id().split('.')[-1]}"
		existing = frappe.db.get_value("Project", {"project_name": name}, "name")
		if existing:
			return existing
		ensure_test_company()
		doc = frappe.get_doc(
			{"doctype": "Project", "project_name": name, "status": "Open", "company": TEST_COMPANY}
		)
		doc.insert(ignore_permissions=True)
		if not frappe.db.exists(
			"User Permission", {"user": EMPLOYEE_USER, "allow": "Project", "for_value": doc.name}
		):
			frappe.get_doc(
				{"doctype": "User Permission", "user": EMPLOYEE_USER, "allow": "Project", "for_value": doc.name}
			).insert(ignore_permissions=True)
		return doc.name

	def _pending_timesheet(self):
		from helixhr.tests.utils import ensure_holiday_list_assignment

		company = frappe.db.get_value("Employee", self.employee_name, "company")
		ensure_holiday_list_assignment(company)
		project = self._make_project()

		frappe.set_user(EMPLOYEE_USER)
		name = save_my_week(
			str(self.monday),
			json.dumps([{"date": str(self.monday), "project": project, "hours": 4, "note": ""}]),
		)
		apply_workflow({"doctype": "Timesheet", "name": name}, "Submit")
		return frappe.get_doc("Timesheet", name)

	def test_managers_list_contains_reports_pending_items_not_their_own(self):
		leave = self._pending_leave()

		frappe.set_user(MANAGER_USER)
		waiting = frappe.get_list(
			"Leave Application",
			filters={"leave_approver": MANAGER_USER, "status": "Open", "docstatus": 0},
			pluck="name",
		)
		self.assertIn(leave.name, waiting)

		own_leaves = frappe.get_list(
			"Leave Application", filters={"employee": self.manager_name}, pluck="name"
		)
		self.assertNotIn(leave.name, own_leaves)

	def test_send_back_without_comment_is_refused(self):
		leave = self._pending_leave()

		frappe.set_user(MANAGER_USER)
		with self.assertRaises(frappe.ValidationError):
			act_on_approval("Leave Application", leave.name, "Send Back")

	def test_reject_without_comment_is_refused_too(self):
		"""P4-R4: the final no needs a reason for the same reason the
		recoverable one does -- and more, since the employee cannot resend."""
		leave = self._pending_leave()

		frappe.set_user(MANAGER_USER)
		with self.assertRaises(frappe.ValidationError):
			act_on_approval("Leave Application", leave.name, "Reject")

	def test_approve_leave_sets_status_and_employee_sees_it(self):
		"""Approval submits the native document (P2-U1), which walks HRMS's
		own holiday-list lookup for the leave date -- the one call in this
		class that reaches it, since every other test here is refused
		before submit. Needs its own assignment; nothing upstream in this
		class's setUp provides one (unlike TestLeaveApprovalIsNative)."""
		ensure_holiday_list_assignment(frappe.db.get_value("Employee", self.employee_name, "company"))
		leave = self._pending_leave()

		frappe.set_user(MANAGER_USER)
		act_on_approval("Leave Application", leave.name, "Approve", **token("Leave Application", leave.name))

		frappe.set_user(EMPLOYEE_USER)
		self.assertEqual(frappe.db.get_value("Leave Application", leave.name, "status"), "Approved")

	def test_wrong_approver_cannot_act_on_leave(self):
		"""AE4 analogue for leave (R26)."""
		leave = self._pending_leave()

		wrong_approver = "wrong-leave-approver@helixhr.test"
		if not frappe.db.exists("User", wrong_approver):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": wrong_approver,
					"first_name": "Wrong",
					"last_name": "Approver",
					"send_welcome_email": 0,
					"roles": [{"doctype": "Has Role", "role": "Employee"}],
				}
			).insert(ignore_permissions=True)
		ensure_leave_approver_role(wrong_approver)

		frappe.set_user(wrong_approver)
		with self.assertRaises(frappe.PermissionError):
			act_on_approval(
				"Leave Application", leave.name, "Approve", **token("Leave Application", leave.name)
			)

		self.assertEqual(frappe.db.get_value("Leave Application", leave.name, "status"), "Open")

	def test_send_back_timesheet_with_comment_via_act_on_approval(self):
		"""AE4 wrong-manager for Timesheet is already covered directly by
		test_api_timesheet.py; this only proves act_on_approval routes to
		the same workflow transition (its condition/guard, not new logic
		here)."""
		ts = self._pending_timesheet()

		frappe.set_user(MANAGER_USER)
		act_on_approval(
			"Timesheet",
			ts.name,
			"Send Back",
			comment="Please fix your hours",
			**token("Timesheet", ts.name),
		)

		doc = frappe.get_doc("Timesheet", ts.name)
		self.assertEqual(doc.workflow_state, "Sent Back")

		comments = frappe.get_all(
			"Comment",
			filters={"reference_doctype": "Timesheet", "reference_name": ts.name, "comment_type": "Comment"},
			pluck="content",
		)
		self.assertIn("Please fix your hours", comments)

	def test_send_back_timesheet_without_comment_is_refused(self):
		ts = self._pending_timesheet()

		frappe.set_user(MANAGER_USER)
		with self.assertRaises(frappe.ValidationError):
			act_on_approval("Timesheet", ts.name, "Send Back")

		doc = frappe.get_doc("Timesheet", ts.name)
		self.assertEqual(doc.workflow_state, "Pending Approval")

	def test_a_timesheet_is_never_finally_rejected(self):
		"""P4-KTD2: a week is one row and the hours still have to be
		recorded, so the Timesheet workflow carries no Reject transition and
		the derived action list therefore never offers one."""
		ts = self._pending_timesheet()

		frappe.set_user(MANAGER_USER)
		self.assertEqual(
			get_approval_detail("timesheet", ts.name)["actions"],
			["Approve", "Send Back", "Send to HR"],
		)
		with self.assertRaises(frappe.ValidationError):
			act_on_approval(
				"Timesheet", ts.name, "Reject", comment="no", **token("Timesheet", ts.name)
			)
		self.assertEqual(
			frappe.db.get_value("Timesheet", ts.name, "workflow_state"), "Pending Approval"
		)

	def test_invalid_doctype_is_refused(self):
		frappe.set_user(MANAGER_USER)
		with self.assertRaises(frappe.ValidationError):
			act_on_approval("Employee", self.employee_name, "Approve")


class TestApprovalQueueAndEvidence(IntegrationTestCase):
	"""P2-U7. The queue a manager decides from, the evidence they read
	before deciding, and the share that carries the access."""

	SECOND_MANAGER = "second-manager@helixhr.test"
	OUTSIDER = "outsider-manager@helixhr.test"

	def setUp(self):
		self.employee_name, _, self.manager_name, _ = make_test_employee_and_manager()
		# Same cross-suite reason as TestApiApprovals: the queue and the
		# pending-aware balance must start this method clean of whatever
		# earlier suites left on the shared employee (discovery order is
		# not stable across machines).
		clear_open_leave(self.employee_name)
		frappe.db.set_value("Employee", self.employee_name, "reports_to", self.manager_name)
		frappe.db.set_value("Employee", self.employee_name, "leave_approver", MANAGER_USER)
		ensure_leave_approver_role(MANAGER_USER)
		self.company = frappe.db.get_value("Employee", self.employee_name, "company")
		ensure_holiday_list_assignment(self.company)

		digest = int(hashlib.md5(self.id().encode()).hexdigest(), 16)
		self.monday, _ = get_week_bounds(add_days(today(), (digest % 200000) * 7))
		self.leave_date = add_days(today(), digest % 100)
		frappe.cache.delete(f"helixhr:rate-limit:save_my_week:{EMPLOYEE_USER}")

	def tearDown(self):
		frappe.set_user("Administrator")
		# Every method leaves the reporting line as it found it -- the
		# reassignment test moves it on purpose.
		frappe.db.set_value("Employee", self.employee_name, "reports_to", self.manager_name)

	# helpers

	def _set_reports_to(self, employee, manager):
		frappe.set_user("Administrator")
		doc = frappe.get_doc("Employee", employee)
		doc.reports_to = manager
		doc.save(ignore_permissions=True)

	def _other(self, user):
		from helixhr.tests.utils import make_test_user

		frappe.set_user("Administrator")
		return make_test_user(user, self.company)

	def _project(self):
		from helixhr.tests.utils import TEST_COMPANY, ensure_test_company

		project_name = f"_Test Evidence Project {self.id().split('.')[-1]}"
		existing = frappe.db.get_value("Project", {"project_name": project_name}, "name")
		if not existing:
			ensure_test_company()
			existing = frappe.get_doc(
				{
					"doctype": "Project",
					"project_name": project_name,
					"status": "Open",
					"company": TEST_COMPANY,
				}
			).insert(ignore_permissions=True).name
		if not frappe.db.exists(
			"User Permission", {"user": EMPLOYEE_USER, "allow": "Project", "for_value": existing}
		):
			frappe.get_doc(
				{
					"doctype": "User Permission",
					"user": EMPLOYEE_USER,
					"allow": "Project",
					"for_value": existing,
				}
			).insert(ignore_permissions=True)
		return existing

	def _pending_timesheet(self, rows=None):
		project = self._project()
		frappe.set_user(EMPLOYEE_USER)
		name = save_my_week(
			str(self.monday),
			json.dumps(
				rows
				or [
					{"date": str(self.monday), "project": project, "hours": 8, "note": "long Monday"},
					{"date": str(add_days(self.monday, 1)), "project": project, "hours": 6.5, "note": ""},
				]
			),
		)
		apply_workflow({"doctype": "Timesheet", "name": name}, "Submit")
		frappe.set_user("Administrator")
		return name

	def _pending_leave(self, approver=MANAGER_USER):
		ensure_leave_allocation(self.employee_name, "Casual Leave", 5)
		frappe.set_user(EMPLOYEE_USER)
		doc = frappe.get_doc(
			{
				"doctype": "Leave Application",
				"employee": self.employee_name,
				"leave_type": "Casual Leave",
				"from_date": str(self.leave_date),
				"to_date": str(self.leave_date),
				"description": "Nephew's wedding",
				"leave_approver": approver,
			}
		).insert()
		frappe.set_user("Administrator")
		return doc

	def _shared_users(self, timesheet):
		return frappe.get_all(
			"DocShare",
			filters={"share_doctype": "Timesheet", "share_name": timesheet},
			pluck="user",
		)

	# P2-U7 scenario 1 / P2-AE6

	def test_timesheet_evidence_is_complete_and_an_unrelated_manager_gets_none_of_it(self):
		name = self._pending_timesheet()

		frappe.set_user(MANAGER_USER)
		detail = get_approval_detail("timesheet", name)
		self.assertEqual(detail["kind"], "timesheet")
		self.assertEqual(detail["week_start"], str(self.monday))
		self.assertEqual(len(detail["day_totals"]), 7)
		self.assertEqual(detail["day_totals"][0]["hours"], 8)
		self.assertEqual(detail["day_totals"][1]["hours"], 6.5)
		self.assertEqual(detail["total_hours"], 14.5)
		self.assertEqual(sum(line["total"] for line in detail["lines"]), 14.5)
		self.assertIn("long Monday", detail["note"])
		# The token the decision has to carry back.
		self.assertTrue(detail["modified"])
		self.assertEqual(detail["state"], "Pending Approval")

		self._other(self.OUTSIDER)
		frappe.set_user(self.OUTSIDER)
		queued = [row["name"] for row in get_my_approvals()["pending"]]
		self.assertNotIn(name, queued)
		with self.assertRaises(frappe.PermissionError):
			get_approval_detail("timesheet", name)

	def test_a_skip_level_manager_is_not_queued_a_grand_reports_week(self):
		"""Native read reaches every descendant (Employee is a nested set),
		but only the direct manager may decide. The queue used to be "anybody
		but me" and so listed the week to the manager's own manager, whose
		click then failed with "That request isn't here"."""
		timesheet = self._pending_timesheet()
		skip_level = self._other(self.SECOND_MANAGER)
		# A real save: the nested set (and so native read) only moves on one.
		self._set_reports_to(self.manager_name, skip_level)
		self.addCleanup(self._set_reports_to, self.manager_name, None)

		frappe.set_user(self.SECOND_MANAGER)
		self.assertNotIn(timesheet, [row["name"] for row in get_my_approvals()["pending"]])

		frappe.set_user(MANAGER_USER)
		self.assertIn(timesheet, [row["name"] for row in get_my_approvals()["pending"]])

	# P2-U7 scenario 2

	def test_leave_evidence_carries_the_reason_dates_days_and_status(self):
		leave = self._pending_leave()

		frappe.set_user(MANAGER_USER)
		detail = get_approval_detail("leave", leave.name)
		self.assertEqual(detail["reason"], "Nephew's wedding")
		self.assertEqual(detail["from_date"], str(self.leave_date))
		self.assertEqual(detail["to_date"], str(self.leave_date))
		self.assertEqual(detail["total_days"], 1)
		self.assertEqual(detail["status"], "Open")
		self.assertEqual(detail["state"], "Open")
		self.assertEqual(detail["employee_name"], frappe.db.get_value("Employee", self.employee_name, "employee_name"))

	def test_the_queue_filters_by_kind_and_counts_every_kind(self):
		"""U6 / R13: `kind` narrows the page; `counts` is the whole queue."""
		leave = self._pending_leave()
		timesheet = self._pending_timesheet()

		frappe.set_user(MANAGER_USER)
		result = get_my_approvals(kind="timesheet")
		names = [row["name"] for row in result["pending"]]
		self.assertIn(timesheet, names)
		self.assertNotIn(leave.name, names)
		kinds = {row["name"]: row["count"] for row in result["counts"]["kinds"]}
		# Plan 2026-10-16-001 KTD1: requests left Approvals; `kind=request`
		# stays a valid, empty answer because the dotted path is public.
		# Plan 2026-10-31-001 U9: the roster request is the newest chip.
		self.assertEqual(list(kinds), ["leave", "timesheet", "attendance", "change", "roster"])
		self.assertEqual(result["total"], kinds["timesheet"])
		self.assertGreaterEqual(kinds["leave"], 1)
		self.assertEqual(get_my_approvals(kind="request")["pending"], [])
		with self.assertRaises(frappe.ValidationError):
			get_my_approvals(kind="nonsense")

	def test_the_queue_mixes_both_kinds_oldest_first_and_excludes_the_managers_own_week(self):
		leave = self._pending_leave()
		timesheet = self._pending_timesheet()

		frappe.set_user(MANAGER_USER)
		result = get_my_approvals()
		by_name = {row["name"]: row for row in result["pending"]}
		self.assertIn(leave.name, by_name)
		self.assertIn(timesheet, by_name)
		self.assertEqual(by_name[leave.name]["kind"], "leave")
		self.assertEqual(by_name[timesheet]["kind"], "timesheet")
		self.assertTrue(by_name[timesheet]["initials"])
		self.assertIsNotNone(by_name[timesheet]["age_days"])

		sent = [row["sent_on"] for row in result["pending"] if row["sent_on"]]
		self.assertEqual(sent, sorted(sent), "the queue is oldest first")

		self.assertNotIn(
			self.manager_name,
			[row["employee"] for row in result["pending"]],
			"a manager never decides their own record",
		)

	# P2-U7 scenario 6

	def test_a_leave_approver_with_no_reports_sees_only_the_leave_assigned_to_them(self):
		from helixhr.api import get_portal_bootstrap

		approver_employee = self._other("lone-approver@helixhr.test")
		self.assertEqual(
			frappe.db.count("Employee", {"reports_to": approver_employee, "status": "Active"}), 0
		)
		frappe.db.set_value("Employee", self.employee_name, "leave_approver", "lone-approver@helixhr.test")
		ensure_leave_approver_role("lone-approver@helixhr.test")
		try:
			# Assigned at insert, not patched afterwards: HRMS's own
			# `share_doc_with_approver` runs on save and is what gives an
			# approver outside the reporting line any sight of the record
			# at all (P2-U1 step 2).
			leave = self._pending_leave(approver="lone-approver@helixhr.test")
			timesheet = self._pending_timesheet()

			frappe.set_user("lone-approver@helixhr.test")
			self.assertTrue(get_portal_bootstrap()["can_approve"])
			pending = get_my_approvals()["pending"]
			self.assertIn(leave.name, [row["name"] for row in pending])
			self.assertNotIn(
				timesheet,
				[row["name"] for row in pending],
				"a leave approver is not the timesheet approver",
			)
		finally:
			frappe.set_user("Administrator")
			frappe.db.set_value("Employee", self.employee_name, "leave_approver", MANAGER_USER)

	# P2-U7 scenario 3 and 5

	def test_a_decision_with_no_token_is_refused_before_anything_happens(self):
		leave = self._pending_leave()

		frappe.set_user(MANAGER_USER)
		with self.assertRaises(frappe.ValidationError):
			act_on_approval("Leave Application", leave.name, "Approve")

		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Leave Application", leave.name, "status"), "Open")

	def test_a_timesheet_decided_twice_transitions_once(self):
		name = self._pending_timesheet()

		frappe.set_user(MANAGER_USER)
		current = token("Timesheet", name)
		act_on_approval("Timesheet", name, "Approve", **current)
		# The double tap: the same evidence, sent twice.
		with self.assertRaises(frappe.ValidationError):
			act_on_approval("Timesheet", name, "Approve", **current)
		with self.assertRaises(frappe.ValidationError):
			act_on_approval("Timesheet", name, "Send Back", comment="on second thoughts", **current)

		frappe.set_user("Administrator")
		doc = frappe.get_doc("Timesheet", name)
		self.assertEqual(doc.workflow_state, "Approved")
		self.assertEqual(doc.docstatus, 1)
		self.assertEqual(
			frappe.get_all(
				"Comment",
				filters={
					"reference_doctype": "Timesheet",
					"reference_name": name,
					"comment_type": "Comment",
				},
				pluck="content",
			),
			[],
			"the loser of a concurrent decision leaves no comment",
		)

	def test_a_state_that_moved_under_the_manager_is_refused(self):
		name = self._pending_timesheet()

		frappe.set_user(MANAGER_USER)
		with self.assertRaises(frappe.ValidationError):
			act_on_approval(
				"Timesheet",
				name,
				"Approve",
				expected_modified=frappe.db.get_value("Timesheet", name, "modified"),
				expected_state="Draft",
			)

		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Timesheet", name, "workflow_state"), "Pending Approval")

	# P2-U7 scenario 8

	def test_the_share_exists_only_while_the_week_is_pending(self):
		name = self._pending_timesheet()
		self.assertIn(MANAGER_USER, self._shared_users(name))

		frappe.set_user(MANAGER_USER)
		act_on_approval("Timesheet", name, "Approve", **token("Timesheet", name))

		frappe.set_user("Administrator")
		self.assertEqual(self._shared_users(name), [])

	def test_cancelling_an_approved_week_leaves_no_share_behind(self):
		name = self._pending_timesheet()
		frappe.set_user(MANAGER_USER)
		act_on_approval("Timesheet", name, "Approve", **token("Timesheet", name))

		frappe.set_user("Administrator")
		doc = frappe.get_doc("Timesheet", name)
		doc.cancel()
		self.assertEqual(self._shared_users(name), [])

	# P2-U7 scenario 7

	def test_reassigning_the_manager_moves_every_pending_share(self):
		second_manager_employee = self._other(self.SECOND_MANAGER)
		name = self._pending_timesheet()
		self.assertEqual(self._shared_users(name), [MANAGER_USER])

		frappe.set_user("Administrator")
		employee = frappe.get_doc("Employee", self.employee_name)
		employee.reports_to = second_manager_employee
		employee.save()

		shared = self._shared_users(name)
		self.assertEqual(shared, [self.SECOND_MANAGER], "only the current manager holds the week")

		# The old manager loses the decision as well as the read.
		frappe.set_user(MANAGER_USER)
		self.assertNotIn(name, [row["name"] for row in get_my_approvals()["pending"]])
		with self.assertRaises(frappe.PermissionError):
			get_approval_detail("timesheet", name)
		with self.assertRaises(frappe.PermissionError):
			act_on_approval(
				"Timesheet",
				name,
				"Approve",
				expected_modified=frappe.db.get_value("Timesheet", name, "modified"),
				expected_state="Pending Approval",
			)

		# The new one gets both.
		frappe.set_user(self.SECOND_MANAGER)
		self.assertIn(name, [row["name"] for row in get_my_approvals()["pending"]])
		self.assertEqual(get_approval_detail("timesheet", name)["name"], name)

	def test_changing_the_managers_own_login_moves_every_pending_share(self):
		"""The same defect from the other side. A rename, an Entra migration
		or a duplicate-account cleanup changes the *manager's* `user_id`;
		`_approver_user` then answers the new address and the portal refuses
		the old one, while the DocShare granting write+submit on every
		pending week still pointed at the old account -- reachable through
		`frappe.client.set_value`, `/api/resource` and `apply_workflow`."""
		name = self._pending_timesheet()
		self.assertEqual(self._shared_users(name), [MANAGER_USER])

		frappe.set_user("Administrator")
		renamed = "manager-renamed@helixhr.test"
		if not frappe.db.exists("User", renamed):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": renamed,
					"first_name": "Renamed",
					"last_name": "Manager",
					"send_welcome_email": 0,
					"roles": [{"doctype": "Has Role", "role": "Employee"}],
				}
			).insert(ignore_permissions=True)
		self.addCleanup(self._restore_manager_record)

		manager = frappe.get_doc("Employee", self.manager_name)
		manager.user_id = renamed
		manager.save()

		self.assertEqual(self._shared_users(name), [renamed])
		frappe.set_user(MANAGER_USER)
		with self.assertRaises(frappe.PermissionError):
			get_approval_detail("timesheet", name)

		# And a manager who leaves keeps nothing at all.
		frappe.set_user("Administrator")
		manager.reload()
		manager.status = "Inactive"
		manager.save()
		self.assertEqual(self._shared_users(name), [])

	def _restore_manager_record(self):
		frappe.set_user("Administrator")
		manager = frappe.get_doc("Employee", self.manager_name)
		manager.status = "Active"
		manager.user_id = MANAGER_USER
		manager.save(ignore_permissions=True)


class TestLeaveApprovalIsNative(IntegrationTestCase):
	"""P2-U1 / P2-R10 / P2-AE1: approving leave through the portal must run
	the native HRMS submit lifecycle, not just stamp a status field, and
	nothing at all may happen before the caller is authorized."""

	def setUp(self):
		self.employee_name, _, self.manager_name, _ = make_test_employee_and_manager()
		frappe.db.set_value("Employee", self.employee_name, "reports_to", self.manager_name)
		frappe.db.set_value("Employee", self.employee_name, "leave_approver", MANAGER_USER)
		ensure_leave_approver_role(MANAGER_USER)
		ensure_holiday_list_assignment(frappe.db.get_value("Employee", self.employee_name, "company"))
		# One day per test method, and the method clears that day first.
		# Leave state is not rolled back between test methods on a real
		# bench (see docs/runbook.md), and HRMS refuses two applications
		# that overlap -- so a shared or reused day makes this class fail
		# on its second run rather than on a real defect. Consecutive
		# even offsets from day 96 keep every date inside the current
		# allocation period (the allocation ends with the calendar year, and
		# each method added here costs two more days), clear of the other fixtures in this repo
		# (which sit inside the first 98 days, on odd offsets), and never
		# consecutive -- Casual Leave caps continuous days, and HRMS reads
		# two applications on adjacent days as one continuous leave.
		methods = sorted(name for name in dir(self) if name.startswith("test_"))
		self.leave_date = add_days(today(), 96 + 2 * methods.index(self.id().split(".")[-1]))
		self._clear_leave_on(self.leave_date)
		# U1 counts Open requests against the balance; earlier methods' stay.
		clear_open_leave(self.employee_name)

	def tearDown(self):
		frappe.set_user("Administrator")

	# helpers

	def _clear_leave_on(self, date):
		for name in frappe.get_all(
			"Leave Application",
			filters={
				"employee": self.employee_name,
				"from_date": ["<=", str(date)],
				"to_date": [">=", str(date)],
			},
			pluck="name",
		):
			doc = frappe.get_doc("Leave Application", name)
			if doc.docstatus == 1:
				doc.cancel()
			frappe.delete_doc("Leave Application", name, force=True, ignore_permissions=True)

	def _pending_leave(self):
		ensure_leave_allocation(self.employee_name, "Casual Leave", 5)
		frappe.set_user(EMPLOYEE_USER)
		doc = frappe.get_doc(
			{
				"doctype": "Leave Application",
				"employee": self.employee_name,
				"leave_type": "Casual Leave",
				"from_date": str(self.leave_date),
				"to_date": str(self.leave_date),
				"description": "test",
				"leave_approver": MANAGER_USER,
			}
		)
		doc.insert()
		frappe.set_user("Administrator")
		return doc

	def _balance(self):
		from hrms.hr.doctype.leave_application.leave_application import get_leave_balance_on

		return get_leave_balance_on(self.employee_name, "Casual Leave", str(self.leave_date))

	def _ledger(self, name):
		return frappe.get_all(
			"Leave Ledger Entry",
			filters={"transaction_name": name, "docstatus": 1},
			fields=["leaves"],
		)

	def _comments(self, name):
		return frappe.get_all(
			"Comment",
			filters={
				"reference_doctype": "Leave Application",
				"reference_name": name,
				"comment_type": "Comment",
			},
			pluck="content",
		)

	def _notifications(self, name):
		return frappe.get_all(
			"Notification Log",
			filters={"document_type": "Leave Application", "document_name": name},
			pluck="subject",
		)

	# P2-AE1

	def test_approval_submits_writes_the_ledger_and_consumes_balance(self):
		leave = self._pending_leave()
		before = self._balance()

		frappe.set_user(MANAGER_USER)
		result = act_on_approval(
			"Leave Application", leave.name, "Approve", **token("Leave Application", leave.name)
		)
		self.assertEqual(result["state"], "Approved")

		frappe.set_user("Administrator")
		doc = frappe.get_doc("Leave Application", leave.name)
		self.assertEqual(doc.status, "Approved")
		self.assertEqual(doc.docstatus, 1)

		ledger = self._ledger(leave.name)
		self.assertEqual(len(ledger), 1)
		self.assertEqual(ledger[0].leaves, -1.0)
		self.assertEqual(self._balance(), before - 1)

		self.assertTrue(
			[subject for subject in self._notifications(leave.name) if "Approved" in subject],
			"the HelixHR Leave Status Changed notification should carry the new status",
		)

	def test_send_back_keeps_the_reason_stays_unsubmitted_and_consumes_nothing(self):
		"""P4-R3: this is the *send back*, which is what the portal's one
		button used to mean when it was labelled Reject. It still leaves the
		application at docstatus 0 with HRMS status Rejected, so the employee
		can edit and resend it. The terminal Reject is a different action and
		submits -- `test_leave_flow.test_a_final_reject_submits_consumes_nothing_and_frees_the_dates`
		covers that."""
		leave = self._pending_leave()
		before = self._balance()

		frappe.set_user(MANAGER_USER)
		act_on_approval(
			"Leave Application",
			leave.name,
			"Send Back",
			comment="Two people are already out",
			**token("Leave Application", leave.name),
		)

		frappe.set_user("Administrator")
		doc = frappe.get_doc("Leave Application", leave.name)
		self.assertEqual(doc.status, "Rejected")
		self.assertEqual(doc.docstatus, 0)

		reasons = [frappe.utils.strip_html(c).strip() for c in self._comments(leave.name)]
		self.assertIn("Two people are already out", reasons)

		self.assertEqual(self._ledger(leave.name), [])
		self.assertEqual(self._balance(), before)

	def test_nobody_but_the_approver_can_act_or_even_leave_a_comment(self):
		leave = self._pending_leave()

		unrelated = "unrelated-manager@helixhr.test"
		if not frappe.db.exists("User", unrelated):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": unrelated,
					"first_name": "Unrelated",
					"send_welcome_email": 0,
					"roles": [{"doctype": "Has Role", "role": "Employee"}],
				}
			).insert(ignore_permissions=True)
		ensure_leave_approver_role(unrelated)

		current = token("Leave Application", leave.name)
		for user in (unrelated, EMPLOYEE_USER):
			frappe.set_user(user)
			with self.assertRaises(frappe.PermissionError):
				act_on_approval("Leave Application", leave.name, "Approve", **current)
			with self.assertRaises(frappe.PermissionError):
				act_on_approval("Leave Application", leave.name, "Reject", comment="mine now", **current)

		frappe.set_user("Administrator")
		doc = frappe.get_doc("Leave Application", leave.name)
		self.assertEqual(doc.status, "Open")
		self.assertEqual(doc.docstatus, 0)
		# The P2-U1 defect: add_comment used to run before the approver check.
		self.assertEqual(self._comments(leave.name), [])
		self.assertEqual(self._ledger(leave.name), [])

	def test_the_employee_cannot_submit_their_own_leave_on_the_generic_route(self):
		leave = self._pending_leave()

		frappe.set_user(EMPLOYEE_USER)
		self.assertFalse(frappe.has_permission("Leave Application", "submit", doc=leave.name))
		doc = frappe.get_doc("Leave Application", leave.name)
		doc.status = "Approved"
		with self.assertRaises(frappe.PermissionError):
			doc.submit()

		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Leave Application", leave.name, "docstatus"), 0)
		self.assertEqual(self._ledger(leave.name), [])

	def test_a_second_decision_is_refused_with_no_second_effect(self):
		"""Concurrent approve/approve and approve/reject: the row is locked
		for update and the state check runs before any side effect, so the
		loser changes nothing and leaves no contradicting comment."""
		leave = self._pending_leave()

		frappe.set_user(MANAGER_USER)
		stale = token("Leave Application", leave.name)
		act_on_approval("Leave Application", leave.name, "Approve", **stale)

		# The loser of a concurrent approve/approve and of an
		# approve/reject: same record, same token, already decided.
		with self.assertRaises(frappe.ValidationError):
			act_on_approval("Leave Application", leave.name, "Approve", **stale)
		with self.assertRaises(frappe.ValidationError):
			act_on_approval(
				"Leave Application", leave.name, "Reject", comment="changed my mind", **stale
			)
		# And with a *fresh* token, which is the reassure-yourself-and-retry
		# case: still refused, because the record is no longer open.
		with self.assertRaises(frappe.ValidationError):
			act_on_approval(
				"Leave Application", leave.name, "Reject", comment="changed my mind",
				**token("Leave Application", leave.name),
			)

		frappe.set_user("Administrator")
		self.assertEqual(len(self._ledger(leave.name)), 1)
		self.assertEqual(self._comments(leave.name), [])
		self.assertEqual(frappe.db.get_value("Leave Application", leave.name, "status"), "Approved")

	def test_a_stale_expected_modified_is_refused(self):
		leave = self._pending_leave()

		frappe.set_user(MANAGER_USER)
		with self.assertRaises(frappe.ValidationError):
			act_on_approval(
				"Leave Application",
				leave.name,
				"Reject",
				comment="stale",
				expected_modified="2000-01-01 00:00:00",
			)

		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Leave Application", leave.name, "status"), "Open")
		self.assertEqual(self._comments(leave.name), [])

		# The current token still works.
		frappe.set_user(MANAGER_USER)
		act_on_approval("Leave Application", leave.name, "Approve", **token("Leave Application", leave.name))
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Leave Application", leave.name, "docstatus"), 1)

	def test_the_approvers_submit_grant_is_native(self):
		"""P2-U1 step 2: the portal calls doc.submit() with no
		ignore_permissions, so the grant has to already exist. Employee is a
		nested set, so a manager's own User Permission covers their reports;
		the Leave Approver role HRMS auto-grants carries submit at permlevel
		0. An approver outside the reporting line instead gets the submit=1
		DocShare hrms.hr.utils.share_doc_with_approver creates on save."""
		leave = self._pending_leave()

		frappe.set_user(MANAGER_USER)
		self.assertTrue(frappe.has_permission("Leave Application", "submit", doc=leave.name))

		frappe.set_user("Administrator")
		roles = frappe.get_roles(MANAGER_USER)
		shared = frappe.get_all(
			"DocShare",
			filters={
				"share_doctype": "Leave Application",
				"share_name": leave.name,
				"user": MANAGER_USER,
				"submit": 1,
			},
			pluck="name",
		)
		self.assertTrue(
			"Leave Approver" in roles or shared,
			"neither the native Leave Approver role nor an HRMS DocShare grants submit",
		)

	def test_an_approver_without_the_leave_approver_role_can_still_decide(self):
		"""HRMS's `status` is permlevel 1, writable only by Leave Approver /
		HR User / HR Manager, and HRMS grants Leave Approver only to users
		named on `Employee.leave_approver`. A Department approver -- what
		`get_employee_leave_approver` falls back to -- never gets it, yet
		passes the portal check and holds submit through the DocShare. Before
		the fix Frappe silently reset `status` to Open on save, so Approve and
		Reject failed with "Only Leave Applications with status 'Approved'
		and 'Rejected' can be submitted" and Send Back saved nothing."""
		self.addCleanup(lambda: frappe.get_doc("User", MANAGER_USER).add_roles("Leave Approver"))
		for action, status, docstatus in (
			("Approve", "Approved", 1),
			("Reject", "Rejected", 1),
			("Send Back", "Rejected", 0),
		):
			leave = self._pending_leave()
			# A direct delete, not `remove_roles`: HRMS re-adds the role on
			# User save while an Employee names this user, which is exactly
			# what a Department approver lacks.
			frappe.db.delete("Has Role", {"parent": MANAGER_USER, "role": "Leave Approver"})
			frappe.clear_cache(user=MANAGER_USER)
			# The submit-only share HRMS gives an approver without the role.
			frappe.share.add_docshare(
				"Leave Application",
				leave.name,
				MANAGER_USER,
				submit=1,
				flags={"ignore_share_permission": True},
			)
			frappe.set_user(MANAGER_USER)
			self.assertNotIn("Leave Approver", frappe.get_roles())
			act_on_approval(
				"Leave Application",
				leave.name,
				action,
				comment=None if action == "Approve" else "no",
				**token("Leave Application", leave.name),
			)
			frappe.set_user("Administrator")
			row = frappe.db.get_value("Leave Application", leave.name, ["status", "docstatus"], as_dict=True)
			self.assertEqual((row.status, row.docstatus), (status, docstatus), action)
			self._clear_leave_on(self.leave_date)

	def test_hr_manager_can_approve_a_leave_they_are_not_the_approver_of(self):
		"""The error copy promises "or HR", and `_assert_may_act_on` lets HR
		through -- so the native submit has to accept them too. HRMS's
		`validate_leave_approver` only checks that the field is *set* (it
		never compares it to the session user) and `validate_for_self_approval`
		only blocks the employee themselves, so the HR Manager role's own
		submit permission carries it. Checked here rather than assumed: if
		HRMS starts requiring the named approver, this fails instead of
		production."""
		leave = self._pending_leave()
		self.assertEqual(leave.leave_approver, MANAGER_USER)

		frappe.set_user("Administrator")
		hr_user = "hr-manager-leave@helixhr.test"
		if not frappe.db.exists("User", hr_user):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": hr_user,
					"first_name": "HR",
					"last_name": "Approver",
					"send_welcome_email": 0,
					"roles": [{"doctype": "Has Role", "role": "HR Manager"}],
				}
			).insert(ignore_permissions=True)
		# Plan 2026-10-19-001 U3: the role alone gives no reach; no Employee,
		# so All orgs, as the migration writes it.
		make_assignment(hr_user, "HR Manager", "all")

		frappe.set_user(hr_user)
		result = act_on_approval(
			"Leave Application", leave.name, "Approve", **token("Leave Application", leave.name)
		)

		self.assertEqual(result["state"], "Approved")
		frappe.set_user("Administrator")
		doc = frappe.get_doc("Leave Application", leave.name)
		self.assertEqual(doc.docstatus, 1)
		self.assertEqual(doc.leave_approver, MANAGER_USER, "the named approver is not rewritten")
		self.assertTrue(self._ledger(leave.name), "an HR approval consumes balance like any other")

	def test_leave_with_no_approver_is_refused_by_hr_settings(self):
		"""P2-U1 step 3: the refusal is HR Settings, not portal copy."""
		original = frappe.db.get_single_value(
			"HR Settings", "leave_approver_mandatory_in_leave_application"
		)
		frappe.db.set_single_value("HR Settings", "leave_approver_mandatory_in_leave_application", 1)
		try:
			ensure_leave_allocation(self.employee_name, "Casual Leave", 5)
			frappe.set_user(EMPLOYEE_USER)
			with self.assertRaises(frappe.ValidationError):
				frappe.get_doc(
					{
						"doctype": "Leave Application",
						"employee": self.employee_name,
						"leave_type": "Casual Leave",
						"from_date": str(self.leave_date),
						"to_date": str(self.leave_date),
						"description": "no approver",
					}
				).insert()
		finally:
			frappe.set_user("Administrator")
			frappe.db.set_single_value(
				"HR Settings", "leave_approver_mandatory_in_leave_application", original
			)

	def test_self_approval_is_refused_by_hr_settings(self):
		"""P4-R8 now refuses this one step earlier -- `_assert_may_act_on`
		checks "not your own request" before anything else and does not
		consult HR Settings at all. The setting is still what closes the
		Desk route, so the switch is left flipped here on purpose."""
		original = frappe.db.get_single_value("HR Settings", "prevent_self_leave_approval")
		frappe.db.set_single_value("HR Settings", "prevent_self_leave_approval", 1)
		try:
			ensure_leave_allocation(self.employee_name, "Casual Leave", 5)
			frappe.db.set_value("Employee", self.employee_name, "leave_approver", EMPLOYEE_USER)
			ensure_leave_approver_role(EMPLOYEE_USER)
			frappe.set_user(EMPLOYEE_USER)
			leave = frappe.get_doc(
				{
					"doctype": "Leave Application",
					"employee": self.employee_name,
					"leave_type": "Casual Leave",
					"from_date": str(self.leave_date),
					"to_date": str(self.leave_date),
					"description": "self approval",
					"leave_approver": EMPLOYEE_USER,
				}
			)
			leave.insert()
			# A PermissionError, not HRMS's ValidationError: R8's refusal runs
			# first and Frappe's PermissionError is not a ValidationError
			# subclass, so asserting the old class here would only prove that
			# the portal never reached HR Settings.
			with self.assertRaises(frappe.PermissionError):
				act_on_approval(
					"Leave Application", leave.name, "Approve", **token("Leave Application", leave.name)
				)
			frappe.set_user("Administrator")
			self.assertEqual(frappe.db.get_value("Leave Application", leave.name, "docstatus"), 0)
		finally:
			frappe.set_user("Administrator")
			frappe.db.set_value("Employee", self.employee_name, "leave_approver", MANAGER_USER)
			frappe.db.set_single_value("HR Settings", "prevent_self_leave_approval", original)
			# Hand the role back. Leave Approver carries submit on Leave
			# Application at permlevel 0, so leaving it on the employee
			# would quietly grant them the very permission the next test
			# asserts they do not have.
			user_doc = frappe.get_doc("User", EMPLOYEE_USER)
			user_doc.set("roles", [row for row in user_doc.roles if row.role != "Leave Approver"])
			user_doc.save(ignore_permissions=True)

	def test_an_unsubmitted_approved_row_is_not_treated_as_leave(self):
		"""P2-R10 / P2-U1 step 4 and 10: the legacy defect state. It consumes
		nothing, preflight counts it, and the server never reports it as a
		day off."""
		from helixhr.api import _leave_days
		from helixhr.preflight import WARN, check_unsubmitted_approved_leave

		leave = self._pending_leave()
		# Exactly what the pre-P2-U1 approval path left behind.
		frappe.db.set_value("Leave Application", leave.name, "status", "Approved", update_modified=False)

		self.assertEqual(self._ledger(leave.name), [])
		self.assertNotIn(
			str(self.leave_date), _leave_days(self.employee_name, self.leave_date, self.leave_date)
		)

		result = check_unsubmitted_approved_leave()
		self.assertEqual(result["status"], WARN)
		self.assertIn("never submitted", result["detail"])


class TestAttendanceRequestApprovals(IntegrationTestCase):
	"""P3-U6. The third kind in the manager's queue: what it lists, what the
	manager reads before deciding, and every refusal (P3-R16, P3-KTD7,
	P3-AE7, P3-AE8).

	Each method picks its own past-year window, hashed from the test id and
	never nearer than 450 days back, and removes what it wrote in tearDown:
	IntegrationTestCase does not roll back between methods here
	(docs/runbook.md) and HRMS refuses two overlapping requests for one
	employee.
	"""

	def setUp(self):
		frappe.set_user("Administrator")
		self.employee_name, _, self.manager_name, _ = make_test_employee_and_manager()
		frappe.db.set_value("Employee", self.employee_name, "reports_to", self.manager_name)
		self.company = frappe.db.get_value("Employee", self.employee_name, "company")
		ensure_holiday_list_assignment(self.company)
		self.hr_user = ensure_hr_manager_user()

		digest = int(hashlib.md5(self.id().encode()).hexdigest(), 16)
		self.start = add_days(today(), -(450 + 3 * (digest % 600)))
		# The attendance-request preview resolves the holiday list per date
		# (P3-U9), so this method's past-year window needs an assignment that
		# covers it and not only the current-year one.
		ensure_holiday_list_assignment_from(self.company, self.start)
		self.created = []

	def tearDown(self):
		frappe.set_user("Administrator")
		for name in self.created:
			if not frappe.db.exists(DOCTYPE, name):
				continue
			doc = frappe.get_doc(DOCTYPE, name)
			if doc.docstatus == 1:
				doc.cancel()
			for row in frappe.get_all("Attendance", filters={"attendance_request": name}, pluck="name"):
				attendance = frappe.get_doc("Attendance", row)
				if attendance.docstatus == 1:
					attendance.cancel()
				frappe.delete_doc("Attendance", row, force=True, ignore_permissions=True)
			frappe.db.delete("DocShare", {"share_doctype": DOCTYPE, "share_name": name})
			frappe.delete_doc(DOCTYPE, name, force=True, ignore_permissions=True)
		frappe.db.set_value("Employee", self.employee_name, "reports_to", self.manager_name)

	# --- helpers -----------------------------------------------------------

	def _day(self, offset=0):
		return str(add_days(self.start, offset))

	def _pending_manager(self, days=1, reason="Work From Home", explanation="Router died"):
		frappe.set_user(EMPLOYEE_USER)
		created = create_my_attendance_request(
			from_date=self._day(),
			to_date=self._day(days - 1),
			reason=reason,
			explanation=explanation,
		)
		self.created.append(created["name"])
		send_my_attendance_request(created["name"], expected_modified=created["modified"])
		frappe.set_user("Administrator")
		return created["name"]

	def _state(self, name):
		return frappe.db.get_value(DOCTYPE, name, "workflow_state")

	def _queue_names(self, kind="attendance"):
		return [row["name"] for row in get_my_approvals()["pending"] if row["kind"] == kind]

	# --- the queue and the evidence (P3-AE7) --------------------------------

	def test_the_queue_carries_the_reason_dates_explanation_and_what_the_calendar_shows(self):
		name = self._pending_manager(days=2)

		frappe.set_user(MANAGER_USER)
		row = next(entry for entry in get_my_approvals()["pending"] if entry["name"] == name)
		self.assertEqual(row["kind"], "attendance")
		self.assertEqual(row["doctype"], DOCTYPE)
		self.assertEqual(row["reason"], "Work From Home")
		self.assertEqual(row["explanation"], "Router died")
		self.assertEqual(row["status"], "Pending Manager")
		self.assertEqual(row["total_days"], 2)
		self.assertFalse(row["half_day"])
		self.assertEqual([day["date"] for day in row["calendar"]], [self._day(), self._day(1)])
		self.assertEqual({day["status"] for day in row["calendar"]}, {None})

		detail = get_approval_detail("attendance", name)
		self.assertEqual(detail["kind"], "attendance")
		self.assertEqual(detail["explanation"], "Router died")
		self.assertEqual(detail["state"], "Pending Manager")
		self.assertEqual(detail["total_days"], 2)
		self.assertTrue(detail["working_days_known"])
		self.assertEqual(len(detail["days"]), 2)
		self.assertEqual(detail["modified"], str(frappe.db.get_value(DOCTYPE, name, "modified")))

	def test_the_managers_approve_is_the_decision_and_writes_the_attendance(self):
		"""P4-R6: one step. The manager's Approve submits the request, so the
		Attendance rows exist the moment they decide -- it used to move the
		request to Pending HR and write nothing."""
		name = self._pending_manager()

		frappe.set_user(MANAGER_USER)
		result = act_on_approval(DOCTYPE, name, "Approve", **token(DOCTYPE, name))
		self.assertEqual(result["state"], "Approved")

		frappe.set_user("Administrator")
		self.assertEqual(self._state(name), "Approved")
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "docstatus"), 1)
		self.assertEqual(
			len(frappe.get_all("Attendance", filters={"attendance_request": name})),
			1,
			"HRMS's cascaded Attendance insert has to succeed under the manager's session",
		)
		self.assertEqual(
			frappe.get_all("DocShare", filters={"share_doctype": DOCTYPE, "share_name": name}),
			[],
			"the manager's access ends with their decision",
		)

	# --- refusals (P3-AE8) --------------------------------------------------

	def test_send_back_without_a_reason_is_refused_and_leaves_no_comment(self):
		name = self._pending_manager()

		frappe.set_user(MANAGER_USER)
		with self.assertRaises(frappe.ValidationError):
			act_on_approval(DOCTYPE, name, "Send Back", **token(DOCTYPE, name))

		frappe.set_user("Administrator")
		self.assertEqual(self._state(name), "Pending Manager")
		self.assertEqual(
			frappe.get_all(
				"Comment",
				filters={"reference_doctype": DOCTYPE, "reference_name": name, "comment_type": "Comment"},
				pluck="content",
			),
			[],
		)

	def test_send_back_with_a_reason_records_it(self):
		name = self._pending_manager()

		frappe.set_user(MANAGER_USER)
		act_on_approval(DOCTYPE, name, "Send Back", comment="Pick the Tuesday", **token(DOCTYPE, name))

		frappe.set_user("Administrator")
		self.assertEqual(self._state(name), "Sent Back")
		self.assertEqual(
			frappe.db.get_value(DOCTYPE, name, DECISION_REASON_FIELD),
			"Pick the Tuesday",
			"P4-KTD7a: the reason lives on the record, which outlives its comments",
		)
		self.assertEqual(
			frappe.utils.strip_html(
				frappe.db.get_value(
					"Comment",
					{"reference_doctype": DOCTYPE, "reference_name": name, "comment_type": "Comment"},
					"content",
				)
			).strip(),
			"Pick the Tuesday",
		)

	# P3-U6 scenario 5

	def test_an_unrelated_manager_gets_no_detail_and_cannot_act(self):
		frappe.set_user("Administrator")
		make_test_user(OTHER_MANAGER_USER, self.company)
		name = self._pending_manager()

		frappe.set_user(OTHER_MANAGER_USER)
		with self.assertRaises(frappe.PermissionError):
			get_approval_detail("attendance", name)
		with self.assertRaises(frappe.PermissionError):
			act_on_approval(DOCTYPE, name, "Approve", **token(DOCTYPE, name))
		self.assertNotIn(name, self._queue_names())

		frappe.set_user("Administrator")
		self.assertEqual(self._state(name), "Pending Manager")

	# P3-U6 scenario 6 / P3-KTD7

	def test_a_decided_request_is_in_nobodys_portal_queue_and_cannot_be_acted_on(self):
		"""P4-U1: the state the manager's Approve reaches is Approved, not
		Pending HR. The HR queue itself arrives in P4-U3; until then HR's own
		portal action on a decided request is refused like anybody's."""
		name = self._pending_manager()
		frappe.set_user(MANAGER_USER)
		act_on_approval(DOCTYPE, name, "Approve", **token(DOCTYPE, name))
		self.assertNotIn(name, self._queue_names())

		# The manager's own second attempt, and an HR Manager's from the
		# portal: both are refused as already decided.
		with self.assertRaises(frappe.ValidationError) as refused:
			act_on_approval(DOCTYPE, name, "Approve", **token(DOCTYPE, name))
		self.assertIn("already been decided", str(refused.exception))

		# The HR Manager fixture holds the role and no Employee record, so
		# it has no portal queue at all -- only the action to refuse.
		frappe.set_user(self.hr_user)
		with self.assertRaises(frappe.ValidationError):
			act_on_approval(DOCTYPE, name, "Approve", **token(DOCTYPE, name))

		frappe.set_user("Administrator")
		self.assertEqual(self._state(name), "Approved")

	def test_a_stale_token_is_refused(self):
		name = self._pending_manager()
		stale = token(DOCTYPE, name)

		frappe.set_user("Administrator")
		frappe.db.set_value(DOCTYPE, name, "explanation", "HR touched this")

		frappe.set_user(MANAGER_USER)
		with self.assertRaises(frappe.ValidationError):
			act_on_approval(DOCTYPE, name, "Approve", **stale)
		# And the other half of the token: the state, read from
		# `workflow_state` rather than from a `status` field this doctype
		# does not have (P3-U6 step 0).
		with self.assertRaises(frappe.ValidationError):
			act_on_approval(
				DOCTYPE,
				name,
				"Approve",
				expected_modified=frappe.db.get_value(DOCTYPE, name, "modified"),
				expected_state="Pending HR",
			)

		frappe.set_user("Administrator")
		self.assertEqual(self._state(name), "Pending Manager")

	def test_every_kind_is_registered_in_every_per_kind_map(self):
		"""P3-U6 step 0, P3-U9. The table replaced `if timesheet else leave`,
		where a third doctype silently became a Timesheet. A kind missing one
		of the per-kind answers would reintroduce exactly that."""
		from helixhr import api

		doctypes = set(api._APPROVAL_DOCTYPES.values())
		self.assertEqual(set(api._APPROVAL_KINDS), doctypes)
		for doctype, kind in api._APPROVAL_KINDS.items():
			self.assertEqual(
				set(kind),
				{
					"state_field",
					"detail",
					"may_act",
					"is_open",
					"open_message",
					"hr_state",
					"hr_queue",
					"act",
				},
				msg=doctype,
			)
		self.assertEqual(set(api._QUEUE_TITLE), set(api._APPROVAL_DOCTYPES))
		# HR Request has no line-manager half and no "recently decided" receipt
		# feed yet -- its whole queue is `_hr_request_summaries`, reached
		# through `_APPROVAL_KINDS["HR Request"]["hr_queue"]` rather than
		# either tuple below (P5-U6; the receipts feed is explicitly deferred
		# in the plan's Deferred to Follow-Up Work). The doctypes that do have
		# both must still each have exactly one entry. HelixHR Timesheet
		# Change (plan 2026-10-04-003 U3) joins the line-manager half with a
		# queue collector of its own; it has no "recently decided" receipt on
		# purpose -- the employee already hears every accept and decline
		# through `timesheet_change_decided`, and the request's own record
		# carries the outcome (R21). Timesheets left the receipt list too
		# (plan 2026-10-15-002 KTD8): they have their own tab.
		# Plan 2026-10-31-001 U9: the roster request (the sixth kind) is HR's
		# alone like HR Request -- the submitting manager is its `employee`, so
		# a line-manager half would be their own manager deciding it. Its
		# receipt is stamped (`_DECIDED_STAMPED_COLLECTORS`), like the change
		# request's.
		self.assertEqual(len(doctypes), 6)
		line_manager_doctypes = doctypes - {"HR Request", "HelixHR Roster Change"}
		self.assertEqual(len(api._APPROVAL_SUMMARY_COLLECTORS), len(line_manager_doctypes))
		self.assertEqual(
			len(api._DECIDED_COLLECTORS),
			len(line_manager_doctypes - {"HelixHR Timesheet Change", "Timesheet"}),
		)
		# Each kind's "already decided" sentence names its own record type.
		self.assertEqual(
			len({kind["open_message"] for kind in api._APPROVAL_KINDS.values()}), len(doctypes)
		)

	def test_a_decided_request_is_the_managers_receipt(self):
		name = self._pending_manager()
		frappe.set_user(MANAGER_USER)
		act_on_approval(DOCTYPE, name, "Approve", **token(DOCTYPE, name))

		receipts = [row for row in get_my_approvals()["decided"] if row["name"] == name]
		self.assertEqual(len(receipts), 1)
		self.assertEqual(receipts[0]["kind"], "attendance")
		self.assertEqual(receipts[0]["label"], "Attendance request")
		self.assertEqual(receipts[0]["status"], "Approved")


class TestFourOutcomesAndTheHrQueue(IntegrationTestCase):
	"""P4-U3. The four outcomes on the server, the one rule table behind
	them, and the HR queue inside the portal (P4-R1, R5, R6, R8, R9, R11,
	R12, R13).

	Its own employees on purpose. `EMPLOYEE_USER`'s Leave Allocation on a
	long-lived bench predates this suite and drifts (docs/runbook.md), and
	this class needs three distinct reporting lines anyway: a manager's
	report, an HR Manager's *own* report, and the HR Manager themselves.

	Attendance windows are the past-year pattern the other request suites
	use -- hashed from the test id, never nearer than 450 days back -- so two
	methods can never collide on HRMS's overlap rule.
	"""

	HR_REPORT_USER = "hr-queue-report@helixhr.test"
	QUEUE_EMPLOYEE_USER = "hr-queue-employee@helixhr.test"

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		# Every Send to HR fires an Email-channel Notification from inside
		# the save, and `frappe.sendmail` throws with no default outgoing
		# account (P4-KTD9).
		ensure_test_email_account()

	def setUp(self):
		frappe.set_user("Administrator")
		_, _, self.manager_name, _ = make_test_employee_and_manager()
		self.company = frappe.db.get_value("Employee", self.manager_name, "company")
		ensure_holiday_list_assignment(self.company)

		self.hr_employee, self.hr_user = make_test_hr_manager_employee()
		self.employee_name = make_test_user(
			self.QUEUE_EMPLOYEE_USER, self.company, reports_to=self.manager_name
		)
		self.hr_report = make_test_user(
			self.HR_REPORT_USER, self.company, reports_to=self.hr_employee
		)
		# The HR Manager is somebody's report too, so a request of their own
		# has a manager to go to -- which is what makes "nobody decides their
		# own" testable on the one identity that used to bypass it.
		frappe.db.set_value("Employee", self.hr_employee, "reports_to", self.manager_name)
		for employee in (self.employee_name, self.hr_employee, self.hr_report):
			frappe.db.set_value("Employee", employee, "leave_approver", MANAGER_USER)
		ensure_leave_approver_role(MANAGER_USER)

		digest = int(hashlib.md5(self.id().encode()).hexdigest(), 16)
		self.start = add_days(today(), -(450 + 3 * (digest % 600)))
		ensure_holiday_list_assignment_from(self.company, self.start)
		self.leave_date = add_days(today(), 20 + (digest % 60))
		self.created = []
		self.attendance = []

	def tearDown(self):
		frappe.set_user("Administrator")
		for name in self.created:
			if not frappe.db.exists(DOCTYPE, name):
				continue
			doc = frappe.get_doc(DOCTYPE, name)
			if doc.docstatus == 1:
				doc.cancel()
			for row in frappe.get_all("Attendance", filters={"attendance_request": name}, pluck="name"):
				self.attendance.append(row)
			frappe.db.delete("DocShare", {"share_doctype": DOCTYPE, "share_name": name})
			frappe.delete_doc(DOCTYPE, name, force=True, ignore_permissions=True)
		for row in set(self.attendance):
			if not frappe.db.exists("Attendance", row):
				continue
			doc = frappe.get_doc("Attendance", row)
			if doc.docstatus == 1:
				doc.cancel()
			frappe.delete_doc("Attendance", row, force=True, ignore_permissions=True)

	# --- helpers -----------------------------------------------------------

	def _day(self, offset=0):
		return str(add_days(self.start, offset))

	def _pending_manager_request(self, employee_user=None, days=1):
		frappe.set_user(employee_user or self.QUEUE_EMPLOYEE_USER)
		created = create_my_attendance_request(
			from_date=self._day(),
			to_date=self._day(days - 1),
			reason="Work From Home",
			explanation="Router died",
		)
		self.created.append(created["name"])
		send_my_attendance_request(created["name"], expected_modified=created["modified"])
		frappe.set_user("Administrator")
		return created["name"]

	def _seed_attendance(self, offset, status, employee=None):
		frappe.set_user("Administrator")
		doc = frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": employee or self.employee_name,
				"attendance_date": self._day(offset),
				"status": status,
				"company": self.company,
			}
		)
		doc.insert(ignore_permissions=True)
		doc.submit()
		self.attendance.append(doc.name)
		return doc.name

	def _project(self):
		from helixhr.tests.utils import TEST_COMPANY, ensure_test_company

		project_name = "_Test HR Queue Project"
		existing = frappe.db.get_value("Project", {"project_name": project_name}, "name")
		if not existing:
			ensure_test_company()
			existing = (
				frappe.get_doc(
					{
						"doctype": "Project",
						"project_name": project_name,
						"status": "Open",
						"company": TEST_COMPANY,
					}
				)
				.insert(ignore_permissions=True)
				.name
			)
		for user in (self.QUEUE_EMPLOYEE_USER, self.HR_REPORT_USER):
			if not frappe.db.exists(
				"User Permission", {"user": user, "allow": "Project", "for_value": existing}
			):
				frappe.get_doc(
					{
						"doctype": "User Permission",
						"user": user,
						"allow": "Project",
						"for_value": existing,
					}
				).insert(ignore_permissions=True)
		return existing

	def _pending_timesheet(self, employee_user=None):
		"""One Pending Approval week, on a window hashed from the test id so
		two methods never write the same week for the same employee."""
		project = self._project()
		user = employee_user or self.QUEUE_EMPLOYEE_USER
		digest = int(hashlib.md5(f"{self.id()}:{user}".encode()).hexdigest(), 16)
		monday, _ = get_week_bounds(add_days(today(), (digest % 200000) * 7))
		frappe.set_user(user)
		frappe.cache.delete(f"helixhr:rate-limit:save_my_week:{user}")
		name = save_my_week(
			str(monday), json.dumps([{"date": str(monday), "project": project, "hours": 4, "note": ""}])
		)
		apply_workflow({"doctype": "Timesheet", "name": name}, "Submit")
		frappe.set_user("Administrator")
		self.addCleanup(self._remove_timesheet, name)
		return name

	def _remove_timesheet(self, name):
		frappe.set_user("Administrator")
		if not frappe.db.exists("Timesheet", name):
			return
		doc = frappe.get_doc("Timesheet", name)
		if doc.docstatus == 1:
			doc.cancel()
		frappe.db.delete("DocShare", {"share_doctype": "Timesheet", "share_name": name})
		frappe.delete_doc("Timesheet", name, force=True, ignore_permissions=True)

	def _open_leave(self, employee=None, user=None, leave_type="Casual Leave"):
		employee = employee or self.employee_name
		user = user or self.QUEUE_EMPLOYEE_USER
		ensure_leave_allocation(employee, leave_type, 30)
		frappe.set_user("Administrator")
		for existing in frappe.get_all(
			"Leave Application",
			filters={"employee": employee, "from_date": str(self.leave_date)},
			pluck="name",
		):
			frappe.delete_doc("Leave Application", existing, force=True, ignore_permissions=True)
		frappe.set_user(user)
		doc = frappe.get_doc(
			{
				"doctype": "Leave Application",
				"employee": employee,
				"leave_type": leave_type,
				"from_date": str(self.leave_date),
				"to_date": str(self.leave_date),
				"description": "hr queue",
				"leave_approver": frappe.db.get_value("Employee", employee, "leave_approver"),
			}
		)
		doc.insert()
		frappe.set_user("Administrator")
		self.addCleanup(self._remove_leave, doc.name)
		return doc.name

	def _remove_leave(self, name):
		frappe.set_user("Administrator")
		if not frappe.db.exists("Leave Application", name):
			return
		doc = frappe.get_doc("Leave Application", name)
		if doc.docstatus == 1:
			doc.cancel()
		frappe.delete_doc("Leave Application", name, force=True, ignore_permissions=True)

	def _queue(self):
		return {row["name"]: row for row in get_my_approvals()["pending"]}

	# --- the action list is a server fact (P4-R1, P4-KTD6) -----------------

	def test_the_manager_of_an_attendance_request_is_offered_all_four_outcomes(self):
		name = self._pending_manager_request()

		frappe.set_user(MANAGER_USER)
		self.assertEqual(
			get_approval_detail("attendance", name)["actions"],
			["Approve", "Send Back", "Reject", "Send to HR"],
		)

	def test_hr_is_offered_everything_but_the_hand_over(self):
		"""P4-R5: only a manager sends to HR; HR never has the button, on any
		kind. The three lists differ only in what their own lifecycle can
		do -- no Reject on a timesheet (P4-KTD2)."""
		request = self._pending_manager_request()
		frappe.set_user(MANAGER_USER)
		act_on_approval(DOCTYPE, request, "Send to HR", comment="policy check", **token(DOCTYPE, request))

		timesheet = self._pending_timesheet()
		frappe.set_user(MANAGER_USER)
		act_on_approval(
			"Timesheet", timesheet, "Send to HR", **token("Timesheet", timesheet)
		)

		leave = self._open_leave()
		frappe.set_user(MANAGER_USER)
		act_on_approval(
			"Leave Application", leave, "Send to HR", **token("Leave Application", leave)
		)

		frappe.set_user(self.hr_user)
		self.assertEqual(
			get_approval_detail("attendance", request)["actions"],
			["Approve", "Send Back", "Reject"],
		)
		self.assertEqual(
			get_approval_detail("timesheet", timesheet)["actions"], ["Approve", "Send Back"]
		)
		self.assertEqual(
			get_approval_detail("leave", leave)["actions"], ["Approve", "Send Back", "Reject"]
		)

	def test_the_requester_is_offered_nothing_and_refused(self):
		"""P4-R8, and the reason `_assert_may_act_on` checks it before the HR
		short-circuit: an HR Manager is otherwise waved straight through to
		their own request."""
		mine = self._pending_manager_request(employee_user=self.HR_REPORT_USER)

		frappe.set_user(self.HR_REPORT_USER)
		with self.assertRaises(frappe.PermissionError):
			get_approval_detail("attendance", mine)
		with self.assertRaises(frappe.PermissionError):
			act_on_approval(DOCTYPE, mine, "Approve", **token(DOCTYPE, mine))

		# The HR Manager's own leave, decided by themselves, through the
		# route that used to allow it.
		own = self._open_leave(employee=self.hr_employee, user=self.hr_user)
		frappe.set_user(self.hr_user)
		self.assertEqual(_allowed_actions(frappe.get_doc("Leave Application", own), self.hr_user), [])
		for action in ("Approve", "Send Back", "Reject", "Send to HR"):
			with self.assertRaises(frappe.PermissionError, msg=action):
				act_on_approval(
					"Leave Application",
					own,
					action,
					comment="mine",
					**token("Leave Application", own),
				)

		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Leave Application", own, "status"), "Open")

	def test_the_action_list_is_derived_from_the_workflow_and_not_from_code(self):
		"""P4-KTD6. Narrowing a transition's condition in Desk narrows the
		button row and the act together, with no code change -- which is the
		whole point of deriving the list from `get_transitions`."""
		name = self._pending_timesheet()
		frappe.set_user(MANAGER_USER)
		self.assertIn("Send to HR", get_approval_detail("timesheet", name)["actions"])

		frappe.set_user("Administrator")
		original = self._set_transition_condition("Send to HR", 'doc.name == "no such week"')
		self.addCleanup(self._set_transition_condition, "Send to HR", original)

		frappe.set_user(MANAGER_USER)
		self.assertNotIn("Send to HR", get_approval_detail("timesheet", name)["actions"])
		with self.assertRaises(frappe.ValidationError):
			act_on_approval("Timesheet", name, "Send to HR", **token("Timesheet", name))

	def _set_transition_condition(self, action, condition):
		frappe.set_user("Administrator")
		workflow = frappe.get_doc("Workflow", "Timesheet Approval")
		row = next(
			transition
			for transition in workflow.transitions
			if transition.action == action and transition.allowed == "Employee"
		)
		previous = row.condition
		row.condition = condition
		workflow.save(ignore_permissions=True)
		frappe.clear_cache()
		return previous

	# --- reasons and notes (P4-R3, P4-R4, P4-R9) ---------------------------

	def test_a_hand_over_takes_an_optional_note_and_a_decision_takes_a_reason(self):
		name = self._pending_manager_request()

		frappe.set_user(MANAGER_USER)
		# No note at all is accepted for a routing act.
		result = act_on_approval(DOCTYPE, name, "Send to HR", **token(DOCTYPE, name))
		self.assertEqual(result["state"], REQUEST_PENDING_HR)

		frappe.set_user(self.hr_user)
		for action in ("Send Back", "Reject"):
			with self.assertRaises(frappe.ValidationError, msg=action):
				act_on_approval(DOCTYPE, name, action, **token(DOCTYPE, name))

		act_on_approval(DOCTYPE, name, "Reject", comment="not on the roster", **token(DOCTYPE, name))
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "workflow_state"), REQUEST_REJECTED)
		self.assertEqual(
			frappe.db.get_value(DOCTYPE, name, DECISION_REASON_FIELD), "not on the roster"
		)

	def test_stale_evidence_from_before_a_hand_over_is_refused(self):
		"""P4-R9: the token is what the approver was looking at, and a Send
		to HR moves the record like any other outcome."""
		name = self._pending_manager_request()
		frappe.set_user(MANAGER_USER)
		stale = token(DOCTYPE, name)
		act_on_approval(DOCTYPE, name, "Send to HR", comment="policy check", **stale)

		frappe.set_user(self.hr_user)
		with self.assertRaises(frappe.ValidationError):
			act_on_approval(DOCTYPE, name, "Approve", **stale)

		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "workflow_state"), REQUEST_PENDING_HR)

	# --- P4-KTD5: the overwrite gate moved to the manager's Approve --------

	def test_the_managers_approve_is_refused_once_a_day_has_attendance(self):
		"""Auto-attendance can mark a day Present between the send and the
		decision, and the manager cannot see Attendance at all -- so the
		overwrite decision stays with HR, who can."""
		name = self._pending_manager_request()
		self._seed_attendance(0, "Present")

		frappe.set_user(MANAGER_USER)
		with self.assertRaises(frappe.ValidationError) as refused:
			act_on_approval(DOCTYPE, name, "Approve", **token(DOCTYPE, name))
		self.assertIn("send this to HR instead", str(refused.exception))

		frappe.set_user("Administrator")
		self.assertEqual(
			frappe.db.get_value(DOCTYPE, name, "workflow_state"), REQUEST_PENDING_MANAGER
		)

		# HR is not gated: they can read the calendar and weigh the rewrite.
		frappe.set_user(self.hr_user)
		self.assertIn("Approve", get_approval_detail("attendance", name)["actions"])
		act_on_approval(DOCTYPE, name, "Approve", **token(DOCTYPE, name))

		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "docstatus"), 1)

	# --- Send to HR needs somebody who could take it (P4-R5) ---------------

	def _other_hr_managers(self, keep):
		"""Every enabled login holding HR Manager but `keep`."""
		holders = set(
			frappe.get_all(
				"Has Role", filters={"role": "HR Manager", "parenttype": "User"}, pluck="parent"
			)
		) - {"Administrator", "Guest", keep}
		if not holders:
			return []
		return frappe.get_all(
			"User", filters={"enabled": 1, "name": ["in", list(holders)]}, pluck="name"
		)

	def test_send_to_hr_is_withheld_when_nobody_could_take_the_hand_over(self):
		"""The only route out of Pending HR is an HR Manager who is not the
		requester, so a hand-over with nobody eligible is a dead end: the
		record would have no legal move for anyone. The action is withheld
		rather than offered, on the list *and* on the act."""
		theirs = self._pending_manager_request()
		mine = self._pending_manager_request(employee_user=self.hr_user)

		frappe.set_user("Administrator")
		for user in self._other_hr_managers(keep=self.hr_user):
			frappe.db.set_value("User", user, "enabled", 0)
			self.addCleanup(frappe.db.set_value, "User", user, "enabled", 1)

		frappe.set_user(MANAGER_USER)
		# Somebody can still take an ordinary employee's request: the HR
		# Manager who is left.
		self.assertIn("Send to HR", get_approval_detail("attendance", theirs)["actions"])
		# Nobody can take that same HR Manager's *own* request -- they are the
		# requester, and every other holder is disabled.
		self.assertNotIn("Send to HR", get_approval_detail("attendance", mine)["actions"])
		with self.assertRaises(frappe.ValidationError):
			act_on_approval(DOCTYPE, mine, "Send to HR", comment="over to you", **token(DOCTYPE, mine))

		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value(DOCTYPE, mine, "workflow_state"), REQUEST_PENDING_MANAGER)

	# --- the offered list cannot disagree with the enforced one (P4-KTD6) ---

	def test_an_outcome_the_workflow_would_refuse_is_never_offered(self):
		"""`apply_workflow` applies `has_approval_access`, which keys on
		`doc.owner`: for a record the acting approver themselves filed (a
		manager raising it for their report) the Employee-role transitions
		carry `allow_self_approval = 0` and the click is refused with "Self
		approval is not allowed". So the derived list applies it too."""
		name = self._pending_manager_request()
		frappe.set_user("Administrator")
		# The manager filed it for their report. `owner` is the only thing
		# that changes; who may decide it does not.
		frappe.db.set_value(DOCTYPE, name, "owner", MANAGER_USER, update_modified=False)

		frappe.set_user(MANAGER_USER)
		self.assertEqual(_allowed_actions(frappe.get_doc(DOCTYPE, name), MANAGER_USER), [])
		with self.assertRaises(frappe.ValidationError):
			act_on_approval(DOCTYPE, name, "Approve", **token(DOCTYPE, name))

		# HR's own transitions allow self approval, so HR is unaffected.
		frappe.set_user(self.hr_user)
		self.assertIn("Approve", get_approval_detail("attendance", name)["actions"])

		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value(DOCTYPE, name, "docstatus"), 0)

	# --- leave: the union, the receipt and the note ------------------------

	def _grant_hr_manager(self, user):
		frappe.set_user("Administrator")
		login = frappe.get_doc("User", user)
		login.add_roles("HR Manager")
		frappe.clear_cache(user=user)
		# HR for their own company (plan 2026-10-19-001 U3).
		company = frappe.db.get_value("Employee", {"user_id": user, "status": "Active"}, "company")
		make_assignment(user, "HR Manager", [company], add_role=False)

		def revoke():
			frappe.set_user("Administrator")
			login.reload()
			login.remove_roles("HR Manager")
			frappe.clear_cache(user=user)
			remove_assignment(user, "HR Manager")

		self.addCleanup(revoke)

	def test_a_manager_who_is_also_hr_gets_the_union(self):
		"""The row of the HTD table that had no coverage: every existing
		self-approval test grants HR Manager to the *employee*, never to the
		approver. A user who is both the `leave_approver` and an HR Manager
		gets both lists -- minus Send to HR once the request is already with
		HR, because there is nowhere left to send it."""
		leave = self._open_leave()
		self._grant_hr_manager(MANAGER_USER)

		frappe.set_user(MANAGER_USER)
		self.assertEqual(
			_allowed_actions(frappe.get_doc("Leave Application", leave), MANAGER_USER),
			["Approve", "Send Back", "Reject", "Send to HR"],
		)

		frappe.set_user("Administrator")
		frappe.db.set_value("Leave Application", leave, "helixhr_stage", "HR", update_modified=False)

		frappe.set_user(MANAGER_USER)
		self.assertEqual(
			_allowed_actions(frappe.get_doc("Leave Application", leave), MANAGER_USER),
			["Approve", "Send Back", "Reject"],
		)

	def test_a_leave_handed_to_hr_is_the_managers_receipt(self):
		"""P4-U4. Timesheet and attendance have reported a handed-over record
		as "Waiting for HR" in the manager's decided list since P3-KTD7;
		leave reported nothing at all, so a manager who escalated saw no
		trace of having acted."""
		leave = self._open_leave()

		frappe.set_user(MANAGER_USER)
		act_on_approval(
			"Leave Application", leave, "Send to HR", comment="policy", **token("Leave Application", leave)
		)

		receipts = [row for row in get_my_approvals()["decided"] if row["name"] == leave]
		self.assertEqual(len(receipts), 1)
		self.assertEqual(receipts[0]["kind"], "leave")
		self.assertEqual(receipts[0]["status"], "Pending HR")

		# For HR the same row is the top of their pending queue, not a
		# receipt (`_decided_hr_handover_states`).
		frappe.set_user(self.hr_user)
		hr_view = get_my_approvals()
		self.assertNotIn(leave, [row["name"] for row in hr_view["decided"]])
		self.assertIn(leave, [row["name"] for row in hr_view["pending"]])

	def test_hrs_receipt_is_their_own_decisions_and_not_the_companys(self):
		"""P4-KTD7's permission-scoping trap, on the decided list this time:
		an HR Manager's native read spans the company, so filtering on
		`employee != caller` alone showed HR every manager's decisions as if
		HR had made them."""
		# Plan 2026-10-15-002 KTD8: timesheets left the decided list, so an
		# attendance request carries the check.
		request = self._pending_manager_request()
		frappe.set_user(MANAGER_USER)
		act_on_approval(DOCTYPE, request, "Approve", **token(DOCTYPE, request))
		self.assertIn(request, [row["name"] for row in get_my_approvals()["decided"]])

		frappe.set_user(self.hr_user)
		self.assertNotIn(request, [row["name"] for row in get_my_approvals()["decided"]])

	def _backdate(self, doctype, name, days=40):
		frappe.set_user("Administrator")
		frappe.db.set_value(doctype, name, "modified", add_days(now_datetime(), -days), update_modified=False)

	def test_search_reaches_a_decision_older_than_the_receipt(self):
		"""Approvals search: `q` turns Decided into an all-time history of the
		caller's own decisions, so a leave rejected 40 days ago is findable by
		the person's name or the record name, newest first, and flagged as a
		search."""
		leave = self._open_leave()
		frappe.set_user(MANAGER_USER)
		act_on_approval("Leave Application", leave, "Reject", comment="no", **token("Leave Application", leave))
		self._backdate("Leave Application", leave)
		person = frappe.db.get_value("Employee", self.employee_name, "employee_name")

		frappe.set_user(MANAGER_USER)
		plain = get_my_approvals()
		self.assertFalse(plain["searched"])
		self.assertNotIn(leave, [row["name"] for row in plain["decided"]])

		for q in (f"  {person}  ", person.upper(), leave):
			found = get_my_approvals(q=q)
			self.assertTrue(found["searched"], q)
			self.assertEqual(found["decided_is_capped"], len(found["decided"]) >= 50, q)
			receipt = [row for row in found["decided"] if row["name"] == leave]
			self.assertEqual(len(receipt), 1, q)
			self.assertEqual(receipt[0]["status"], "Rejected")
			self.assertGreater(receipt[0]["age_days"], 14)
			stamps = [row["decided_on"] for row in found["decided"]]
			self.assertEqual(stamps, sorted(stamps, reverse=True))
			self.assertTrue(all(person.lower() in row["employee_name"].lower() or row["name"] == q for row in found["pending"]))

		self.assertNotIn(leave, [row["name"] for row in get_my_approvals(q="zz-no-such-person")["decided"]])
		# The leave was never HR's decision, so HR's search does not list it.
		frappe.set_user(self.hr_user)
		self.assertNotIn(leave, [row["name"] for row in get_my_approvals(q=leave)["decided"]])

	def test_search_keeps_hrs_history_their_own(self):
		"""`_decided_by_me` holds for the all-time search: HR's native read
		spans the company, but a manager's old decision is not HR's."""
		request = self._pending_manager_request()
		frappe.set_user(MANAGER_USER)
		act_on_approval(DOCTYPE, request, "Approve", **token(DOCTYPE, request))
		self._backdate(DOCTYPE, request)

		frappe.set_user(MANAGER_USER)
		self.assertIn(request, [row["name"] for row in get_my_approvals(q=request)["decided"]])
		frappe.set_user(self.hr_user)
		self.assertNotIn(request, [row["name"] for row in get_my_approvals(q=request)["decided"]])

	def test_a_short_search_is_no_search(self):
		"""Under two characters `q` asks nothing: the payload is exactly the
		unsearched one, receipt window and all."""
		self._open_leave()
		frappe.set_user(MANAGER_USER)
		plain = get_my_approvals()
		for q in ("a", " b ", "", None):
			self.assertEqual(get_my_approvals(q=q), plain, q)

	def test_search_narrows_pending_but_counts_stay_the_whole_queue(self):
		leave = self._open_leave()
		person = frappe.db.get_value("Employee", self.employee_name, "employee_name")
		frappe.set_user(MANAGER_USER)
		plain = get_my_approvals()
		self.assertIn(leave, [row["name"] for row in plain["pending"]])

		found = get_my_approvals(q=person[:4])
		self.assertIn(leave, [row["name"] for row in found["pending"]])
		self.assertEqual(found["counts"], plain["counts"])

		missed = get_my_approvals(q="zz-no-such-person")
		self.assertEqual(missed["pending"], [])
		self.assertEqual(missed["total"], 0)
		self.assertEqual(missed["counts"], plain["counts"])

	def test_a_hand_over_note_is_never_read_back_as_a_send_back_reason(self):
		"""P4-R5's note is written for HR's eyes. It lives in the same
		Comment stream as the reason the employee reads, so a later
		reason-less send-back surfaced it as *their* reason."""
		from helixhr import api

		leave = self._open_leave()
		frappe.set_user(MANAGER_USER)
		act_on_approval(
			"Leave Application",
			leave,
			"Send to HR",
			comment="check this against the policy",
			**token("Leave Application", leave),
		)

		# HR reads it as the note it is.
		frappe.set_user(self.hr_user)
		row = next(entry for entry in get_my_approvals()["pending"] if entry["name"] == leave)
		self.assertEqual(row["hr_note"], "check this against the policy")

		# HR then sends it back from Desk, with no reason of its own.
		hr_doc = frappe.get_doc("Leave Application", leave)
		hr_doc.status = "Rejected"
		hr_doc.save()

		frappe.set_user("Administrator")
		owner = frappe.db.get_value("Leave Application", leave, "owner")
		self.assertEqual(api._leave_reason([leave], {leave: owner}), {})

	# --- the HR queue (P4-R11, P4-KTD7) ------------------------------------

	def test_the_hr_queue_carries_every_kind_tagged_with_its_sender_and_note(self):
		request = self._pending_manager_request()
		timesheet = self._pending_timesheet()
		leave = self._open_leave()

		frappe.set_user(MANAGER_USER)
		act_on_approval(DOCTYPE, request, "Send to HR", comment="policy check", **token(DOCTYPE, request))
		act_on_approval(
			"Timesheet", timesheet, "Send to HR", comment="hours on Sunday", **token("Timesheet", timesheet)
		)
		act_on_approval(
			"Leave Application", leave, "Send to HR", comment="special case", **token("Leave Application", leave)
		)

		frappe.set_user(self.hr_user)
		queue = self._queue()
		for name, note in (
			(request, "policy check"),
			(timesheet, "hours on Sunday"),
			(leave, "special case"),
		):
			self.assertIn(name, queue)
			self.assertTrue(queue[name]["for_hr"], msg=name)
			self.assertTrue(queue[name]["sent_to_hr_by"], msg=name)
			self.assertEqual(queue[name]["hr_note"], note, msg=name)

		# Oldest first, across the two halves of the one queue.
		sent = [row["sent_on"] for row in get_my_approvals()["pending"]]
		self.assertEqual(sent, sorted(sent))

		# And the same three keys on the detail head, so the screen needs no
		# second request to say "sent by X".
		detail = get_approval_detail("timesheet", timesheet)
		self.assertTrue(detail["for_hr"])
		self.assertEqual(detail["hr_note"], "hours on Sunday")

		# The manager who handed them over has no queue left.
		frappe.set_user(MANAGER_USER)
		mine = self._queue()
		for name in (request, timesheet, leave):
			self.assertNotIn(name, mine, msg=name)

	def test_a_full_hr_cycle_mails_one_email_per_event_per_recipient(self):
		"""Plan 2026-10-02-001 U9 verification: hand all three kinds to HR,
		HR approves each -- every HR Manager gets one "for HR" mail per
		record and the employee one decision mail per record; the manager
		who acted gets none."""
		request = self._pending_manager_request()
		timesheet = self._pending_timesheet()
		leave = self._open_leave()
		before = set(frappe.get_all("Email Queue", pluck="name"))

		frappe.set_user(MANAGER_USER)
		for doctype, name in ((DOCTYPE, request), ("Timesheet", timesheet), ("Leave Application", leave)):
			act_on_approval(doctype, name, "Send to HR", **token(doctype, name))
		frappe.set_user(self.hr_user)
		for doctype, name in ((DOCTYPE, request), ("Timesheet", timesheet), ("Leave Application", leave)):
			act_on_approval(doctype, name, "Approve", **token(doctype, name))
		frappe.set_user("Administrator")

		rows = set(frappe.get_all("Email Queue", pluck="name")) - before
		self.addCleanup(frappe.db.delete, "Email Queue", {"name": ["in", list(rows) or [""]]})
		self.addCleanup(frappe.db.delete, "Email Queue Recipient", {"parent": ["in", list(rows) or [""]]})
		sent = {}
		for row in rows:
			reference = frappe.db.get_value("Email Queue", row, "reference_name")
			for recipient in frappe.get_all(
				"Email Queue Recipient", filters={"parent": row}, pluck="recipient"
			):
				sent.setdefault((recipient, reference), []).append(row)

		for name in (request, timesheet, leave):
			self.assertEqual(len(sent.get((self.hr_user, name), [])), 1, msg=name)
			self.assertEqual(len(sent.get((self.QUEUE_EMPLOYEE_USER, name), [])), 1, msg=name)
			self.assertEqual(sent.get((MANAGER_USER, name)), None, msg=name)
		other_hr = {user for user, _ in sent} - {self.QUEUE_EMPLOYEE_USER}
		for user in other_hr:
			for name in (request, timesheet, leave):
				self.assertEqual(len(sent.get((user, name), [])), 1, msg=(user, name))

	def test_hr_sees_their_own_reports_and_hr_work_and_nothing_else(self):
		"""P4-KTD7, P4-R6. HR Manager holds native read on all three
		doctypes, so the line-manager half of their queue has to be narrowed
		by `reports_to` -- without it the queue is every pending request in
		the company."""
		theirs = self._pending_manager_request(employee_user=self.HR_REPORT_USER)
		somebody_elses = self._pending_manager_request()
		theirs_week = self._pending_timesheet(employee_user=self.HR_REPORT_USER)
		somebody_elses_week = self._pending_timesheet()

		frappe.set_user(self.hr_user)
		queue = self._queue()
		self.assertIn(theirs, queue)
		self.assertIn(theirs_week, queue)
		self.assertFalse(queue[theirs]["for_hr"], "their own report's work is not HR work")
		self.assertNotIn(
			somebody_elses, queue, "another manager's pending request is not HR's to decide"
		)
		self.assertNotIn(somebody_elses_week, queue)

	def test_a_stage_hr_leave_leaves_its_approvers_queue(self):
		"""P4-R7. `leave_approver` deliberately stays the manager so HRMS's
		own validation and DocShare keep working, so the queue is what has to
		drop the row."""
		leave = self._open_leave()

		frappe.set_user(MANAGER_USER)
		self.assertIn(leave, self._queue())
		act_on_approval("Leave Application", leave, "Send to HR", **token("Leave Application", leave))
		self.assertNotIn(leave, self._queue())

		frappe.set_user(self.hr_user)
		self.assertIn(leave, self._queue())

	def test_an_hr_managers_own_request_is_never_in_their_own_queue(self):
		own = self._pending_manager_request(employee_user=self.hr_user)

		frappe.set_user(self.hr_user)
		self.assertNotIn(own, self._queue())

	def test_the_approvals_nav_item_is_there_for_hr_with_an_empty_queue(self):
		"""P4-R13. HR work arrives without warning; a rail item that comes
		and goes is one nobody trusts."""
		frappe.set_user("Administrator")
		frappe.db.set_value("Employee", self.hr_report, "reports_to", self.manager_name)
		self.addCleanup(
			frappe.db.set_value, "Employee", self.hr_report, "reports_to", self.hr_employee
		)

		frappe.set_user(self.hr_user)
		boot = get_portal_bootstrap()
		# Plan 2026-10-31-001 KTD15: "With managers" rows are not work HR owes.
		self.assertEqual(
			{name for name, row in self._queue().items() if row["hr_reason"] != "with_manager"}, set()
		)
		self.assertFalse(boot["has_reports"])
		self.assertTrue(boot["can_approve"])


def _count_only_rows(employee):
	"""The names the bootstrap's badge counts (`count_only`), as the session."""
	from helixhr.api import _approval_summaries

	rows, _capped, _lanes = _approval_summaries(employee, include_requests=False, count_only=True)
	return {row["name"] for row in rows}


class TestHrSeesStalledManagerLeave(IntegrationTestCase):
	"""Plan 2026-10-02-001 U4 (R10, R11, R25, KTD4, KTD13). Manager-stage
	leave reaches HR's queue when the approver is away or the request is
	overdue, and HR's decision is recorded as made for the approver."""

	EMPLOYEE = "u4-stalled-employee@helixhr.test"
	OTHER_CO_EMPLOYEE = "u4-other-company@helixhr.test"

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		ensure_test_email_account()

	def setUp(self):
		frappe.set_user("Administrator")
		_, _, self.manager_name, _ = make_test_employee_and_manager()
		self.company = frappe.db.get_value("Employee", self.manager_name, "company")
		ensure_holiday_list_assignment(self.company)
		self.hr_employee, self.hr_user = make_test_hr_manager_employee()
		self.employee = make_test_user(self.EMPLOYEE, self.company, reports_to=self.manager_name)
		frappe.db.set_value("Employee", self.employee, "leave_approver", MANAGER_USER)
		ensure_leave_approver_role(MANAGER_USER)
		digest = int(hashlib.md5(self.id().encode()).hexdigest(), 16)
		self.leave_date = add_days(today(), 20 + (digest % 60))
		frappe.local.conf["helixhr_approval_overdue_days"] = 2
		self.addCleanup(frappe.local.conf.pop, "helixhr_approval_overdue_days", None)
		# The away check is "approved leave covering today": anything a past
		# run left on the manager would decide these tests for them.
		self._clear_manager_leave_today()

	def _clear_manager_leave_today(self):
		frappe.db.delete(
			"Leave Application",
			{
				"employee": self.manager_name,
				"from_date": ["<=", today()],
				"to_date": [">=", today()],
			},
		)

	def _manager_on_leave_today(self, docstatus=1, status="Approved"):
		"""A raw row: the away check reads only these columns, and a real
		submit would fail whenever today is a holiday."""
		doc = frappe.get_doc(
			{
				"doctype": "Leave Application",
				"employee": self.manager_name,
				"leave_type": "Casual Leave",
				"from_date": today(),
				"to_date": today(),
				"half_day": 1,
				"half_day_date": today(),
				"status": status,
				"company": self.company,
				"posting_date": today(),
			}
		)
		doc.set_new_name()
		doc.docstatus = docstatus
		doc.db_insert()
		self.addCleanup(frappe.db.delete, "Leave Application", {"name": doc.name})
		return doc.name

	def _open_leave(self, offset=0):
		ensure_leave_allocation(self.employee, "Casual Leave", 30)
		day = str(add_days(self.leave_date, offset))
		for existing in frappe.get_all(
			"Leave Application",
			filters={"employee": self.employee, "from_date": day},
			pluck="name",
		):
			frappe.delete_doc("Leave Application", existing, force=True, ignore_permissions=True)
		frappe.set_user(self.EMPLOYEE)
		doc = frappe.get_doc(
			{
				"doctype": "Leave Application",
				"employee": self.employee,
				"leave_type": "Casual Leave",
				"from_date": day,
				"to_date": day,
				"description": "u4",
				"leave_approver": MANAGER_USER,
			}
		)
		doc.insert()
		frappe.set_user("Administrator")
		self.addCleanup(self._remove_leave, doc.name)
		return doc.name

	def _remove_leave(self, name):
		frappe.set_user("Administrator")
		if not frappe.db.exists("Leave Application", name):
			return
		doc = frappe.get_doc("Leave Application", name)
		if doc.docstatus == 1:
			doc.cancel()
		frappe.delete_doc("Leave Application", name, force=True, ignore_permissions=True)

	def _hr_queue(self):
		frappe.set_user(self.hr_user)
		return {row["name"]: row for row in get_my_approvals()["pending"]}

	def _age(self, name, days):
		frappe.db.set_value(
			"Leave Application",
			name,
			PENDING_SINCE_FIELD,
			add_to_date(now_datetime(), days=-days),
			update_modified=False,
		)

	# --- the predicate -------------------------------------------------------

	def test_overdue_is_strictly_longer_than_the_threshold(self):
		day = getdate(today())
		self.assertTrue(is_overdue(add_days(day, -3), day, 2))
		self.assertFalse(is_overdue(add_days(day, -2), day, 2))
		self.assertFalse(is_overdue(None, day, 2))
		self.assertEqual(approval_overdue_days(), 2)

	# --- the slice -------------------------------------------------------------

	def test_an_away_approvers_request_is_listed_for_hr(self):
		leave = self._open_leave()
		frappe.set_user("Administrator")
		self._manager_on_leave_today()

		row = self._hr_queue().get(leave)
		self.assertIsNotNone(row)
		self.assertEqual(row["hr_reason"], "approver_away")
		self.assertTrue(row["for_hr"])

	def test_an_open_unapproved_leave_does_not_make_the_approver_away(self):
		leave = self._open_leave()
		frappe.set_user("Administrator")
		self._manager_on_leave_today(docstatus=0, status="Open")

		# Still listed, but as waiting on the manager, not as theirs to decide.
		self.assertEqual(self._hr_queue()[leave]["hr_reason"], "with_manager")

	def test_a_request_pending_past_the_threshold_is_listed_as_overdue(self):
		leave = self._open_leave()
		self._age(leave, 3)

		row = self._hr_queue().get(leave)
		self.assertIsNotNone(row)
		self.assertEqual(row["hr_reason"], "overdue")

	def test_hrs_home_names_the_approver_of_a_stalled_leave_not_hr(self):
		"""Plan 2026-10-31-001 R22, the reproduced "Waiting for HR": an
		overdue manager-stage leave reached HR's Home decisions as
		"... · waiting for HR", because the stalled rows are tagged `for_hr`
		and `_pending_approvals` worded every `for_hr` row that way."""
		from helixhr.api import _pending_approvals

		leave = self._open_leave()
		self._age(leave, 3)

		frappe.set_user(self.hr_user)
		titles = {row["reference_name"]: row["title"] for row in _pending_approvals(self.hr_employee)}
		self.assertIn(leave, titles)
		self.assertNotIn("waiting for HR", titles[leave])
		self.assertIn(f"waiting for {self._manager_display_name()}", titles[leave])

	def _manager_display_name(self):
		return frappe.db.get_value("Employee", self.manager_name, "employee_name")

	# --- plan 2026-10-31-001 U12: "With managers" -----------------------------

	def test_a_fresh_request_is_with_the_manager_and_counted_nowhere(self):
		"""R23 / KTD15: listed for HR, named, decidable -- and not work HR owes."""
		from helixhr.api import _pending_approvals

		leave = self._open_leave()

		row = self._hr_queue().get(leave)
		self.assertIsNotNone(row)
		self.assertEqual(row["hr_reason"], "with_manager")
		self.assertEqual(row["approver_name"], self._manager_display_name())
		self.assertTrue(row["for_hr"])

		frappe.set_user(self.hr_user)
		result = get_my_approvals()
		self.assertEqual(result["total"], get_portal_bootstrap()["approvals_count"])
		self.assertEqual(
			result["total"], sum(1 for row in result["pending"] if row["hr_reason"] != "with_manager")
		)
		self.assertNotIn(leave, _count_only_rows(self.hr_employee))
		self.assertNotIn(leave, {row["reference_name"] for row in _pending_approvals(self.hr_employee)})

	def test_an_away_approvers_row_keeps_its_reason_and_gains_the_name(self):
		leave = self._open_leave()
		frappe.set_user("Administrator")
		self._manager_on_leave_today()

		row = self._hr_queue()[leave]
		self.assertEqual(row["hr_reason"], "approver_away")
		self.assertEqual(row["approver_name"], self._manager_display_name())
		frappe.set_user(self.hr_user)
		self.assertIn(leave, _count_only_rows(self.hr_employee))

	def test_an_approver_who_left_or_lost_the_login_is_still_named(self):
		leave = self._open_leave()
		frappe.set_user("Administrator")
		for doctype, name, field, before, after in (
			("Employee", self.manager_name, "status", "Active", "Inactive"),
			("User", MANAGER_USER, "enabled", 1, 0),
		):
			frappe.db.set_value(doctype, name, field, after, update_modified=False)
			self.addCleanup(frappe.db.set_value, doctype, name, field, before, update_modified=False)

		row = self._hr_queue()[leave]
		self.assertEqual(row["hr_reason"], "with_manager")
		self.assertEqual(row["approver_name"], self._manager_display_name())

	def test_a_leave_with_no_approver_is_listed_with_no_name(self):
		leave = self._open_leave()
		frappe.db.set_value("Leave Application", leave, "leave_approver", None, update_modified=False)

		row = self._hr_queue()[leave]
		self.assertEqual(row["hr_reason"], "with_manager")
		self.assertIsNone(row["approver_name"])

	def test_hr_opens_a_manager_stage_leave_and_sees_who_it_waits_on(self):
		leave = self._open_leave()

		frappe.set_user(self.hr_user)
		detail = get_approval_detail("leave", leave)
		self.assertEqual(detail["waiting_on"], self._manager_display_name())
		self.assertFalse(detail["for_hr"])
		self.assertIn("Approve", detail["actions"])

		# The approver's own view names nobody: it is waiting on them.
		frappe.set_user(MANAGER_USER)
		self.assertIsNone(get_approval_detail("leave", leave)["waiting_on"])

	def test_fresh_requests_never_crowd_a_stalled_one_out_of_the_bound(self):
		"""The stalled read is its own, so the cap holds for each half."""
		from unittest.mock import patch

		from helixhr import api

		fresh = self._open_leave()
		stalled = self._open_leave(1)
		self._age(stalled, 3)

		frappe.set_user(self.hr_user)
		with patch.object(api, "_QUEUE_FETCH", 1):
			rows = api._hr_stalled_leave_summaries(
				self.hr_employee, getdate(today()), ["in", [self.employee]]
			)
			counted = api._hr_stalled_leave_summaries(
				self.hr_employee, getdate(today()), ["in", [self.employee]], count_only=True
			)
		self.assertEqual(
			{row["name"]: row["hr_reason"] for row in rows}, {stalled: "overdue", fresh: "with_manager"}
		)
		self.assertEqual([row["name"] for row in counted], [stalled])

	def test_an_employee_outside_hrs_admin_scope_is_not_listed(self):
		leave = self._open_leave()
		self._age(leave, 3)
		frappe.db.set_value(
			"Leave Application", leave, "employee", self._other_company_employee(), update_modified=False
		)
		self.assertNotIn(leave, self._hr_queue())

	def _other_company_employee(self):
		return make_test_user(self.OTHER_CO_EMPLOYEE, ensure_baseline_company())

	# --- waiting-since ---------------------------------------------------------

	def test_insert_stamps_pending_since_and_an_unrelated_save_keeps_it(self):
		leave = self._open_leave()
		self._age(leave, 3)
		stamped = frappe.db.get_value("Leave Application", leave, PENDING_SINCE_FIELD)

		doc = frappe.get_doc("Leave Application", leave)
		doc.description = "edited in Desk"
		doc.save()
		self.assertEqual(frappe.db.get_value("Leave Application", leave, PENDING_SINCE_FIELD), stamped)

	def test_send_to_hr_resets_pending_since(self):
		leave = self._open_leave()
		self._age(leave, 3)
		stamped = frappe.db.get_value("Leave Application", leave, PENDING_SINCE_FIELD)

		frappe.set_user(MANAGER_USER)
		act_on_approval("Leave Application", leave, "Send to HR", **token("Leave Application", leave))
		self.assertGreater(frappe.db.get_value("Leave Application", leave, PENDING_SINCE_FIELD), stamped)

	# --- HR decides --------------------------------------------------------------

	def test_hr_approves_for_the_away_approver(self):
		leave = self._open_leave()
		frappe.set_user("Administrator")
		self._manager_on_leave_today()

		frappe.set_user(self.hr_user)
		act_on_approval("Leave Application", leave, "Approve", **token("Leave Application", leave))

		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Leave Application", leave, "docstatus"), 1)
		comments = frappe.get_all(
			"Comment",
			# Info, not Comment: a Comment would be read back as the approver's reason.
			filters={"reference_doctype": "Leave Application", "reference_name": leave, "comment_type": "Info"},
			pluck="content",
		)
		self.assertTrue(any("Decided by HR for" in (text or "") for text in comments), comments)
		self.assertTrue(
			frappe.db.exists(
				"Notification Log",
				{"for_user": MANAGER_USER, "document_type": "Leave Application", "document_name": leave},
			)
		)

	def test_hr_acting_on_a_row_the_manager_already_decided_is_refused(self):
		leave = self._open_leave()
		self._age(leave, 3)
		stale = token("Leave Application", leave)

		frappe.set_user(MANAGER_USER)
		act_on_approval("Leave Application", leave, "Approve", **token("Leave Application", leave))

		frappe.set_user(self.hr_user)
		with self.assertRaises(frappe.ValidationError):
			act_on_approval("Leave Application", leave, "Approve", **stale)


class TestHrOverdueTab(IntegrationTestCase):
	"""Plan 2026-10-02-001 U12 (R26). HR's Overdue tab reads U11's collector
	through the HR summary's scoped grouping. The timesheet is a raw insert:
	the collector reads columns only."""

	OTHER_CO_EMPLOYEE = "u12-other-company@helixhr.test"

	def setUp(self):
		frappe.set_user("Administrator")
		self.employee, _, self.manager, _ = make_test_employee_and_manager()
		self.company = frappe.db.get_value("Employee", self.employee, "company")
		self.hr_employee, self.hr_user = make_test_hr_manager_employee()
		frappe.local.conf["helixhr_approval_overdue_days"] = 2
		self.addCleanup(frappe.local.conf.pop, "helixhr_approval_overdue_days", None)

	def _timesheet(self, age_days, employee=None):
		doc = frappe.get_doc(
			{
				"doctype": "Timesheet",
				"employee": employee or self.employee,
				"employee_name": "U12 Overdue Fixture",
				"company": self.company,
				"start_date": add_days(today(), -7),
				"end_date": add_days(today(), -1),
				"workflow_state": "Pending Approval",
				PENDING_SINCE_FIELD: add_to_date(now_datetime(), days=-age_days),
			}
		)
		doc.set_new_name()
		doc.db_insert()
		self.addCleanup(frappe.db.delete, "Timesheet", {"name": doc.name})
		return doc.name

	def _rows(self):
		frappe.set_user(self.hr_user)
		result = get_overdue_approvals()
		return result, {
			row["name"]: (group, row) for group in result["groups"] for row in group["items"]
		}

	def test_hr_sees_a_managers_overdue_timesheet_with_its_age(self):
		name = self._timesheet(4)
		_, rows = self._rows()
		group, row = rows[name]
		self.assertEqual(row["age_days"], 4)
		self.assertEqual(row["threshold_days"], 2)
		self.assertEqual(row["route_kind"], "timesheet")
		self.assertEqual(group["owner_name"], frappe.db.get_value("Employee", self.manager, "employee_name"))

	def test_a_timesheet_within_the_threshold_is_not_listed(self):
		name = self._timesheet(1)
		self.assertNotIn(name, self._rows()[1])

	def test_an_item_outside_admin_scope_is_hidden(self):
		other = make_test_user(self.OTHER_CO_EMPLOYEE, ensure_baseline_company())
		frappe.set_user("Administrator")
		name = self._timesheet(4, employee=other)
		self.assertNotIn(name, self._rows()[1])

	def test_a_non_hr_user_is_refused(self):
		frappe.set_user(EMPLOYEE_USER)
		self.assertRaises(frappe.PermissionError, get_overdue_approvals)

	def test_nothing_overdue_is_an_empty_tab(self):
		from unittest.mock import patch

		from helixhr import reminders

		frappe.set_user(self.hr_user)
		with patch.object(reminders, "collect_overdue", return_value=[]):
			self.assertEqual(get_overdue_approvals(), {"groups": [], "count": 0})

	def test_the_tabs_counts_equal_the_hr_summarys(self):
		from helixhr import reminders

		self._timesheet(4)
		result, _ = self._rows()
		summary = reminders._summary_owners(reminders.collect_overdue(), self.hr_user)
		self.assertEqual(
			[(g["owner_name"], len(g["items"])) for g in result["groups"]],
			[(g["owner_name"], len(g["items"])) for g in summary],
		)


class TestBulkApproval(IntegrationTestCase):
	"""Plan 2026-10-04-003 U6 (R17, R18): `approve_clean_items`.

	The batch re-authorizes every item through `_decide_one`, re-checks each
	concurrency token, and recomputes the R16 flags on the server before
	approving -- so "clean" is the server's judgement, never the browser's.
	One refused item never stops the rest (R18)."""

	def setUp(self):
		frappe.set_user("Administrator")
		self.standard = frappe.db.get_single_value("HR Settings", "standard_working_hours")
		frappe.db.set_single_value("HR Settings", "standard_working_hours", 8)

		self.employee_name, self.employee_user, self.manager_name, self.manager_user = (
			make_test_employee_and_manager()
		)
		self.company = frappe.db.get_value("Employee", self.employee_name, "company")
		frappe.db.set_value("Employee", self.employee_name, "reports_to", self.manager_name)
		self.second_name = make_test_user("bulk-second@helixhr.test", self.company, reports_to=self.manager_name)

		digest = int(hashlib.md5(self.id().encode()).hexdigest(), 16)
		self.digest = digest
		# The leave half runs on this test's own employee: the batch commits
		# per item (R18), so whatever it does persists, and a shared fixture
		# employee's balance is the last place that should land.
		self.leave_name = make_test_user(f"bulk-leave-{digest % 10000}@helixhr.test", self.company)
		self.leave_user = frappe.db.get_value("Employee", self.leave_name, "user_id")
		frappe.db.set_value("Employee", self.leave_name, "reports_to", self.manager_name)
		# HRMS's own access check for the approve path reads the *Employee
		# record's* leave approver, not the application's -- name the manager
		# there the way HR does on a real site.
		frappe.db.set_value("Employee", self.leave_name, "leave_approver", self.manager_user)
		ensure_leave_approver_role(self.manager_user)
		self.monday = get_week_bounds(add_days(today(), (digest % 200) + 50))[0]
		list_name = "_Test Bulk Week"
		if frappe.db.exists("Holiday List", list_name):
			frappe.delete_doc("Holiday List", list_name, force=1, ignore_permissions=True)
		self.holiday_list = (
			frappe.get_doc(
				{
					"doctype": "Holiday List",
					"holiday_list_name": list_name,
					"from_date": "2019-01-01",
					"to_date": "2049-12-31",
					"holidays": [
						{
							"holiday_date": add_days(self.monday, 5),
							"weekly_off": 1,
							"description": "weekly off",
						},
						{
							"holiday_date": add_days(self.monday, 6),
							"weekly_off": 1,
							"description": "weekly off",
						},
					],
				}
			)
			.insert(ignore_permissions=True)
			.name
		)
		# A dedicated allocation window wide enough for the dates below,
		# which sit years ahead on purpose: this test's leaves must never
		# share dates with any other suite's (the overlap flag counts the
		# whole company's leaves on the same days). This test's leave starts
		# clean every run -- the leaves go before their allocations, which an
		# existing application would refuse to release -- and earlier runs'
		# allocations go too, because two overlapping windows are refused.
		for name in frappe.get_all(
			"Leave Application", filters={"employee": self.leave_name}, pluck="name"
		):
			doc = frappe.get_doc("Leave Application", name)
			if doc.docstatus == 1:
				doc.flags.ignore_permissions = True
				doc.cancel()
			frappe.delete_doc("Leave Application", name, force=1, ignore_permissions=True)
		for name in frappe.get_all(
			"Leave Allocation", filters={"employee": self.leave_name}, pluck="name"
		):
			doc = frappe.get_doc("Leave Allocation", name)
			if doc.docstatus == 1:
				doc.flags.ignore_permissions = True
				doc.cancel()
			frappe.delete_doc("Leave Allocation", name, force=1, ignore_permissions=True)
		if not frappe.db.exists(
			"Leave Allocation",
			{
				"employee": self.leave_name,
				"leave_type": "Casual Leave",
				"from_date": str(today()),
				"to_date": str(add_days(today(), 1400)),
			},
		):
			frappe.get_doc(
				{
					"doctype": "Leave Allocation",
					"employee": self.leave_name,
					"leave_type": "Casual Leave",
					"from_date": str(today()),
					"to_date": str(add_days(today(), 1400)),
					"new_leaves_allocated": 60,
				}
			).insert(ignore_permissions=True).submit()
		# Two resolutions, two stores: the APP's working-day arithmetic reads
		# the `Employee.holiday_list` field (16.17 and tips alike), while the
		# tips' `get_holiday_list_for_employee` -- which Leave Application's
		# submit path validates through -- resolves only submitted
		# `Holiday List Assignment` rows (the field no longer feeds it after
		# 16.20's resolution refactor). The fixture feeds both.
		# The field is reset in the committed teardown: the batch commits, so
		# a rollback cannot undo it, and the shared fixture employee would
		# carry the 2019-2049 bulk list into the holiday suite.
		self._original_holiday_lists = {
			employee: frappe.db.get_value("Employee", employee, "holiday_list")
			for employee in (self.employee_name, self.second_name, self.leave_name)
		}
		for employee in (self.employee_name, self.second_name, self.leave_name):
			frappe.db.set_value("Employee", employee, "holiday_list", self.holiday_list)
			# Earlier runs' assignments persist (an aborted run can strand a
			# submitted row), and the shared fixture employees resolve the
			# whole-year bulk list for every later suite through them.
			frappe.db.delete(
				"Holiday List Assignment",
				{"assigned_to": employee, "holiday_list": self.holiday_list},
			)
			if not frappe.db.exists(
				"Holiday List Assignment",
				{"assigned_to": employee, "holiday_list": self.holiday_list, "docstatus": 1},
			):
				assignment = frappe.get_doc(
					{
						"doctype": "Holiday List Assignment",
						"assigned_to": employee,
						"holiday_list": self.holiday_list,
						"from_date": "2019-01-01",
						"to_date": "2049-12-31",
					}
				)
				assignment.insert(ignore_permissions=True)
				assignment.submit()
		# The batch commits per item, so approved leave permanently consumes
		# the shared fixture employee's balance. Top the allocation up to a
		# working level rather than incrementing it forever: an allocation
		# larger than its own period refuses to save, and earlier runs have
		# already pushed this one around (the runbook's balance-baseline
		# note). The document's own save keeps the ledger with it.
		allocation = frappe.db.get_value(
			"Leave Allocation",
			{"employee": self.employee_name, "leave_type": "Casual Leave", "docstatus": 1},
			"name",
		)
		if allocation and flt(frappe.db.get_value("Leave Allocation", allocation, "new_leaves_allocated")) < 30:
			allocation_doc = frappe.get_doc("Leave Allocation", allocation)
			allocation_doc.new_leaves_allocated = 30
			allocation_doc.save(ignore_permissions=True)
		# Open leave from earlier runs would trip HRMS's pending-balance
		# check for every later request; this test's leave starts clean.
		for name in frappe.get_all(
			"Leave Application",
			filters={"employee": self.leave_name, "status": "Open", "docstatus": 0},
			pluck="name",
		):
			frappe.delete_doc("Leave Application", name, force=1, ignore_permissions=True)
		self.project = self._project()
		# Weeks from earlier runs persist and a Pending Approval week refuses
		# edits; this test's week starts empty every run.
		for employee in (self.employee_name, self.second_name, self.manager_name):
			for name in frappe.get_all(
				"Timesheet",
				filters={
					"employee": employee,
					"start_date": ["between", [str(self.monday), str(add_days(self.monday, 6))]],
				},
				pluck="name",
			):
				doc = frappe.get_doc("Timesheet", name)
				if doc.docstatus == 1:
					doc.flags.ignore_permissions = True
					doc.cancel()
				frappe.delete_doc("Timesheet", name, force=1, ignore_permissions=True)

		# The batch commits per item (R18); give it a committed baseline so
		# a refused item's rollback cannot eat the fixtures -- the same
		# pattern the test framework itself uses at class setup.
		frappe.db.commit()

	def tearDown(self):
		frappe.set_user("Administrator")
		# The batch commits per item (R18), so whatever a test approved is
		# already in the database -- including its leave applications, whose
		# far-future dates then surface in every later suite's action queue
		# (the dashboard-week suite reads the same manager's queue). Delete
		# what this class committed, exactly like setUp's entry cleanup.
		for name in frappe.get_all(
			"Leave Application", filters={"employee": self.leave_name}, pluck="name"
		):
			doc = frappe.get_doc("Leave Application", name)
			if doc.docstatus == 1:
				doc.flags.ignore_permissions = True
				doc.cancel()
			frappe.delete_doc("Leave Application", name, force=1, ignore_permissions=True)
		# The applications' ledger entries survive both the cancel (which
		# writes reversed rows) and the delete, and an allocation cancel
		# refuses while an application's ledger rows overlap its window --
		# so the ledger goes before the allocation does, or the next run's
		# own cleanup dies cancelling it.
		frappe.db.delete(
			"Leave Ledger Entry",
			{"transaction_type": "Leave Application", "employee": self.leave_name},
		)
		for name in frappe.get_all(
			"Leave Allocation", filters={"employee": self.leave_name}, pluck="name"
		):
			doc = frappe.get_doc("Leave Allocation", name)
			if doc.docstatus == 1:
				doc.flags.ignore_permissions = True
				doc.cancel()
			frappe.delete_doc("Leave Allocation", name, force=1, ignore_permissions=True)
		for employee in (self.employee_name, self.second_name, self.manager_name):
			for name in frappe.get_all(
				"Timesheet",
				filters={
					"employee": employee,
					"start_date": ["between", [str(self.monday), str(add_days(self.monday, 6))]],
				},
				pluck="name",
			):
				doc = frappe.get_doc("Timesheet", name)
				if doc.docstatus == 1:
					doc.flags.ignore_permissions = True
					doc.cancel()
				frappe.delete_doc("Timesheet", name, force=1, ignore_permissions=True)
		# This suite's Holiday List Assignments resolve the whole-year bulk
		# list for the shared fixture employees; delete them inside the
		# committed teardown -- an addCleanup's delete runs after the last
		# commit and is rolled back at the next test's boundary, which is
		# exactly how a leaked assignment poisons the holiday suites that
		# follow. They go last: cancelling the submitted leave above resolves
		# its holiday list through them.
		frappe.db.delete("Holiday List Assignment", {"holiday_list": self.holiday_list})
		for employee, original in self._original_holiday_lists.items():
			# Never back to this suite's own list, whatever an aborted run left.
			if original == self.holiday_list:
				original = None
			frappe.db.set_value("Employee", employee, "holiday_list", original)
		frappe.db.set_single_value("HR Settings", "standard_working_hours", self.standard)
		frappe.db.commit()

	def _project(self):
		name = frappe.db.get_value("Project", {"project_name": "_Test Bulk Project"}, "name")
		if not name:
			name = (
				frappe.get_doc(
					{"doctype": "Project", "project_name": "_Test Bulk Project", "company": self.company}
				)
				.insert(ignore_permissions=True)
				.name
			)
		for user in (self.employee_user, "bulk-second@helixhr.test", self.manager_user):
			if not frappe.db.exists("User Permission", {"user": user, "allow": "Project", "for_value": name}):
				frappe.get_doc(
					{"doctype": "User Permission", "user": user, "allow": "Project", "for_value": name}
				).insert(ignore_permissions=True)
		return name

	def _clean_week(self, employee, user, hours=8):
		frappe.set_user(user)
		rows = [
			{"date": str(add_days(self.monday, offset)), "project": self.project, "task": "", "hours": hours, "note": ""}
			for offset in range(5)
		]
		name = save_my_week(str(self.monday), json.dumps(rows))
		apply_workflow({"doctype": "Timesheet", "name": name}, "Submit")
		return name, frappe.db.get_value("Timesheet", name, ["modified", "workflow_state"], as_dict=True)

	def _clean_leave(self, offset):
		user, employee = self.leave_user, self.leave_name
		frappe.set_user(user)
		# Dates unique to this test: the overlap flag counts any other
		# employee's leave on the same days, so two runs or two tests sharing
		# dates would flag each other through no fault of the endpoint.
		start = 700 + (self.digest % 40) * 25 + offset * 3
		doc = frappe.get_doc(
			{
				"doctype": "Leave Application",
				"employee": employee,
				"leave_type": "Casual Leave",
				"from_date": str(add_days(today(), start)),
				"to_date": str(add_days(today(), start + 1)),
				"description": "bulk",
				"leave_approver": self.manager_user,
			}
		)
		doc.insert()
		return doc.name, frappe.db.get_value("Leave Application", doc.name, ["modified", "status"], as_dict=True)

	def _items(self, *entries):
		return [
			{
				"doctype": doctype,
				"name": name,
				"expected_modified": str(row.modified),
				"expected_state": row.workflow_state if hasattr(row, "workflow_state") else row.status,
			}
			for doctype, name, row in entries
		]

	def _call(self, items, user=None):
		frappe.set_user(user or self.manager_user)
		from helixhr.api import approve_clean_items

		return approve_clean_items(json.dumps(items))

	def test_a_mixed_batch_approves_every_clean_item(self):
		week_one, week_one_row = self._clean_week(self.employee_name, self.employee_user)
		week_two, week_two_row = self._clean_week(self.second_name, "bulk-second@helixhr.test")
		leave_one, leave_one_row = self._clean_leave(0)
		leave_two, leave_two_row = self._clean_leave(10)

		# A refused item's per-item rollback undoes everything since the
		# last commit; give the batch a committed baseline, the way the
		# framework itself does at class setup.
		frappe.db.commit()
		results = self._call(
			self._items(
				("Timesheet", week_one, week_one_row),
				("Timesheet", week_two, week_two_row),
				("Leave Application", leave_one, leave_one_row),
				("Leave Application", leave_two, leave_two_row),
			)
		)

		self.assertEqual([row["ok"] for row in results], [True, True, True, True])
		for name in (week_one, week_two):
			self.assertEqual(
				frappe.db.get_value("Timesheet", name, ["workflow_state", "docstatus"], as_dict=True).workflow_state,
				"Approved",
			)
		for name in (leave_one, leave_two):
			self.assertEqual(frappe.db.get_value("Leave Application", name, "status"), "Approved")

	def test_a_flagged_item_is_refused_and_the_rest_still_approve(self):
		"""The server recomputes the flags (KTD6): a short week reads
		"needs a look" at decide time, whatever the browser sent."""
		clean, _row = self._clean_week(self.employee_name, self.employee_user)
		frappe.set_user(self.employee_user)
		apply_workflow({"doctype": "Timesheet", "name": clean}, "Recall")
		save_my_week(
			str(self.monday),
			json.dumps(
				[
					{"date": str(add_days(self.monday, offset)), "project": self.project, "task": "", "hours": 2, "note": ""}
					for offset in range(5)
				]
			),
		)
		apply_workflow({"doctype": "Timesheet", "name": clean}, "Submit")
		flagged_row = frappe.db.get_value("Timesheet", clean, ["modified", "workflow_state"], as_dict=True)

		leave, leave_row = self._clean_leave(20)
		frappe.db.commit()
		results = self._call(
			self._items(
				("Timesheet", clean, flagged_row),
				("Leave Application", leave, leave_row),
			)
		)

		self.assertFalse(results[0]["ok"])
		self.assertIn("needs a look", results[0]["message"])
		self.assertTrue(results[1]["ok"])
		self.assertEqual(frappe.db.get_value("Timesheet", clean, "workflow_state"), "Pending Approval")

	def test_a_stale_item_is_refused_and_the_rest_still_approve(self):
		clean, _row = self._clean_week(self.employee_name, self.employee_user)
		leave, leave_row = self._clean_leave(30)
		frappe.db.commit()

		results = self._call(
			self._items(
				("Timesheet", clean, frappe._dict(modified="2000-01-01 00:00:00", workflow_state="Pending Approval")),
				("Leave Application", leave, leave_row),
			)
		)

		self.assertFalse(results[0]["ok"])
		self.assertTrue(results[1]["ok"])
		self.assertEqual(frappe.db.get_value("Timesheet", clean, "workflow_state"), "Pending Approval")

	def test_an_unexpected_failure_is_logged_and_not_echoed(self):
		from unittest.mock import patch

		clean, row = self._clean_week(self.employee_name, self.employee_user)
		frappe.db.commit()
		before = frappe.db.count("Error Log", {"method": ["like", "Bulk approve failed%"]})

		with patch("helixhr.api._decide_one", side_effect=RuntimeError("secret internals")):
			results = self._call(self._items(("Timesheet", clean, row)))

		self.assertFalse(results[0]["ok"])
		self.assertNotIn("secret", results[0]["message"])
		self.assertTrue(results[0]["message"])
		# A later item's rollback must not take the log row with it.
		frappe.db.rollback()
		after = frappe.db.count("Error Log", {"method": ["like", "Bulk approve failed%"]})
		self.assertEqual(after, before + 1)

	def test_change_requests_are_never_batchable(self):
		results = self._call(
			[
				{
					"doctype": "HelixHR Timesheet Change",
					"name": "whatever",
					"expected_modified": "2000-01-01 00:00:00",
					"expected_state": "Open",
				}
			]
		)
		self.assertFalse(results[0]["ok"])

	def test_another_managers_report_is_refused(self):
		from helixhr.tests.utils import OTHER_MANAGER_USER

		week, week_row = self._clean_week(self.employee_name, self.employee_user)
		frappe.db.commit()
		results = self._call(self._items(("Timesheet", week, week_row)), user=OTHER_MANAGER_USER)
		self.assertFalse(results[0]["ok"])
		self.assertEqual(frappe.db.get_value("Timesheet", week, "workflow_state"), "Pending Approval")

	def test_the_managers_own_week_is_refused(self):
		frappe.set_user("Administrator")
		manager_employee = self.manager_name
		frappe.db.set_value("Employee", self.manager_name, "reports_to", self.employee_name)
		week, week_row = self._clean_week(manager_employee, self.manager_user)
		frappe.db.set_value("Employee", self.manager_name, "reports_to", None)
		frappe.db.commit()

		results = self._call(self._items(("Timesheet", week, week_row)))
		self.assertFalse(results[0]["ok"])

	def test_more_than_sixty_items_is_refused_before_any_work(self):
		before = frappe.db.count("Timesheet", {"workflow_state": "Approved"})
		items = [
			{
				"doctype": "Timesheet",
				"name": f"TS-{index:05d}",
				"expected_modified": "2000-01-01 00:00:00",
				"expected_state": "Pending Approval",
			}
			for index in range(61)
		]
		with self.assertRaises(frappe.ValidationError):
			self._call(items)
		self.assertEqual(frappe.db.count("Timesheet", {"workflow_state": "Approved"}), before)


class TestBootstrapApprovalsCount(IntegrationTestCase):
	"""Plan 2026-10-17-001 U4 (KTD7, KTD8). The bootstrap seeds the
	Approvals badge with a count-only run of the page's own read, and says
	whether the caller is a *stable* approver (reports, or HR) -- the flag
	that swaps Approvals into the phone tab bar. The badge must say what the
	page says, for every identity, and cost the bootstrap a bounded number of
	reads."""

	LONE_APPROVER = "boot-count-approver@helixhr.test"
	HR_USER = "boot-count-hr-user@helixhr.test"

	def setUp(self):
		frappe.set_user("Administrator")
		self.employee_name, _, self.manager_name, _ = make_test_employee_and_manager()
		clear_open_leave(self.employee_name)
		frappe.db.set_value("Employee", self.employee_name, "reports_to", self.manager_name)
		frappe.db.set_value("Employee", self.employee_name, "leave_approver", MANAGER_USER)
		ensure_leave_approver_role(MANAGER_USER)
		self.company = frappe.db.get_value("Employee", self.employee_name, "company")
		ensure_holiday_list_assignment(self.company)
		digest = int(hashlib.md5(self.id().encode()).hexdigest(), 16)
		self.leave_date = add_days(today(), 120 + digest % 100)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.set_value("Employee", self.employee_name, "leave_approver", MANAGER_USER)

	# helpers

	def _as(self, user, fn, *args, **kwargs):
		frappe.set_user(user)
		try:
			return fn(*args, **kwargs)
		finally:
			frappe.set_user("Administrator")

	def _pending_leave(self, approver=MANAGER_USER):
		ensure_leave_allocation(self.employee_name, "Casual Leave", 5)
		frappe.set_user(EMPLOYEE_USER)
		doc = frappe.get_doc(
			{
				"doctype": "Leave Application",
				"employee": self.employee_name,
				"leave_type": "Casual Leave",
				"from_date": str(self.leave_date),
				"to_date": str(self.leave_date),
				"description": "Badge count",
				"leave_approver": approver,
			}
		).insert()
		frappe.set_user("Administrator")
		self.addCleanup(frappe.delete_doc, "Leave Application", doc.name, force=True, ignore_permissions=True)
		return doc.name

	def _pending_timesheet(self, state="Pending Approval", share_with=MANAGER_USER):
		from helixhr.tests.test_pending_by_approver import make_timesheet

		name = make_timesheet(self, self.employee_name, 3, state=state)
		if share_with:
			frappe.share.add_docshare(
				"Timesheet", name, share_with, write=1, submit=1, flags={"ignore_share_permission": True}
			)
			self.addCleanup(frappe.db.delete, "DocShare", {"share_doctype": "Timesheet", "share_name": name})
		return name

	def _assert_badge_matches_page(self, user):
		boot = self._as(user, get_portal_bootstrap)
		page = self._as(user, get_my_approvals)
		self.assertEqual(boot["approvals_count"], page["total"])
		self.assertEqual(boot["approvals_count_capped"], page["total_is_capped"])
		return boot, page

	def _fake_applications(self, count):
		"""HRMS's own answer for a manager with `count` pending leaves --
		the bound under test is ours, not the fixture's ability to book 150
		non-overlapping leaves."""
		return [
			{
				"name": f"BOOT-COUNT-LEAVE-{index:04d}",
				"employee": self.employee_name,
				"employee_name": "Badge Count",
				"leave_type": "Casual Leave",
				"from_date": getdate(self.leave_date),
				"to_date": getdate(self.leave_date),
				"total_leave_days": 1,
				"status": "Open",
				"creation": now_datetime(),
				"posting_date": getdate(today()),
			}
			for index in range(count)
		]

	# the badge says what the page says

	def test_a_managers_badge_is_the_approvals_total(self):
		leave = self._pending_leave()
		timesheet = self._pending_timesheet()
		boot, page = self._assert_badge_matches_page(MANAGER_USER)
		self.assertTrue({leave, timesheet} <= {row["name"] for row in page["pending"]})
		self.assertTrue(boot["stable_approver"])
		self.assertTrue(boot["can_approve"])

	def test_an_hr_managers_badge_is_the_approvals_total(self):
		_hr_employee, hr_user = make_test_hr_manager_employee()
		handed_over = self._pending_timesheet(state="Pending HR", share_with=None)
		boot, page = self._assert_badge_matches_page(hr_user)
		self.assertIn(handed_over, [row["name"] for row in page["pending"]])
		self.assertTrue(boot["stable_approver"])

	def test_a_leave_approver_with_no_reports_is_counted_but_not_stable(self):
		"""KTD7: the badge follows the queue; the tab bar does not. Two hard
		loads with different queue states give the same `stable_approver`."""
		approver_employee = make_test_user(self.LONE_APPROVER, self.company)
		self.assertEqual(frappe.db.count("Employee", {"reports_to": approver_employee, "status": "Active"}), 0)
		ensure_leave_approver_role(self.LONE_APPROVER)
		frappe.db.set_value("Employee", self.employee_name, "leave_approver", self.LONE_APPROVER)
		leave = self._pending_leave(approver=self.LONE_APPROVER)

		boot, page = self._assert_badge_matches_page(self.LONE_APPROVER)
		self.assertGreaterEqual(boot["approvals_count"], 1)
		self.assertIn(leave, [row["name"] for row in page["pending"]])
		self.assertTrue(boot["can_approve"])
		self.assertFalse(boot["stable_approver"])

		frappe.delete_doc("Leave Application", leave, force=True, ignore_permissions=True)
		boot = self._as(self.LONE_APPROVER, get_portal_bootstrap)
		self.assertEqual(boot["approvals_count"], 0)
		self.assertFalse(boot["stable_approver"])

	def test_capped_matches_the_page_below_and_at_the_leave_bound(self):
		from unittest.mock import patch

		# 120 pending leaves sit under the 150 bound: an exact count.
		with patch("hrms.api.get_leave_applications", return_value=self._fake_applications(120)):
			boot, _page = self._assert_badge_matches_page(MANAGER_USER)
		self.assertGreaterEqual(boot["approvals_count"], 120)
		self.assertFalse(boot["approvals_count_capped"])

		# A full collector makes the total a floor, on both surfaces.
		with patch("hrms.api.get_leave_applications", return_value=self._fake_applications(150)):
			boot, _page = self._assert_badge_matches_page(MANAGER_USER)
		self.assertTrue(boot["approvals_count_capped"])

	# who gets no badge

	def test_oversight_only_hr_user_and_it_count_nothing(self):
		from helixhr.tests.utils import _make_role_user, make_test_it_user

		_hr, hr_user = _make_role_user(self.HR_USER, "HR User", self.company, status="Active")
		_it, it_user = make_test_it_user()
		for user in (hr_user, it_user):
			with self.subTest(user=user):
				boot = self._as(user, get_portal_bootstrap)
				self.assertEqual(boot["approvals_count"], 0)
				self.assertFalse(boot["approvals_count_capped"])
				self.assertFalse(boot["stable_approver"])
		self.assertTrue(self._as(hr_user, get_portal_bootstrap)["can_oversee_timesheets"])

	def test_a_desk_only_session_gets_the_keys_as_zero(self):
		user = ensure_hr_manager_user()
		boot = self._as(user, get_portal_bootstrap)
		self.assertFalse(boot["employee"])
		self.assertEqual(boot["approvals_count"], 0)
		self.assertFalse(boot["approvals_count_capped"])
		self.assertFalse(boot["stable_approver"])

	def test_a_failing_count_still_returns_the_bootstrap(self):
		from unittest.mock import patch

		from helixhr import api

		with patch.object(api, "_approval_summaries", side_effect=RuntimeError("collector down")):
			boot = self._as(MANAGER_USER, get_portal_bootstrap)
		self.assertEqual(boot["approvals_count"], 0)
		self.assertFalse(boot["approvals_count_capped"])
		# The stable half does not depend on the read that failed.
		self.assertTrue(boot["stable_approver"])
		self.assertTrue(boot["can_approve"])

	# one code path

	def test_count_only_keeps_every_collectors_rows(self):
		from helixhr import api

		self._pending_leave()
		self._pending_timesheet()
		hr_employee, hr_user = make_test_hr_manager_employee()
		self._pending_timesheet(state="Pending HR", share_with=None)

		def names(user, collect, employee):
			today_ = api._as_date(api.user_today())
			# Plan 2026-10-31-001 KTD15: "With managers" rows are the full
			# read's alone; `count_only` keeps exactly the owed ones.
			full = [row for row in self._as(user, collect, employee, today_) if api._owed(row)]
			bare = self._as(user, collect, employee, today_, count_only=True)
			self.assertEqual(len(full), len(bare))
			return {row["name"] for row in full}, {row["name"] for row in bare}

		seen = 0
		for collect, _bound in api._APPROVAL_SUMMARY_COLLECTORS:
			with self.subTest(collector=collect.__name__):
				full, bare = names(MANAGER_USER, collect, self.manager_name)
				self.assertEqual(full, bare)
				seen += len(full)
		for doctype, kind in api._APPROVAL_KINDS.items():
			if doctype == "HR Request":
				continue
			with self.subTest(hr_queue=doctype):
				full, bare = names(hr_user, kind["hr_queue"], hr_employee)
				self.assertEqual(full, bare)
				seen += len(full)
		self.assertGreaterEqual(seen, 3, "the parity check must compare real rows")

	# the read budget

	def _bootstrap_queries(self, user):
		"""SQL statements one warm bootstrap runs for `user`."""
		from unittest.mock import patch

		frappe.set_user(user)
		try:
			get_portal_bootstrap()  # warm the meta and role caches
			count = {"n": 0}
			real_sql = frappe.db.sql

			def counting_sql(*args, **kwargs):
				count["n"] += 1
				return real_sql(*args, **kwargs)

			with patch.object(frappe.db, "sql", side_effect=counting_sql):
				get_portal_bootstrap()
			return count["n"]
		finally:
			frappe.set_user("Administrator")

	# Measured in exactly this scenario against `main` (aaf1840), on test_site
	# and on a fresh site alike: `main` ran no approval read for either
	# identity (`can_approve` short-circuited on reports or HR).
	MAIN_MANAGER_QUERIES = 12
	MAIN_HR_MANAGER_QUERIES = 22

	def test_the_count_costs_a_bounded_number_of_reads(self):
		"""U4 performance gate: <= main + 6 for a manager with 50 reports,
		<= main + 12 for an HR Manager. Measured on this branch, this scenario
		(one pending leave, one pending week): manager 18 (+6), HR Manager 30
		(+8). The count read itself costs about 8 and 15; the bootstrap pays
		part of it back by reading its timezone, its read scope and the
		reports once each (`_shared_queue_reads`). Since the bootstrap runs
		inside one `shared_admin_scope` (and the count-only collectors select
		only what they filter on), HR Manager measures 22 (+0); manager 18."""
		self._pending_leave()
		self._pending_timesheet()
		reports = []
		for index in range(49):
			number = f"_test-boot-count-{index}"
			name = frappe.db.get_value("Employee", {"employee_number": number}, "name")
			if not name:
				name = (
					frappe.get_doc(
						{
							"doctype": "Employee",
							"employee_number": number,
							"first_name": "Badge",
							"last_name": str(index),
							"company": self.company,
							"date_of_birth": "1990-01-01",
							"date_of_joining": "2020-01-01",
							"gender": frappe.db.get_value("Gender", {}, "name"),
							"status": "Active",
						}
					)
					.insert(ignore_permissions=True)
					.name
				)
			frappe.db.set_value("Employee", name, "reports_to", self.manager_name)
			reports.append(name)
		self.addCleanup(
			lambda: [frappe.db.set_value("Employee", name, "reports_to", None) for name in reports]
		)
		self.assertGreaterEqual(
			frappe.db.count("Employee", {"reports_to": self.manager_name, "status": "Active"}), 50
		)

		counted = self._bootstrap_queries(MANAGER_USER)
		self.assertLessEqual(counted, self.MAIN_MANAGER_QUERIES + 6, f"manager: {counted} queries")

		_hr_employee, hr_user = make_test_hr_manager_employee()
		counted = self._bootstrap_queries(hr_user)
		self.assertLessEqual(counted, self.MAIN_HR_MANAGER_QUERIES + 12, f"HR Manager: {counted} queries")
