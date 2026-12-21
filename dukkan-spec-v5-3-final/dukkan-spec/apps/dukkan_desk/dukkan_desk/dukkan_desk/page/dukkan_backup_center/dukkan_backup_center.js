frappe.pages["dukkan-backup-center"].on_page_load = function (wrapper) {
	frappe.require("/assets/dukkan_desk/js/dukkan_backup_center.js", function () {
		window.dukkan_backup_center.render(wrapper);
	});
};
