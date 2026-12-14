frappe.pages["diva-invoices"].on_page_load = function (wrapper) {
	frappe.require("/assets/diva_desk/js/diva_invoices.js", function () {
		window.diva_invoices.render(wrapper);
	});
};
