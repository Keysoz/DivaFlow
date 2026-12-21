// Backup Center page (TASK-E-17 Phase 5). Monitoring only: data comes from
// dukkan_guard.backup_center.get_backup_center_data (System Manager only).
window.dukkan_backup_center = {
	render(wrapper) {
		const style = document.createElement("style");
		style.textContent =
			".dukkan-bc{max-width:1100px;margin:0 auto;padding:16px}" +
			".dukkan-bc h3{margin-top:18px}" +
			".dukkan-bc .cards{display:flex;gap:12px;flex-wrap:wrap}" +
			".dukkan-bc .card{border:1px solid var(--border-color,#dfe3ea);border-radius:10px;padding:12px 16px;min-width:160px;background:var(--subtle-accent,#f7f9fc)}" +
			".dukkan-bc .card b{display:block;font-size:22px}" +
			".dukkan-bc table{width:100%;border-collapse:collapse;font-size:13px}" +
			".dukkan-bc th,.dukkan-bc td{border-bottom:1px solid var(--border-color,#dfe3ea);padding:6px 8px;text-align:start}" +
			".dukkan-bc .hint{font-size:12px;opacity:.75}" +
			".dukkan-bc .fail{color:#b42318}";
		wrapper.appendChild(style);
		const $page = $(`
			<div class="dukkan-bc">
				<h2>${__("Backup Center")}</h2>
				<div class="cards"></div>
				<p class="hint cloud-hint"></p>
				<h3>${__("Recent failures")}</h3>
				<div class="failures"></div>
				<h3>${__("Backups")}</h3>
				<div class="runs"></div>
			</div>`);
		$(wrapper).append($page);
		const esc = (s) => frappe.utils.escape_html(s == null ? "" : String(s));
		frappe.call({
			method: "dukkan_guard.backup_center.get_backup_center_data",
			callback(r) {
				const d = r.message || {};
				const cards = $page.find(".cards");
				const card = (label, value) =>
					$("<div>").addClass("card").append($("<span>").text(label), $("<b>").text(value == null ? "—" : value));
				cards.append(
					card(__("Backups"), d.counts ? d.counts.runs : 0),
					card(__("Local OK"), d.counts ? d.counts.local_ok : 0),
					card(__("Cloud verified"), d.counts ? d.counts.cloud_verified : 0),
					card(__("Windows verified"), d.counts ? d.counts.windows_verified : 0)
				);
				$page.find(".cloud-hint").text(d.cloud_configured_hint || "");
				const ls = d.last_success
					? `${esc(d.last_success.backup_id)} (${esc(d.last_success.created_utc)})`
					: __("No backups recorded yet");
				cards.append(card(__("Last successful backup"), ls));
				const rt = d.last_restore_test
					? `${esc(d.last_restore_test.test_date)} — ${esc(d.last_restore_test.overall_result || "")}`
					: __("No restore test recorded");
				cards.append(card(__("Last restore test"), rt));

				const failures = d.recent_failures || [];
				const $fail = $page.find(".failures");
				if (!failures.length) {
					$fail.append($("<p>").text(__("No failures recorded")));
				} else {
					const rows = failures
						.map(
							(f) =>
								`<tr><td>${esc(f.backup_id)}</td><td>${esc(f.created_utc)}</td>` +
								`<td class="fail">${esc(f.local_status)}</td><td>${esc(f.error)}</td></tr>`
						)
						.join("");
					$fail.html(
						`<table><tr><th>${__("Backup ID")}</th><th>${__("Created")}</th><th>${__("Status")}</th><th>${__("Error")}</th></tr>${rows}</table>`
					);
				}

				const runs = d.runs || [];
				const $runs = $page.find(".runs");
				if (!runs.length) {
					$runs.append($("<p>").text(__("No backups recorded yet")));
				} else {
					const rows = runs
						.map(
							(r) =>
								`<tr><td>${esc(r.backup_id)}</td><td>${esc(r.created_utc || r.created_local)}</td>` +
								`<td>${esc(r.local_status)}</td><td>${esc(r.cloud_status)}</td><td>${esc(r.windows_status)}</td>` +
								`<td>${esc(r.size_bytes)}</td></tr>`
						)
						.join("");
					$runs.html(
						`<table><tr><th>${__("Backup ID")}</th><th>${__("Created")}</th><th>${__("Local")}</th>` +
							`<th>${__("Cloud")}</th><th>${__("Windows")}</th><th>${__("Size (bytes)")}</th></tr>${rows}</table>`
					);
				}
			},
		});
	},
};
