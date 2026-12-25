frappe.pages["dukkan-ops"].on_page_load = function (wrapper) {
	frappe.require("/assets/dukkan_desk/js/dukkan_ops.js", function () {
		window.dukkan_ops.render(wrapper);
	});
};
