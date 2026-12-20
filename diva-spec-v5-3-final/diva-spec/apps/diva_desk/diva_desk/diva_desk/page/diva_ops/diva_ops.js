frappe.pages["diva-ops"].on_page_load = function (wrapper) {
	frappe.require("/assets/diva_desk/js/diva_ops.js", function () {
		window.diva_ops.render(wrapper);
	});
};
