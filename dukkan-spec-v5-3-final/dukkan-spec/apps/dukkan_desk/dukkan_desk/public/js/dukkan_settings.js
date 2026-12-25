/* Dukkan app settings pages (DEC-127).
 *
 * One renderer for the six Desk pages. The server (dukkan_guard.api) owns which
 * settings are visible and which are editable; this file only draws them. Bot
 * tokens, API keys and pin hashes never reach the browser because the server
 * never puts them in the response.
 */
(function () {
	"use strict";

	function escape(value) {
		return frappe.utils.escape_html(value == null ? "" : String(value));
	}

	function render_facts($body, facts) {
		if (!facts.length) return;
		const rows = facts
			.map(
				(fact) =>
					`<tr><th class="text-muted" style="width: 45%;">${escape(
						fact.label
					)}</th><td>${escape(fact.value)}</td></tr>`
			)
			.join("");
		$(`<div class="table-responsive"><table class="table table-sm">${rows}</table></div>`).appendTo(
			$body
		);
	}

	function render_links($body, links, labels) {
		if (!links.length) return;
		const rows = links
			.map((link) => {
				const url = escape(link.url);
				return `<a class="btn btn-default btn-sm" href="${url}">${escape(link.label)}</a>`;
			})
			.join(" ");
		$(
			`<div class="dukkan-settings-links" style="margin-top: var(--margin-md);">
				<span class="text-muted" style="margin-inline-end: 8px;">${escape(
					labels.open
				)}</span>${rows}
			</div>`
		).appendTo($body);
	}

	function render_fields($body, fields) {
		if (!fields.length) return null;
		const wrapper = $('<div class="dukkan-settings-form"></div>').appendTo($body);
		const group = new frappe.ui.FieldGroup({
			fields: fields.map((field) => ({
				fieldname: field.fieldname,
				label: field.label,
				fieldtype: field.fieldtype,
				options: field.options || undefined,
			})),
			body: wrapper,
		});
		group.make();
		fields.forEach((field) => group.set_value(field.fieldname, field.value));
		return group;
	}

	function show_error(page, message) {
		page.body.empty().append(`<div class="text-danger">${escape(message)}</div>`);
	}

	window.dukkan_settings = {
		render(wrapper, app) {
			const page = frappe.ui.make_app_page({
				parent: wrapper,
				title: __("Settings"),
				single_column: true,
			});
			const $body = $('<div class="dukkan-settings text-muted">' + escape(__("Loading...")) + "</div>")
				.appendTo(page.body);

			frappe.call({
				method: "dukkan_guard.app_settings.get_app_settings_page",
				args: { app: app },
				callback(response) {
					const data = response.message;
					if (!data) return;
					page.set_title(data.title);
					$body.empty().removeClass("text-muted");

					if (!data.editable) {
						$(
							`<p><span class="indicator-pill gray">${escape(
								data.ui.read_only
							)}</span></p>`
						).appendTo($body);
					}

					render_facts($body, data.facts || []);
					const group = render_fields($body, data.fields || []);
					render_links($body, data.links || [], { open: __("Open") });

					if (data.note) {
						$(`<p class="text-muted" style="margin-top: var(--margin-md);">${escape(
							data.note
						)}</p>`).appendTo($body);
					}

					if (data.editable && group) {
						page.set_primary_action(data.ui.save, () => {
							frappe.call({
								method: "dukkan_guard.app_settings.update_app_settings_page",
								args: { app: app, values: group.get_values() },
								callback(result) {
									if (!result.message) return;
									frappe.show_alert({
										message: result.message.ui.saved,
										indicator: "green",
									});
									const refreshed = result.message;
									(refreshed.fields || []).forEach((field) =>
										group.set_value(field.fieldname, field.value)
									);
								},
								error() {
									frappe.show_alert({
										message: data.ui.save_failed,
										indicator: "red",
									});
								},
							});
						});
					}
				},
				error() {
					show_error(page, __("Could not load settings."));
				},
			});
		},
	};
})();
