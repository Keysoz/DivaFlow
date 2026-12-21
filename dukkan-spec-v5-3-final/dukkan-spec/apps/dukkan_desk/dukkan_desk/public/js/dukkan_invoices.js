/* Ops Invoices sharing screen (E-18, DEC-97 level 1).
 *
 * Lists recent submitted Sales/Purchase Invoices and Payment Entries the
 * signed-in user may read, with Print / Download PDF / Open in WhatsApp
 * actions. The wa.me link and ready message come from
 * dukkan_guard.share.invoice_share; this file only draws the lists.
 */
(function () {
	"use strict";

	function esc(value) {
		return frappe.utils.escape_html(value == null ? "" : String(value));
	}

	const HEADINGS = {
		"Sales Invoice": () => __("Sales Invoices"),
		"Purchase Invoice": () => __("Purchase Invoices"),
		"Payment Entry": () => __("Payment Receipts"),
	};

	window.dukkan_invoices = {
		render(wrapper) {
			const page = frappe.ui.make_app_page({
				parent: wrapper,
				title: __("Share Invoices"),
				single_column: true,
			});
			const $body = $('<div class="dukkan-settings"></div>').appendTo(page.body);
			const $controls = $(
				'<div class="dukkan-invoices-controls">' +
					'<label class="dukkan-ops-field"><span>' +
					esc(__("Message Language")) +
					'</span><select class="form-control dukkan-invoices-language">' +
					'<option value="ar">' +
					esc(__("Arabic")) +
					"</option>" +
					'<option value="en">' +
					esc(__("English")) +
					"</option></select></label>" +
					'<button type="button" class="btn btn-default btn-sm dukkan-invoices-refresh">' +
					esc(__("Refresh")) +
					"</button></div>"
			).appendTo($body);
			const $lists = $('<div class="dukkan-invoices-lists"></div>').appendTo($body);

			function print_url(doctype, row) {
				return (
					"/printview?doctype=" +
					encodeURIComponent(doctype) +
					"&name=" +
					encodeURIComponent(row.name) +
					"&format=" +
					encodeURIComponent(row.print_format) +
					"&no_letterhead=1"
				);
			}

			function pdf_url(doctype, row) {
				return (
					"/api/method/frappe.utils.print_format.download_pdf?doctype=" +
					encodeURIComponent(doctype) +
					"&name=" +
					encodeURIComponent(row.name) +
					"&format=" +
					encodeURIComponent(row.print_format) +
					"&no_letterhead=1"
				);
			}

			function party_of(doctype, row) {
				if (doctype === "Payment Entry") return row.party || "";
				return row.customer || row.supplier || "";
			}

			function amount_of(doctype, row) {
				return doctype === "Payment Entry" ? row.paid_amount : row.grand_total;
			}

			function render(data) {
				$lists.empty();
				const documents = (data && data.documents) || {};
				const doctypes = Object.keys(documents);
				if (!doctypes.length) {
					$(
						'<div class="text-muted">' +
							esc(__("No submitted documents you can read are available to share.")) +
							"</div>"
					).appendTo($lists);
					return;
				}
				doctypes.forEach(function (doctype) {
					const heading = (HEADINGS[doctype] || (() => doctype))();
					const $section = $(
						'<section class="dukkan-ops-section"><h3>' + esc(heading) + "</h3></section>"
					).appendTo($lists);
					const rows = documents[doctype]
						.map(function (row) {
							return (
								"<tr><td>" +
								esc(row.name) +
								"</td><td>" +
								esc(row.posting_date || "") +
								"</td><td>" +
								esc(party_of(doctype, row)) +
								"</td><td>" +
								esc(amount_of(doctype, row)) +
								"</td><td>" +
								(row.outstanding_amount != null ? esc(row.outstanding_amount) : "") +
								"</td><td></td></tr>"
							);
						})
						.join("");
					const $table = $(
						'<div class="table-responsive"><table class="table table-sm"><thead><tr><th>' +
							esc(__("Document")) +
							"</th><th>" +
							esc(__("Date")) +
							"</th><th>" +
							esc(__("Party")) +
							"</th><th>" +
							esc(__("Amount")) +
							"</th><th>" +
							esc(__("Outstanding")) +
							"</th><th>" +
							esc(__("Share")) +
							"</th></tr></thead><tbody>" +
							rows +
							"</tbody></table></div>"
					).appendTo($section);
					documents[doctype].forEach(function (row, index) {
						const $cell = $table.find("tbody tr").eq(index).find("td").last();
						const $print = $(
							'<a class="btn btn-default btn-sm" target="_blank" href="' +
								esc(print_url(doctype, row)) +
								'">' +
								esc(__("Print")) +
								"</a>"
						).appendTo($cell);
						$(
							'<a class="btn btn-default btn-sm" target="_blank" href="' +
								esc(pdf_url(doctype, row)) +
								'">' +
								esc(__("Download PDF")) +
								"</a>"
						).appendTo($cell);
						const $wa = $(
							'<button type="button" class="btn btn-default btn-sm">' +
								esc(__("Open in WhatsApp")) +
								"</button>"
						).appendTo($cell);
						$wa.on("click", function () {
							frappe
								.xcall("dukkan_guard.share.invoice_share", {
									doctype: doctype,
									name: row.name,
									language: $controls.find(".dukkan-invoices-language").val(),
								})
								.then(function (share) {
									if (share && share.wa_link) window.open(share.wa_link, "_blank");
								})
								.catch(function (error) {
									frappe.msgprint({
										title: __("Open in WhatsApp"),
										message: (error && error.message) || __("Could not prepare the WhatsApp message."),
										indicator: "red",
									});
								});
						});
						$print.attr("title", row.name);
					});
				});
			}

			function load() {
				$lists.empty();
				frappe
					.xcall("dukkan_guard.share.list_shareable_documents", { limit: 25 })
					.then(render)
					.catch(function () {
						$lists.html(
							'<div class="text-danger">' +
								esc(__("Could not load the invoices list.")) +
								"</div>"
						);
					});
			}

			$controls.find(".dukkan-invoices-refresh").on("click", load);
			load();
		},
	};
})();
