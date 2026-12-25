/* Dukkan Desk: Pay button on Customer and Supplier forms (DEC-144).
 *
 * One amount is allocated oldest-invoice-first across the party's unpaid
 * invoices in a single submitted Payment Entry. This file only draws the
 * button and dialog; the allocation, permissions and posting live in
 * dukkan_guard.desk_api, and the ladder itself is the pure rule in
 * rules-engine. Nothing is posted until Pay is pressed, and a payment is
 * never marked verified here (payment_reviewer stays a human step).
 */
(function () {
	"use strict";

	const SUMMARY_METHOD = "dukkan_guard.desk_api.party_payment_summary";
	const PREVIEW_METHOD = "dukkan_guard.desk_api.preview_party_payment";
	const PAY_METHOD = "dukkan_guard.desk_api.pay_party";
	const DEFAULT_PAYMENT_MODE = "نقدي";

	function esc(value) {
		return frappe.utils.escape_html(value == null ? "" : String(value));
	}

	function money(value, currency) {
		return format_currency(
			flt(value),
			currency || frappe.defaults.get_default("currency") || "EGP"
		);
	}

	function default_payment_mode() {
		const boot = frappe.boot && frappe.boot.dukkan;
		return (boot && boot.default_payment_mode) || DEFAULT_PAYMENT_MODE;
	}

	function is_saved(frm) {
		return Boolean(frm && frm.doc && frm.doc.name && !frm.doc.__islocal);
	}

	function request_token() {
		return (
			"dukkan" +
			Date.now().toString(36) +
			Math.random().toString(36).slice(2, 10)
		);
	}

	function open_party_pay_dialog(frm, summary, party_type) {
		const companies = summary.companies || [];
		const default_company = companies.length === 1 ? companies[0].company : "";
		const token = request_token();
		let preview_timer = null;

		const company_total = (company) => {
			// Net of unallocated advances: the most that can still be paid
			// in cash (DEC-144 amendment, matches the GL party balance).
			const row = companies.find((entry) => entry.company === company);
			if (!row) return 0;
			return row.net_outstanding != null
				? flt(row.net_outstanding)
				: flt(row.total_outstanding);
		};
		const company_currency = (company) => {
			const row = companies.find((entry) => entry.company === company);
			return row ? row.currency : "";
		};

		const fields = [];
		if (companies.length > 1) {
			fields.push({
				fieldname: "company",
				label: __("Company"),
				fieldtype: "Link",
				options: "Company",
				reqd: 1,
			});
		}
		fields.push(
			{
				fieldname: "amount",
				label: __("Amount to pay"),
				fieldtype: "Currency",
				reqd: 1,
			},
			{
				fieldname: "mode_of_payment",
				label: __("Mode of Payment"),
				fieldtype: "Link",
				options: "Mode of Payment",
				reqd: 1,
				default: default_payment_mode(),
			},
			{
				fieldname: "reference_no",
				label: __("Reference No"),
				fieldtype: "Data",
				description: __("Leave blank to generate one"),
			},
			{
				fieldname: "payment_date",
				label: __("Payment Date"),
				fieldtype: "Date",
				reqd: 1,
				default: frappe.datetime.get_today(),
			},
			{
				fieldname: "party_pay_preview",
				label: __("Allocation preview"),
				fieldtype: "HTML",
			}
		);

		const render_preview = (data) => {
			const currency = data.currency || "";
			const rows = (data.allocations || [])
				.map(
					(row) =>
						"<tr>" +
						`<td>${esc(row.invoice)}</td>` +
						`<td>${esc(row.posting_date)}</td>` +
						`<td>${esc(row.due_date)}</td>` +
						`<td class="text-right">${esc(money(row.outstanding, currency))}</td>` +
						`<td class="text-right">${esc(money(row.advance_allocated, currency))}</td>` +
						`<td class="text-right"><strong>${esc(money(row.allocated, currency))}</strong></td>` +
						`<td class="text-right">${esc(money(row.remaining_after, currency))}</td>` +
						"</tr>"
				)
				.join("");
			let totals_line =
				__("Total outstanding") + ": " + money(data.total_outstanding, currency);
			if (flt(data.unallocated_total) > 0) {
				totals_line +=
					" · " +
					__("Unallocated payments: {0}", [money(data.unallocated_total, currency)]) +
					" · " +
					__("Net outstanding: {0}", [money(data.net_outstanding, currency)]);
			}
			let html =
				`<div class="text-muted small" style="margin-bottom: 6px;">${esc(totals_line)}</div>` +
				(flt(data.unallocated_total) > 0
					? `<div class="text-muted small" style="margin-bottom: 6px;">${esc(
							__("Existing unallocated payments will be applied to the oldest invoices first.")
						)}</div>`
					: "") +
				'<div class="table-responsive"><table class="table table-sm table-bordered">' +
				"<thead><tr>" +
				`<th>${esc(__("Invoice"))}</th>` +
				`<th>${esc(__("Posting Date"))}</th>` +
				`<th>${esc(__("Due Date"))}</th>` +
				`<th class="text-right">${esc(__("Outstanding"))}</th>` +
				`<th class="text-right">${esc(__("Applied from unallocated payments"))}</th>` +
				`<th class="text-right">${esc(__("Allocation"))}</th>` +
				`<th class="text-right">${esc(__("Remaining after payment"))}</th>` +
				"</tr></thead>" +
				`<tbody>${rows}</tbody></table></div>`;
			if ((data.skipped || []).length) {
				html += `<div class="text-muted small">${esc(
					__("Some invoices are skipped because their currency differs from the company currency.")
				)}</div>`;
			}
			if (flt(data.credit_notes_count) > 0) {
				html += `<div class="text-muted small">${esc(
					__("Credit notes are settled separately and are not included.")
				)}</div>`;
			}
			dialog.fields_dict.party_pay_preview.$wrapper.html(html);
		};

		const refresh_preview = () => {
			const company =
				companies.length > 1
					? dialog.get_value("company")
					: default_company;
			if (!company) {
				dialog.fields_dict.party_pay_preview.$wrapper.html(
					`<div class="text-muted small">${esc(__("Select a company to preview the allocation."))}</div>`
				);
				return;
			}
			frappe
				.xcall(PREVIEW_METHOD, {
					party_type: party_type,
					party: frm.doc.name,
					company: company,
					amount: flt(dialog.get_value("amount")) || 0,
				})
				.then(render_preview)
				.catch(() => {
					dialog.fields_dict.party_pay_preview.$wrapper.html(
						`<div class="text-muted small">${esc(__("Could not load the allocation preview."))}</div>`
					);
				});
		};

		const schedule_preview = () => {
			if (preview_timer) clearTimeout(preview_timer);
			preview_timer = setTimeout(refresh_preview, 350);
		};

		const dialog = new frappe.ui.Dialog({
			title: __("Pay {0}", [frm.doc.name]),
			fields: fields,
			primary_action_label: __("Pay"),
			primary_action(values) {
				const company =
					companies.length > 1 ? values.company : default_company;
				const amount = flt(values.amount);
				const total = company_total(company);
				if (amount < 0 || amount > total + 0.005) {
					frappe.msgprint(
						__("Enter an amount between 0 and {0}", [
							money(total, company_currency(company)),
						])
					);
					return;
				}
				dialog.disable_primary_action();
				frappe.dom.freeze(__("Creating the payment..."));
				frappe
					.xcall(PAY_METHOD, {
						party_type: party_type,
						party: frm.doc.name,
						company: company,
						amount: amount,
						mode_of_payment: values.mode_of_payment,
						reference_no: values.reference_no || "",
						reference_date: values.payment_date || frappe.datetime.get_today(),
						request_token: token,
					})
					.then((result) => {
						dialog.hide();
						if (result.payment_entry) {
							const link =
								'<a href="/desk/payment-entry/' +
								encodeURIComponent(result.payment_entry) +
								'">' +
								esc(result.payment_entry) +
								"</a>";
							frappe.show_alert({
								message: __("Payment {0} submitted.", [link]),
								indicator: "green",
							});
						} else {
							frappe.show_alert({
								message: __("Unallocated payments applied."),
								indicator: "green",
							});
						}
						frm.reload_doc();
					})
					.catch((error) => {
						dialog.enable_primary_action();
						frappe.msgprint({
							title: __("Payment failed"),
							message:
								(error && (error.message || error._server_messages)) ||
								String(error),
							indicator: "red",
						});
					})
					.finally(() => frappe.dom.unfreeze());
			},
		});

		dialog.show();
		if (companies.length > 1) {
			dialog.fields_dict.company.$input.on("change", schedule_preview);
		}
		dialog.fields_dict.amount.$input.on("input", schedule_preview);
		setTimeout(() => dialog.fields_dict.amount.$input.trigger("focus"), 150);
		refresh_preview();
		// The amount default settles after show(); refresh again so the first
		// preview does not render the zero-amount ladder.
		setTimeout(refresh_preview, 600);
	}

	function add_party_pay_button(frm, party_type) {
		if (!is_saved(frm)) return;
		frappe
			.xcall(SUMMARY_METHOD, { party_type: party_type, party: frm.doc.name })
			.then((summary) => {
				if (!summary || !summary.can_pay) return;
				if (flt(summary.total_outstanding) <= 0) return;
				frm.add_custom_button(__("Pay"), () =>
					open_party_pay_dialog(frm, summary, party_type)
				);
			})
			.catch(() => {
				// The button is an enhancement; a failed summary must never
				// break the stock Customer/Supplier form.
			});
	}

	frappe.ui.form.on("Customer", {
		refresh(frm) {
			add_party_pay_button(frm, "Customer");
		},
	});

	frappe.ui.form.on("Supplier", {
		refresh(frm) {
			add_party_pay_button(frm, "Supplier");
		},
	});
})();
