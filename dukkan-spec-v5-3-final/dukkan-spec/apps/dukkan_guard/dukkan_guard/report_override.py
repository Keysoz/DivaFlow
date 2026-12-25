"""Report doctype override: default the company filter (DEC-154).

ERPNext's Item-wise Sales/Purchase History reports treat the company
filter as mandatory in JS but crash server-side with a TypeError when
it arrives empty (dashboard-view posts partial filters, and a site
without a ``company`` user default pre-fills nothing). Rather than
editing ERPNext core, this governed subclass fills the filter from
the site's default company for those two reports only; every other
report executes exactly as stock Frappe does.
"""

from typing import Any

import frappe
from frappe.core.doctype.report.report import Report

_COMPANY_DEFAULT_REPORTS = frozenset({"Item-wise Sales History", "Item-wise Purchase History"})


class DukkanReport(Report):
	"""Report with a company-filter default for the history reports."""

	def execute_script_report(self, filters: Any) -> Any:
		if self.name in _COMPANY_DEFAULT_REPORTS and filters is not None and not filters.get("company"):
			company = frappe.defaults.get_global_default("company") or frappe.db.get_single_value(
				"Global Defaults", "default_company"
			)
			if company:
				filters["company"] = company
		return super().execute_script_report(filters)
