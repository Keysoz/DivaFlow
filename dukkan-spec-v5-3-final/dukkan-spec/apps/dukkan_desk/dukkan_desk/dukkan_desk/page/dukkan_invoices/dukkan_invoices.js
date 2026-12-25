frappe.pages["dukkan-invoices"].on_page_load = function (wrapper) {
	frappe.require("/assets/dukkan_desk/js/dukkan_invoices.js", function () {
		window.dukkan_invoices.render(wrapper);
	});
};
