"""Lock HRMS's Employee profile tables from Employee-role writes.

HRMS v16 adds `documents` (Employee Document, whose `status` says whether HR
verified a file) and `profile_sections` to Employee at permlevel 0. The
Employee role can write permlevel-0 fields on its own record, so an employee
could mark their own document Verified through a raw save. HRMS's own profile
page saves these two with `ignore_permissions`, so locking them does not stop
it. Mirror the fixture Property Setters on upgraded sites where the fields
exist.
"""

import frappe

FIELDS = ("documents", "profile_sections")


def execute():
	meta = frappe.get_meta("Employee")
	changed = False
	for fieldname in FIELDS:
		if not meta.has_field(fieldname):
			continue
		name = f"Employee-{fieldname}-permlevel"
		if frappe.db.exists("Property Setter", name):
			frappe.db.set_value("Property Setter", name, "value", "1")
		else:
			frappe.get_doc(
				{
					"doctype": "Property Setter",
					"doctype_or_field": "DocField",
					"doc_type": "Employee",
					"field_name": fieldname,
					"property": "permlevel",
					"property_type": "Int",
					"value": "1",
					"module": "HelixHR",
				}
			).insert(ignore_permissions=True)
		changed = True

	if changed:
		frappe.clear_cache(doctype="Employee")
