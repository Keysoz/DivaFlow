frappe.pages["diva-product-info-settings"].on_page_load = function (wrapper) {
	frappe.require("/assets/diva_desk/js/diva_settings.js", function () {
		window.diva_settings.render(wrapper, "diva-product-info");
	});
};
