from types import MappingProxyType, SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, today

from helixhr import preflight
from helixhr.tests.utils import (
	EMPLOYEE_USER,
	ensure_email_admin_user,
	ensure_test_company,
	leave_rules,
	make_test_employee_and_manager,
	make_test_user,
	suspend_chart_of_account_fixtures,
)


class TestPreflight(IntegrationTestCase):
	"""The checks that guard against a lockout or a data leak must judge
	real site state, not just print. Settings are flipped and restored in
	place -- System Settings is a Single, so there is nothing to roll back
	but the one field."""

	def setUp(self):
		frappe.set_user("Administrator")
		self.employee_name, _, _, _ = make_test_employee_and_manager()

	def _with_system_setting(self, field, value, fn):
		original = frappe.db.get_single_value("System Settings", field)
		frappe.db.set_single_value("System Settings", field, value)
		try:
			return fn()
		finally:
			frappe.db.set_single_value("System Settings", field, original)

	def test_every_check_returns_a_well_formed_result(self):
		for check in preflight.CHECKS:
			result = check()
			self.assertIn(result["status"], (preflight.PASS, preflight.WARN, preflight.FAIL), check.__name__)
			self.assertTrue(result["name"] and result["detail"], check.__name__)

	def test_disabling_password_login_without_entra_is_a_lockout(self):
		# The test site has no Social Login Key at all, which is exactly the
		# lockout shape; guard the assumption rather than mutate a key.
		self.assertFalse(preflight._entra_enabled())
		result = self._with_system_setting("disable_user_pass_login", 1, preflight.check_password_login)
		self.assertEqual(result["status"], preflight.FAIL)

	def test_password_login_on_is_fine_in_the_local_login_phase(self):
		result = self._with_system_setting("disable_user_pass_login", 0, preflight.check_password_login)
		self.assertEqual(result["status"], preflight.PASS)

	def test_strict_user_permissions_off_fails(self):
		result = self._with_system_setting(
			"apply_strict_user_permissions", 0, preflight.check_strict_user_permissions
		)
		self.assertEqual(result["status"], preflight.FAIL)

	def test_employee_field_locks_pass_on_a_clean_site(self):
		self.assertEqual(preflight.check_employee_open_fields()["status"], preflight.PASS)

	def test_an_unlocked_employee_field_fails_by_name(self):
		from unittest.mock import patch

		real = frappe.get_meta("Employee")
		extra = SimpleNamespace(fieldname="custom_tax_id", fieldtype="Data", permlevel=0)
		fake = SimpleNamespace(fields=[*real.fields, extra])
		with patch.object(preflight.frappe, "get_meta", return_value=fake):
			result = preflight.check_employee_open_fields()
		self.assertEqual(result["status"], preflight.FAIL)
		self.assertIn("custom_tax_id", result["detail"])

	def test_a_level_zero_child_table_fails_too(self):
		"""A level-0 Table field lets the employee add and edit its rows."""
		from unittest.mock import patch

		real = frappe.get_meta("Employee")
		extra = SimpleNamespace(fieldname="custom_dependants", fieldtype="Table", permlevel=0)
		fake = SimpleNamespace(fields=[*real.fields, extra])
		with patch.object(preflight.frappe, "get_meta", return_value=fake):
			result = preflight.check_employee_open_fields()
		self.assertEqual(result["status"], preflight.FAIL)
		self.assertIn("custom_dependants", result["detail"])

	def test_a_site_can_exempt_a_field_it_reviewed(self):
		from unittest.mock import patch

		real = frappe.get_meta("Employee")
		extra = SimpleNamespace(fieldname="custom_tax_id", fieldtype="Data", permlevel=0)
		fake = SimpleNamespace(fields=[*real.fields, extra])
		with (
			patch.object(preflight.frappe, "get_meta", return_value=fake),
			patch.dict(frappe.conf, {"helixhr_employee_open_fields_exempt": ["custom_tax_id"]}),
		):
			result = preflight.check_employee_open_fields()
		self.assertEqual(result["status"], preflight.PASS)

	def test_it_team_role_is_portal_only_and_its_hr_request_lock_is_reviewed(self):
		self.assertEqual(preflight.check_it_team_role()["status"], preflight.PASS)

		from unittest.mock import patch

		with patch.object(
			preflight.frappe,
			"get_meta",
			return_value=SimpleNamespace(
				fields=[SimpleNamespace(fieldname="unreviewed_field", permlevel=1)]
			),
		):
			result = preflight.check_it_team_role()
		self.assertEqual(result["status"], preflight.FAIL)
		self.assertIn("unreviewed_field", result["detail"])

	def test_delivery_manager_role_is_portal_only_report_free_and_hooked(self):
		self.assertEqual(preflight.check_delivery_manager_role()["status"], preflight.PASS)

		from unittest.mock import patch

		real_get_value = frappe.db.get_value

		def _no_role(doctype, filters=None, *args, **kwargs):
			if doctype == "Role" and filters == preflight.DELIVERY_MANAGER:
				return None
			return real_get_value(doctype, filters, *args, **kwargs)

		with patch.object(preflight.frappe.db, "get_value", side_effect=_no_role):
			result = preflight.check_delivery_manager_role()
		self.assertEqual(result["status"], preflight.FAIL)
		self.assertIn("Role fixture is missing", result["detail"])

		def _report_grant(doctype, filters=None, *args, **kwargs):
			if doctype == "Custom DocPerm" and isinstance(filters, dict) and filters.get("parent") == "Timesheet":
				return "some-row"
			return real_get_value(doctype, filters, *args, **kwargs)

		with patch.object(preflight.frappe.db, "get_value", side_effect=_report_grant):
			result = preflight.check_delivery_manager_role()
		self.assertEqual(result["status"], preflight.FAIL)
		self.assertIn("report permission on Timesheet", result["detail"])

		with patch.object(preflight.frappe, "get_hooks", return_value={}):
			result = preflight.check_delivery_manager_role()
		self.assertEqual(result["status"], preflight.FAIL)
		self.assertIn("hook", result["detail"])

	def test_portal_admin_role_warns_when_nobody_holds_it(self):
		"""The Portal Admin owns the email theme and templates now; with no
		holder only System Manager can edit them."""
		real_get_all = frappe.get_all

		def _no_holders(doctype, *args, **kwargs):
			if doctype == "Has Role":
				return []
			return real_get_all(doctype, *args, **kwargs)

		with patch.object(preflight.frappe, "get_all", side_effect=_no_holders):
			result = preflight.check_portal_admin_role()
		self.assertEqual(result["status"], preflight.WARN)
		self.assertIn("email templates", result["detail"])

		ensure_email_admin_user()
		self.assertEqual(preflight.check_portal_admin_role()["status"], preflight.PASS)

	def test_notification_manager_role_stays_portal_only(self):
		"""Plan 2026-10-02-001 U7; it no longer owns templates, so holders
		are not checked."""
		self.assertEqual(preflight.check_notification_manager_role()["status"], preflight.PASS)

		real_get_value = frappe.db.get_value

		def _desk_role(doctype, filters=None, *args, **kwargs):
			if doctype == "Role" and filters == preflight.NOTIFICATION_MANAGER:
				return frappe._dict(desk_access=1, is_custom=0)
			return real_get_value(doctype, filters, *args, **kwargs)

		with patch.object(preflight.frappe.db, "get_value", side_effect=_desk_role):
			result = preflight.check_notification_manager_role()
		self.assertEqual(result["status"], preflight.FAIL)
		self.assertIn("desk_access", result["detail"])

	def test_no_role_this_app_grants_holds_report_permission_on_timesheet(self):
		"""P7-U8 / R16: the standing guard, not `check_delivery_manager_role`'s
		own narrower one -- grant `report` on Timesheet to `IT Team` (a role
		that check does not look at), run the check, and clean up, mirroring
		how `test_an_hr_manager_scoped_to_their_own_employee_is_named` above
		grants and cleans up a User Permission."""
		from frappe.permissions import add_permission

		from helixhr.preflight import FAIL, IT_TEAM, PASS, check_no_timesheet_report_permission

		self.assertEqual(check_no_timesheet_report_permission()["status"], PASS)

		existing = frappe.db.get_value(
			"Custom DocPerm", {"parent": "Timesheet", "role": IT_TEAM, "permlevel": 0}, "name"
		)
		if not existing:
			add_permission("Timesheet", IT_TEAM, 0)
			existing = frappe.db.get_value(
				"Custom DocPerm", {"parent": "Timesheet", "role": IT_TEAM, "permlevel": 0}, "name"
			)
			self.addCleanup(frappe.delete_doc, "Custom DocPerm", existing, force=True)
		else:
			self.addCleanup(frappe.db.set_value, "Custom DocPerm", existing, "report", 0)

		frappe.db.set_value("Custom DocPerm", existing, "report", 1)
		frappe.clear_cache(doctype="Timesheet")
		self.addCleanup(frappe.clear_cache, doctype="Timesheet")

		result = check_no_timesheet_report_permission()
		self.assertEqual(result["status"], FAIL)
		self.assertIn(IT_TEAM, result["detail"])
		self.assertIn("Timesheet", result["detail"])

	def test_a_linked_employee_without_a_user_permission_fails(self):
		perms = frappe.get_all(
			"User Permission",
			filters={"user": EMPLOYEE_USER, "allow": "Employee", "for_value": self.employee_name},
			pluck="name",
		)
		self.assertTrue(perms, "fixture should have created the permission")
		for name in perms:
			frappe.delete_doc("User Permission", name, force=True)
		try:
			result = preflight.check_employee_user_permissions()
			self.assertEqual(result["status"], preflight.FAIL)
			self.assertIn(EMPLOYEE_USER, result["detail"])
		finally:
			frappe.get_doc(
				{
					"doctype": "User Permission",
					"user": EMPLOYEE_USER,
					"allow": "Employee",
					"for_value": self.employee_name,
				}
			).insert(ignore_permissions=True)

	def test_fixtures_are_installed_on_this_site(self):
		self.assertEqual(preflight.check_fixtures()["status"], preflight.PASS)

	def test_a_fixture_that_never_installed_fails_and_is_named(self):
		"""P3-AE13. The check only earns its place if it fails on a site that
		missed a fixture -- and it has to say *which* one, because the fix is
		per fixture. The lookup is stubbed rather than a real row removed: a
		Workflow State is linked from live Workflows, so deleting one to make
		the check fail would break more than it proves.
		"""
		from unittest.mock import patch

		real_exists = frappe.db.exists
		# One per fixture the import can silently skip: the Workflow's state
		# and action names are Links and `sync_fixtures` runs with
		# `ignore_links`, so an absent row leaves the Workflow itself looking
		# fine (P4-U1 added "Sent Back" and the two new actions).
		for absent in (
			("Workflow State", "Pending HR"),
			("Workflow State", "Sent Back"),
			("Workflow Action Master", "Send Back"),
			("Workflow Action Master", "Send to HR"),
		):

			def _exists(doctype, name=None, *args, _absent=absent, **kwargs):
				if (doctype, name) == _absent:
					return None
				return real_exists(doctype, name, *args, **kwargs)

			with patch.object(frappe.db, "exists", side_effect=_exists):
				result = preflight.check_fixtures()

			self.assertEqual(result["status"], preflight.FAIL, msg=absent)
			self.assertIn(absent[1], result["detail"])
			self.assertIn("bench migrate", result["detail"])

	def test_retired_request_notifications_fails_when_re_enabled(self):
		"""P5-U16: neither retired Notification -- the un-routable bell-only
		arrival one, nor the hardcoded status ladder -- may come back
		enabled, whether it exists on this site at all or not."""
		self.assertEqual(preflight.check_retired_request_notifications()["status"], preflight.PASS)

		for name in ("HelixHR New Request For HR", "HelixHR Request Status Changed"):
			if not frappe.db.exists("Notification", name):
				continue
			original = frappe.db.get_value("Notification", name, "enabled")
			frappe.db.set_value("Notification", name, "enabled", 1)
			try:
				result = preflight.check_retired_request_notifications()
				self.assertEqual(result["status"], preflight.FAIL, msg=name)
				self.assertIn(name, result["detail"])
			finally:
				frappe.db.set_value("Notification", name, "enabled", original)

	def test_retired_hr_email_notifications_are_gone_and_fail_when_re_created(self):
		"""Plan 2026-10-02-001 U9: the four HR-queue email fixtures are gone
		after migrate, and one coming back is a FAIL naming it."""
		from helixhr.patches.v1_0.retire_hr_email_notifications import RETIRED_NOTIFICATIONS

		for name in RETIRED_NOTIFICATIONS:
			self.assertFalse(frappe.db.exists("Notification", name), msg=name)
		self.assertEqual(preflight.check_retired_hr_email_notifications()["status"], preflight.PASS)

		real_exists = frappe.db.exists

		def _exists(doctype, name=None, *args, **kwargs):
			if (doctype, name) == ("Notification", RETIRED_NOTIFICATIONS[0]):
				return name
			return real_exists(doctype, name, *args, **kwargs)

		with patch.object(frappe.db, "exists", side_effect=_exists):
			result = preflight.check_retired_hr_email_notifications()
		self.assertEqual(result["status"], preflight.FAIL)
		self.assertIn(RETIRED_NOTIFICATIONS[0], result["detail"])

	def test_hrms_leave_notification_fails_when_on(self):
		"""Plan 2026-10-02-001 R21: HRMS's own leave mail is off after
		migrate, and a raw re-enable (which skips `validate`) is a FAIL."""
		self.assertEqual(preflight.check_hrms_leave_notification()["status"], preflight.PASS)
		frappe.db.set_single_value("HR Settings", "send_leave_notification", 1)
		try:
			self.assertEqual(preflight.check_hrms_leave_notification()["status"], preflight.FAIL)
		finally:
			frappe.db.set_single_value("HR Settings", "send_leave_notification", 0)

	def test_hr_request_workflow_state_order_fails_when_open_is_not_first(self):
		"""P5-KTD4: `Open` not being `states[0]` throws on every insert, not
		just on read -- this is the standing guard for a regression a
		Desk edit or a later fixture patch could otherwise reintroduce
		silently."""
		self.assertEqual(preflight.check_hr_request_workflow_state_order()["status"], preflight.PASS)

		from types import SimpleNamespace
		from unittest.mock import patch

		with patch.object(
			preflight.frappe,
			"get_doc",
			return_value=SimpleNamespace(states=[SimpleNamespace(state="In Progress")]),
		):
			result = preflight.check_hr_request_workflow_state_order()
		self.assertEqual(result["status"], preflight.FAIL)
		self.assertIn("In Progress", result["detail"])

	def test_timesheet_workflow_state_order_passes_on_the_fixture_and_fails_when_reordered(self):
		"""Plan 2026-10-04-003 U1 / KTD2: Draft first (docstatus-0 backfill),
		Approved the first doc_status-1 state, Cancelled present and last --
		the fixture is append-only and this is the standing guard."""
		self.assertEqual(preflight.check_timesheet_workflow_state_order()["status"], preflight.PASS)

		from types import SimpleNamespace
		from unittest.mock import patch

		def _workflow(states):
			return SimpleNamespace(
				states=[SimpleNamespace(state=name, doc_status=doc) for name, doc in states]
			)

		shuffled = _workflow(
			[
				("Pending Approval", "0"),
				("Draft", "0"),
				("Pending HR", "0"),
				("Approved", "1"),
				("Sent Back", "0"),
				("Cancelled", "2"),
			]
		)
		with patch.object(preflight.frappe, "get_doc", return_value=shuffled):
			result = preflight.check_timesheet_workflow_state_order()
		self.assertEqual(result["status"], preflight.FAIL)
		self.assertIn("Draft", result["detail"])

		missing_cancelled = _workflow(
			[("Draft", "0"), ("Pending Approval", "0"), ("Approved", "1"), ("Sent Back", "0")]
		)
		with patch.object(preflight.frappe, "get_doc", return_value=missing_cancelled):
			result = preflight.check_timesheet_workflow_state_order()
		self.assertEqual(result["status"], preflight.FAIL)
		self.assertIn("Cancelled", result["detail"])

		inserted_middle = _workflow(
			[
				("Draft", "0"),
				("Pending Approval", "0"),
				("Cancelled", "2"),
				("Pending HR", "0"),
				("Approved", "1"),
				("Sent Back", "0"),
			]
		)
		with patch.object(preflight.frappe, "get_doc", return_value=inserted_middle):
			result = preflight.check_timesheet_workflow_state_order()
		self.assertEqual(result["status"], preflight.FAIL)
		self.assertIn("not last", result["detail"])

	def test_request_category_routes_warns_when_nobody_holds_the_role(self):
		"""P5-KTD8's fallback exists so this never blocks the employee, but a
		category nobody currently works should not go unnoticed at deploy
		time. `Has Role` is stubbed to answer "nobody" for `IT Team` rather
		than disabling the real fixture identity every other suite in this
		run depends on; every other lookup passes through untouched.

		The seeded categories route to `HR Manager` and `IT Team` (P5-U1,
		P5-U2's `route_it_asset_requests` patch) -- on a genuinely fresh
		site nobody holds either role yet, so the baseline assertion below
		would see WARN before this test ever touches anything, on run order
		alone. This test asserts its own precondition instead of borrowing
		enabled holders another test happened to leave behind."""
		from helixhr.tests.utils import make_test_hr_manager_employee, make_test_it_user

		make_test_hr_manager_employee()
		make_test_it_user()

		self.assertEqual(preflight.check_request_category_routes()["status"], preflight.PASS)

		category = frappe.get_doc(
			{
				"doctype": "HelixHR Request Category",
				"category_name": "_Test Unrouted Category",
				"hint": "test fixture",
				"route_to_role": "IT Team",
				"is_active": 1,
			}
		)
		category.insert(ignore_permissions=True)
		try:
			from unittest.mock import patch

			real_get_all = frappe.get_all

			def _stub(doctype, filters=None, **kwargs):
				if doctype == "Has Role" and (filters or {}).get("role") == "IT Team":
					return []
				return real_get_all(doctype, filters=filters, **kwargs)

			with patch.object(preflight.frappe, "get_all", side_effect=_stub):
				result = preflight.check_request_category_routes()
			self.assertEqual(result["status"], preflight.WARN)
			self.assertIn(category.name, result["detail"])
		finally:
			frappe.delete_doc("HelixHR Request Category", category.name, force=True, ignore_permissions=True)

	def test_request_category_prefixes_fail_on_a_corrupt_stored_prefix(self):
		"""Plan 2026-10-04-002 U1: a prefix written around the doctype's own
		validate would build a broken naming series for every new request in
		that category, so preflight names it instead of letting naming accept
		whatever the Data field carries."""
		self.assertEqual(preflight.check_request_category_prefixes()["status"], preflight.PASS)

		original = frappe.db.get_value("HelixHR Request Category", "IT / Asset", "name_prefix")
		frappe.db.set_value("HelixHR Request Category", "IT / Asset", "name_prefix", "IT REQ!")
		try:
			result = preflight.check_request_category_prefixes()
			self.assertEqual(result["status"], preflight.FAIL)
			self.assertIn("IT / Asset", result["detail"])
		finally:
			frappe.db.set_value("HelixHR Request Category", "IT / Asset", "name_prefix", original)

	def test_run_exits_non_zero_when_something_fails(self):
		def _run():
			with self.assertRaises(SystemExit):
				preflight.run()

		self._with_system_setting("apply_strict_user_permissions", 0, _run)


class TestPreflightP2U1(IntegrationTestCase):
	"""P2-U1 steps 3 and 4: the two HR Settings that carry R14 and
	self-approval natively, the legacy-row WARN, and the Custom DocPerm
	coverage trap. All four judge real site state."""

	def setUp(self):
		frappe.set_user("Administrator")
		self.employee_name, _, self.manager_name, _ = make_test_employee_and_manager()

	def _with_hr_setting(self, field, value, fn):
		original = frappe.db.get_single_value("HR Settings", field)
		frappe.db.set_single_value("HR Settings", field, value)
		try:
			return fn()
		finally:
			frappe.db.set_single_value("HR Settings", field, original)

	def test_leave_approver_mandatory_off_fails(self):
		result = self._with_hr_setting(
			"leave_approver_mandatory_in_leave_application",
			0,
			preflight.check_leave_approver_mandatory,
		)
		self.assertEqual(result["status"], preflight.FAIL)

	def test_leave_approver_mandatory_on_passes(self):
		result = self._with_hr_setting(
			"leave_approver_mandatory_in_leave_application",
			1,
			preflight.check_leave_approver_mandatory,
		)
		self.assertEqual(result["status"], preflight.PASS)

	def test_self_leave_approval_allowed_fails(self):
		result = self._with_hr_setting(
			"prevent_self_leave_approval", 0, preflight.check_self_leave_approval_blocked
		)
		self.assertEqual(result["status"], preflight.FAIL)

	def test_self_leave_approval_blocked_passes(self):
		result = self._with_hr_setting(
			"prevent_self_leave_approval", 1, preflight.check_self_leave_approval_blocked
		)
		self.assertEqual(result["status"], preflight.PASS)

	def test_hrms_backdated_restriction_on_fails_beside_the_grace_rule(self):
		result = self._with_hr_setting(
			"restrict_backdated_leave_application", 1, preflight.check_backdated_leave_grace
		)
		self.assertEqual(result["status"], preflight.FAIL)
		self.assertIn("restrict_backdated_leave_application", result["detail"])

	def test_a_missing_backdated_exempt_role_fails(self):
		with leave_rules(grace_days=1, exempt_role="No Such Role"):
			result = self._with_hr_setting(
				"restrict_backdated_leave_application", 0, preflight.check_backdated_leave_grace
			)
		self.assertEqual(result["status"], preflight.FAIL)
		self.assertIn("No Such Role", result["detail"])

	def test_backdated_grace_passes_and_shows_the_effective_days(self):
		with leave_rules(grace_days=2, exempt_role="HR User"):
			result = self._with_hr_setting(
				"restrict_backdated_leave_application", 0, preflight.check_backdated_leave_grace
			)
		self.assertEqual(result["status"], preflight.PASS)
		self.assertIn("2 working days", result["detail"])
		self.assertIn("HR User", result["detail"])

	def test_a_legacy_approved_but_unsubmitted_leave_is_counted_as_a_warning(self):
		from helixhr.tests.utils import ensure_leave_allocation

		ensure_leave_allocation(self.employee_name, "Casual Leave", 5)
		leave = frappe.get_doc(
			{
				"doctype": "Leave Application",
				"employee": self.employee_name,
				"leave_type": "Casual Leave",
				"from_date": add_days(today(), 96),
				"to_date": add_days(today(), 96),
				"description": "legacy defect row",
				"leave_approver": frappe.session.user,
			}
		)
		leave.insert(ignore_permissions=True)
		# Exactly the shape the pre-P2-U1 approval path left behind.
		frappe.db.set_value("Leave Application", leave.name, "status", "Approved", update_modified=False)
		try:
			result = preflight.check_unsubmitted_approved_leave()
			self.assertEqual(result["status"], preflight.WARN)
			self.assertIn("never submitted", result["detail"])

			# And the patch that reports them finds this row.
			from helixhr.patches.v1_0.report_unsubmitted_approved_leave import FIELDS

			listed = frappe.get_all(
				"Leave Application", filters={"docstatus": 0, "status": "Approved"}, fields=FIELDS
			)
			self.assertIn(leave.name, [row.name for row in listed])
		finally:
			frappe.delete_doc("Leave Application", leave.name, force=True, ignore_permissions=True)

	def test_an_approver_written_around_the_save_fails_until_the_cleanup_runs(self):
		"""Plan 2026-10-07-001 R8. A long-lived site carries other drift, so
		this asserts on the one employee it bends, not on a site-wide PASS."""
		from helixhr.events import rederive_approvers

		frappe.db.set_value("Employee", self.employee_name, "leave_approver", "Administrator")
		self.addCleanup(rederive_approvers, self.employee_name)
		result = preflight.check_approvers_follow_reports_to()
		self.assertEqual(result["status"], preflight.FAIL)
		self.assertIn("Settings > Approvers", result["detail"])
		with patch("helixhr.events.approver_drift", return_value=[{"employee": self.employee_name, "will_change": True}]):
			self.assertIn(self.employee_name, preflight.check_approvers_follow_reports_to()["detail"])

	def test_an_employee_without_a_usable_manager_warns(self):
		row = {"employee": self.employee_name, "will_change": False, "problem": "manager_no_login"}
		with patch("helixhr.events.approver_drift", return_value=[row]):
			result = preflight.check_approvers_follow_reports_to()
		self.assertEqual(result["status"], preflight.WARN)
		self.assertIn(self.employee_name, result["detail"])

	def test_a_javascript_document_link_written_before_the_rule_is_a_fail(self):
		"""P2-R19: the doctype validates on save and nothing revalidates a
		row that is never saved again, so a link written before that rule
		still renders into an `:href`. Inserted here past validation, the
		way it got into the table in the first place."""
		doc = frappe.get_doc(
			{
				"doctype": "HelixHR Document Link",
				"title": "_Test legacy link",
				"url": "https://example.test/policy.pdf",
			}
		).insert(ignore_permissions=True)
		frappe.db.set_value(
			"HelixHR Document Link", doc.name, "url", "javascript:alert(1)", update_modified=False
		)
		try:
			result = preflight.check_document_link_urls()
			self.assertEqual(result["status"], preflight.FAIL)
			self.assertIn(doc.name, result["detail"])
		finally:
			frappe.delete_doc("HelixHR Document Link", doc.name, force=True, ignore_permissions=True)

		self.assertEqual(preflight.check_document_link_urls()["status"], preflight.PASS)

	def test_custom_docperm_coverage_passes_on_this_site(self):
		"""If this ever fails, something has removed another role's access to
		one of the doctypes this app customises -- see
		patches.v1_0.apply_permission_deltas."""
		result = preflight.check_custom_docperm_coverage()
		self.assertEqual(result["status"], preflight.PASS, result["detail"])


class TestPreflightP2U9(IntegrationTestCase):
	"""P2-U9 scenario 6. The go-live gate has to judge *values*: an upload
	policy that still allows SVG, a per-user bound quietly loosened in site
	config, a production site left in test mode, CSRF turned off, or an auth
	phase that contradicts itself."""

	def setUp(self):
		frappe.set_user("Administrator")

	def _with_system_setting(self, field, value, fn):
		original = frappe.db.get_single_value("System Settings", field)
		frappe.db.set_single_value("System Settings", field, value)
		try:
			return fn()
		finally:
			frappe.db.set_single_value("System Settings", field, original)

	def _with_conf(self, key, value, fn):
		missing = object()
		original = frappe.conf.get(key, missing)
		if value is None:
			frappe.conf.pop(key, None)
		else:
			frappe.conf[key] = value
		try:
			return fn()
		finally:
			if original is missing:
				frappe.conf.pop(key, None)
			else:
				frappe.conf[key] = original

	def test_allow_tests_on_a_site_is_a_fail(self):
		self.assertEqual(
			self._with_conf("allow_tests", 1, preflight.check_test_mode)["status"], preflight.FAIL
		)
		self.assertEqual(
			self._with_conf("allow_tests", 0, preflight.check_test_mode)["status"], preflight.PASS
		)

	def test_error_tracebacks_on_is_a_warn_that_names_the_setting(self):
		result = self._with_system_setting("allow_error_traceback", 1, preflight.check_error_traceback)
		self.assertEqual(result["status"], preflight.WARN)
		self.assertIn("allow_error_traceback", result["detail"])
		result = self._with_system_setting("allow_error_traceback", 0, preflight.check_error_traceback)
		self.assertEqual(result["status"], preflight.PASS)

	def test_ignore_csrf_is_a_fail(self):
		self.assertEqual(self._with_conf("ignore_csrf", 1, preflight.check_csrf)["status"], preflight.FAIL)
		self.assertEqual(self._with_conf("ignore_csrf", 0, preflight.check_csrf)["status"], preflight.PASS)

	def test_an_upload_extension_outside_the_policy_fails(self):
		def _svg_allowed():
			return self._with_system_setting(
				"allowed_file_extensions", "PDF\nPNG\nSVG", preflight.check_file_settings
			)

		result = _svg_allowed()
		self.assertEqual(result["status"], preflight.FAIL)
		self.assertIn("SVG", result["detail"])

	def test_the_exact_policy_passes(self):
		def _exact():
			return self._with_system_setting(
				"allowed_file_extensions",
				"PDF\nPNG\nJPG\nJPEG\nDOCX\nXLSX",
				lambda: self._with_system_setting(
					"max_file_size",
					10,
					lambda: self._with_system_setting(
						"allow_guests_to_upload_files",
						0,
						lambda: self._with_system_setting(
							"only_allow_system_managers_to_upload_public_files",
							1,
							preflight.check_file_settings,
						),
					),
				),
			)

		self.assertEqual(_exact()["status"], preflight.PASS)

	def test_a_max_file_size_above_the_policy_fails(self):
		result = self._with_system_setting(
			"max_file_size",
			50,
			lambda: self._with_system_setting(
				"allowed_file_extensions", "PDF", preflight.check_file_settings
			),
		)
		self.assertEqual(result["status"], preflight.FAIL)
		self.assertIn("50 MB", result["detail"])

	def test_a_missing_or_loosened_rate_bound_fails(self):
		result = self._with_conf(
			"helixhr_rate_limits", {"apply_for_leave": [200, 3600]}, preflight.check_rate_limits
		)
		self.assertEqual(result["status"], preflight.FAIL)
		self.assertIn("apply_for_leave", result["detail"])

	def test_a_tightened_rate_bound_still_passes(self):
		result = self._with_conf(
			"helixhr_rate_limits", {"apply_for_leave": [5, 3600]}, preflight.check_rate_limits
		)
		self.assertEqual(result["status"], preflight.PASS)

	def test_the_entra_phase_fails_while_the_key_is_missing(self):
		self.assertFalse(preflight._entra_enabled())
		result = self._with_conf("helixhr_auth_phase", "entra", preflight.check_entra)
		self.assertEqual(result["status"], preflight.FAIL)

	def test_an_enabled_key_fails_when_the_callback_override_is_lost(self):
		from unittest.mock import patch

		with (
			patch.object(preflight, "_entra_enabled", return_value=True),
			patch.object(frappe, "override_whitelisted_method", side_effect=lambda cmd: cmd),
		):
			result = self._with_conf("helixhr_auth_phase", "entra", preflight.check_entra)
		self.assertEqual(result["status"], preflight.FAIL)
		self.assertIn("land on Desk", result["detail"])

	def test_an_enabled_key_passes_with_the_callback_override_in_place(self):
		from unittest.mock import patch

		with patch.object(preflight, "_entra_enabled", return_value=True):
			result = self._with_conf("helixhr_auth_phase", "entra", preflight.check_entra)
		self.assertEqual(result["status"], preflight.PASS)

	def test_the_entra_phase_fails_while_password_login_is_still_on(self):
		result = self._with_conf(
			"helixhr_auth_phase",
			"entra",
			lambda: self._with_system_setting(
				"disable_user_pass_login", 0, preflight.check_password_login
			),
		)
		self.assertEqual(result["status"], preflight.FAIL)
		self.assertIn("still enabled", result["detail"])

	def test_the_https_check_warns_rather_than_passing_when_it_cannot_run(self):
		result = self._with_conf("helixhr_public_url", None, preflight.check_public_endpoint)
		self.assertEqual(result["status"], preflight.WARN)
		self.assertIn("host-only", result["detail"])

	def test_a_plain_http_public_url_fails(self):
		result = self._with_conf(
			"helixhr_public_url", "http://example.invalid/helixhr", preflight.check_public_endpoint
		)
		self.assertEqual(result["status"], preflight.FAIL)


class TestPreflightP3U1(IntegrationTestCase):
	"""P3-U1 step 6 / P3-R26 / P3-AE13: the check-in prerequisites, judged as
	values. The `Permissions-Policy` check reads a fetched response, so the
	fetch is stubbed; everything else flips real site state and restores it."""

	def setUp(self):
		frappe.set_user("Administrator")

	def _with_conf(self, key, value, fn):
		missing = object()
		original = frappe.conf.get(key, missing)
		if value is None:
			frappe.conf.pop(key, None)
		else:
			frappe.conf[key] = value
		try:
			return fn()
		finally:
			if original is missing:
				frappe.conf.pop(key, None)
			else:
				frappe.conf[key] = original

	def _with_hr_setting(self, field, value, fn):
		original = frappe.db.get_single_value("HR Settings", field)
		frappe.db.set_single_value("HR Settings", field, value)
		try:
			return fn()
		finally:
			frappe.db.set_single_value("HR Settings", field, original)

	# -- Permissions-Policy value (P3-KTD12) ---------------------------------

	_GOOD_HEADERS = MappingProxyType(
		{
			"Strict-Transport-Security": "max-age=63072000",
			"Content-Security-Policy": "frame-ancestors 'none'",
			"X-Content-Type-Options": "nosniff",
			"Referrer-Policy": "strict-origin-when-cross-origin",
			"Set-Cookie": "sid=abc; Secure; HttpOnly; SameSite=Lax",
		}
	)

	def _check_with_response_headers(self, headers):
		from unittest.mock import patch

		class _Response:
			def __init__(self, headers):
				self.headers = headers
				self.raw = None

		with patch("requests.get", return_value=_Response(headers)):
			return self._with_conf(
				"helixhr_public_url", "https://portal.example.invalid/helixhr", preflight.check_public_endpoint
			)

	def test_a_permissions_policy_that_denies_geolocation_fails(self):
		"""P3-AE13. `geolocation=()` -- the app's own value before P3, and what
		a reverse proxy template commonly sets -- makes every punch read as a
		denial by the user."""
		result = self._check_with_response_headers(
			{**self._GOOD_HEADERS, "Permissions-Policy": "camera=(), geolocation=(), usb=()"}
		)
		self.assertEqual(result["status"], preflight.FAIL)
		self.assertIn("geolocation", result["detail"])

	def test_a_second_geolocation_directive_appended_by_a_proxy_fails(self):
		"""A substring match passed this: the app's own `geolocation=(self)`
		is still in the header, and the browser denies anyway because the
		proxy's `geolocation=()` is there too (P3-KTD12)."""
		result = self._check_with_response_headers(
			{
				**self._GOOD_HEADERS,
				"Permissions-Policy": "geolocation=(self), camera=(), geolocation=()",
			}
		)
		self.assertEqual(result["status"], preflight.FAIL)
		self.assertIn("geolocation", result["detail"])

	def test_a_missing_permissions_policy_still_fails(self):
		result = self._check_with_response_headers(dict(self._GOOD_HEADERS))
		self.assertEqual(result["status"], preflight.FAIL)
		self.assertIn("no Permissions-Policy", result["detail"])

	def test_the_apps_own_header_value_passes(self):
		from helixhr.utils import SECURITY_HEADERS

		result = self._check_with_response_headers(
			{**self._GOOD_HEADERS, "Permissions-Policy": SECURITY_HEADERS["Permissions-Policy"]}
		)
		self.assertEqual(result["status"], preflight.PASS, result["detail"])

	# -- HR Settings flags (P3-R8, P3-KTD4) ---------------------------------

	def test_mobile_checkin_off_warns_and_on_passes(self):
		off = self._with_hr_setting(
			"allow_employee_checkin_from_mobile_app", 0, preflight.check_checkin_settings
		)
		self.assertEqual(off["status"], preflight.WARN)
		self.assertIn("never shows the check-in button", off["detail"])

		on = self._with_hr_setting("allow_employee_checkin_from_mobile_app", 1, preflight.check_checkin_settings)
		self.assertEqual(on["status"], preflight.PASS)

	def test_geolocation_tracking_is_reported_either_way_without_changing_the_verdict(self):
		def _with_mobile_on(fn):
			return self._with_hr_setting("allow_employee_checkin_from_mobile_app", 1, fn)

		for value, phrase in ((0, "tracking off"), (1, "tracking on")):
			result = _with_mobile_on(
				lambda: self._with_hr_setting("allow_geolocation_tracking", value, preflight.check_checkin_settings)
			)
			self.assertEqual(result["status"], preflight.PASS, result["detail"])
			self.assertIn(phrase, result["detail"])

	# -- Shift Types (P3-KTD5) ----------------------------------------------

	def _shift_type(self, **fields):
		name = "_Test P3-U1 Preflight Shift"
		if not frappe.db.exists("Shift Type", name):
			frappe.get_doc(
				{"doctype": "Shift Type", "__newname": name, "start_time": "09:00:00", "end_time": "17:00:00"}
			).insert(ignore_permissions=True)
		frappe.db.set_value("Shift Type", name, fields, update_modified=False)
		self.addCleanup(frappe.delete_doc, "Shift Type", name, force=True, ignore_permissions=True)
		return name

	def test_no_auto_attendance_shift_type_warns(self):
		"""The baseline is not assumed empty: every auto-attendance shift on
		the site is switched off for the duration and switched back."""
		enabled = frappe.get_all("Shift Type", filters={"enable_auto_attendance": 1}, pluck="name")
		for name in enabled:
			frappe.db.set_value("Shift Type", name, "enable_auto_attendance", 0, update_modified=False)
		try:
			result = preflight.check_shift_types()
		finally:
			for name in enabled:
				frappe.db.set_value("Shift Type", name, "enable_auto_attendance", 1, update_modified=False)
		self.assertEqual(result["status"], preflight.WARN)
		self.assertIn("no Shift Type", result["detail"])

	def test_an_auto_attendance_shift_that_cannot_mark_attendance_warns(self):
		name = self._shift_type(
			enable_auto_attendance=1,
			process_attendance_after=None,
			auto_update_last_sync=0,
			last_sync_of_checkin=None,
		)
		result = preflight.check_shift_types()
		self.assertEqual(result["status"], preflight.WARN)
		self.assertIn(f"{name}: Process Attendance After is empty", result["detail"])
		self.assertIn(f"{name}: Last Sync of Checkin is empty", result["detail"])

	def test_a_stale_last_sync_warns_and_a_fresh_one_does_not(self):
		name = self._shift_type(
			enable_auto_attendance=1,
			process_attendance_after=add_days(today(), -30),
			auto_update_last_sync=0,
			last_sync_of_checkin=frappe.utils.add_days(frappe.utils.now_datetime(), -5),
		)
		stale = preflight.check_shift_types()
		self.assertEqual(stale["status"], preflight.WARN)
		self.assertIn(f"{name}: Last Sync of Checkin is", stale["detail"])
		self.assertIn("older than 2 days", stale["detail"])

		frappe.db.set_value(
			"Shift Type", name, "last_sync_of_checkin", frappe.utils.now_datetime(), update_modified=False
		)
		fresh = preflight.check_shift_types()
		self.assertNotIn(name, fresh["detail"])

	def test_an_auto_updated_shift_needs_no_last_sync(self):
		name = self._shift_type(
			enable_auto_attendance=1,
			process_attendance_after=add_days(today(), -30),
			auto_update_last_sync=1,
			last_sync_of_checkin=None,
		)
		result = preflight.check_shift_types()
		self.assertNotIn(name, result["detail"])

	# -- retention key (P3-KTD15) -------------------------------------------

	def test_the_retention_key_warns_while_unset_and_passes_when_set(self):
		unset = self._with_conf(
			"helixhr_checkin_location_retention_days", None, preflight.check_checkin_location_retention
		)
		self.assertEqual(unset["status"], preflight.WARN)
		self.assertIn("helixhr_checkin_location_retention_days", unset["detail"])

		result = self._with_conf(
			"helixhr_checkin_location_retention_days", 90, preflight.check_checkin_location_retention
		)
		self.assertEqual(result["status"], preflight.PASS)
		self.assertIn("90 days", result["detail"])

	# -- delta coverage (P3-KTD13) ------------------------------------------

	def test_a_delta_doctype_with_no_custom_docperm_row_fails(self):
		"""A doctype named in the patch's delta table with no Custom DocPerm
		row at all means the delta never ran on this site. Asserted through a
		doctype that has none, rather than by deleting real rows."""
		from unittest.mock import patch

		customised = set(frappe.get_all("Custom DocPerm", distinct=True, pluck="parent"))
		untouched = next(
			(
				dt
				for dt in frappe.get_all(
					"DocType", filters={"istable": 0, "issingle": 0, "custom": 0}, pluck="name", order_by="name"
				)
				if dt not in customised
			),
			None,
		)
		self.assertIsNotNone(untouched, "every doctype on this site has Custom DocPerm rows?")

		with patch.object(preflight, "DELTAS", {untouched: ()}):
			result = preflight.check_custom_docperm_coverage()
		self.assertEqual(result["status"], preflight.FAIL)
		self.assertIn(untouched, result["detail"])
		self.assertIn("never ran", result["detail"])

	def test_a_delta_flipped_back_on_the_site_fails_and_names_the_doctype(self):
		"""Presence was not the question. A site where somebody handed role
		Employee its `create` on Employee Checkin back in the Role
		Permissions Manager still has Custom DocPerm rows for the doctype,
		and the delta P3-KTD13 applies is gone."""
		row = frappe.db.get_value(
			"Custom DocPerm",
			{"parent": "Employee Checkin", "role": "Employee", "permlevel": 0, "if_owner": 0},
			"name",
		)
		self.assertIsNotNone(row, "the Employee Checkin delta has not run on this site")
		self.assertEqual(preflight.check_custom_docperm_coverage()["status"], preflight.PASS)

		frappe.db.set_value("Custom DocPerm", row, "create", 1)
		try:
			result = preflight.check_custom_docperm_coverage()
			self.assertEqual(result["status"], preflight.FAIL)
			self.assertIn("Employee Checkin", result["detail"])
			self.assertIn("create", result["detail"])
		finally:
			frappe.db.set_value("Custom DocPerm", row, "create", 0)
			frappe.clear_cache(doctype="Employee Checkin")
		self.assertEqual(preflight.check_custom_docperm_coverage()["status"], preflight.PASS)

	def test_the_delta_doctypes_are_all_covered_on_this_site(self):
		"""Employee Checkin and Attendance Request joined the table in P3; a
		site that ran the dated re-run line in patches.txt carries both."""
		from helixhr.patches.v1_0.apply_permission_deltas import DELTAS

		self.assertIn("Employee Checkin", DELTAS)
		self.assertIn("Attendance Request", DELTAS)
		result = preflight.check_custom_docperm_coverage()
		self.assertEqual(result["status"], preflight.PASS, result["detail"])

	def test_every_new_rate_limit_action_has_bounds(self):
		"""P3-U1 scenario 4: every method P3 adds is bounded before it exists."""
		from helixhr.utils import rate_limit_bounds

		for action in (
			"punch_my_checkin",
			"create_my_attendance_request",
			"send_my_attendance_request",
			"withdraw_my_attendance_request",
			"get_attendance_request_preview",
			"download_my_payslip",
			"get_directory",
			"get_my_team_week",
		):
			limit, seconds = rate_limit_bounds(action)
			self.assertGreater(limit, 0, action)
			self.assertGreater(seconds, 0, action)
		self.assertEqual(preflight.check_rate_limits()["status"], preflight.PASS)

class TestPreflightHolidayCoverage(IntegrationTestCase):
	"""P3-R26: the holiday-list check, judged against real assignments.

	It is the quietest missing setting in the phase -- the Holidays page says
	it cannot tell, the attendance calendar cannot name working days, and a
	Fix a day preview cannot separate a holiday from a working day -- so it
	fails rather than warns.
	"""

	def setUp(self):
		frappe.set_user("Administrator")

	def test_it_passes_once_every_active_employee_resolves_a_list(self):
		from helixhr.preflight import PASS, check_holiday_list_coverage
		from helixhr.tests.utils import ensure_holiday_list_assignment, ensure_test_company

		ensure_holiday_list_assignment(ensure_test_company())
		# Anyone left over from another suite without an assignment would
		# fail this legitimately, so the assertion is about our own company's
		# employees resolving, not about the whole site being tidy.
		uncovered = self._uncovered()
		if uncovered:
			self.skipTest(f"site carries employees outside the fixture company: {uncovered[:3]}")

		self.assertEqual(check_holiday_list_coverage()["status"], PASS)

	def test_it_fails_and_names_the_people_when_no_list_resolves(self):
		from helixhr.preflight import FAIL, check_holiday_list_coverage
		from helixhr.tests.utils import ensure_test_company, ensure_test_gender

		employee = frappe.get_doc(
			{
				"doctype": "Employee",
				"employee_number": "P3-PREFLIGHT-NO-HOLIDAYS",
				"first_name": "Holidayless Person",
				"date_of_birth": "1990-01-01",
				"date_of_joining": "2020-01-01",
				"gender": ensure_test_gender(),
				"company": self._company_without_a_holiday_list(),
				"status": "Active",
			}
		).insert(ignore_permissions=True)
		self.addCleanup(frappe.delete_doc, "Employee", employee.name, force=True)

		result = check_holiday_list_coverage()

		self.assertEqual(result["status"], FAIL)
		self.assertIn("Holidayless Person", result["detail"])
		self.assertIn("Holiday List Assignment", result["detail"])

	def _company_without_a_holiday_list(self):
		"""A company of its own, so the fixture company's assignment cannot
		cover this employee and the failure is the one being asserted."""
		name = "_Test Holidayless Company"
		if not frappe.db.exists("Company", name):
			with suspend_chart_of_account_fixtures():
				frappe.get_doc(
					{
						"doctype": "Company",
						"company_name": name,
						"abbr": "THC",
						"default_currency": "USD",
						"country": "United States",
					}
				).insert(ignore_permissions=True)
		return name

	def _uncovered(self):
		from hrms.utils.holiday_list import get_holiday_list_for_employee

		names = []
		for row in frappe.get_all("Employee", filters={"status": "Active"}, pluck="name"):
			try:
				if not get_holiday_list_for_employee(row, raise_exception=False):
					names.append(row)
			except Exception:
				names.append(row)
		return names

class TestPreflightHolidayWeeklyOffs(IntegrationTestCase):
	"""Plan 2026-11-05-001 U2 / 2026-11-06-002 U6: holiday lists in use with
	no weekly-off rows, or rows that stop before the list ends.
	`_holiday_list_spans` is patched so the verdict depends on the lists
	built here, not on which lists this site's employees resolve."""

	def holiday_list(self, name, weekly_off, last="2031-12-27"):
		"""A 2031 list; with `weekly_off`, Saturday rows from 4 Jan to `last`
		(both Saturdays) -- the last row is what the partial check reads."""
		if not frappe.db.exists("Holiday List", name):
			days = ["2031-01-04", last] if weekly_off else ["2031-01-04"]
			frappe.get_doc(
				{
					"doctype": "Holiday List",
					"holiday_list_name": name,
					"from_date": "2031-01-01",
					"to_date": "2031-12-31",
					"holidays": [
						{"holiday_date": day, "description": "Saturday", "weekly_off": weekly_off}
						for day in dict.fromkeys(days)
					],
				}
			).insert(ignore_permissions=True)
		return name

	def check(self, *names, raises=False):
		spans = [{"holiday_list": name} for name in names]

		def resolve(employee, start, end):
			if raises:
				raise frappe.ValidationError("resolver broke")
			return spans

		with patch("helixhr.api._holiday_list_spans", side_effect=resolve):
			return preflight.check_holiday_list_weekly_offs()

	def test_it_passes_when_every_list_in_use_has_weekly_offs(self):
		result = self.check(self.holiday_list("_Test U2 Weekly Offs", 1))
		self.assertEqual(result["status"], preflight.PASS)

	def test_it_warns_naming_a_list_with_only_public_holidays(self):
		with_offs = self.holiday_list("_Test U2 Weekly Offs", 1)
		holidays_only = self.holiday_list("_Test U2 Holidays Only", 0)

		result = self.check(with_offs, holidays_only)

		self.assertEqual(result["status"], preflight.WARN)
		self.assertIn(holidays_only, result["detail"])
		self.assertNotIn(with_offs, result["detail"])
		self.assertIn("Add to Holidays", result["detail"])
		self.assertIn("Saturday and Sunday", result["detail"])
		self.assertIn("untick Skip weekends", result["detail"])

	def test_it_warns_when_weekly_offs_stop_before_the_list_ends(self):
		"""Plan 2026-11-06-002 U6: rows to June on a list to December keep the
		later weekends as working days."""
		partial = self.holiday_list("_Test U6 Weekly Offs To June", 1, last="2031-06-28")
		full = self.holiday_list("_Test U2 Weekly Offs", 1)

		result = self.check(partial, full)

		self.assertEqual(result["status"], preflight.WARN)
		self.assertIn(partial, result["detail"])
		self.assertNotIn(full, result["detail"])
		self.assertIn("stop before the list ends", result["detail"])

	def test_lists_nobody_resolves_are_ignored(self):
		self.holiday_list("_Test U2 Holidays Only", 0)
		result = self.check(self.holiday_list("_Test U2 Weekly Offs", 1))
		self.assertEqual(result["status"], preflight.PASS)

	def test_a_resolver_that_throws_does_not_break_the_run(self):
		result = self.check(raises=True)
		self.assertEqual(result["status"], preflight.PASS)
		self.assertIn("no holiday list in use", result["detail"])
		self.assertIn("skipped", result["detail"])

	def test_the_check_is_registered(self):
		self.assertIn(preflight.check_holiday_list_weekly_offs, preflight.CHECKS)


class TestPreflightProfileChangeFields(IntegrationTestCase):
	"""Fix plan 2026-11-04-001 U4: the Bank & IDs allow-list against the
	Employee meta. `has_field` is patched so the verdict does not depend on
	which regional fields this site happens to carry."""

	def check(self, missing=()):
		with patch.object(type(frappe.get_meta("Employee")), "has_field", lambda _meta, field: field not in missing):
			return preflight.check_profile_change_fields()

	def test_it_passes_when_every_field_exists(self):
		self.assertEqual(self.check()["status"], preflight.PASS)

	def test_a_missing_regional_field_warns_naming_it(self):
		for field in ("ifsc_code", "pan_number"):
			result = self.check({field})
			self.assertEqual(result["status"], preflight.WARN, field)
			self.assertIn(field, result["detail"])
			self.assertIn("first-fill", result["detail"])

	def test_a_missing_standard_field_fails_naming_it(self):
		result = self.check({"bank_ac_no", "ifsc_code"})
		self.assertEqual(result["status"], preflight.FAIL)
		self.assertIn("bank_ac_no", result["detail"])


class TestPreflightPdfGenerator(IntegrationTestCase):
	"""P3-R2: a payslip download is only as available as the binary that
	renders it, and its absence looks like a server fault rather than a
	setup gap -- which is how it first surfaced, as a 500 in CI."""

	def setUp(self):
		frappe.set_user("Administrator")

	def test_it_passes_when_the_generator_is_on_the_path(self):
		"""Mocked, not read off this host: the CI job that runs the Python
		suite has no PDF generator (only the e2e job installs one), so
		asserting against the real PATH tests the runner, not the check."""
		from unittest.mock import patch

		from helixhr.preflight import PASS, check_pdf_generator

		with patch("shutil.which", return_value="/usr/local/bin/wkhtmltopdf"):
			result = check_pdf_generator()

		self.assertEqual(result["status"], PASS)
		self.assertIn("wkhtmltopdf", result["detail"])
		self.assertIn("/usr/local/bin/wkhtmltopdf", result["detail"])

	def test_it_fails_and_names_the_missing_binary(self):
		from unittest.mock import patch

		from helixhr.preflight import FAIL, check_pdf_generator

		with patch("shutil.which", return_value=None):
			result = check_pdf_generator()

		self.assertEqual(result["status"], FAIL)
		self.assertIn("wkhtmltopdf", result["detail"])
		self.assertIn("500", result["detail"])


class TestPreflightEmployeePhoto(IntegrationTestCase):
	"""Plan 2026-09-30-001 R6: the photo hooks are registered, and legacy
	public Desk photos are surfaced."""

	def setUp(self):
		frappe.set_user("Administrator")
		self.employee = make_test_employee_and_manager()[0]

	def test_the_photo_hooks_pass_when_registered(self):
		self.assertEqual(preflight.check_employee_photo_hooks()["status"], preflight.PASS)

	def test_a_missing_photo_hook_fails_and_names_it(self):
		from unittest.mock import patch

		hooks = {"Employee": {"on_update": ["helixhr.events.employee_on_update"]}}
		with patch.object(preflight.frappe, "get_hooks", return_value=hooks):
			result = preflight.check_employee_photo_hooks()

		self.assertEqual(result["status"], preflight.FAIL)
		self.assertIn("employee_before_save", result["detail"])

	def test_a_public_desk_photo_warns_and_names_the_employee(self):
		original = frappe.db.get_value("Employee", self.employee, "image")
		frappe.db.set_value("Employee", self.employee, "image", "/files/legacy.jpg")
		try:
			result = preflight.check_public_employee_photos()
		finally:
			frappe.db.set_value("Employee", self.employee, "image", original)

		self.assertEqual(result["status"], preflight.WARN)
		self.assertIn(self.employee, result["detail"])

	def test_a_private_photo_does_not_warn(self):
		original = frappe.db.get_value("Employee", self.employee, "image")
		frappe.db.set_value("Employee", self.employee, "image", "/private/files/x.jpg")
		try:
			result = preflight.check_public_employee_photos()
		finally:
			frappe.db.set_value("Employee", self.employee, "image", original)

		self.assertNotIn(self.employee, result["detail"])


class TestPreflightCelebrationReminders(IntegrationTestCase):
	"""P4-R18 / P4-KTD10: the double-send guard, after the fact.

	`events.hr_settings_validate` refuses the contradiction at the moment HR
	creates it; these are the routes that never reach `validate` -- a fixture
	import, a raw `db_set`, a restored site.
	"""

	# P8-U10/U11: the picker moved from two HR Settings Custom Fields to
	# one `HelixHR Celebration Reminder` row per event -- `_set` still
	# takes the old field names (every call site below is unchanged) and
	# routes them to whichever store now actually owns the value.
	FIELDS = (
		"helixhr_birthday_template",
		"helixhr_anniversary_template",
		"helixhr_holiday_template",
		"send_birthday_reminders",
		"send_work_anniversary_reminders",
		"send_holiday_reminders",
	)
	_FIELD_TO_EVENT = MappingProxyType(
		{
			"helixhr_birthday_template": "birthday",
			"helixhr_anniversary_template": "work_anniversary",
			"helixhr_holiday_template": "holiday",
		}
	)
	TEMPLATE = "_Test HelixHR Birthday"

	def setUp(self):
		frappe.set_user("Administrator")
		from helixhr.tests.test_reminders import _template
		from helixhr.tests.utils import ensure_test_company

		self.company = ensure_test_company()
		_template(self.TEMPLATE, "BDAYMARK {{ names }}")
		for event in ("birthday", "work_anniversary", "holiday"):
			# Per company since plan 2026-10-04-004 U1: the row this suite
			# drives is the test company's own.
			if not frappe.db.get_value(
				"HelixHR Celebration Reminder", {"event": event, "company": self.company}, "name"
			):
				frappe.get_doc(
					{
						"doctype": "HelixHR Celebration Reminder",
						"event": event,
						"company": self.company,
						"recipient_mode": "All employees",
						# A holiday row cannot exist without a cadence (U1).
						**({"frequency": "Weekly"} if event == "holiday" else {}),
					}
				).insert(ignore_permissions=True)
		self.original = {
			field: frappe.db.get_single_value("HR Settings", field)
			for field in (
				"send_birthday_reminders",
				"send_work_anniversary_reminders",
				"send_holiday_reminders",
			)
		}
		self.original_reminders = {
			event: frappe.db.get_value(
				"HelixHR Celebration Reminder",
				{"event": event, "company": self.company},
				["name", "is_enabled", "email_template"],
				as_dict=True,
			)
			for event in self._FIELD_TO_EVENT.values()
		}
		self._set(dict.fromkeys(self.FIELDS, None))

	def tearDown(self):
		self._set(self.original)
		for _event, snapshot in self.original_reminders.items():
			frappe.db.set_value(
				"HelixHR Celebration Reminder",
				snapshot.name,
				{"is_enabled": snapshot.is_enabled, "email_template": snapshot.email_template},
				update_modified=False,
			)
			frappe.clear_document_cache("HelixHR Celebration Reminder", snapshot.name)

	def _set(self, values):
		for field, value in values.items():
			if field in self._FIELD_TO_EVENT:
				event = self._FIELD_TO_EVENT[field]
				row = frappe.db.get_value(
					"HelixHR Celebration Reminder", {"event": event, "company": self.company}, "name"
				)
				frappe.db.set_value(
					"HelixHR Celebration Reminder",
					row,
					{"email_template": value, "is_enabled": 1 if value else 0},
					update_modified=False,
				)
				frappe.clear_document_cache("HelixHR Celebration Reminder", row)
			else:
				frappe.db.set_single_value("HR Settings", field, value)
		frappe.clear_document_cache("HR Settings", "HR Settings")

	def _check(self):
		from helixhr.preflight import check_celebration_reminders

		return check_celebration_reminders()

	def test_both_senders_on_for_one_event_fails_and_names_both_fields(self):
		from helixhr.preflight import FAIL

		self._set({"send_birthday_reminders": 1, "helixhr_birthday_template": self.TEMPLATE})
		result = self._check()

		self.assertEqual(result["status"], FAIL)
		self.assertIn("Birthday", result["detail"])
		self.assertIn("Birthdays", result["detail"])

	def test_a_picked_template_that_does_not_exist_fails(self):
		from helixhr.preflight import FAIL

		self._set({"helixhr_anniversary_template": "_Test Template That Went Away"})
		result = self._check()

		self.assertEqual(result["status"], FAIL)
		self.assertIn("_Test Template That Went Away", result["detail"])

	def test_neither_sender_on_warns_rather_than_failing(self):
		from helixhr.preflight import WARN

		result = self._check()

		self.assertEqual(result["status"], WARN)
		self.assertIn("nobody sends", result["detail"])

	def test_helixhr_only_passes_and_names_the_sender(self):
		from helixhr.preflight import PASS

		self._set(
			{
				"helixhr_birthday_template": self.TEMPLATE,
				"helixhr_anniversary_template": self.TEMPLATE,
				"helixhr_holiday_template": self.TEMPLATE,
			}
		)
		result = self._check()

		self.assertEqual(result["status"], PASS)
		self.assertIn(f"HelixHR sends '{self.TEMPLATE}'", result["detail"])

	def test_hrms_sending_on_its_own_fails_because_desk_cannot_untick_it(self):
		from helixhr.preflight import FAIL

		self._set({"send_work_anniversary_reminders": 1})
		result = self._check()

		self.assertEqual(result["status"], FAIL)
		self.assertIn("Work anniversary", result["detail"])
		self.assertIn("read-only in Desk", result["detail"])


class TestPreflightCrossCompanyMailboxes(IntegrationTestCase):
	"""Plan 2026-10-04-004 U6 / R6: the duplicate-mailbox check.

	The pair is the reported bug's shape: a real employee and a stale
	active duplicate in another company resolving to one address."""

	@classmethod
	def setUpClass(cls):
		from helixhr.tests.utils import ensure_test_company

		cls.company = ensure_test_company()

	def _employee(self, suffix, company, email):
		from helixhr.tests.utils import make_celebration_employee

		name = make_celebration_employee(
			f"PREFLIGHT-{suffix}",
			company,
			date_of_birth="1990-01-01",
			date_of_joining="2020-01-01",
			company_email=email,
		)
		self.addCleanup(frappe.db.set_value, "Employee", name, "status", "Left")
		return name

	def test_two_companies_sharing_an_address_warn_and_name_both(self):
		from helixhr.preflight import WARN, check_cross_company_mailboxes

		other_company = "_Test Reminders Co B"
		if not frappe.db.exists("Company", other_company):
			with suspend_chart_of_account_fixtures():
				frappe.get_doc(
					{
						"doctype": "Company",
						"company_name": other_company,
						"abbr": "TRCB",
						"default_currency": "USD",
						"country": "United States",
					}
				).insert(ignore_permissions=True)
			self.addCleanup(
				frappe.delete_doc, "Company", other_company, force=True, ignore_permissions=True
			)
		# Both without a User: the resolution order's first pick is then the
		# company_email, which is the address the two share.
		first = self._employee("DUP1", self.company, "shared-preflight@helixhr.test")
		second = self._employee("DUP2", other_company, "shared-preflight@helixhr.test")

		result = check_cross_company_mailboxes()

		self.assertEqual(result["status"], WARN)
		self.assertIn("shared-preflight@helixhr.test", result["detail"])
		self.assertIn(first, result["detail"])
		self.assertIn(second, result["detail"])

	def test_an_address_shared_within_one_company_passes(self):
		"""A shared mailbox inside one company is a normal arrangement."""
		from helixhr.preflight import PASS, check_cross_company_mailboxes

		self._employee("SAMECO1", self.company, "one-company@helixhr.test")
		self._employee("SAMECO2", self.company, "one-company@helixhr.test")

		result = check_cross_company_mailboxes()

		self.assertEqual(result["status"], PASS)
		self.assertNotIn("one-company@helixhr.test", result["detail"])

	def test_one_of_the_pair_set_to_left_passes(self):
		from helixhr.preflight import PASS, WARN, check_cross_company_mailboxes

		other_company = "_Test Reminders Co B"
		if not frappe.db.exists("Company", other_company):
			with suspend_chart_of_account_fixtures():
				frappe.get_doc(
					{
						"doctype": "Company",
						"company_name": other_company,
						"abbr": "TRCB",
						"default_currency": "USD",
						"country": "United States",
					}
				).insert(ignore_permissions=True)
			self.addCleanup(
				frappe.delete_doc, "Company", other_company, force=True, ignore_permissions=True
			)
		first = self._employee("LEFT1", self.company, "left-pair@helixhr.test")
		stale = self._employee("LEFT2", other_company, "left-pair@helixhr.test")

		result = check_cross_company_mailboxes()
		self.assertEqual(result["status"], WARN)

		frappe.db.set_value("Employee", stale, "status", "Left")
		frappe.clear_document_cache("Employee", stale)
		result = check_cross_company_mailboxes()

		self.assertEqual(result["status"], PASS)
		self.assertNotIn("left-pair@helixhr.test", result["detail"])
		self.assertTrue(first)


class TestPreflightMailAndHRQueue(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")

	def test_a_site_with_a_default_outgoing_account_passes(self):
		from helixhr.preflight import PASS, check_outgoing_email
		from helixhr.tests.utils import ensure_test_email_account

		account = ensure_test_email_account()
		result = check_outgoing_email()

		self.assertEqual(result["status"], PASS)
		self.assertIn(account, result["detail"])

	def test_a_site_with_no_default_outgoing_account_fails(self):
		"""FAIL, not WARN: since plan 2026-10-02-001 U9 a send failure is
		logged rather than refusing the save, so with no account every
		portal email silently goes nowhere. The detail says so."""
		from unittest.mock import patch

		from helixhr.preflight import FAIL, check_outgoing_email

		with patch("frappe.db.get_value", return_value=None):
			result = check_outgoing_email()

		self.assertEqual(result["status"], FAIL)
		self.assertIn("Email Account", result["detail"])
		self.assertIn("no portal email is sent", result["detail"])

	def test_an_hr_manager_scoped_to_their_own_employee_is_named(self):
		"""P4-R11 carry-forward: a User Permission on Employee beats HR
		Manager's own read permission on the three approval doctypes, so the
		HR queue is silently empty -- `get_transitions` throws on every row
		that is not theirs. Reported, not judged."""
		from helixhr.preflight import PASS, WARN, check_hr_manager_self_scope
		from helixhr.tests.utils import make_test_hr_manager_employee

		employee, user = make_test_hr_manager_employee()
		self.assertEqual(check_hr_manager_self_scope()["status"], PASS)

		permission = frappe.get_doc(
			{"doctype": "User Permission", "user": user, "allow": "Employee", "for_value": employee}
		).insert(ignore_permissions=True)
		self.addCleanup(frappe.delete_doc, "User Permission", permission.name, force=True)

		result = check_hr_manager_self_scope()

		self.assertEqual(result["status"], WARN)
		self.assertIn(user, result["detail"])


class TestReportAccessHrLockout(IntegrationTestCase):
	"""(review fix) the access matrix has no second door for HR Manager: the
	permission delta removes the DocPerm, and preflight catches a re-grant."""

	def setUp(self):
		frappe.set_user("Administrator")

	def test_passes_after_the_permission_delta(self):
		self.assertEqual(preflight.check_report_access_hr_lockout()["status"], preflight.PASS)

	def test_a_regranted_write_fails(self):
		source = (
			"Custom DocPerm"
			if frappe.db.exists("Custom DocPerm", {"parent": "HelixHR Report Access"})
			else "DocPerm"
		)
		real_get_all = preflight.frappe.get_all

		def leaking_get_all(doctype, *args, **kwargs):
			if doctype == source:
				return [frappe._dict(write=1, create=0, delete=0)]
			return real_get_all(doctype, *args, **kwargs)

		with patch.object(preflight.frappe, "get_all", side_effect=leaking_get_all):
			result = preflight.check_report_access_hr_lockout()
		self.assertEqual(result["status"], preflight.FAIL)
		self.assertIn("apply_permission_deltas", result["detail"])


class TestCombinedExportTable(IntegrationTestCase):
	"""Plan 2026-10-15-001 U7, kept when the grant check it lived in retired."""

	def test_present_passes(self):
		self.assertEqual(preflight.check_combined_export_table()["status"], preflight.PASS)

	def test_a_missing_export_company_table_fails(self):
		real_exists = preflight.frappe.db.exists

		def missing(doctype, name=None, *args, **kwargs):
			if doctype == "DocType" and name == "HelixHR Report Export Company":
				return None
			return real_exists(doctype, name, *args, **kwargs)

		with patch.object(preflight.frappe.db, "exists", side_effect=missing):
			result = preflight.check_combined_export_table()
		self.assertEqual(result["status"], preflight.FAIL)
		self.assertIn("HelixHR Report Export Company", result["detail"])


U10_HOLDER = "u10-holder@helixhr.test"
U10_OTHER = "u10-other@helixhr.test"


def _bare_user(email):
	"""An enabled login with no Employee record: R4 lets its rows apply."""
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{"doctype": "User", "email": email, "first_name": email.split("@")[0], "send_welcome_email": 0}
		).insert(ignore_permissions=True)
	frappe.db.set_value("User", email, "enabled", 1)
	return email


class TestAccessPreflight(IntegrationTestCase):
	"""Plan 2026-10-19-001 U10: each access check fires on seeded data and is
	quiet without it. Every test starts from a site with no assignment rows
	and no managed Frappe role, inside a savepoint it rolls back, so the
	site's own (and other suites') rows never decide an answer."""

	def setUp(self):
		from helixhr.utils import ASSIGNABLE_ROLES, clear_role_scope_cache

		frappe.set_user("Administrator")
		frappe.db.savepoint("u10_preflight")
		# Cleanups run last-in first-out: roll back, then drop every cache
		# that saw the emptied tables (role lists live in Redis).
		self.addCleanup(frappe.clear_cache)
		self.addCleanup(clear_role_scope_cache)
		self.addCleanup(frappe.db.rollback, save_point="u10_preflight")
		frappe.db.delete("HelixHR Access Assignment")
		frappe.db.delete("Has Role", {"parenttype": "User", "role": ["in", list(ASSIGNABLE_ROLES)]})
		clear_role_scope_cache()
		frappe.clear_cache()
		self.holder = _bare_user(U10_HOLDER)
		self.other = _bare_user(U10_OTHER)

	def _assign(self, user, role, orgs, **kwargs):
		from helixhr.tests.utils import make_assignment

		make_assignment(user, role, orgs, **kwargs)
		frappe.clear_cache(user=user)

	# --- Manage access holders ------------------------------------------------

	def test_a_fresh_site_with_no_assignments_warns(self):
		result = preflight.check_manage_access_holders()
		self.assertEqual(result["status"], preflight.WARN)
		self.assertIn("Nobody can manage access yet", result["detail"])

	def test_assignments_without_a_manage_access_holder_fail(self):
		self._assign(self.other, "HelixHR Org Viewer", [ensure_test_company()])
		self.assertEqual(preflight.check_manage_access_holders()["status"], preflight.FAIL)

	def test_an_enabled_holder_passes(self):
		self._assign(self.holder, "HelixHR Access Admin", "all")
		result = preflight.check_manage_access_holders()
		self.assertEqual(result["status"], preflight.PASS)
		self.assertIn(self.holder, result["detail"])

	def test_a_holder_who_fails_the_person_gate_does_not_count(self):
		from helixhr.utils import clear_role_scope_cache

		self._assign(self.holder, "HelixHR Access Admin", "all")
		frappe.db.set_value("User", self.holder, "enabled", 0)
		clear_role_scope_cache()
		self.assertEqual(preflight.check_manage_access_holders()["status"], preflight.FAIL)

		frappe.db.set_value("User", self.holder, "enabled", 1)
		employee = make_test_user(self.holder, ensure_test_company())
		frappe.db.set_value("Employee", employee, {"status": "Left", "relieving_date": today()})
		clear_role_scope_cache()
		self.assertEqual(preflight.check_manage_access_holders()["status"], preflight.FAIL)

	# --- Access assignment permissions ----------------------------------------

	def test_the_shipped_doctypes_are_read_only(self):
		result = preflight.check_access_doctype_permissions()
		self.assertEqual(result["status"], preflight.PASS, result["detail"])

	def test_a_write_docperm_fails(self):
		frappe.get_doc(
			{
				"doctype": "Custom DocPerm",
				"parent": "HelixHR Access Change",
				"role": "System Manager",
				"permlevel": 0,
				"read": 1,
				"write": 1,
			}
		).insert(ignore_permissions=True)
		result = preflight.check_access_doctype_permissions()
		self.assertEqual(result["status"], preflight.FAIL)
		self.assertIn("System Manager holds write on HelixHR Access Change (Custom DocPerm)", result["detail"])

	# --- Access drift -----------------------------------------------------------

	def test_rows_and_roles_in_step_pass(self):
		self._assign(self.holder, "HR Manager", [ensure_test_company()])
		# A portal-only row reaches without its Frappe role (migrated grants).
		self._assign(self.other, "HelixHR Org Viewer", [ensure_test_company()], add_role=False)
		result = preflight.check_access_drift()
		self.assertEqual(result["status"], preflight.PASS, result["detail"])

	def test_a_role_set_outside_helixhr_warns(self):
		frappe.get_doc("User", self.holder).add_roles("HR User")
		result = preflight.check_access_drift()
		self.assertEqual(result["status"], preflight.WARN)
		self.assertIn(f"set outside HelixHR: {self.holder} (HR User)", result["detail"])

	def test_a_role_missing_in_frappe_warns(self):
		self._assign(self.holder, "IT Team", "all", add_role=False)
		result = preflight.check_access_drift()
		self.assertEqual(result["status"], preflight.WARN)
		self.assertIn(f"missing in Frappe: {self.holder} (IT Team)", result["detail"])

	def test_system_managers_never_drift(self):
		user = frappe.get_doc("User", self.holder)
		user.add_roles("System Manager", "HR Manager")
		self.assertEqual(preflight.check_access_drift()["status"], preflight.PASS)

	# --- Access on inactive people ----------------------------------------------

	def test_rows_on_active_people_pass(self):
		self._assign(self.holder, "HR Manager", "all")
		self.assertEqual(preflight.check_access_inactive_holders()["status"], preflight.PASS)

	def test_rows_on_a_disabled_login_or_a_left_person_warn(self):
		company = ensure_test_company()
		self._assign(self.holder, "HR Manager", "all")
		self._assign(self.other, "HelixHR Org Viewer", [company])
		frappe.db.set_value("User", self.holder, "enabled", 0)
		employee = make_test_user(self.other, company)
		frappe.db.set_value("Employee", employee, {"status": "Left", "relieving_date": today()})
		result = preflight.check_access_inactive_holders()
		self.assertEqual(result["status"], preflight.WARN)
		self.assertIn(f"{self.holder} (login disabled)", result["detail"])
		self.assertIn(f"{self.other} (employee record not Active)", result["detail"])

	# --- Org access coverage ----------------------------------------------------

	def _coverage(self, company):
		real_get_all = frappe.get_all

		def one_company(doctype, *args, **kwargs):
			if doctype == "Company":
				return [company]
			return real_get_all(doctype, *args, **kwargs)

		with patch.object(preflight.frappe, "get_all", side_effect=one_company):
			return preflight.check_org_access_coverage()

	def test_an_org_with_nobody_warns_and_all_orgs_rows_cover_it(self):
		company = ensure_test_company()
		result = self._coverage(company)
		self.assertEqual(result["status"], preflight.WARN)
		self.assertIn(f"{company} (no HR Manager or IT Admin)", result["detail"])

		self._assign(self.holder, "HR Manager", [company])
		self.assertIn(f"{company} (no IT Admin)", self._coverage(company)["detail"])

		self._assign(self.other, "IT Team", "all")
		self.assertEqual(self._coverage(company)["status"], preflight.PASS)

	def test_a_row_without_its_frappe_role_does_not_cover(self):
		company = ensure_test_company()
		self._assign(self.holder, "HR Manager", "all", add_role=False)
		self._assign(self.other, "IT Team", "all")
		self.assertIn(f"{company} (no HR Manager)", self._coverage(company)["detail"])


class TestAccessLifecycle(IntegrationTestCase):
	"""Plan 2026-10-19-001 U10 / KTD2: assignments name their orgs, so an
	Employee's company move or transfer changes no row and switches nothing
	off -- the move shows as "Own org not covered" instead."""

	def setUp(self):
		from helixhr.tests.utils import ensure_baseline_company

		frappe.set_user("Administrator")
		self.company = ensure_test_company()
		self.other = ensure_baseline_company()

	def _rows(self, user):
		return frappe.get_all(
			"HelixHR Access Assignment",
			filters={"user": user},
			fields=["name", "role", "all_orgs", "company", "allow_export", "modified"],
			order_by="name asc",
		)

	def test_a_company_move_leaves_rows_and_shows_own_org_not_covered(self):
		from helixhr.api import get_elevated_access
		from helixhr.tests.utils import make_assignment

		user = "u10-mover@helixhr.test"
		employee = make_test_user(user, self.company)
		make_assignment(user, "HelixHR Delivery Manager", [self.company])
		before = self._rows(user)

		doc = frappe.get_doc("Employee", employee)
		doc.company = self.other
		doc.save(ignore_permissions=True)

		self.assertEqual(self._rows(user), before)
		person = next(row for row in get_elevated_access()["people"] if row["user"] == user)
		self.assertEqual(person["own_company"], self.other)
		self.assertIn("own_org_not_covered", {warning["key"] for warning in person["warnings"]})

	def test_an_employee_transfer_for_a_former_grant_holder_raises_nothing(self):
		from helixhr.tests.utils import make_test_company_grant
		from helixhr.utils import clear_role_scope_cache, read_companies, resolve_read_scope

		user = "u10-transfer@helixhr.test"
		employee = make_test_user(user, self.company)
		make_test_company_grant(user, [self.other])
		before = self._rows(user)
		designation = frappe.db.get_value("Designation", {}, "name") or (
			frappe.get_doc({"doctype": "Designation", "designation_name": "_Test U10 Designation"})
			.insert(ignore_permissions=True)
			.name
		)

		transfer = frappe.get_doc(
			{
				"doctype": "Employee Transfer",
				"employee": employee,
				"transfer_date": today(),
				"company": self.company,
				"new_company": self.other,
				"create_new_employee_id": 1,
				"transfer_details": [
					{
						"property": "Designation",
						"fieldname": "designation",
						"current": frappe.db.get_value("Employee", employee, "designation"),
						"new": designation,
					}
				],
			}
		).insert(ignore_permissions=True)
		transfer.flags.ignore_permissions = True
		transfer.submit()

		moved_to = transfer.new_employee_id
		self.assertEqual(frappe.db.get_value("Employee", moved_to, ["user_id", "company"]), (user, self.other))
		self.assertEqual(self._rows(user), before)
		# The legacy grant is history now: nothing switches it off.
		self.assertEqual(frappe.db.get_value("HelixHR Company Access", user, "enabled"), 1)
		clear_role_scope_cache()
		self.assertIn(self.other, read_companies(resolve_read_scope(user)))

	def test_a_status_change_refreshes_the_gate_in_the_same_request(self):
		from helixhr.tests.utils import make_assignment
		from helixhr.utils import role_scope

		user = "u10-leaver@helixhr.test"
		employee = make_test_user(user, self.company)
		make_assignment(user, "HR Manager", [self.company])
		self.assertEqual(role_scope(user, "HR Manager")["kind"], "company")

		doc = frappe.get_doc("Employee", employee)
		doc.status = "Left"
		doc.relieving_date = today()
		doc.save(ignore_permissions=True)
		# No manual cache clear: the Employee hook drops the cached gate.
		self.assertEqual(role_scope(user, "HR Manager")["kind"], "none")

	def test_leaving_or_a_login_change_expires_exports_and_a_company_move_does_not(self):
		"""R4: an Employee save that shuts the old login's gate expires the
		Ready exports it could no longer request; a company move changes no
		assignment, so it expires nothing."""
		user = "u10-expiry@helixhr.test"
		new_login = "u10-expiry-new@helixhr.test"
		employee = make_test_user(user, self.company)
		frappe.db.set_value("Employee", {"user_id": new_login}, "user_id", None)
		if not frappe.db.exists("User", new_login):
			frappe.get_doc(
				{"doctype": "User", "email": new_login, "first_name": "New", "send_welcome_email": 0}
			).insert(ignore_permissions=True)
		target = "helixhr.helixhr.doctype.helixhr_report_export.helixhr_report_export.expire_unreachable_exports"

		with patch(target) as expire:
			doc = frappe.get_doc("Employee", employee)
			doc.company = self.other
			doc.save(ignore_permissions=True)
		expire.assert_not_called()

		with patch(target) as expire:
			doc = frappe.get_doc("Employee", employee)
			doc.user_id = new_login
			doc.save(ignore_permissions=True)
		expire.assert_called_once_with(user)

		with patch(target) as expire:
			doc = frappe.get_doc("Employee", employee)
			doc.status = "Left"
			doc.relieving_date = today()
			doc.save(ignore_permissions=True)
		# Once from the Employee hook; again if leaving also disables the login.
		self.assertTrue(expire.called)
		self.assertEqual({call.args for call in expire.call_args_list}, {(new_login,)})

	def test_re_enabling_a_login_expires_nothing(self):
		user = "u10-reenabled@helixhr.test"
		make_test_user(user, self.company)
		frappe.db.set_value("User", user, "enabled", 0)
		with patch(
			"helixhr.helixhr.doctype.helixhr_report_export.helixhr_report_export.expire_unreachable_exports"
		) as expire:
			doc = frappe.get_doc("User", user)
			doc.enabled = 1
			doc.save(ignore_permissions=True)
		expire.assert_not_called()

	def test_disabling_a_login_expires_its_exports(self):
		from helixhr.tests.utils import make_assignment

		user = "u10-disabled@helixhr.test"
		make_test_user(user, self.company)
		make_assignment(user, "HR Manager", [self.company])
		with patch(
			"helixhr.helixhr.doctype.helixhr_report_export.helixhr_report_export.expire_unreachable_exports"
		) as expire:
			doc = frappe.get_doc("User", user)
			doc.enabled = 0
			doc.save(ignore_permissions=True)
		expire.assert_called_once_with(user)
