// Opening Balances page (DEC-183).
//
// Posts a party opening balance through the governed
// dukkan_guard.desk_api.post_opening_balance endpoint: a submitted Journal
// Entry against Opening Balance Equity. No fake invoice or stock entry is
// created. The same endpoint backs the Add Opening Balance buttons on the
// Customer/Supplier forms.
frappe.pages["dukkan-opening-balances"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __("Opening Balances"),
		single_column: true,
	});
	const $page = $(`
		<div class="dukkan-opening-balances" style="max-width:640px;margin:0 auto;padding:16px">
			<p class="text-muted">${__(
				"Record what a customer already owed you, or what you already owed a supplier, before this system started. Each entry posts a balanced Journal Entry against Opening Balance Equity — no invoice or stock is created."
			)}</p>
			<div class="ob-fields"></div>
			<div class="ob-msg" style="margin-top:12px"></div>
		</div>`);
	page.body.append($page);

	const fields = [
		{
			fieldname: "party_type",
			label: __("Party Type"),
			fieldtype: "Select",
			options: "Customer\nSupplier",
			default: "Customer",
			reqd: 1,
		},
		{
			fieldname: "party",
			label: __("Customer"),
			fieldtype: "Link",
			options: "Customer",
			reqd: 1,
		},
		{
			fieldname: "opening_balance",
			label: __("Amount Owed"),
			fieldtype: "Currency",
			reqd: 1,
			description: __("Enter a positive amount; the party type decides receivable vs payable."),
		},
		{
			fieldname: "posting_date",
			label: __("Posting Date"),
			fieldtype: "Date",
			default: frappe.datetime.get_today(),
			reqd: 1,
		},
		{
			fieldname: "description",
			label: __("Description"),
			fieldtype: "Text",
		},
	];
	const controls = {};
	fields.forEach((df) => {
		const control = frappe.ui.form.make_control({
			df,
			parent: $page.find(".ob-fields"),
			render_input: true,
		});
		control._dukkan_df = df;
		controls[df.fieldname] = control;
	});
	controls.party_type.df.onchange = () => {
		const party_type = controls.party_type.get_value();
		const party = controls.party;
		party.df.options = party_type;
		party.df.label = party_type === "Supplier" ? __("Supplier") : __("Customer");
		party.set_value("");
		party.refresh_input();
	};
	const $msg = $page.find(".ob-msg");
	const set_msg = (message, is_fail) => {
		$msg.text(message || "").toggleClass("text-danger", !!is_fail);
	};

	page.set_primary_action(__("Create Opening Entry"), function () {
		const party_type = controls.party_type.get_value();
		const party_name = controls.party.get_value();
		const amount = flt(controls.opening_balance.get_value());
		const posting_date = controls.posting_date.get_value();
		const description = controls.description.get_value() || "";
		set_msg("");
		if (!party_name) {
			frappe.msgprint(__("Select a {0} first.").format(party_type));
			return;
		}
		if (!(amount > 0)) {
			frappe.msgprint(__("Enter an amount greater than zero."));
			return;
		}
		frappe.dom.freeze(__("Creating opening balance entry..."));
		frappe
			.call({
				method: "dukkan_guard.desk_api.post_opening_balance",
				args: {
					party_type,
					party_name,
					opening_balance: amount,
					posting_date,
					description,
				},
			})
			.then((r) => {
				const result = (r && r.message) || {};
				const entry = result.journal_entry || result.name || result;
				set_msg(__("Opening balance entry {0} created", [entry]));
				frappe.show_alert({
					message: __("Opening balance entry {0} created", [entry]),
					indicator: "green",
				});
				frappe.set_route("Form", "Journal Entry", entry);
			})
			.catch((err) => {
				set_msg(
					__("Could not create opening balance entry") +
						": " +
						((err && (err.message || err._server_messages)) || String(err)),
					true
				);
			})
			.finally(() => frappe.dom.unfreeze());
	});
};
