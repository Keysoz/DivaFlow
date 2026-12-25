frappe.pages["dukkan-product-info-settings"].on_page_load = function (wrapper) {
	frappe.require("/assets/dukkan_desk/js/dukkan_settings.js", function () {
		window.dukkan_settings.render(wrapper, "dukkan-product-info");
	});
};
