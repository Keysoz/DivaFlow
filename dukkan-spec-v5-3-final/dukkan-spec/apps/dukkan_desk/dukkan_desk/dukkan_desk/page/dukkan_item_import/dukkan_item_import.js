frappe.pages["dukkan-item-import"].on_page_load = function (wrapper) {
	frappe.require("/assets/dukkan_desk/js/dukkan_item_import.js", function () {
		window.dukkan_item_import.render(wrapper);
	});
};
