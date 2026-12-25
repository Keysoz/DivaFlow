/* Dukkan counter Ops page (E-13/E-10, DEC-148).
 *
 * One Desk page for the daily counter operations: item labels (dozen and
 * piece), Receive (Purchase Invoice with Update Stock), Transfer (Stock
 * Entry, optionally via Goods In Transit), Count (Stock Reconciliation),
 * Collect (party payment through the DEC-144 endpoints) and Expenses
 * (marked Journal Entry with an optional receipt). The page only draws
 * forms; dukkan_guard.ops_api / desk_api own validation and permissions.
 */
(function () {
	"use strict";

	function esc(value) {
		return frappe.utils.escape_html(value == null ? "" : String(value));
	}

	function alert_ok(message) {
		frappe.show_alert({ message: message, indicator: "green" }, 8);
	}

	function options_html(values, selected) {
		return (values || [])
			.map(function (value) {
				let item_value;
				let text;
				if (typeof value === "string") {
					item_value = value;
					text = value;
				} else if (value && Object.prototype.hasOwnProperty.call(value, "value")) {
					item_value = value.value;
					text = value.label == null ? value.value : value.label;
				} else {
					item_value = (value && (value.name || value.label)) || "";
					text = item_value;
				}
				const sel = item_value === selected ? " selected" : "";
				return '<option value="' + esc(item_value) + '"' + sel + ">" + esc(text) + "</option>";
			})
			.join("");
	}

	function read_file_base64(file) {
		return new Promise(function (resolve, reject) {
			const reader = new FileReader();
			reader.onload = function () {
				const data_url = String(reader.result || "");
				resolve(data_url.slice(data_url.indexOf(",") + 1));
			};
			reader.onerror = function () {
				reject(new Error("read failed"));
			};
			reader.readAsDataURL(file);
		});
	}

	function request_token() {
		return "dukkan" + Date.now().toString(36) + Math.random().toString(36).slice(2, 10);
	}

	function line_row(container, with_rate, get_warehouse) {
		const row = $(
			'<div class="dukkan-ops-line">' +
				'<input type="text" class="form-control dukkan-ops-item" placeholder="' +
				esc(__("Item Code")) +
				'">' +
				'<input type="number" step="any" min="0" class="form-control dukkan-ops-qty" placeholder="' +
				esc(__("Qty (دستة)")) +
				'">' +
				'<select class="form-control dukkan-ops-uom" dir="ltr" aria-label="' +
					esc(__("UOM")) +
				'"><option value=""></option><option value="دستة">' +
					esc(__("دستة")) +
				'</option><option value="قطعة">' +
					esc(__("قطعة")) +
				"</option></select>" +
				(with_rate
					? '<input type="number" step="any" min="0" class="form-control dukkan-ops-rate" placeholder="' +
                      esc(__("Rate / دستة")) +
                      '">'
					: "") +
				'<button type="button" class="btn btn-default btn-sm dukkan-ops-remove">' +
				esc(__("Remove")) +
				"</button>" +
				"</div>"
		).appendTo(container);
		row.find(".dukkan-ops-remove").on("click", function () {
			row.remove();
		});
		// OPS-03: debounced item/barcode picker; re-scanning an existing
		// item increments its line instead of duplicating it.
		const $item_input = row.find(".dukkan-ops-item");
		const $hint = $('<div class="dukkan-ops-item-hint"></div>').appendTo(row);
		let picker_timer = null;
		let picker_results = [];
		function close_picker() { picker_results = []; $hint.empty(); }
		function pick_item(result) {
			const code = result.item_code;
			let duplicate = null;
			container.find(".dukkan-ops-line").each(function () {
				if (this !== row[0] && $(this).find(".dukkan-ops-item").val() === code) duplicate = $(this);
			});
			close_picker();
			if (duplicate) {
				const $qty = duplicate.find(".dukkan-ops-qty");
				const current = parseFloat($qty.val() || "0");
				$qty.val(String((isNaN(current) ? 0 : current) + 1));
				row.remove();
				$qty.trigger("focus").trigger("select");
				return;
			}
			$item_input.val(code);
			$hint.text((result.item_name || "") + " \u00b7 " + __("On hand") + " " + (result.warehouse_qty || "0") + " " + (result.stock_uom || ""));
			row.find(".dukkan-ops-qty").trigger("focus");
		}
		$item_input.on("input", function () {
			const query = $item_input.val().trim();
			if (picker_timer) clearTimeout(picker_timer);
			if (query.length < 2) { close_picker(); return; }
			picker_timer = setTimeout(function () {
				frappe.xcall("dukkan_guard.ops_api.ops_item_lookup", { query: query, warehouse: get_warehouse ? get_warehouse() || "" : "" })
					.then(function (data) {
						picker_results = data.items || [];
						$hint.empty();
						picker_results.forEach(function (result) {
							const $pick = $('<button type="button" class="btn btn-default btn-sm dukkan-ops-pick">' + esc(result.item_name || result.item_code) + " \u2014 " + esc(result.item_code) + " \u00b7 " + esc(__("On hand")) + " " + esc(result.warehouse_qty || "0") + " " + esc(result.stock_uom || "") + " \u00b7 " + esc(result.selling_price || "") + " " + esc(result.selling_uom || "") + "</button>").appendTo($hint);
							$pick.on("mousedown", function (event) { event.preventDefault(); pick_item(result); });
						});
					});
			}, 250);
		});
		$item_input.on("keydown", function (event) {
			if (event.key === "Enter" && picker_results.length) { event.preventDefault(); pick_item(picker_results[0]); }
		});
		return row;
	}

	function collect_lines(container, with_rate) {
		const lines = [];
		container.find(".dukkan-ops-line").each(function () {
			const item = $(this).find(".dukkan-ops-item").val();
			const qty = $(this).find(".dukkan-ops-qty").val();
			if (!item || qty === "") return;
			const line = { item_code: item.trim(), qty: qty };
			const line_uom = $(this).find(".dukkan-ops-uom").val();
			if (line_uom) line.uom = line_uom;
			if (with_rate) line.rate = $(this).find(".dukkan-ops-rate").val();
			lines.push(line);
		});
		return lines;
	}

	function barcode_svg(spans, modules_len) {
		if (!spans || !spans.length) return "";
		const rects = spans
			.map(function (span) {
				return (
					'<rect x="' +
					(span[0] + 10) +
					'" y="0" width="' +
					span[1] +
					'" height="24" fill="#000"></rect>'
				);
			})
			.join("");
		return (
			'<svg class="dukkan-label-svg" viewBox="0 0 ' +
			(modules_len + 20) +
			' 26" preserveAspectRatio="none">' +
			rects +
			"</svg>"
		);
	}

	window.dukkan_ops = {
		render(wrapper) {
			const page = frappe.ui.make_app_page({
				parent: wrapper,
				title: __("Inventory Operations"),
				single_column: true,
			});
			const $body = $('<div class="dukkan-settings dukkan-ops"></div>').appendTo(page.body);
			const $print = $('<div id="dukkan-ops-print"></div>').appendTo($body);
			let options = null;
			let label_codes = [];

						// OPS-01: tabbed shell, remembered per user, hash deep-linkable.
			const OPS_TABS = [
				{ id: "overview", label: __("Overview") },
				{ id: "receive", label: __("Receive purchase") },
				{ id: "transfer", label: __("Transfer stock") },
				{ id: "count", label: __("Count stock") },
				{ id: "collect", label: __("Collect payment") },
				{ id: "expenses", label: __("Expenses") },
				{ id: "labels", label: __("Labels") },
			];
			const $tabbar = $('<div class="dukkan-ops-tabs" role="tablist"></div>').appendTo($body);
			const panels = {};
			const tab_buttons = {};
			let current_tab = "overview";
			function show_tab(id) {
				if (!panels[id]) id = "overview";
				current_tab = id;
				OPS_TABS.forEach(function (tab) {
					const active = tab.id === id;
					if (active) panels[tab.id].show(); else panels[tab.id].hide();
					tab_buttons[tab.id].toggleClass("active", active);
					tab_buttons[tab.id].attr("aria-selected", active ? "true" : "false");
				});
				try {
					localStorage.setItem("dukkan-ops-tab:" + frappe.session.user, id);
					history.replaceState(null, "", "#" + id);
				} catch (e) { /* storage unavailable: tabs still work */ }
			}
			OPS_TABS.forEach(function (tab) {
				const $btn = $('<button type="button" role="tab" class="dukkan-ops-tab">' + esc(tab.label) + "</button>").appendTo($tabbar);
				tab_buttons[tab.id] = $btn;
				panels[tab.id] = $('<div class="dukkan-ops-panel"></div>').appendTo($body);
				$btn.on("click", function () { show_tab(tab.id); });
			});

function section(title, tab_id) {
				const $s = $(
					'<section class="dukkan-ops-section"><h3>' + esc(title) + "</h3></section>"
				).appendTo(panels[tab_id] || panels.overview);
				return $s;
			}

			function field(label, control_html) {
				return (
					'<label class="dukkan-ops-field"><span>' +
					esc(label) +
					"</span>" +
					control_html +
					"</label>"
				);
			}

			function text_input(cls, placeholder) {
				return (
					'<input type="text" class="form-control ' +
					cls +
					'" placeholder="' +
					esc(placeholder || "") +
					'">'
				);
			}

			// ---- Labels -------------------------------------------------
						// ---- Overview (OPS-07) --------------------------------------------
			const $overview = section(__("Overview"), "overview");
			const $overview_body = $('<div class="dukkan-ops-overview">' + esc(__("Loading...")) + "</div>").appendTo($overview);
			function load_overview() {
				frappe.xcall("dukkan_guard.ops_api.ops_overview", {}).then(function (data) {
					function card(label, value) {
						return '<div class="dukkan-ops-card"><span>' + esc(label) + "</span><strong>" + esc(value) + "</strong></div>";
					}
					function rows_html(rows, render_row) { return (rows || []).map(render_row).join(""); }
					$overview_body.html(
						'<div class="dukkan-ops-cards">' +
							card(__("Received today"), (data.received_count || 0) + " \u00b7 " + (data.received_total || "0")) +
							card(__("Collected today"), data.collected_total || "0") +
							card(__("Transfers today"), (data.transfers || []).length) +
							card(__("Counts today"), (data.counts || []).length) +
						"</div>" +
						"<h4>" + esc(__("Recent activity")) + "</h4>" +
						((data.recent || []).length ? '<ul class="dukkan-ops-recent">' + rows_html(data.recent, function (row) { return "<li>" + esc(row.subject) + " <small>" + esc(row.creation) + "</small></li>"; }) + "</ul>" : '<p class="text-muted">' + esc(__("No operations today yet")) + "</p>") +
						"<h4>" + esc(__("Low stock")) + "</h4>" +
						((data.low_stock || []).length ? '<ul class="dukkan-ops-recent">' + rows_html(data.low_stock, function (row) { return "<li>" + esc(row.item_code) + " \u00b7 " + esc(row.warehouse) + " \u00b7 " + esc(row.available_qty) + " / " + esc(row.reorder_qty) + "</li>"; }) + "</ul>" : '<p class="text-muted">' + esc(__("No low stock")) + "</p>") +
						"<h4>" + esc(__("In transit")) + " (" + esc(data.in_transit_warehouse || "") + ")</h4>" +
						((data.in_transit || []).length ? '<ul class="dukkan-ops-recent">' + rows_html(data.in_transit, function (row) { return "<li>" + esc(row.item_code) + " \u00b7 " + esc(row.qty) + "</li>"; }) + "</ul>" : '<p class="text-muted">' + esc(__("Nothing in transit")) + "</p>")
					);
				}).catch(function () {
					$overview_body.html('<div class="text-danger">' + esc(__("Could not load the overview.")) + "</div>");
				});
			}

const $labels = section(__("Labels"), "labels");
			const $label_search = $(
				'<div class="dukkan-ops-row">' +
					field(__("Search items"), text_input("dukkan-ops-label-query")) +
					'<button type="button" class="btn btn-default btn-sm dukkan-ops-label-search">' +
					esc(__("Search")) +
					"</button>" +
					'<label class="dukkan-ops-field"><span>' +
					esc(__("Label size")) +
					'</span><select class="form-control dukkan-ops-label-size" dir="ltr"><option value="58mm">58mm</option><option value="38mm">38mm</option></select></label>' +
					'<button type="button" class="btn btn-primary btn-sm dukkan-ops-label-print">' +
					esc(__("Print Labels")) +
					"</button>" +
					"</div>" +
					'<div class="dukkan-ops-results"></div>' +
					'<div class="dukkan-ops-selected"></div>'
			).appendTo($labels);
			const $results = $label_search.filter(".dukkan-ops-results");
			const $selected = $label_search.filter(".dukkan-ops-selected");

			function render_selected() {
				$selected.empty();
				if (!label_codes.length) return;
				label_codes.forEach(function (code) {
					$(
						"<div>" +
							esc(__("Selected for labels")) +
							": " +
							esc(code) +
							' <input type="number" min="1" value="1" class="form-control dukkan-ops-label-qty" dir="ltr" data-code="' +
							esc(code) +
							'">' +
						"</div>"
					).appendTo($selected);
				});
			}

			$labels.find(".dukkan-ops-label-search").on("click", function () {
				const query = $labels.find(".dukkan-ops-label-query").val();
				frappe
					.xcall("dukkan_guard.desk_api.global_search", { query: query || "" })
					.then(function (results) {
						$results.empty();
						(results || [])
							.filter(function (r) {
								return r.doctype === "Item";
							})
							.forEach(function (r) {
								const $row = $(
									'<div class="dukkan-ops-result"><span>' +
										esc(r.title || r.name) +
										" — " +
										esc(r.name) +
										"</span></div>"
								).appendTo($results);
								const $btn = $(
									'<button type="button" class="btn btn-default btn-sm">' +
										esc(__("Add")) +
										"</button>"
								).appendTo($row);
								$btn.on("click", function () {
									if (!label_codes.includes(r.name)) label_codes.push(r.name);
									render_selected();
								});
							});
					})
					.catch(function () {
						$results.html(
							'<div class="text-danger">' + esc(__("Could not search items.")) + "</div>"
						);
					});
			});

			$labels.find(".dukkan-ops-label-print").on("click", function () {
				if (!label_codes.length) {
					frappe.show_alert({ message: __("Search and add at least one item"), indicator: "orange" });
					return;
				}
				frappe
					.xcall("dukkan_guard.ops_api.ops_labels_data", {
						items_json: JSON.stringify(
							label_codes.map(function (code) {
								const qty = parseInt(($labels.find('.dukkan-ops-label-qty[data-code="' + code + '"]').val() || "1"), 10);
									return { item_code: code, qty: qty > 0 ? qty : 1 };
							})
						),
					})
					.then(function (data) {
						$print.empty();
						const label_size = $labels.find(".dukkan-ops-label-size").val() || "58mm";
						(data.labels || []).forEach(function (label) {
							const barcodes = label.barcodes || [];
							const variants = [
								{ price: label.price_dozen, uom: __("دستة"), match_uom: ["دستة", "Dozen"] },
								{ price: label.price_nos, uom: __("قطعة"), match_uom: ["قطعة", "Nos"] },
							];
							const copies = Math.max(1, parseInt(label.qty || "1", 10) || 1);
							for (let copy_index = 0; copy_index < copies; copy_index++) {
							variants.forEach(function (variant) {
								// DEC-175 fix: show the barcode whose UOM matches this
								// price variant (دستة vs قطعة), falling back to the first.
								const barcode = barcodes.filter(function (b) { return variant.match_uom.indexOf(b.uom) !== -1; })[0]
									|| barcodes[0] || { code: "", spans: [] };
								const modules_len = barcode.spans && barcode.spans.length ? Math.max.apply(null, barcode.spans.map(function (span) { return span[0] + span[1]; })) : 0;
								$(
									'<div class="dukkan-label-card" style="width:' + esc(label_size) + '">' +
										'<div class="dukkan-label-name">' +
										esc(label.item_name) +
										"</div>" +
										'<div class="dukkan-label-code">' +
										esc(label.catalog_code || label.item_code) +
										" · " +
										esc(variant.uom) +
										"</div>" +
										barcode_svg(barcode.spans, modules_len) +
										'<div class="dukkan-label-barcode">' +
										esc(barcode.code || "") +
										"</div>" +
										'<div class="dukkan-label-price">' +
										esc(variant.price) +
										"</div>" +
										"</div>"
								).appendTo($print);
							 }); }
						});
						document.body.classList.add("dukkan-printing-labels");
						$print.append("<style>@page { size: " + label_size + " auto; margin: 0; }</style>");
						window.print();
						setTimeout(function () {
							document.body.classList.remove("dukkan-printing-labels");
						}, 800);
					});
			});

			// ---- Receive ------------------------------------------------
			const $receive = section(__("Receive purchase"), "receive");
			const $receive_form = $(
				'<div class="dukkan-ops-row">' +
					field(__("Supplier"), '<select class="form-control dukkan-ops-rec-supplier"></select>') +
					field(__("Warehouse"), '<select class="form-control dukkan-ops-rec-warehouse"></select>') +
					field(__("Supplier Invoice No"), text_input("dukkan-ops-rec-bill")) +
					"</div>" +
					'<div class="dukkan-ops-lines"></div>' +
					'<div class="dukkan-ops-row">' +
					'<button type="button" class="btn btn-default btn-sm dukkan-ops-rec-add">' +
					esc(__("Add line")) +
					"</button></div>" +
					'<div class="dukkan-ops-row">' +
					field(__("Payment Mode"), '<select class="form-control dukkan-ops-rec-mode"></select>') +
					field(__("Paid Amount"), text_input("dukkan-ops-rec-paid")) +
					field(__("Reference No"), text_input("dukkan-ops-rec-ref")) +
					'<button type="button" class="btn btn-primary btn-sm dukkan-ops-rec-submit">' +
					esc(__("Receive")) +
					"</button></div>"
			).appendTo($receive);
			const $rec_lines = $receive_form.filter(".dukkan-ops-lines");
			const $rec_total = $('<div class="dukkan-ops-total"></div>').appendTo($receive_form);
			$rec_total.insertAfter($rec_lines);
			function refresh_receive_total() {
				let total = 0;
				$rec_lines.find(".dukkan-ops-line").each(function () {
					const qty = parseFloat($(this).find(".dukkan-ops-qty").val() || "0");
					const rate = parseFloat($(this).find(".dukkan-ops-rate").val() || "0");
					if (!isNaN(qty) && !isNaN(rate)) total += qty * rate;
				});
				$rec_total.text(__("Total") + " " + total.toFixed(2));
			}
			$rec_lines.on("input change", refresh_receive_total);
			refresh_receive_total();
			line_row($rec_lines, true, function () { return $receive_form.find(".dukkan-ops-rec-warehouse").val(); });
			$receive_form.filter(".dukkan-ops-rec-add").on("click", function () {
				line_row($rec_lines, true, function () { return $receive_form.find(".dukkan-ops-rec-warehouse").val(); });
			});
			$receive_form.filter(".dukkan-ops-rec-submit").on("click", function () {
				const $submit_btn = $(this).prop("disabled", true);
				setTimeout(function () { $submit_btn.prop("disabled", false); }, 10000);
				frappe
					.xcall("dukkan_guard.ops_api.receive_purchase", {
						supplier: $receive_form.find(".dukkan-ops-rec-supplier").val(),
						warehouse: $receive_form.find(".dukkan-ops-rec-warehouse").val(),
						bill_no: $receive_form.find(".dukkan-ops-rec-bill").val() || "",
						items_json: JSON.stringify(collect_lines($rec_lines, true)),
						payment_mode: $receive_form.find(".dukkan-ops-rec-mode").val() || "",
						paid_amount: $receive_form.find(".dukkan-ops-rec-paid").val() || "",
						reference_no: $receive_form.find(".dukkan-ops-rec-ref").val() || "",
						request_token: request_token(),
					})
					.then(function (result) {
						$submit_btn.prop("disabled", false);
						alert_ok(
							__("Received: Purchase Invoice {0}", [
								'<a href="/desk/purchase-invoice/' +
									encodeURIComponent(result.purchase_invoice) +
									'">' +
									esc(result.purchase_invoice) +
									"</a>",
							])
						);
					});
			});

			// ---- Transfer -----------------------------------------------
			const $transfer = section(__("Transfer stock"), "transfer");
			const $transfer_form = $(
				'<div class="dukkan-ops-row">' +
					field(__("From Warehouse"), '<select class="form-control dukkan-ops-tr-from"></select>') +
					field(__("To Warehouse"), '<select class="form-control dukkan-ops-tr-to"></select>') +
					'<label class="dukkan-ops-field"><span>' +
					esc(__("Via Goods In Transit")) +
					'</span><input type="checkbox" class="dukkan-ops-tr-via"></label>' +
					"</div>" +
					'<div class="dukkan-ops-lines"></div>' +
					'<div class="dukkan-ops-row">' +
					'<button type="button" class="btn btn-default btn-sm dukkan-ops-tr-add">' +
					esc(__("Add line")) +
					"</button>" +
					'<button type="button" class="btn btn-primary btn-sm dukkan-ops-tr-submit">' +
					esc(__("Transfer")) +
					"</button></div>"
			).appendTo($transfer);
			const $tr_lines = $transfer_form.filter(".dukkan-ops-lines");
			line_row($tr_lines, false, function () { return $transfer_form.find(".dukkan-ops-tr-from").val(); });
			$transfer_form.filter(".dukkan-ops-tr-add").on("click", function () {
				line_row($tr_lines, false, function () { return $transfer_form.find(".dukkan-ops-tr-from").val(); });
			});
			$transfer_form.filter(".dukkan-ops-tr-submit").on("click", function () {
				const $submit_btn = $(this).prop("disabled", true);
				setTimeout(function () { $submit_btn.prop("disabled", false); }, 10000);
				frappe
					.xcall("dukkan_guard.ops_api.transfer_stock", {
						from_warehouse: $transfer_form.find(".dukkan-ops-tr-from").val(),
						to_warehouse: $transfer_form.find(".dukkan-ops-tr-to").val(),
						items_json: JSON.stringify(collect_lines($tr_lines, false)),
						via_in_transit: $transfer_form.find(".dukkan-ops-tr-via").is(":checked") ? 1 : 0,
						request_token: request_token(),
					})
					.then(function (result) {
						$submit_btn.prop("disabled", false);
						alert_ok(
							__("Transferred: {0}", [
								(result.stock_entries || []).map(esc).join(", "),
							])
						);
					});
			});

			// ---- Count ----------------------------------------------------
			const $count = section(__("Count stock"), "count");
			const $count_form = $(
				'<div class="dukkan-ops-row">' +
					field(__("Warehouse"), '<select class="form-control dukkan-ops-ct-warehouse"></select>') +
					"</div>" +
					'<div class="dukkan-ops-lines"></div>' +
					'<div class="dukkan-ops-row">' +
					'<button type="button" class="btn btn-default btn-sm dukkan-ops-ct-add">' +
					esc(__("Add line")) +
					"</button>" +
					'<button type="button" class="btn btn-primary btn-sm dukkan-ops-ct-submit">' +
					esc(__("Save count")) +
					"</button></div>"
			).appendTo($count);
			const $ct_lines = $count_form.filter(".dukkan-ops-lines");
			const $count_extra = $(
				'<div class="dukkan-ops-row">' +
					field(__("Reason"), '<select class="form-control dukkan-ops-ct-reason"><option value=""></option></select>') +
					'<label class="dukkan-ops-field"><span>' + esc(__("Save as draft")) + '</span><input type="checkbox" class="dukkan-ops-ct-draft"></label>' +
					'<button type="button" class="btn btn-default btn-sm dukkan-ops-ct-preview">' + esc(__("Preview count")) + "</button></div>" +
					'<div class="dukkan-ops-ct-preview-result"></div>'
			).appendTo($count_form);
			const $ct_preview = $count_extra.filter(".dukkan-ops-ct-preview-result");
			$count_extra.find(".dukkan-ops-ct-preview").on("click", function () {
				frappe.xcall("dukkan_guard.ops_api.ops_count_preview", {
					warehouse: $count_form.find(".dukkan-ops-ct-warehouse").val(),
					items_json: JSON.stringify(collect_lines($ct_lines, false)),
				}).then(function (data) {
					const rows = (data.lines || []).map(function (row) {
						const diff = parseFloat(row.difference || "0");
						const cls = diff < 0 ? "dukkan-ops-negative" : diff > 0 ? "dukkan-ops-positive" : "";
						return "<tr><td>" + esc(row.item_name || row.item_code) + "</td><td>" + esc(row.system_qty) + "</td><td>" + esc(row.counted_stock_qty) + '</td><td class="' + cls + '">' + esc(row.difference) + "</td><td>" + esc(row.value_delta) + "</td><td>" + (row.needs_reason ? esc(__("Reason required")) : "") + "</td></tr>";
					}).join("");
					$ct_preview.html('<div class="table-responsive"><table class="table table-sm"><thead><tr><th>' + esc(__("Item")) + "</th><th>" + esc(__("System Qty")) + "</th><th>" + esc(__("Counted")) + "</th><th>" + esc(__("Difference")) + "</th><th>" + esc(__("Value delta")) + "</th><th></th></tr></thead><tbody>" + rows + "</tbody></table></div>");
				});
			});
			line_row($ct_lines, false, function () { return $count_form.find(".dukkan-ops-ct-warehouse").val(); });
			$count_form.filter(".dukkan-ops-ct-add").on("click", function () {
				line_row($ct_lines, false, function () { return $count_form.find(".dukkan-ops-ct-warehouse").val(); });
			});
			$count_form.filter(".dukkan-ops-ct-submit").on("click", function () {
				const $submit_btn = $(this).prop("disabled", true);
				setTimeout(function () { $submit_btn.prop("disabled", false); }, 10000);
				frappe
					.xcall("dukkan_guard.ops_api.count_stock", {
						warehouse: $count_form.find(".dukkan-ops-ct-warehouse").val(),
						items_json: JSON.stringify(collect_lines($ct_lines, false)),
						reason: $count_form.find(".dukkan-ops-ct-reason").val() || "",
						submit: $count_form.find(".dukkan-ops-ct-draft").is(":checked") ? 0 : 1,
						request_token: request_token(),
					})
					.then(function (result) {
						$submit_btn.prop("disabled", false);
						alert_ok(
							__("Count saved: {0}", [
								'<a href="/desk/stock-reconciliation/' +
									encodeURIComponent(result.stock_reconciliation) +
									'">' +
									esc(result.stock_reconciliation) +
									"</a>",
							])
						);
					});
			});

			// ---- Collect --------------------------------------------------
			const $collect = section(__("Collect payment"), "collect");
			const $collect_form = $(
				'<div class="dukkan-ops-row">' +
					field(
						__("Party Type"),
						'<select class="form-control dukkan-ops-co-type">' +
							'<option value="Customer">' +
							esc(__("Customer")) +
							"</option>" +
							'<option value="Supplier">' +
							esc(__("Supplier")) +
							"</option></select>"
					) +
					field(__("Party"), '<select class="form-control dukkan-ops-co-party"></select>') +
					'<button type="button" class="btn btn-default btn-sm dukkan-ops-co-load">' +
					esc(__("Load balance")) +
					"</button></div>" +
					'<div class="dukkan-ops-co-summary"></div>' +
					'<div class="dukkan-ops-row">' +
					field(__("Amount"), text_input("dukkan-ops-co-amount")) +
					field(__("Payment Mode"), '<select class="form-control dukkan-ops-co-mode"></select>') +
					field(__("Reference No"), text_input("dukkan-ops-co-ref")) +
					'<button type="button" class="btn btn-default btn-sm dukkan-ops-co-preview">' +
					esc(__("Preview")) +
					"</button>" +
					'<button type="button" class="btn btn-primary btn-sm dukkan-ops-co-pay">' +
					esc(__("Collect payment")) +
					"</button></div>" +
					'<div class="dukkan-ops-co-preview-result"></div>'
			).appendTo($collect);
			const $co_summary = $collect_form.filter(".dukkan-ops-co-summary");
			const $co_preview = $collect_form.filter(".dukkan-ops-co-preview-result");
			let collect_company = "";

			function fill_collect_parties(selected) {
				const party_type = $collect_form.find(".dukkan-ops-co-type").val();
				const source = !options
					? []
					: party_type === "Supplier"
					? options.suppliers || []
					: options.customers || [];
				const rows = source.map(function (party) {
					return {
						value: party.name,
						label: party.supplier_name || party.customer_name || party.name,
					};
				});
				$collect_form.find(".dukkan-ops-co-party").html(
					'<option value=""></option>' + options_html(rows, selected || "")
				);
			}
			$collect_form.find(".dukkan-ops-co-type").on("change", function () {
				fill_collect_parties("");
			});

			function co_args() {
				return {
					party_type: $collect_form.find(".dukkan-ops-co-type").val(),
					party: ($collect_form.find(".dukkan-ops-co-party").val() || "").trim(),
				};
			}

			$collect_form.find(".dukkan-ops-co-load").on("click", function () {
				const args = co_args();
				frappe
					.xcall("dukkan_guard.desk_api.party_payment_summary", args)
					.then(function (summary) {
						collect_company =
							summary.companies && summary.companies.length === 1
								? summary.companies[0].company
								: "";
						$co_summary.html(
							"<div>" +
								esc(__("Net outstanding")) +
								": <strong>" +
								esc(summary.net_outstanding) +
								" " +
								esc(
									(summary.companies &&
										summary.companies[0] &&
										summary.companies[0].currency) ||
										""
								) +
								"</strong></div>"
						);
					});
			});

			$collect_form.find(".dukkan-ops-co-preview").on("click", function () {
				const args = co_args();
				args.company = collect_company;
				args.amount = $collect_form.find(".dukkan-ops-co-amount").val() || 0;
				frappe
					.xcall("dukkan_guard.desk_api.preview_party_payment", args)
					.then(function (preview) {
						collect_company = preview.company;
						const rows = (preview.allocations || [])
							.map(function (row) {
								return (
									"<tr><td>" +
									esc(row.invoice) +
									"</td><td>" +
									esc(row.outstanding) +
									"</td><td>" +
									esc(row.allocated) +
									"</td><td>" +
									esc(row.remaining_after) +
									"</td></tr>"
								);
							})
							.join("");
						$co_preview.html(
							'<div class="table-responsive"><table class="table table-sm"><thead><tr><th>' +
								esc(__("Invoice")) +
								"</th><th>" +
								esc(__("Outstanding")) +
								"</th><th>" +
								esc(__("Allocated")) +
								"</th><th>" +
								esc(__("Remaining")) +
								"</th></tr></thead><tbody>" +
								rows +
								"</tbody></table></div>"
						);
					});
			});

			$collect_form.find(".dukkan-ops-co-pay").on("click", function () {
				const $submit_btn = $(this).prop("disabled", true);
				setTimeout(function () { $submit_btn.prop("disabled", false); }, 10000);
				const args = co_args();
				frappe
					.xcall("dukkan_guard.desk_api.pay_party", {
						party_type: args.party_type,
						party: args.party,
						company: collect_company,
						amount: $collect_form.find(".dukkan-ops-co-amount").val() || 0,
						mode_of_payment: $collect_form.find(".dukkan-ops-co-mode").val() || "",
						reference_no: $collect_form.find(".dukkan-ops-co-ref").val() || "",
						request_token: request_token(),
					})
					.then(function (result) {
						alert_ok(
							result.payment_entry
								? __("Payment {0} submitted.", [
										'<a href="/desk/payment-entry/' +
											encodeURIComponent(result.payment_entry) +
											'">' +
											esc(result.payment_entry) +
											"</a>",
                                  ])
								: __("Unallocated payments applied.")
						);
						$collect_form.find(".dukkan-ops-co-load").click();
					});
			});

			// ---- Expenses ---------------------------------------------------
			const $expense = section(__("Expenses"), "expenses");
			const $expense_form = $(
				'<div class="dukkan-ops-row">' +
					field(__("Expense Account"), '<select class="form-control dukkan-ops-ex-account"></select>') +
					field(__("Paid From"), '<select class="form-control dukkan-ops-ex-from"></select>') +
					field(__("Amount"), text_input("dukkan-ops-ex-amount")) +
					field(__("Date"), '<input type="date" class="form-control dukkan-ops-ex-date">') +
					"</div>" +
					'<div class="dukkan-ops-row">' +
					field(__("Category"), '<select class="form-control dukkan-ops-ex-category"></select>') +
					field(__("Remark"), text_input("dukkan-ops-ex-remark")) +
					field(__("Receipt"), '<input type="file" class="dukkan-ops-ex-receipt">') +
					'<button type="button" class="btn btn-primary btn-sm dukkan-ops-ex-submit">' +
					esc(__("Record expense")) +
					"</button></div>" +
					'<div class="dukkan-ops-ex-list"></div>'
			).appendTo($expense);
			const $ex_list = $expense_form.filter(".dukkan-ops-ex-list");

			function load_expenses() {
				frappe.xcall("dukkan_guard.ops_api.list_expenses", { limit: 20 }).then(function (data) {
					const rows = (data.expenses || [])
						.map(function (row) {
							return (
								"<tr><td>" +
								esc(row.posting_date) +
								"</td><td>" +
								esc(row.account) +
								"</td><td>" +
								esc(row.amount) +
								"</td><td>" +
								esc(row.remark) +
								"</td><td>" +
								(row.has_receipt ? esc(__("Receipt attached")) : "") +
								"</td></tr>"
							);
						})
						.join("");
					$ex_list.html(
						'<div class="table-responsive"><table class="table table-sm"><thead><tr><th>' +
							esc(__("Date")) +
							"</th><th>" +
							esc(__("Expense Account")) +
							"</th><th>" +
							esc(__("Amount")) +
							"</th><th>" +
							esc(__("Remark")) +
							"</th><th>" +
							esc(__("Receipt")) +
							"</th></tr></thead><tbody>" +
							rows +
							"</tbody></table></div>"
					);
				});
			}

			$expense_form.find(".dukkan-ops-ex-submit").on("click", async function () {
				const $submit_btn = $(this).prop("disabled", true);
				setTimeout(function () { $submit_btn.prop("disabled", false); }, 10000);
				const file = $expense_form.find(".dukkan-ops-ex-receipt")[0].files[0];
				let receipt_b64 = "";
				let receipt_filename = "";
				if (file) {
					receipt_b64 = await read_file_base64(file);
					receipt_filename = file.name;
				}
				frappe
					.xcall("dukkan_guard.ops_api.create_expense", {
						account: $expense_form.find(".dukkan-ops-ex-account").val(),
						paid_from: $expense_form.find(".dukkan-ops-ex-from").val(),
						amount: $expense_form.find(".dukkan-ops-ex-amount").val() || "",
						posting_date: $expense_form.find(".dukkan-ops-ex-date").val() || "",
						category: $expense_form.find(".dukkan-ops-ex-category").val() || "",
						remark: $expense_form.find(".dukkan-ops-ex-remark").val() || "",
						receipt_b64: receipt_b64,
						receipt_filename: receipt_filename,
						request_token: request_token(),
					})
					.then(function (result) {
						$submit_btn.prop("disabled", false);
						alert_ok(__("Expense recorded: {0}", [esc(result.journal_entry)]));
						load_expenses();
					});
			});

			// OPS-01: initial tab from the hash, else the remembered tab.
			let initial_tab = (location.hash || "").replace("#", "");
			if (!panels[initial_tab]) {
				try { initial_tab = localStorage.getItem("dukkan-ops-tab:" + frappe.session.user) || "overview"; } catch (e) { initial_tab = "overview"; }
			}
			show_tab(initial_tab);

			// ---- Options ------------------------------------------------------
			frappe
				.xcall("dukkan_guard.ops_api.get_ops_options", {})
				.then(function (data) {
					options = data;
					$receive_form.find(".dukkan-ops-rec-supplier").html(
						options_html(
							(data.suppliers || []).map(function (s) {
								return s.name;
							})
						)
					);
					$receive_form.find(".dukkan-ops-rec-warehouse").html(
						options_html(data.warehouses, data.default_warehouse)
					);
					$receive_form.find(".dukkan-ops-rec-mode").html(
						'<option value=""></option>' + options_html(data.payment_modes)
					);
					$transfer_form.find(".dukkan-ops-tr-from").html(
						options_html(data.warehouses, data.default_warehouse)
					);
					$transfer_form.find(".dukkan-ops-tr-to").html(options_html(data.warehouses));
					$count_form.find(".dukkan-ops-ct-warehouse").html(
						options_html(data.warehouses, data.default_warehouse)
					);
					$count_form.find(".dukkan-ops-ct-reason").html(
						'<option value=""></option>' +
							options_html(
								(data.count_reasons || []).map(function (reason) {
									return { value: reason, label: __(reason) };
								})
							)
					);
					$collect_form.find(".dukkan-ops-co-mode").html(
						options_html(data.payment_modes)
					);
					fill_collect_parties("");
					$expense_form.find(".dukkan-ops-ex-account").html(
						options_html(data.expense_accounts)
					);
					$expense_form.find(".dukkan-ops-ex-from").html(
						options_html(data.cash_bank_accounts)
					);
					$expense_form.find(".dukkan-ops-ex-category").html(
						options_html(
							(data.expense_categories || []).map(function (category) {
								return { value: category, label: __(category) };
							})
						)
					);
					load_expenses();
					const caps = data.capabilities || {};
					const cap_tabs = { receive: "receive", transfer: "transfer", count: "count", collect: "collect", expense: "expenses", labels: "labels" };
					let active_hidden = false;
					Object.keys(cap_tabs).forEach(function (key) {
						if (caps[key] === false) {
							tab_buttons[cap_tabs[key]].hide();
							panels[cap_tabs[key]].hide();
							if (current_tab === cap_tabs[key]) active_hidden = true;
						}
					});
					if (active_hidden) show_tab("overview");
					load_overview();
				})
				.catch(function () {
					$body.prepend(
						'<div class="text-danger">' +
							esc(__("Could not load the Ops page.")) +
							"</div>"
					);
				});
		},
	};
})();
