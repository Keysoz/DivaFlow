// Diva Low Stock — filters (DEC-138). The threshold logic lives server-side
// in rules_engine.low_stock; this file only declares the public inputs.

frappe.query_reports["Diva Low Stock"] = {
	filters: [
		{
			fieldname: "company",
			label: __("Company"),
			fieldtype: "Link",
			options: "Company",
			reqd: 1,
			default: frappe.defaults.get_default("company"),
		},
		{
			fieldname: "threshold_dozen",
			label: __("Threshold (Dozen)"),
			fieldtype: "Int",
			default: 10,
		},
	],
};
