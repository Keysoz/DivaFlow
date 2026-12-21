/* Dukkan Excel item import page (ENH-ITEM-IMPORT, DEC-147).
 *
 * One supplier for the whole file. The page previews every row through
 * dukkan_guard.item_import.preview_item_import (which writes nothing) and
 * only then enables Import; commit re-validates server-side and creates
 * all items in one transaction. Item Codes may repeat — the document
 * name is always the generated internal ID (DEC-145).
 */
(function () {
	"use strict";

	function escape(value) {
		return frappe.utils.escape_html(value == null ? "" : String(value));
	}

	const ERROR_TEXT = {
		supplier_not_found: () => __("Supplier does not exist"),
		supplier_disabled: () => __("Supplier is disabled"),
		warehouse_required: () => __("Warehouse is required when opening quantities are present"),
		unknown_warehouse: () => __("Warehouse does not exist"),
		missing_item_name: () => __("Item Name is required"),
		unknown_item_group: () => __("Item Group does not exist"),
		invalid_number: () => __("Value is not a number"),
		negative_value: () => __("Value cannot be negative"),
		selling_price_required: () => __("Selling Price must be greater than zero"),
		duplicate_row: () => __("Same Item Code and Item Name already in this file"),
		invalid_barcode: () => __("Barcode must be 8 or 13 digits"),
		invalid_image: () => __("Image must be a web link (http:// or https://)"),
		invalid_uom: () => __("UOM must be Dozen or Nos"),
		empty_row: () => __("Row is empty"),
	};

	function read_file_base64(file) {
		return new Promise((resolve, reject) => {
			const reader = new FileReader();
			reader.onload = () => {
				const data_url = String(reader.result || "");
				resolve(data_url.slice(data_url.indexOf(",") + 1));
			};
			reader.onerror = () => reject(new Error("read failed"));
			reader.readAsDataURL(file);
		});
	}

	function download_base64(filename, content_base64) {
		const binary = atob(content_base64);
		const bytes = new Uint8Array(binary.length);
		for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
		const url = URL.createObjectURL(new Blob([bytes], {
			type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
		}));
		const link = document.createElement("a");
		link.href = url;
		link.download = filename;
		link.click();
		URL.revokeObjectURL(url);
	}

	window.dukkan_item_import = {
		render(wrapper) {
			const page = frappe.ui.make_app_page({
				parent: wrapper,
				title: __("Import Items"),
				single_column: true,
			});
			const $body = $('<div class="dukkan-settings"></div>').appendTo(page.body);
			let file_b64 = "";
			let file_name = "";
			let preview = null;

			const $form = $('<div class="dukkan-import-form"></div>').appendTo($body);
			const group = new frappe.ui.FieldGroup({
				fields: [
					{ fieldname: "supplier", label: __("Supplier"), fieldtype: "Link", options: "Supplier", reqd: 1 },
					{ fieldname: "warehouse", label: __("Warehouse"), fieldtype: "Link", options: "Warehouse" },
				],
				body: $form,
			});
			group.make();

			const $controls = $(
				`<div class="dukkan-import-controls">
					<input type="file" accept=".xlsx" class="dukkan-import-file">
					<button class="btn btn-default btn-sm dukkan-import-template">${escape(__("Download template"))}</button>
					<button class="btn btn-default btn-sm dukkan-import-preview">${escape(__("Preview"))}</button>
				</div>`
			).appendTo($body);
			const $result = $('<div class="dukkan-import-result"></div>').appendTo($body);

			function reset_preview() {
				preview = null;
				$result.empty();
				page.clear_primary_action();
			}

			group.get_field("supplier").df.onchange = reset_preview;
			group.get_field("warehouse").df.onchange = reset_preview;
			$controls.find(".dukkan-import-file").on("change", async (event) => {
				const file = event.target.files && event.target.files[0];
				reset_preview();
				if (!file) return;
				file_name = file.name;
				file_b64 = await read_file_base64(file);
			});

			$controls.find(".dukkan-import-template").on("click", () => {
				frappe.call({
					method: "dukkan_guard.item_import.item_import_template",
					callback(response) {
						if (response.message) {
							download_base64(response.message.filename, response.message.content_base64);
						}
					},
				});
			});

			function render_preview(data) {
				preview = data;
				$result.empty();
				const errors = data.errors || [];
				if (errors.length) {
					const items = errors
						.map((error) => {
							const text = (ERROR_TEXT[error.code] || (() => escape(error.code)))();
							const where = error.line ? `${escape(__("Line {0}", [error.line]))}: ` : "";
							return `<li>${where}${escape(text)}</li>`;
						})
						.join("");
					$(`<div class="dukkan-import-errors"><h4>${escape(__("Problems"))}</h4><ul>${items}</ul></div>`).appendTo($result);
				}
				if (data.valid && data.valid.length) {
					const rows = data.valid
						.map(
							(row) =>
								`<tr><td>${escape(row.line)}</td><td>${escape(row.catalog_code)}</td><td>${escape(row.item_name)}</td>` +
								`<td>${escape(row.item_group)}</td><td>${escape(row.uom)}</td><td>${escape(row.buying_price)}</td><td>${escape(row.selling_price)}</td>` +
								`<td>${escape(row.wholesale_price)}</td><td>${escape(row.opening_qty)}</td><td>${escape(row.warehouse)}</td><td>${escape(row.image)}</td></tr>`
						)
						.join("");
					$(`<div class="table-responsive dukkan-import-table-wrap"><h4>${escape(__("New items"))} (${data.valid.length})</h4>
						<table class="table table-sm"><thead><tr>
						<th>${escape(__("Line"))}</th><th>${escape(__("Item Code"))}</th><th>${escape(__("Item Name"))}</th>
						<th>${escape(__("Item Group"))}</th><th>${escape(__("UOM"))}</th><th>${escape(__("Buying Price"))}</th><th>${escape(__("Selling Price"))}</th>
						<th>${escape(__("Wholesale Price"))}</th><th>${escape(__("Opening Qty"))}</th><th>${escape(__("Warehouse"))}</th><th>${escape(__("Image"))}</th>
						</tr></thead><tbody>${rows}</tbody></table></div>`).appendTo($result);
				}
				if (!errors.length && data.valid && data.valid.length) {
					page.set_primary_action(__("Import Items"), () => commit());
				} else {
					page.clear_primary_action();
				}
			}

			function current_args() {
				const values = group.get_values() || {};
				return {
					supplier: values.supplier || "",
					warehouse: values.warehouse || "",
					file_b64: file_b64,
					filename: file_name,
				};
			}

			function commit() {
				if (!preview) return;
				frappe.confirm(
					__(
						"Import {0} items for supplier {1}? Item Codes may repeat; each item gets a new internal ID.",
						[preview.valid.length, preview.supplier]
					),
					() => {
						frappe.call({
							method: "dukkan_guard.item_import.commit_item_import",
							args: current_args(),
							freeze: true,
							callback(response) {
								const data = response.message;
								if (!data) return;
								reset_preview();
								$controls.find(".dukkan-import-file").val("");
								file_b64 = "";
								file_name = "";
								const rows = (data.created || [])
									.map(
										(row) =>
											`<li>${escape(row.item_code)} — ${escape(row.catalog_code)} — ${escape(row.item_name)}</li>`
									)
									.join("");
								$(`<div class="dukkan-import-done"><h4>${escape(__("Items imported: {0}", [data.count]))}</h4><ul>${rows}</ul></div>`).appendTo($result);
							},
						});
					}
				);
			}

			$controls.find(".dukkan-import-preview").on("click", () => {
				if (!file_b64) {
					frappe.show_alert({ message: __("Choose a supplier and an Excel file first"), indicator: "orange" });
					return;
				}
				frappe.call({
					method: "dukkan_guard.item_import.preview_item_import",
					args: current_args(),
					freeze: true,
					callback(response) {
						if (response.message) render_preview(response.message);
					},
				});
			});

			frappe.call({
				method: "dukkan_guard.item_import.get_item_import_options",
				callback(response) {
					const data = response.message;
					if (data && data.default_warehouse) {
						group.set_value("warehouse", data.default_warehouse);
					}
				},
				error() {
					$result.append(`<div class="text-danger">${escape(__("Could not load the import page."))}</div>`);
				},
			});
		},
	};
})();
