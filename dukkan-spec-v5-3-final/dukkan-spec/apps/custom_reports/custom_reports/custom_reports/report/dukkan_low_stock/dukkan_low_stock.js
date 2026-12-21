// Dukkan Low Stock — filters (DEC-138, DEC-139). The threshold logic lives
// server-side in rules_engine.low_stock; this file only declares the public
// inputs. Stock is scoped by warehouse: leave the warehouse empty to see every
// sellable store warehouse, or pick one shelf.

frappe.query_reports["Dukkan Low Stock"] = {
	filters: [
		{
			fieldname: "warehouse",
			label: __("Warehouse"),
			fieldtype: "Link",
			options: "Warehouse",
			get_query: () => ({
				filters: { is_group: 0, disabled: 0 },
			}),
		},
		{
			fieldname: "threshold_dozen",
			label: __("Threshold (Dozen)"),
			fieldtype: "Int",
			default: 10,
		},
	],
};
