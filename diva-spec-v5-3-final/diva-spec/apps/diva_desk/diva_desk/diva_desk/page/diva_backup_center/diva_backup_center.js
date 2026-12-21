frappe.pages["diva-backup-center"].on_page_load = function (wrapper) {
	frappe.require("/assets/diva_desk/js/diva_backup_center.js", function () {
		window.diva_backup_center.render(wrapper);
	});
};
