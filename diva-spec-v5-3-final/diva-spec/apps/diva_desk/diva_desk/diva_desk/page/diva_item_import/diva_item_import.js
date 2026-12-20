frappe.pages["diva-item-import"].on_page_load = function (wrapper) {
	frappe.require("/assets/diva_desk/js/diva_item_import.js", function () {
		window.diva_item_import.render(wrapper);
	});
};
