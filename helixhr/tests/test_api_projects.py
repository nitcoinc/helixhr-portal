"""P7-U1 / P7-U2: the HelixHR Delivery Manager role, its Project/Task permission
hooks, and the project scope helper they both call.

This file grows through the rest of the plan (creating projects and tasks,
reading them, the billable-hours report) -- it is organised by unit so a
later addition finds its section rather than being appended at the bottom.
"""

import frappe
from frappe.tests import IntegrationTestCase

from helixhr.tests.utils import (
	TEST_COMPANY,
	ensure_baseline_company,
	ensure_hr_manager_user,
	ensure_test_company,
	ensure_test_email_account,
	make_assignment,
	make_test_delivery_manager,
	make_test_employee_and_manager,
	make_test_hr_manager_employee,
	make_test_project,
	make_test_user,
)
from helixhr.utils import RATE_LIMIT_POLICY, project_scope_filters, reset_rate_limit, resolve_project_scope

# --- U2: resolve_project_scope -----------------------------------------------


class TestResolveProjectScope(IntegrationTestCase):
	"""The scope table, as tests, per the plan's Execution note for U2 --
	written before `project_permissions.py`'s hooks so the hooks have a
	settled rule to call rather than one derived alongside them."""

	def setUp(self):
		frappe.set_user("Administrator")

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_system_manager_is_unscoped(self):
		self.assertEqual(resolve_project_scope("Administrator")["kind"], "unscoped")

	def test_an_active_hr_manager_resolves_to_their_own_company(self):
		_, hr_user = make_test_hr_manager_employee()
		scope = resolve_project_scope(hr_user)
		self.assertEqual(scope, {"kind": "company", "company": TEST_COMPANY})

	def test_an_hr_manager_whose_employee_is_left_resolves_to_none(self):
		company = ensure_test_company()
		user = "left-hr-manager-projects@helixhr.test"
		make_test_user(user, company, create_user_permission=0, status="Left", relieving_date="2026-01-31")
		make_assignment(user, "HR Manager", [company])
		self.assertEqual(resolve_project_scope(user), {"kind": "none"})

	def test_an_hr_role_holder_with_no_employee_record_resolves_unscoped(self):
		user = ensure_hr_manager_user()
		self.assertEqual(resolve_project_scope(user), {"kind": "unscoped", "company": None})

	def test_a_delivery_manager_resolves_to_every_project_their_org_owns(self):
		"""Plan 2026-10-19-001 U4: membership no longer decides it."""
		company = ensure_test_company()
		other_company = ensure_baseline_company()
		_, dm_user = make_test_delivery_manager()
		member_project = make_test_project(company, "_Test DM Member Project", members=[dm_user])
		other_project = make_test_project(company, "_Test DM Other Project")
		foreign_project = make_test_project(other_company, "_Test DM Foreign Project", members=[dm_user])

		scope = resolve_project_scope(dm_user)
		self.assertEqual(scope, {"kind": "company", "company": company})

		names = set(frappe.get_all("Project", filters=project_scope_filters(scope), pluck="name"))
		self.assertTrue({member_project, other_project} <= names)
		self.assertNotIn(foreign_project, names)

	def test_a_delivery_manager_with_zero_memberships_still_reaches_their_org(self):
		company = ensure_test_company()
		_, dm_user = make_test_delivery_manager()
		# `IntegrationTestCase` rolls back once per class, not per method, so
		# an earlier test method in this same class may have already made
		# this identity a member of something -- clear it so this test's
		# "zero memberships" premise holds regardless of run order.
		for row_name in frappe.get_all("Project User", filters={"user": dm_user}, pluck="name"):
			frappe.delete_doc("Project User", row_name, ignore_permissions=True, force=True)
		project = make_test_project(company, "_Test DM Zero Membership Project")

		scope = resolve_project_scope(dm_user)
		self.assertEqual(project_scope_filters(scope), {"company": company})
		self.assertIn(project, frappe.get_all("Project", filters=project_scope_filters(scope), pluck="name"))

	def test_an_all_orgs_delivery_manager_is_unscoped(self):
		_, dm_user = make_test_delivery_manager()
		make_assignment(dm_user, "HelixHR Delivery Manager", "all")
		self.assertEqual(resolve_project_scope(dm_user), {"kind": "unscoped", "company": None})

	def test_a_plain_employee_resolves_to_none(self):
		_, employee_user, _, _ = make_test_employee_and_manager()
		self.assertEqual(resolve_project_scope(employee_user), {"kind": "none"})

	def test_a_delivery_manager_whose_employee_is_not_active_resolves_to_none(self):
		ensure_test_company()
		_, dm_user = make_test_delivery_manager()
		employee = frappe.get_doc("Employee", {"user_id": dm_user})
		employee.status = "Left"
		employee.relieving_date = "2026-01-31"
		employee.save(ignore_permissions=True)
		try:
			self.assertEqual(resolve_project_scope(dm_user), {"kind": "none"})
		finally:
			employee.reload()
			employee.status = "Active"
			employee.relieving_date = None
			employee.save(ignore_permissions=True)


# --- U1: the REST-route acceptance criterion ---------------------------------


class TestDeliveryManagerRestRouteScope(IntegrationTestCase):
	"""KTD8 / the plan's own words: "the REST-route tests are the unit's
	real acceptance criterion -- the portal methods are not." Every case
	here goes through `frappe.client`, the generic route Frappe itself
	exposes as `/api/resource/...`, never through a HelixHR whitelisted
	method.

	Revised after code review: U1 originally paired a plain read/write/
	create DocPerm with these hooks so REST access would be *scoped* to
	member projects rather than open to every project. That pairing had no
	field-level notion of scope, and neither Project's nor Task's
	costing-tab fields carry any permlevel restriction in stock ERPNext, so
	a Delivery Manager reading even their own member project through this
	route got the whole document -- costing tab included -- bypassing
	`get_project`'s field allow-list entirely (R8, KTD9). The role now
	holds no DocPerm on either doctype at all, so this route is refused
	outright rather than scoped; the class name and its position as U1's
	acceptance criterion stay, since the criterion itself -- "does the
	generic REST route leak something HelixHR's own methods would refuse"
	-- is unchanged, only the answer is now "nothing, ever" rather than
	"only member projects"."""

	def setUp(self):
		frappe.set_user("Administrator")
		self.company = ensure_test_company()
		_, self.dm_user = make_test_delivery_manager()
		self.member_project = make_test_project(
			self.company, "_Test REST Member Project", members=[self.dm_user]
		)
		self.other_project = make_test_project(self.company, "_Test REST Other Project")
		self.member_task = self._make_task(self.member_project, "_Test REST Member Task")
		self.other_task = self._make_task(self.other_project, "_Test REST Other Task")

	def tearDown(self):
		frappe.set_user("Administrator")

	def _make_task(self, project, subject):
		existing = frappe.db.get_value("Task", {"project": project, "subject": subject})
		if existing:
			return existing
		return frappe.get_doc(
			{"doctype": "Task", "project": project, "subject": subject}
		).insert(ignore_permissions=True).name

	def test_listing_projects_is_refused_outright_not_silently_filtered(self):
		"""Stale before this fix: asserted an empty list, the *scoped*
		behaviour U1 abandoned per this class's own docstring above ("the
		role now holds no DocPerm... refused outright rather than
		scoped"). A long-lived dev bench passed it anyway on a leftover
		Custom DocPerm row from before that revision -- `apply_permission_deltas`
		only ever adds or edits rows, never deletes one it has stopped
		naming, so the stale row silently kept the pre-revision behaviour
		alive there. A genuinely fresh site, with no such row, throws
		`PermissionError` instead -- what the class docstring actually
		documents, and what the fresh-site gate exists to catch."""
		from frappe.client import get_list

		frappe.set_user(self.dm_user)
		with self.assertRaises(frappe.PermissionError):
			get_list("Project", filters={})

	def test_reading_any_project_is_refused_member_or_not(self):
		from frappe.client import get

		frappe.set_user(self.dm_user)
		with self.assertRaises(frappe.PermissionError):
			get("Project", self.member_project)
		with self.assertRaises(frappe.PermissionError):
			get("Project", self.other_project)

	def test_task_listing_and_reading_is_refused_member_or_not(self):
		from frappe.client import get, get_list

		frappe.set_user(self.dm_user)
		# With zero standing permission at all on Task, `get_list` refuses
		# outright rather than degrading to an empty result (unlike
		# Project's list route) -- both mean the same thing here: no
		# accessible task, member or not.
		with self.assertRaises(frappe.PermissionError):
			get_list("Task", filters={})

		with self.assertRaises(frappe.PermissionError):
			get("Task", self.member_task)
		with self.assertRaises(frappe.PermissionError):
			get("Task", self.other_task)

	def test_writing_to_any_project_or_task_is_refused_member_or_not(self):
		from frappe.client import set_value

		frappe.set_user(self.dm_user)
		with self.assertRaises(frappe.PermissionError):
			set_value("Project", self.member_project, "status", "On hold")
		with self.assertRaises(frappe.PermissionError):
			set_value("Project", self.other_project, "status", "On hold")
		with self.assertRaises(frappe.PermissionError):
			set_value("Task", self.member_task, "status", "Cancelled")
		with self.assertRaises(frappe.PermissionError):
			set_value("Task", self.other_task, "status", "Cancelled")

	def test_a_delivery_manager_calling_the_report_endpoint_for_timesheet_billing_summary_is_refused(self):
		from frappe.desk.query_report import run

		frappe.set_user(self.dm_user)
		with self.assertRaises(frappe.PermissionError):
			run("Timesheet Billing Summary")

	def test_an_all_orgs_delivery_manager_is_refused_too(self):
		"""Plan 2026-10-19-001 KTD10: the hooks never read Delivery Manager
		rows, so All orgs opens nothing here either."""
		from frappe.client import get, get_list

		make_assignment(self.dm_user, "HelixHR Delivery Manager", "all")
		frappe.set_user(self.dm_user)
		for doctype, name in (("Project", self.other_project), ("Task", self.other_task)):
			with self.assertRaises(frappe.PermissionError):
				get(doctype, name)
			with self.assertRaises(frappe.PermissionError):
				get_list(doctype, filters={})

	def test_a_delivery_manager_is_a_website_user_and_cannot_open_desk(self):
		from helixhr.api import _can_open_desk

		self.assertEqual(frappe.db.get_value("User", self.dm_user, "user_type"), "Website User")
		self.assertFalse(_can_open_desk(self.dm_user))


# --- U3: search_projects / get_project ---------------------------------------


class TestSearchAndGetProject(IntegrationTestCase):
	"""P7-U3. `search_projects` and `get_project`, the read half of R1-R4 --
	scoped by `resolve_project_scope` exactly like the REST routes above, but
	reached through HelixHR's own whitelisted methods rather than the
	generic `frappe.client` routes."""

	def setUp(self):
		frappe.set_user("Administrator")
		self.company = ensure_test_company()
		self.other_company = ensure_baseline_company()
		_, self.dm_user = make_test_delivery_manager()
		_, self.hr_user = make_test_hr_manager_employee()
		_, self.employee_user, _, _ = make_test_employee_and_manager()

		self.member_project = make_test_project(
			self.company, "_Test U3 Member Project", members=[self.dm_user]
		)
		self.other_project = make_test_project(self.company, "_Test U3 Other Project")
		self.other_company_project = make_test_project(self.other_company, "_Test U3 Other Company Project")
		self.empty_project = make_test_project(self.company, "_Test U3 Empty Project")

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_a_delivery_manager_lists_every_project_in_their_org(self):
		from helixhr.api import search_projects

		frappe.set_user(self.dm_user)
		projects = {row["name"]: row for row in search_projects()["projects"]}
		self.assertTrue({self.member_project, self.other_project, self.empty_project} <= set(projects))
		self.assertNotIn(self.other_company_project, projects)
		self.assertTrue(projects[self.other_project]["can_edit"])

	def test_an_hr_manager_lists_projects_in_their_own_company_only(self):
		from helixhr.api import search_projects

		frappe.set_user(self.hr_user)
		names = {row["name"] for row in search_projects()["projects"]}
		self.assertIn(self.member_project, names)
		self.assertIn(self.other_project, names)
		self.assertIn(self.empty_project, names)
		self.assertNotIn(self.other_company_project, names)

	def test_a_plain_employee_is_refused_by_both_methods(self):
		from helixhr.api import get_project, search_projects

		frappe.set_user(self.employee_user)
		with self.assertRaises(frappe.PermissionError):
			search_projects()
		with self.assertRaises(frappe.PermissionError):
			get_project(self.member_project)

	def test_opening_a_project_outside_scope_matches_the_missing_project_error(self):
		from helixhr.api import get_project

		frappe.set_user(self.dm_user)
		with self.assertRaises(frappe.PermissionError) as outside_scope:
			get_project(self.other_company_project)
		with self.assertRaises(frappe.PermissionError) as missing:
			get_project("_Test U3 Project That Does Not Exist")
		self.assertEqual(str(outside_scope.exception), str(missing.exception))

	def test_the_refusal_names_no_project_no_customer_no_person(self):
		from helixhr.api import get_project

		frappe.set_user(self.dm_user)
		with self.assertRaises(frappe.PermissionError) as caught:
			get_project(self.other_company_project)
		message = str(caught.exception)
		for leak in (
			self.other_company_project,
			"_Test U3 Other Company Project",
			self.other_company,
			self.dm_user,
		):
			self.assertNotIn(leak, message)

	def test_get_project_returns_members_as_employee_names_never_logins(self):
		from helixhr.api import get_project

		frappe.set_user(self.dm_user)
		result = get_project(self.member_project)
		dm_employee_name = frappe.db.get_value("Employee", {"user_id": self.dm_user}, "employee_name")
		names = [member["employee_name"] for member in result["members"]]
		self.assertEqual(names, [dm_employee_name])
		for member in result["members"]:
			self.assertNotEqual(member["employee_name"], self.dm_user)

	def test_get_project_excludes_every_costing_and_link_field(self):
		from helixhr.api import get_project

		frappe.set_user(self.dm_user)
		result = get_project(self.member_project)
		expected_keys = {
			"name",
			"project_name",
			"status",
			"billable",
			# P8-U2: the create form's own two extra fields.
			"priority",
			"project_type",
			"expected_start_date",
			"expected_end_date",
			"tasks",
			"members",
			# Plan 2026-10-14-001 KTD4: whether the caller may change it.
			"can_edit",
			# Plan 2026-10-31-001 U4/U5: the flag, and the bulk-add picker's
			# departments (empty for a caller who cannot edit).
			"open_to_all",
			"departments",
			# Plan 2026-11-01-001 U2: the company and the open-company lists.
			"company",
			"open_companies",
			"open_company_choices",
			"stored_open_companies",
			"fixed_open_companies",
		}
		self.assertEqual(set(result.keys()), expected_keys)
		for forbidden in (
			"estimated_costing",
			"total_costing_amount",
			"total_billable_amount",
			"total_billed_amount",
			"total_sales_amount",
			"gross_margin",
			"customer",
			"sales_order",
		):
			self.assertNotIn(forbidden, result)

	def test_a_new_project_field_does_not_appear_in_the_response(self):
		from helixhr.api import get_project

		fieldname = "custom_helixhr_u3_leak_probe"
		custom_field = frappe.get_doc(
			{
				"doctype": "Custom Field",
				"dt": "Project",
				"fieldname": fieldname,
				"label": "HelixHR U3 Leak Probe",
				"fieldtype": "Data",
			}
		).insert(ignore_permissions=True)
		frappe.db.set_value("Project", self.member_project, fieldname, "leaked-value")
		try:
			frappe.set_user(self.dm_user)
			result = get_project(self.member_project)
			self.assertNotIn(fieldname, result)
			self.assertNotIn("leaked-value", result.values())
		finally:
			frappe.set_user("Administrator")
			# Custom Field insert is a DDL (ALTER TABLE ADD COLUMN), which
			# MariaDB commits implicitly regardless of the surrounding
			# transaction -- IntegrationTestCase's own class-level rollback
			# does not undo it, so without this cleanup the field survives
			# every future test run on this site. Deleting the Custom Field
			# *document* is an ordinary DELETE, not DDL, so it IS undone by
			# that same rollback unless committed explicitly here -- this
			# was tried without the commit first and reproduced the leak on
			# the very next run. The explicit commit is safe: every other
			# row this class's setUp created (company, delivery manager,
			# project) is from idempotent `ensure_*`/`make_test_*`
			# fixtures, safe to persist the same way this whole suite
			# already tolerates on a long-lived site.
			frappe.delete_doc("Custom Field", custom_field.name, ignore_permissions=True, force=True)
			frappe.db.commit()
			frappe.delete_doc("Custom Field", custom_field.name, ignore_permissions=True, force=True)

	def test_get_project_with_no_tasks_and_no_members_returns_empty_collections(self):
		from helixhr.api import get_project

		frappe.set_user(self.hr_user)
		result = get_project(self.empty_project)
		self.assertEqual(result["tasks"], [])
		self.assertEqual(result["members"], [])

	def test_a_member_with_no_linked_employee_is_still_reported(self):
		from helixhr.api import get_project
		from helixhr.tests.utils import make_test_user_without_employee

		orphan_user = make_test_user_without_employee()
		project = make_test_project(self.company, "_Test U3 Orphan Member Project", members=[orphan_user])

		frappe.set_user(self.hr_user)
		result = get_project(project)
		self.assertEqual(len(result["members"]), 1)
		member = result["members"][0]
		self.assertIsNone(member["employee"])
		self.assertNotEqual(member["employee_name"], orphan_user)
		self.assertTrue(member["employee_name"])

	def test_both_methods_appear_in_the_rate_limit_policy(self):
		self.assertIn("search_projects", RATE_LIMIT_POLICY)
		self.assertIn("get_project", RATE_LIMIT_POLICY)

	def test_each_listed_project_carries_its_member_and_open_task_counts(self):
		"""Plan 2026-10-17-001 U17 (HR-15): counted the way `get_project`
		lists -- every member, and only tasks that are not closed."""
		from helixhr.api import search_projects

		project = make_test_project(self.company, "_Test U17 Counted Project", members=[self.dm_user])
		for subject, status in (
			("_Test U17 Open Task", "Open"),
			("_Test U17 Working Task", "Working"),
			("_Test U17 Dropped Task", "Cancelled"),
		):
			if not frappe.db.exists("Task", {"project": project, "subject": subject}):
				frappe.get_doc(
					{"doctype": "Task", "project": project, "subject": subject, "status": status}
				).insert(ignore_permissions=True)

		frappe.set_user(self.hr_user)
		rows = {row["name"]: row for row in search_projects()["projects"]}
		self.assertEqual(rows[project]["member_count"], 1)
		self.assertEqual(rows[project]["open_task_count"], 2)
		self.assertEqual(rows[self.empty_project]["member_count"], 0)
		self.assertEqual(rows[self.empty_project]["open_task_count"], 0)


# --- U4: create_project / save_task / set_project_members --------------------


def _make_employee_without_user(company, employee_number):
	"""An Employee with no `user_id` at all -- the case `set_project_members`
	must refuse the whole call over, naming this employee, rather than
	silently dropping them from the membership it does write.

	Deliberately built here rather than in `helixhr/tests/utils.py`: this
	unit's scope is this test file plus `api.py`/`utils.py`/the fixture, not
	the shared test-fixture module."""
	from helixhr.tests.utils import ensure_test_gender

	existing = frappe.db.get_value("Employee", {"employee_number": employee_number})
	if existing:
		return existing
	employee = frappe.get_doc(
		{
			"doctype": "Employee",
			"employee_number": employee_number,
			"first_name": employee_number,
			"company": company,
			"date_of_birth": "1990-01-01",
			"date_of_joining": "2020-01-01",
			"gender": ensure_test_gender(),
			"status": "Active",
		}
	)
	employee.insert(ignore_permissions=True)
	return employee.name


class TestCreateProject(IntegrationTestCase):
	"""P7-U4. `create_project` -- the company comes from the caller, never
	the request, and the creator must not immediately fall out of their own
	`resolve_project_scope` (KTD... / the plan's own named risk for this
	unit)."""

	def setUp(self):
		frappe.set_user("Administrator")
		# `create_project` reaches ERPNext's own `Project.validate` ->
		# `send_welcome_email`, called directly here rather than through
		# `make_test_project` -- that fixture ensures this on its own path,
		# this class needs the same guard on its own (see `make_test_project`'s
		# own docstring for the full reason).
		ensure_test_email_account()
		self.company = ensure_test_company()
		self.other_company = ensure_baseline_company()
		self.dm_employee, self.dm_user = make_test_delivery_manager()
		_, self.employee_user, _, _ = make_test_employee_and_manager()

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_a_delivery_manager_creates_a_project_and_is_immediately_a_member(self):
		from helixhr.api import create_project, search_projects

		frappe.set_user(self.dm_user)
		result = create_project(project_name="_Test U4 New Project", is_billable=1)

		self.assertTrue(result["billable"])
		dm_employee_name = frappe.db.get_value("Employee", self.dm_employee, "employee_name")
		self.assertEqual([m["employee_name"] for m in result["members"]], [dm_employee_name])

		names = {row["name"] for row in search_projects()["projects"]}
		self.assertIn(result["name"], names)

	def test_created_project_takes_the_callers_own_company_a_request_company_is_ignored(self):
		from helixhr.api import create_project

		frappe.set_user(self.dm_user)
		result = create_project(project_name="_Test U4 Company Ignored", company=self.other_company)
		self.assertEqual(frappe.db.get_value("Project", result["name"], "company"), self.company)

	# --- P8-U2: priority and project type on create -------------------------

	def test_priority_and_project_type_persist_and_are_returned(self):
		from helixhr.api import create_project

		if not frappe.db.exists("Project Type", "_Test U2 Project Type"):
			frappe.get_doc(
				{"doctype": "Project Type", "project_type": "_Test U2 Project Type"}
			).insert(ignore_permissions=True)

		frappe.set_user(self.dm_user)
		result = create_project(
			project_name="_Test U2 Priority And Type",
			priority="High",
			project_type="_Test U2 Project Type",
		)
		self.assertEqual(result["priority"], "High")
		self.assertEqual(result["project_type"], "_Test U2 Project Type")
		self.assertEqual(frappe.db.get_value("Project", result["name"], "priority"), "High")
		self.assertEqual(
			frappe.db.get_value("Project", result["name"], "project_type"), "_Test U2 Project Type"
		)

	def test_creating_with_neither_leaves_erpnexts_own_defaults(self):
		from helixhr.api import _project_priority_options, create_project

		frappe.set_user(self.dm_user)
		result = create_project(project_name="_Test U2 No Priority Or Type")
		# `Project.priority` carries no explicit `default` in its own
		# metadata -- Frappe's own new-document defaulting falls back to a
		# Select field's first option when none is given, so this asserts
		# against that same first option (from the meta, not a hardcoded
		# "Medium") rather than re-deriving Frappe's own rule.
		self.assertEqual(result["priority"], _project_priority_options()[0])
		self.assertIsNone(result["project_type"])

	def test_an_invalid_priority_is_refused(self):
		from helixhr.api import create_project

		frappe.set_user(self.dm_user)
		with self.assertRaises(frappe.ValidationError):
			create_project(project_name="_Test U2 Bad Priority", priority="Urgent-ish")

	def test_a_project_type_that_does_not_exist_is_refused(self):
		from helixhr.api import create_project

		frappe.set_user(self.dm_user)
		with self.assertRaises(frappe.ValidationError):
			create_project(
				project_name="_Test U2 Bad Project Type", project_type="_Test U2 Nonexistent Type"
			)

	def test_search_projects_returns_the_create_forms_option_lists_and_company(self):
		from helixhr.api import search_projects

		frappe.set_user(self.dm_user)
		result = search_projects()
		self.assertIn("Low", result["priority_options"])
		self.assertIn("Medium", result["priority_options"])
		self.assertIn("High", result["priority_options"])
		self.assertIsInstance(result["project_types"], list)
		self.assertEqual(result["company"], self.company)

	def test_search_projects_reports_no_company_for_the_unscoped_no_employee_persona(self):
		from helixhr.api import search_projects

		hr_user_no_employee = ensure_hr_manager_user()
		frappe.set_user(hr_user_no_employee)
		self.assertIsNone(search_projects()["company"])

	def test_a_plain_employee_is_refused_on_all_three_methods(self):
		from helixhr.api import create_project, save_task, set_project_members

		project = make_test_project(self.company, "_Test U4 Refusal Target Project")

		frappe.set_user(self.employee_user)
		with self.assertRaises(frappe.PermissionError):
			create_project(project_name="_Test U4 Refused Project")
		with self.assertRaises(frappe.PermissionError):
			save_task(project, subject="_Test U4 Refused Task")
		with self.assertRaises(frappe.PermissionError):
			set_project_members(project, [])

	def test_all_three_methods_are_post_only(self):
		from helixhr import api

		for fn in (api.create_project, api.save_task, api.set_project_members):
			self.assertEqual(frappe.allowed_http_methods_for_whitelisted_func[fn], ["POST"])

	def test_all_three_methods_appear_in_the_rate_limit_policy(self):
		for action in ("create_project", "save_task", "set_project_members"):
			self.assertIn(action, RATE_LIMIT_POLICY)

	def test_an_unscoped_caller_with_no_employee_record_is_refused_clearly(self):
		"""`resolve_project_scope` deliberately resolves an HR-role holder
		with no Employee record at all to "unscoped" (the Desk-only persona
		`ensure_hr_manager_user` builds). `create_project` must not crash with
		an unhandled `AttributeError` from `get_current_employee` for that
		caller -- `Project.company` is mandatory and there is no "own record"
		to take one from, so the call is refused with a clear message
		instead of guessing a company or propagating a crash."""
		from helixhr.api import create_project

		hr_user_no_employee = ensure_hr_manager_user()
		self.assertEqual(resolve_project_scope(hr_user_no_employee)["kind"], "unscoped")

		frappe.set_user(hr_user_no_employee)
		with self.assertRaises(frappe.ValidationError):
			create_project(project_name="_Test U4 Unscoped No Employee Project")


class TestSaveTaskAndSetProjectMembers(IntegrationTestCase):
	"""P7-U4. `save_task` (add, rename, close) and `set_project_members`
	(replace, idempotent), both scoped by the same `resolve_project_scope`
	pair `get_project` already uses -- no separate authorisation logic."""

	def setUp(self):
		frappe.set_user("Administrator")
		self.company = ensure_test_company()
		self.other_company = ensure_baseline_company()
		self.dm_employee, self.dm_user = make_test_delivery_manager()
		_, self.hr_user = make_test_hr_manager_employee()
		# `HelixHR Delivery Manager` deliberately carries no `Employee` role
		# (P7-U1 -- the same shape as `IT Team`), so it cannot book its own
		# time through `save_my_week`. Booking time needs a real Employee;
		# this one is added to `member_project` alongside the Delivery
		# Manager so `save_my_week`'s own bookable-project check passes.
		#
		# A fresh identity of this class's own, not the shared
		# `make_test_employee_and_manager()` fixture: on a long-lived bench
		# that identity accumulates a strict-mode `User Permission` on every
		# Project it has ever booked time on (`test_api_timesheet.py`'s own
		# fixture), which would restrict it to projects this class never
		# created (docs/runbook.md's own warning about this site).
		self.worker_user = "u4-worker@helixhr.test"
		make_test_user(self.worker_user, self.company)

		self.member_project = make_test_project(
			self.company, "_Test U4 Member Project", members=[self.dm_user, self.worker_user]
		)
		self.other_project = make_test_project(self.company, "_Test U4 Other Project")
		self.other_company_project = make_test_project(
			self.other_company, "_Test U4 Other Company Project"
		)

	def tearDown(self):
		frappe.set_user("Administrator")

	def _book_time(self, project, task, hours=2):
		"""One row of the current week's Timesheet, through `save_my_week`
		exactly as an employee's own week screen would -- not a Timesheet
		inserted directly -- so "time already booked" means what it means
		for a real caller of this API. Booked as `worker_user`, the plain
		Employee added to `member_project` in `setUp`, since the Delivery
		Manager holds no `Employee` role to book time with."""
		from frappe.utils import today

		from helixhr.api import save_my_week
		from helixhr.utils import get_week_bounds

		monday, _sunday = get_week_bounds(today())
		frappe.set_user(self.worker_user)
		save_my_week(str(monday), [{"date": str(monday), "project": project, "task": task, "hours": hours}])
		return monday

	def test_a_delivery_manager_cannot_add_a_task_to_another_orgs_project(self):
		"""Plan 2026-10-19-001 U4: their org, member or not; never another's."""
		from helixhr.api import save_task

		frappe.set_user(self.dm_user)
		with self.assertRaises(frappe.PermissionError):
			save_task(self.other_company_project, subject="_Test U4 Cross-Company Task")

	def test_an_hr_manager_cannot_write_to_a_project_in_another_company(self):
		from helixhr.api import save_task, set_project_members

		frappe.set_user(self.hr_user)
		with self.assertRaises(frappe.PermissionError):
			save_task(self.other_company_project, subject="_Test U4 Cross-Company Task")
		with self.assertRaises(frappe.PermissionError):
			set_project_members(self.other_company_project, [])

	def test_closing_a_task_sets_status_and_keeps_booked_time_readable(self):
		from helixhr.api import save_task

		frappe.set_user(self.dm_user)
		task = save_task(self.member_project, subject="_Test U4 Task To Close")
		self.assertEqual(task["status"], "Open")

		self._book_time(self.member_project, task["name"], hours=3)

		frappe.set_user(self.dm_user)
		closed = save_task(self.member_project, task=task["name"], status="Completed")
		self.assertEqual(closed["status"], "Completed")
		self.assertTrue(frappe.db.exists("Task", task["name"]))

		rows = frappe.get_all(
			"Timesheet Detail", filters={"task": task["name"]}, fields=["hours", "is_billable"]
		)
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0].hours, 3)

	def test_renaming_a_task_does_not_change_its_status(self):
		from helixhr.api import save_task

		frappe.set_user(self.dm_user)
		task = save_task(self.member_project, subject="_Test U4 Task To Rename")
		renamed = save_task(self.member_project, task=task["name"], subject="_Test U4 Task Renamed")
		self.assertEqual(renamed["name"], task["name"])
		self.assertEqual(renamed["subject"], "_Test U4 Task Renamed")
		self.assertEqual(renamed["status"], "Open")

	def test_adding_a_task_to_a_project_the_caller_does_not_administer_by_id_is_refused(self):
		"""A task that belongs to `other_project` cannot be reached by
		naming `member_project` (the caller's own scope) alongside it."""
		from helixhr.api import save_task

		other_task = frappe.get_doc(
			{"doctype": "Task", "project": self.other_project, "subject": "_Test U4 Foreign Task"}
		).insert(ignore_permissions=True)

		frappe.set_user(self.dm_user)
		with self.assertRaises(frappe.PermissionError):
			save_task(self.member_project, task=other_task.name, subject="Hijacked")

	def test_assigning_an_employee_with_no_linked_user_refuses_the_whole_call_and_names_them(self):
		from helixhr.api import set_project_members

		linked_employee = frappe.db.get_value("Employee", {"user_id": self.dm_user})
		orphan_name = _make_employee_without_user(self.company, "_Test U4 Orphan Employee")
		orphan_display_name = frappe.db.get_value("Employee", orphan_name, "employee_name")

		frappe.set_user(self.dm_user)
		with self.assertRaises(frappe.ValidationError) as caught:
			set_project_members(self.member_project, [linked_employee, orphan_name])
		self.assertIn(orphan_display_name, str(caught.exception))

		# The whole call refused -- membership is unchanged, not partially applied.
		members = {row.user for row in frappe.get_doc("Project", self.member_project).users}
		self.assertEqual(members, {self.dm_user, self.worker_user})

	def test_assigning_the_same_set_twice_is_idempotent(self):
		from helixhr.api import set_project_members

		linked_employee = frappe.db.get_value("Employee", {"user_id": self.dm_user})

		frappe.set_user(self.dm_user)
		first = set_project_members(self.member_project, [linked_employee])
		second = set_project_members(self.member_project, [linked_employee])
		self.assertEqual(first, second)
		members = [row.user for row in frappe.get_doc("Project", self.member_project).users]
		self.assertEqual(members, [self.dm_user])

	def test_removing_a_member_does_not_alter_time_they_already_recorded(self):
		from helixhr.api import save_task, set_project_members

		frappe.set_user(self.dm_user)
		task = save_task(self.member_project, subject="_Test U4 Removed Member Task")
		self._book_time(self.member_project, task["name"], hours=4)

		# Replace the membership with an empty set -- the caller removes
		# themselves along with everyone else.
		frappe.set_user(self.dm_user)
		set_project_members(self.member_project, [])

		rows = frappe.get_all("Timesheet Detail", filters={"task": task["name"]}, fields=["hours"])
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0].hours, 4)
		# `setUp`'s `make_test_project` re-adds any member missing from its
		# `members` list on the next test, so membership left empty here
		# does not need restoring for this class's other tests to hold.

	def test_marking_a_project_billable_does_not_alter_an_existing_timesheet_detail_row(self):
		"""R9, thin per the plan's own note: full billable-hours capture is
		U6. This only confirms flipping the flag never touches a
		`Timesheet Detail` row that already exists."""
		from helixhr.api import save_task

		frappe.set_user(self.dm_user)
		task = save_task(self.member_project, subject="_Test U4 Billable Flip Task")
		self._book_time(self.member_project, task["name"], hours=1)

		before = frappe.get_all(
			"Timesheet Detail",
			filters={"task": task["name"]},
			fields=["name", "hours", "is_billable", "billing_hours"],
		)
		self.assertEqual(len(before), 1)

		frappe.set_user("Administrator")
		frappe.db.set_value("Project", self.member_project, "helixhr_is_billable", 1)

		after = frappe.get_all(
			"Timesheet Detail",
			filters={"task": task["name"]},
			fields=["name", "hours", "is_billable", "billing_hours"],
		)
		self.assertEqual(after, before)


# --- P8-U1: the Administrator escalation must not damage the caller's session ---


class TestWriteProjectUsersSessionSafety(IntegrationTestCase):
	"""P8-R1 / KTD1. `_write_project_users` escalates to Administrator to
	satisfy ERPNext's `control_access_for_project_users` auto-share. Before
	this fix that escalation ran through `frappe.set_user`, which mutates
	`frappe.local.session` in place -- wiping `session.data` and
	overwriting `session.sid` with the escalated username -- so whichever
	request handled a project write signed its own caller out. These tests
	construct a real `Session` (the same object a live HTTP request would
	build) so the assertions exercise the actual session shape, not a
	simplified stand-in.
	"""

	def setUp(self):
		frappe.set_user("Administrator")
		# create_project reaches Project.validate -> send_welcome_email
		# (see make_test_project's own docstring for the full reason);
		# called directly here, not through that fixture.
		ensure_test_email_account()
		self.company = ensure_test_company()
		self.dm_employee, self.dm_user = make_test_delivery_manager()

	def tearDown(self):
		frappe.set_user("Administrator")

	def _sign_in(self, user):
		"""A `Session` shaped exactly like one a live HTTP request would
		build -- `session.sid` a real generated hash, `session.data` a
		top-level `user`/`sid` plus a nested `data` dict carrying `user` and
		`csrf_token` -- built without going through `Session.__init__`'s
		`start()` path.

		`Session.start()` always ends with `frappe.db.commit()` (twice, in
		fact, once here and again in `Session.update()`): it is written for
		a real request, where committing is exactly right, but calling it
		from a test permanently commits whatever the test creates to this
		shared, long-lived `test_site` database -- there is no per-test
		rollback once a commit has happened. Building the object's slots
		directly gets the same shape `set_user`'s bug depends on (a live
		`session.sid` and populated `session.data`) without that side
		effect, so a bare `frappe.set_user` still would not have caught
		this defect, but this construction does not corrupt the site
		either."""
		from frappe.sessions import Session

		sid = frappe.generate_hash()
		session = Session.__new__(Session)
		session.sid = sid
		session.user = user
		session.user_type = "System User"
		session.full_name = user
		session.time_diff = None
		session._update_in_cache = False
		session.data = frappe._dict(
			{
				"user": user,
				"sid": sid,
				"data": frappe._dict(
					{
						"user": user,
						"csrf_token": frappe.generate_hash(),
						"last_updated": frappe.utils.now(),
						"session_expiry": "240:00:00",
					}
				),
			}
		)
		frappe.local.session_obj = session
		frappe.local.session = session.data
		frappe.local.form_dict = frappe._dict({"answer": 42})
		return session

	def test_create_project_leaves_the_caller_signed_in(self):
		from helixhr.api import create_project

		session = self._sign_in(self.dm_user)
		original_sid = session.sid
		original_session_user = frappe.session.data.get("user")

		create_project(project_name="_Test U1 Session Safety Create")

		self.assertEqual(frappe.session.sid, original_sid)
		self.assertEqual(frappe.session.user, self.dm_user)
		self.assertEqual(frappe.session.data.get("user"), original_session_user)
		self.assertEqual(frappe.local.form_dict.get("answer"), 42)

	def test_set_project_members_leaves_the_caller_signed_in(self):
		from helixhr.api import create_project, set_project_members

		session = self._sign_in(self.dm_user)
		project = create_project(project_name="_Test U1 Session Safety Members")["name"]
		original_sid = session.sid

		set_project_members(project, [])

		self.assertEqual(frappe.session.sid, original_sid)
		self.assertEqual(frappe.session.user, self.dm_user)
		self.assertEqual(frappe.session.data.get("user"), self.dm_user)

	def test_add_project_members_leaves_the_caller_signed_in(self):
		"""Plan 2026-10-31-001 U5: the bulk add writes through the same
		`_write_project_users` escalation."""
		from helixhr.api import add_project_members, create_project

		session = self._sign_in(self.dm_user)
		project = create_project(project_name="_Test U5 Session Safety Bulk Add")["name"]
		original_sid = session.sid
		worker = make_test_user("u5-session-worker@helixhr.test", self.company)

		result = add_project_members(project, employees=[worker])

		self.assertEqual([row["employee"] for row in result["added"]], [worker])
		self.assertEqual(frappe.session.sid, original_sid)
		self.assertEqual(frappe.session.user, self.dm_user)
		self.assertEqual(frappe.session.data.get("user"), self.dm_user)

	def test_the_caller_is_restored_even_when_the_write_raises(self):
		from unittest.mock import patch

		from helixhr import api

		self._sign_in(self.dm_user)
		with (
			self.assertRaises(RuntimeError),
			patch.object(frappe.model.document.Document, "insert", side_effect=RuntimeError("boom")),
		):
			api.create_project(project_name="_Test U1 Session Safety Raises")

		self.assertEqual(frappe.session.user, self.dm_user)

	def test_regression_the_cached_session_survives_a_write_back(self):
		"""The actual symptom, reproduced at the exact boundary it happens
		at: `Session.update()`'s last line is
		`frappe.cache.hset("session", self.sid, self.data)` -- it writes
		back whatever `self.data` (== `frappe.local.session`) holds *at
		that moment*, under the sid captured in the `Session` object's own
		slot. Before this fix, `_write_project_users` reassigned
		`session.sid` to the escalated/restored username and replaced
		`session.data` with an empty dict, so this exact write-back would
		have cached a payload with no `user` under the *original* sid --
		which is precisely what signed the caller out on their next
		request. `Session.update()` itself is not called here (see
		`_sign_in`'s docstring): it forces a real commit that this shared
		`test_site` database cannot afford, and the commit is orthogonal to
		what this test is actually checking -- what ends up in the cache
		under `session.sid`."""
		from helixhr.api import create_project

		session = self._sign_in(self.dm_user)
		create_project(project_name="_Test U1 Session Safety Cache Roundtrip")

		frappe.cache.hset("session", session.sid, frappe.local.session)
		cached = frappe.cache.hget("session", session.sid)

		self.assertIsNotNone(cached)
		self.assertEqual(cached["data"]["user"], self.dm_user)
		self.assertEqual(cached["sid"], session.sid)
		frappe.cache.hdel("session", session.sid)


# --- plan 2026-10-31-001 U1: list fields, bulk task add ------------------------

_COSTING_FIELDS = (
	"estimated_costing",
	"total_costing_amount",
	"total_billable_amount",
	"total_billed_amount",
	"total_sales_amount",
	"gross_margin",
	"customer",
	"sales_order",
)


class TestProjectListFieldsAndAddTasks(IntegrationTestCase):
	"""`search_projects`' table fields and `add_tasks` (R1, R2, R4). Each
	test starts its project with no open task, so a rerun on a long-lived
	site sees the same state."""

	def setUp(self):
		frappe.set_user("Administrator")
		self.company = ensure_test_company()
		self.other_company = ensure_baseline_company()
		_, self.dm_user = make_test_delivery_manager()
		_, self.hr_user = make_test_hr_manager_employee()
		frappe.cache.delete(f"helixhr:rate-limit:add_tasks:{self.dm_user}")

	def tearDown(self):
		frappe.set_user("Administrator")

	def _fresh_project(self, name, status="Open", company=None):
		project = make_test_project(company or self.company, name)
		frappe.db.set_value("Project", project, "status", status)
		frappe.db.set_value(
			"Task",
			{"project": project, "status": ["not in", ("Completed", "Cancelled")]},
			"status",
			"Cancelled",
		)
		return project

	def _open_subjects(self, project):
		return sorted(
			frappe.get_all(
				"Task",
				filters={"project": project, "status": ["not in", ("Completed", "Cancelled")]},
				pluck="subject",
			)
		)

	def test_hr_gets_the_table_fields_on_every_row_and_no_costing(self):
		from helixhr.api import search_projects

		project = self._fresh_project("_Test U1 Table Fields")
		frappe.db.set_value("Project", project, {"helixhr_is_billable": 1, "priority": "High"})

		frappe.set_user(self.hr_user)
		rows = search_projects()["projects"]
		self.assertTrue(rows)
		for row in rows:
			for key in ("project_type", "priority", "billable", "expected_end_date", "open_to_all"):
				self.assertIn(key, row)
			for forbidden in (*_COSTING_FIELDS, "helixhr_is_billable", "helixhr_open_to_all"):
				self.assertNotIn(forbidden, row)
		mine = next(row for row in rows if row["name"] == project)
		self.assertIs(mine["billable"], True)
		self.assertIs(mine["open_to_all"], False)
		self.assertEqual(mine["priority"], "High")

	def test_blanks_and_a_duplicate_of_an_open_task_are_dropped(self):
		from helixhr.api import add_tasks, save_task

		project = self._fresh_project("_Test U1 Paste Project")
		frappe.set_user(self.dm_user)
		save_task(project, subject="_Test U1 Existing")

		result = add_tasks(project, ["  _Test U1 Alpha ", "", "_test u1 existing", "_Test U1 Beta", "   "])

		self.assertEqual([task["subject"] for task in result["tasks"]], ["_Test U1 Alpha", "_Test U1 Beta"])
		self.assertEqual(result["duplicates"], ["_test u1 existing"])
		self.assertTrue(all(task["status"] == "Open" for task in result["tasks"]))
		self.assertEqual(
			self._open_subjects(project), ["_Test U1 Alpha", "_Test U1 Beta", "_Test U1 Existing"]
		)

	def test_a_line_repeated_within_the_paste_is_added_once(self):
		from helixhr.api import add_tasks

		project = self._fresh_project("_Test U1 Paste Repeat Project")
		frappe.set_user(self.dm_user)
		result = add_tasks(project, frappe.as_json(["_Test U1 Gamma", "_TEST U1 GAMMA"]))
		self.assertEqual([task["subject"] for task in result["tasks"]], ["_Test U1 Gamma"])
		self.assertEqual(result["duplicates"], ["_TEST U1 GAMMA"])

	def test_101_lines_are_refused_and_nothing_is_created(self):
		from helixhr.api import add_tasks

		project = self._fresh_project("_Test U1 Too Many Project")
		frappe.set_user(self.dm_user)
		with self.assertRaises(frappe.ValidationError) as caught:
			add_tasks(project, [f"_Test U1 Task {n}" for n in range(101)])
		self.assertIn("at most 100", str(caught.exception))
		self.assertEqual(self._open_subjects(project), [])

	def test_a_141_character_line_refuses_the_whole_call_naming_the_line(self):
		from helixhr.api import add_tasks

		project = self._fresh_project("_Test U1 Long Line Project")
		frappe.set_user(self.dm_user)
		with self.assertRaises(frappe.ValidationError) as caught:
			add_tasks(project, ["_Test U1 Fine", "", "x" * 141])
		self.assertIn("Line 3", str(caught.exception))
		self.assertEqual(self._open_subjects(project), [])

	def test_a_failing_insert_leaves_no_task_behind(self):
		from unittest.mock import patch

		from frappe.model.document import Document

		from helixhr.api import add_tasks

		project = self._fresh_project("_Test U1 Rollback Project")
		original = Document.insert
		calls = []

		def insert_then_fail(doc, *args, **kwargs):
			calls.append(doc.doctype)
			if doc.doctype == "Task" and calls.count("Task") == 2:
				raise frappe.ValidationError("boom")
			return original(doc, *args, **kwargs)

		frappe.set_user(self.dm_user)
		with patch.object(Document, "insert", insert_then_fail), self.assertRaises(frappe.ValidationError):
			add_tasks(project, ["_Test U1 First", "_Test U1 Second"])
		self.assertEqual(self._open_subjects(project), [])

	def test_out_of_scope_and_missing_projects_get_the_same_refusal(self):
		from helixhr.api import _PROJECT_NOT_FOUND, add_tasks

		elsewhere = self._fresh_project("_Test U1 Elsewhere", company=self.other_company)
		frappe.set_user(self.dm_user)
		with self.assertRaises(frappe.PermissionError) as outside:
			add_tasks(elsewhere, ["_Test U1 Sneaky"])
		with self.assertRaises(frappe.PermissionError) as missing:
			add_tasks("_Test U1 No Such Project", ["_Test U1 Sneaky"])
		self.assertEqual(str(outside.exception), _PROJECT_NOT_FOUND)
		self.assertEqual(str(missing.exception), _PROJECT_NOT_FOUND)
		frappe.set_user("Administrator")
		self.assertEqual(self._open_subjects(elsewhere), [])

	def test_a_completed_project_is_refused(self):
		from helixhr.api import add_tasks

		project = self._fresh_project("_Test U1 Completed Project", status="Completed")
		frappe.set_user(self.dm_user)
		with self.assertRaises(frappe.ValidationError) as caught:
			add_tasks(project, ["_Test U1 Late Task"])
		self.assertIn("Open project", str(caught.exception))
		self.assertEqual(self._open_subjects(project), [])

	def test_post_only_and_in_the_rate_limit_policy(self):
		from helixhr import api

		self.assertEqual(frappe.allowed_http_methods_for_whitelisted_func[api.add_tasks], ["POST"])
		self.assertIn("add_tasks", RATE_LIMIT_POLICY)


# --- plan 2026-10-31-001 U5: bulk member add ----------------------------------


def _ensure_department(name, company, parent=None, is_group=0):
	existing = frappe.db.get_value("Department", {"department_name": name, "company": company})
	if existing:
		return existing
	return (
		frappe.get_doc(
			{
				"doctype": "Department",
				"department_name": name,
				"company": company,
				"parent_department": parent or "All Departments",
				"is_group": is_group,
			}
		)
		.insert(ignore_permissions=True)
		.name
	)


class TestAddProjectMembers(IntegrationTestCase):
	"""`add_project_members` (R5-R7, KTD4, KTD5). Every identity here is this
	class's own; each test resets its project to the Delivery Manager alone."""

	def setUp(self):
		frappe.set_user("Administrator")
		self.company = ensure_test_company()
		self.other_company = ensure_baseline_company()
		self.dm_employee, self.dm_user = make_test_delivery_manager()
		frappe.cache.delete(f"helixhr:rate-limit:add_project_members:{self.dm_user}")

		self.dept = _ensure_department("_Test U5 Dept", self.company, is_group=1)
		self.sub_dept = _ensure_department("_Test U5 Sub Dept", self.company, parent=self.dept)
		self.foreign_dept = _ensure_department("_Test U5 Foreign Dept", self.other_company)

		self.alice = make_test_user("u5-alice@helixhr.test", self.company)
		self.member = make_test_user("u5-member@helixhr.test", self.company)
		self.no_login = _make_employee_without_user(self.company, "_Test U5 No Login")
		self.foreign = make_test_user("u5-foreign@helixhr.test", self.other_company)
		self.in_dept = make_test_user("u5-dept@helixhr.test", self.company, department=self.dept)
		self.in_sub = make_test_user("u5-sub@helixhr.test", self.company, department=self.sub_dept)
		self.left_in_sub = make_test_user(
			"u5-sub-left@helixhr.test",
			self.company,
			department=self.sub_dept,
			status="Left",
			relieving_date="2021-01-01",
		)

	def tearDown(self):
		frappe.set_user("Administrator")

	def _fresh_project(self, name, members=("u5-member@helixhr.test",)):
		"""``name`` with exactly the Delivery Manager and ``members``."""
		project = make_test_project(self.company, name)
		frappe.db.delete("Project User", {"parent": project})
		frappe.db.delete("DocShare", {"share_doctype": "Project", "share_name": project})
		for idx, user in enumerate((self.dm_user, *members), start=1):
			frappe.get_doc(
				{
					"doctype": "Project User",
					"parent": project,
					"parenttype": "Project",
					"parentfield": "users",
					"idx": idx,
					"user": user,
					"welcome_email_sent": 1,
				}
			).db_insert()
		return project

	def _member_users(self, project):
		return set(frappe.get_all("Project User", filters={"parent": project}, pluck="user"))

	def _add(self, project, **kwargs):
		from helixhr.api import add_project_members

		frappe.set_user(self.dm_user)
		try:
			return add_project_members(project, **kwargs)
		finally:
			frappe.set_user("Administrator")

	def test_adds_one_and_skips_an_existing_member_and_a_no_login_employee(self):
		project = self._fresh_project("_Test U5 Three Project")
		result = self._add(project, employees=frappe.as_json([self.alice, self.member, self.no_login]))

		self.assertEqual([row["employee"] for row in result["added"]], [self.alice])
		self.assertTrue(result["added"][0]["employee_name"])
		skipped = {row["employee"]: row for row in result["skipped"]}
		self.assertEqual(skipped[self.member]["reason"], "already a member")
		self.assertEqual(skipped[self.no_login]["reason"], "no portal login")
		self.assertEqual(
			skipped[self.no_login]["employee_name"],
			frappe.db.get_value("Employee", self.no_login, "employee_name"),
		)
		self.assertIn("u5-alice@helixhr.test", self._member_users(project))
		self.assertEqual(len(result["members"]), 3)

	def test_a_department_add_reaches_sub_departments_and_leaves_out_the_left(self):
		project = self._fresh_project("_Test U5 Department Project")
		result = self._add(project, department=self.dept)

		added = {row["employee"] for row in result["added"]}
		self.assertEqual(added, {self.in_dept, self.in_sub})
		self.assertNotIn(self.left_in_sub, added)
		self.assertNotIn(self.left_in_sub, {row["employee"] for row in result["skipped"]})
		self.assertNotIn("u5-sub-left@helixhr.test", self._member_users(project))

	def test_an_out_of_scope_or_unknown_id_is_skipped_without_a_name(self):
		project = self._fresh_project("_Test U5 Foreign Project")
		result = self._add(project, employees=[self.foreign, "HR-EMP-NO-SUCH", self.left_in_sub])

		self.assertEqual(result["added"], [])
		self.assertEqual(
			result["skipped"],
			[
				{"employee": self.foreign, "employee_name": None, "reason": "not available"},
				{"employee": "HR-EMP-NO-SUCH", "employee_name": None, "reason": "not available"},
				{"employee": self.left_in_sub, "employee_name": None, "reason": "not available"},
			],
		)
		foreign_name = frappe.db.get_value("Employee", self.foreign, "employee_name")
		self.assertNotIn(foreign_name, frappe.as_json(result))
		self.assertNotIn("u5-foreign@helixhr.test", self._member_users(project))

	def test_a_department_outside_scope_is_refused(self):
		project = self._fresh_project("_Test U5 Foreign Department Project")
		with self.assertRaises(frappe.ValidationError) as caught:
			self._add(project, department=self.foreign_dept)
		self.assertIn("department isn't here", str(caught.exception))

	def test_a_department_over_the_cap_is_refused_whole(self):
		from unittest.mock import patch

		from helixhr import api

		project = self._fresh_project("_Test U5 Cap Project")
		with patch.object(api, "_BULK_MEMBER_LIMIT", 1), self.assertRaises(frappe.ValidationError) as caught:
			self._add(project, department=self.dept)
		self.assertIn("more than 1 people", str(caught.exception))
		self.assertEqual(self._member_users(project), {self.dm_user, "u5-member@helixhr.test"})

	def test_a_bulk_add_mails_nobody_and_leaves_no_share(self):
		project = self._fresh_project("_Test U5 Quiet Project")
		queued = frappe.db.count("Email Queue")
		result = self._add(project, employees=[self.alice, self.in_dept])

		self.assertEqual(len(result["added"]), 2)
		self.assertEqual(frappe.db.count("Email Queue"), queued)
		self.assertEqual(
			frappe.get_all("DocShare", filters={"share_doctype": "Project", "share_name": project}), []
		)
		flags = frappe.get_all(
			"Project User", filters={"parent": project}, fields=["user", "welcome_email_sent"]
		)
		self.assertTrue(all(row.welcome_email_sent for row in flags))

	def test_the_same_call_twice_is_a_no_op_the_second_time(self):
		project = self._fresh_project("_Test U5 Twice Project")
		first = self._add(project, employees=[self.alice])
		after_first = self._member_users(project)
		second = self._add(project, employees=[self.alice])

		self.assertEqual(len(first["added"]), 1)
		self.assertEqual(second["added"], [])
		self.assertEqual([row["reason"] for row in second["skipped"]], ["already a member"])
		self.assertEqual(self._member_users(project), after_first)

	def test_an_out_of_scope_project_is_refused(self):
		from helixhr.api import _PROJECT_NOT_FOUND

		elsewhere = make_test_project(self.other_company, "_Test U5 Elsewhere Project")
		with self.assertRaises(frappe.PermissionError) as caught:
			self._add(elsewhere, employees=[self.alice])
		self.assertEqual(str(caught.exception), _PROJECT_NOT_FOUND)

	def test_nothing_to_add_is_refused(self):
		project = self._fresh_project("_Test U5 Empty Call Project")
		with self.assertRaises(frappe.ValidationError):
			self._add(project, employees=[])

	def test_get_project_lists_departments_the_editor_may_add(self):
		from helixhr.api import get_project

		project = self._fresh_project("_Test U5 Picker Project")
		frappe.set_user(self.dm_user)
		departments = {row["name"]: row for row in get_project(project)["departments"]}
		self.assertEqual(
			departments[self.sub_dept],
			{
				"name": self.sub_dept,
				"department_name": "_Test U5 Sub Dept",
				"company": self.company,
				# Plan 2026-11-01-001 U4: the checklist labels a row with its parent.
				"parent_department": self.dept,
			},
		)
		self.assertIn(self.dept, departments)
		self.assertNotIn(self.foreign_dept, departments)
		self.assertNotIn("All Departments", departments)

	def test_post_only_and_in_the_rate_limit_policy(self):
		from helixhr import api

		self.assertEqual(frappe.allowed_http_methods_for_whitelisted_func[api.add_project_members], ["POST"])
		self.assertIn("add_project_members", RATE_LIMIT_POLICY)


# --- plan 2026-11-01-001 U3: several departments, covered people skipped -----


class TestSetProjectMembersScope(IntegrationTestCase):
	"""`set_project_members` holds the same scope and Active rule as
	`add_project_members` for the people a call would add, and its refusals
	name no one outside the caller's reach."""

	def setUp(self):
		frappe.set_user("Administrator")
		self.company = ensure_test_company()
		self.other_company = ensure_baseline_company()
		self.dm_employee, self.dm_user = make_test_delivery_manager()
		frappe.cache.delete(f"helixhr:rate-limit:set_project_members:{self.dm_user}")

		self.alice = make_test_user("sec1-alice@helixhr.test", self.company)
		self.foreign = make_test_user("sec1-foreign@helixhr.test", self.other_company)
		self.left = make_test_user(
			"sec1-left@helixhr.test", self.company, status="Left", relieving_date="2021-01-01"
		)
		self.no_login = _make_employee_without_user(self.company, "_Test Sec1 No Login")
		self.foreign_no_login = _make_employee_without_user(self.other_company, "_Test Sec1 Foreign Orphan")
		self.project = make_test_project(self.company, "_Test Sec1 Project")
		frappe.db.delete("Project User", {"parent": self.project})

	def tearDown(self):
		frappe.set_user("Administrator")

	def _set(self, employees):
		from helixhr.api import set_project_members

		frappe.set_user(self.dm_user)
		try:
			return set_project_members(self.project, employees)
		finally:
			frappe.set_user("Administrator")

	def _members(self):
		return set(frappe.get_all("Project User", filters={"parent": self.project}, pluck="user"))

	def test_an_unknown_employee_is_refused(self):
		with self.assertRaises(frappe.ValidationError) as caught:
			self._set([self.alice, "HR-EMP-NO-SUCH-PERSON"])
		self.assertIn("isn't available", str(caught.exception))
		self.assertEqual(self._members(), set())

	def test_an_employee_of_another_company_is_refused_without_a_name(self):
		foreign_name = frappe.db.get_value("Employee", self.foreign, "employee_name")
		with self.assertRaises(frappe.ValidationError) as caught:
			self._set([self.alice, self.foreign])
		self.assertNotIn(foreign_name, str(caught.exception))
		self.assertEqual(self._members(), set())

	def test_a_left_employee_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			self._set([self.left])
		self.assertEqual(self._members(), set())

	def test_a_foreign_employee_with_no_login_is_refused_without_a_name(self):
		name = frappe.db.get_value("Employee", self.foreign_no_login, "employee_name")
		with self.assertRaises(frappe.ValidationError) as caught:
			self._set([self.foreign_no_login])
		self.assertNotIn(name, str(caught.exception))

	def test_an_in_scope_employee_with_no_login_is_refused_and_named(self):
		name = frappe.db.get_value("Employee", self.no_login, "employee_name")
		with self.assertRaises(frappe.ValidationError) as caught:
			self._set([self.no_login])
		self.assertIn(name, str(caught.exception))

	def test_an_existing_out_of_scope_member_is_kept(self):
		# Desk may have added them; the replace must not refuse to keep them.
		foreign_user = frappe.db.get_value("Employee", self.foreign, "user_id")
		frappe.get_doc(
			{
				"doctype": "Project User",
				"parent": self.project,
				"parenttype": "Project",
				"parentfield": "users",
				"idx": 1,
				"user": foreign_user,
				"welcome_email_sent": 1,
			}
		).db_insert()

		self._set([self.foreign, self.alice])

		self.assertEqual(self._members(), {foreign_user, frappe.db.get_value("Employee", self.alice, "user_id")})


class TestAddProjectMembersDepartmentsAndCovered(IntegrationTestCase):
	"""`add_project_members`'s ``departments`` list and its "can already book"
	skip (plan 2026-11-01-001 U3, R4-R6). Departments and people are this
	class's own; every project is reset to the Delivery Manager alone, not
	open, Open, in setUp and tearDown."""

	_member_users = TestAddProjectMembers._member_users

	def setUp(self):
		frappe.set_user("Administrator")
		self.company = ensure_test_company()
		self.other_company = ensure_baseline_company()
		_, self.dm_user = make_test_delivery_manager()
		for user in (self.dm_user, "Administrator"):
			reset_rate_limit("add_project_members", user)

		self.parent = _ensure_department("_Test U3M Parent", self.company, is_group=1)
		self.sub = _ensure_department("_Test U3M Sub", self.company, parent=self.parent)
		self.other = _ensure_department("_Test U3M Other", self.company)
		self.foreign_dept = _ensure_department("_Test U3M Foreign", self.other_company)
		self.in_parent = make_test_user("u3m-parent@helixhr.test", self.company, department=self.parent)
		self.in_sub = make_test_user("u3m-sub@helixhr.test", self.company, department=self.sub)
		self.in_other = make_test_user("u3m-other@helixhr.test", self.company, department=self.other)
		self.in_foreign = make_test_user(
			"u3m-foreign@helixhr.test", self.other_company, department=self.foreign_dept
		)
		self.projects = []

	def tearDown(self):
		frappe.set_user("Administrator")
		for project in self.projects:
			frappe.db.delete("HelixHR Project Company", {"parent": project, "parenttype": "Project"})
			frappe.db.set_value("Project", project, {"helixhr_open_to_all": 0, "status": "Open"})

	def _fresh_project(self, name, open_to=None, status="Open"):
		"""``name`` with only the Delivery Manager as member; ``open_to`` is
		None (not open) or the extra open companies (own company implied)."""
		project = TestAddProjectMembers._fresh_project(self, name, members=())
		self.projects.append(project)
		frappe.db.delete("HelixHR Project Company", {"parent": project, "parenttype": "Project"})
		frappe.db.set_value("Project", project, {"helixhr_open_to_all": 0, "status": status})
		if open_to is not None:
			from helixhr.api import set_project_open_to_all

			# The rows' only writer; a document save is refused (project_validate).
			set_project_open_to_all(project, 1, list(open_to))
		return project

	def _add(self, project, user=None, **kwargs):
		from helixhr.api import add_project_members

		frappe.set_user(user or self.dm_user)
		try:
			return add_project_members(project, **kwargs)
		finally:
			frappe.set_user("Administrator")

	def _added(self, result):
		return [row["employee"] for row in result["added"]]

	def test_two_departments_sharing_a_person_add_everyone_once(self):
		project = self._fresh_project("_Test U3M Union Project")
		result = self._add(project, departments=[self.parent, self.sub])
		added = self._added(result)
		self.assertEqual(sorted(added), sorted([self.in_parent, self.in_sub]))
		self.assertEqual(len(added), len(set(added)))
		self.assertEqual(result["skipped"], [])

	def test_real_additions_over_the_cap_are_refused_with_that_count(self):
		from unittest.mock import patch

		from helixhr import api

		project = self._fresh_project("_Test U3M Cap Project")
		with patch.object(api, "_BULK_MEMBER_LIMIT", 1):
			with self.assertRaises(frappe.ValidationError) as caught:
				self._add(project, departments=[self.sub, self.other])
			self.assertIn("would add 2 people", str(caught.exception))
			self.assertEqual(self._member_users(project), {self.dm_user})

			# Members are left out before the cap: one real addition fits.
			self._add(project, employees=[self.in_sub])
			result = self._add(project, departments=[self.sub, self.other])
		self.assertEqual(self._added(result), [self.in_other])

	def test_the_single_department_still_works_beside_the_list(self):
		project = self._fresh_project("_Test U3M Legacy Project")
		result = self._add(project, department=self.other, departments=frappe.as_json([self.sub]))
		self.assertEqual(sorted(self._added(result)), sorted([self.in_other, self.in_sub]))

	def test_more_than_fifty_departments_are_refused(self):
		project = self._fresh_project("_Test U3M Fifty One Project")
		with self.assertRaises(frappe.ValidationError) as caught:
			self._add(project, departments=[self.sub] * 51)
		self.assertIn("at most 50 departments", str(caught.exception))
		self.assertEqual(self._member_users(project), {self.dm_user})

	# --- covered: the project is Open and open to the person's company -------

	def test_people_in_an_open_company_are_skipped_as_able_to_book(self):
		project = self._fresh_project("_Test U3M Covered Project", open_to=[])
		result = self._add(project, departments=[self.parent], employees=[self.in_other])
		self.assertEqual(result["added"], [])
		skipped = {row["employee"]: row for row in result["skipped"]}
		self.assertEqual(set(skipped), {self.in_parent, self.in_sub, self.in_other})
		for employee, row in skipped.items():
			self.assertEqual(row["reason"], "can already book")
			self.assertEqual(row["employee_name"], frappe.db.get_value("Employee", employee, "employee_name"))
		self.assertEqual(self._member_users(project), {self.dm_user})

	def test_on_a_project_that_is_not_open_people_are_added(self):
		project = self._fresh_project("_Test U3M Completed Project", open_to=[], status="Completed")
		result = self._add(project, departments=[self.parent])
		self.assertEqual(sorted(self._added(result)), sorted([self.in_parent, self.in_sub]))

	def test_a_department_in_a_company_that_is_not_open_is_added(self):
		project = self._fresh_project("_Test U3M Not Open Company Project", open_to=[])
		result = self._add(project, user="Administrator", departments=[self.foreign_dept])
		self.assertEqual(self._added(result), [self.in_foreign])

	# --- refusals --------------------------------------------------------------

	def test_a_department_outside_scope_in_the_list_refuses_the_whole_call(self):
		project = self._fresh_project("_Test U3M Foreign List Project")
		with self.assertRaises(frappe.ValidationError) as caught:
			self._add(project, departments=[self.sub, self.foreign_dept])
		self.assertIn("department isn't here", str(caught.exception))
		self.assertEqual(self._member_users(project), {self.dm_user})

	def test_a_non_string_department_is_refused(self):
		project = self._fresh_project("_Test U3M Non String Project")
		for departments in ([self.sub, 5], frappe.as_json([self.sub, {"name": self.other}])):
			with self.assertRaises(frappe.ValidationError) as caught:
				self._add(project, departments=departments)
			self.assertIn("must be a list", str(caught.exception))
		self.assertEqual(self._member_users(project), {self.dm_user})

	def test_an_out_of_scope_id_in_a_covered_company_is_still_not_available(self):
		project = self._fresh_project("_Test U3M Covered Foreign Project", open_to=[self.other_company])
		result = self._add(project, employees=[self.in_foreign])
		self.assertEqual(
			result["skipped"],
			[{"employee": self.in_foreign, "employee_name": None, "reason": "not available"}],
		)
		foreign_name = frappe.db.get_value("Employee", self.in_foreign, "employee_name")
		self.assertNotIn(foreign_name, frappe.as_json(result))


# --- plan 2026-10-05-001 U6: get_my_project_overview -------------------------


class TestGetMyProjectOverview(IntegrationTestCase):
	"""The My projects page's read: the caller's Open projects, their own
	open tasks, their own hours this month, and nothing about money."""

	def setUp(self):
		from helixhr.tests.test_api_timesheet import make_test_project as make_permitted_project
		from helixhr.tests.utils import EMPLOYEE_USER, MANAGER_USER

		frappe.set_user("Administrator")
		self.employee, self.user, self.other_employee, self.other_user = make_test_employee_and_manager()
		self.assertEqual((self.user, self.other_user), (EMPLOYEE_USER, MANAGER_USER))
		self.alpha = make_permitted_project("U6 Overview Alpha", users=[self.user, self.other_user])
		self.beta = make_permitted_project("U6 Overview Beta", users=[self.user])
		self.done = make_permitted_project("U6 Overview Done", users=[self.user])
		frappe.db.set_value("Project", self.done, "status", "Completed")

		self.my_task = self._task(self.alpha, "U6 mine", self.user)
		self.their_task = self._task(self.alpha, "U6 theirs", self.other_user)
		self._task(self.alpha, "U6 mine but closed", self.user, status="Completed")

		self._log(self.employee, self.beta, 3)
		self._log(self.other_employee, self.alpha, 7)

	def tearDown(self):
		frappe.set_user("Administrator")

	def _task(self, project, subject, assignee, status="Open"):
		name = frappe.db.get_value("Task", {"project": project, "subject": subject}, "name")
		if not name:
			name = frappe.get_doc(
				{"doctype": "Task", "project": project, "subject": subject, "status": status}
			).insert(ignore_permissions=True).name
		frappe.db.set_value("Task", name, "_assign", frappe.as_json([assignee]))
		return name

	def _log(self, employee, project, hours):
		from frappe.utils import get_datetime, nowdate

		doc = frappe.get_doc(
			{
				"doctype": "Timesheet",
				"employee": employee,
				"company": TEST_COMPANY,
				"start_date": nowdate(),
				"end_date": nowdate(),
				"time_logs": [
					{
						"activity_type": None,
						"from_time": get_datetime(f"{nowdate()} 09:00:00"),
						"hours": hours,
						"project": project,
					}
				],
			}
		)
		doc.flags.ignore_validate = True
		doc.insert(ignore_permissions=True)

	def _overview(self, user=None):
		from helixhr.api import get_my_project_overview

		frappe.set_user(user or self.user)
		return {row["name"]: row for row in get_my_project_overview()}

	def test_open_projects_with_my_open_tasks_only(self):
		rows = self._overview()
		self.assertIn(self.alpha, rows)
		self.assertIn(self.beta, rows)
		self.assertNotIn(self.done, rows)
		self.assertEqual([t["name"] for t in rows[self.alpha]["tasks"]], [self.my_task])

	def test_only_my_hours_are_summed_and_ordered_highest_first(self):
		overview = self._overview()
		self.assertEqual(overview[self.alpha]["hours_this_month"], 0)
		self.assertGreaterEqual(overview[self.beta]["hours_this_month"], 3)
		ordered = list(overview)
		self.assertLess(ordered.index(self.beta), ordered.index(self.alpha))

	def test_no_costing_or_billing_keys(self):
		for row in self._overview().values():
			self.assertFalse({k for k in row if "bill" in k or "cost" in k or "rate" in k})

	def test_a_user_with_no_projects_gets_an_empty_list(self):
		from frappe.utils import random_string

		user = f"u6-noprojects-{random_string(6).lower()}@helixhr.test"
		make_test_user(user, ensure_test_company())
		self.assertEqual(self._overview(user), {})

	def test_timesheet_dropdown_payload_is_unchanged(self):
		from helixhr.api import get_my_projects

		frappe.set_user(self.user)
		alpha = next(p for p in get_my_projects() if p["name"] == self.alpha)
		self.assertEqual(set(alpha), {"name", "project_name", "billable", "tasks"})
		self.assertEqual({tuple(t) for t in alpha["tasks"]}, {("name", "subject")})
