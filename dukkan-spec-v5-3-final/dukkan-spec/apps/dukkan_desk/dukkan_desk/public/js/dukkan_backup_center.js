// Backup Center page (TASK-E-17 Phase 5, GUI cloud setup DEC-181).
// Dashboard data: dukkan_guard.backup_center.get_backup_center_data.
// Cloud setup: dukkan_guard.backup_center.get_backup_cloud_status +
// request_backup_cloud_action (allowlisted host-agent actions only; the
// Google token never reaches this page or Frappe).
window.dukkan_backup_center = {
	render(wrapper) {
		// DEC-183: use the standard app page shell so the Desk page header
		// (back/refresh arrows and title area used by dukkan_nav.js) exists.
		const page = frappe.ui.make_app_page({
			parent: wrapper,
			title: __("Backup Center"),
			single_column: true,
		});
		const container = page.body && page.body.length ? page.body : $(wrapper);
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
			".dukkan-bc .fail{color:#b42318}" +
			".dukkan-bc .bc-cloud{border:1px solid var(--border-color,#dfe3ea);border-radius:10px;padding:12px 16px}" +
			".dukkan-bc .bc-actions{display:flex;gap:8px;flex-wrap:wrap;margin:10px 0}" +
			".dukkan-bc .bc-row{display:flex;gap:12px;flex-wrap:wrap;align-items:end;margin:8px 0}" +
			".dukkan-bc .bc-row label{display:flex;flex-direction:column;font-size:12px;gap:4px}" +
			".dukkan-bc .bc-auth{margin:10px 0;padding:10px;border:1px dashed var(--border-color,#dfe3ea);border-radius:8px}" +
			".dukkan-bc .bc-msg{margin:8px 0;min-height:18px}";
		container.prepend(style);
		const $page = $(`
			<div class="dukkan-bc">
				<div class="cards"></div>
				<p class="hint cloud-hint"></p>
				<h3>${__("Google Drive cloud backup")}</h3>
				<div class="bc-cloud">
					<p class="bc-cloud-state">—</p>
					<div class="bc-auth" hidden>
						<p><a class="bc-auth-link" href="#" target="_blank" rel="noopener noreferrer">${__("Sign in with Google")}</a></p>
						<p class="hint">${__("Open the link, sign in with the store Google account, then wait here.")}</p>
						<div class="bc-row">
							<label>${__("Paste the code from the Google redirect page")}
								<input type="text" class="bc-code" autocomplete="off" size="40">
							</label>
							<button class="btn btn-default btn-sm bc-paste">${__("Use this code")}</button>
						</div>
					</div>
					<div class="bc-actions">
						<button class="btn btn-primary btn-sm bc-connect">${__("Connect Google Drive")}</button>
						<button class="btn btn-default btn-sm bc-disconnect">${__("Disconnect")}</button>
						<button class="btn btn-default btn-sm bc-test">${__("Test connection")}</button>
						<button class="btn btn-default btn-sm bc-sync">${__("Run cloud sync now")}</button>
						<button class="btn btn-default btn-sm bc-backup">${__("Back up now")}</button>
						<button class="btn btn-default btn-sm bc-refresh">${__("Refresh")}</button>
					</div>
					<div class="bc-row">
						<label><input type="checkbox" class="bc-enabled"> ${__("Enable cloud sync")}</label>
						<label>${__("Remote name")}<input type="text" class="bc-remote" size="12"></label>
						<label>${__("Drive folder")}<input type="text" class="bc-folder" size="24"></label>
						<label>${__("Daily retention")}<input type="number" class="bc-daily" min="0" max="365" style="width:80px"></label>
						<label>${__("Weekly retention")}<input type="number" class="bc-weekly" min="0" max="365" style="width:80px"></label>
						<label>${__("Monthly retention")}<input type="number" class="bc-monthly" min="0" max="365" style="width:80px"></label>
						<button class="btn btn-default btn-sm bc-save">${__("Save cloud settings")}</button>
					</div>
					<p class="bc-msg"></p>
					<p class="hint bc-local"></p>
				</div>
				<h3>${__("Recent failures")}</h3>
				<div class="failures"></div>
				<h3>${__("Backups")}</h3>
				<div class="runs"></div>
			</div>`);
		container.append($page);
		const esc = (s) => frappe.utils.escape_html(s == null ? "" : String(s));
		const $msg = $page.find(".bc-msg");
		const setMsg = (text, isFail) => {
			$msg.text(text || "").toggleClass("fail", !!isFail);
		};
		const fmtBytes = (n) => {
			if (n == null) return "—";
			const units = ["B", "KB", "MB", "GB", "TB"];
			let v = Number(n);
			let i = 0;
			while (v >= 1024 && i < units.length - 1) {
				v /= 1024;
				i += 1;
			}
			return `${v.toFixed(1)} ${units[i]}`;
		};

		let connectTimer = null;
		let cloudLoaded = false;

		function renderCloud(s) {
			const $state = $page.find(".bc-cloud-state");
			const $auth = $page.find(".bc-auth");
			if (!s || !s.agent_available) {
				$state.text(
					s && s.message
						? s.message
						: __("Backup agent is not reachable yet. The Dukkan Backup Agent service must be running on the store host.")
				);
				$auth.prop("hidden", true);
				return;
			}
			const c = s.cloud || {};
			const parts = [];
			parts.push(c.connected ? __("Connected") : __("Not connected"));
			parts.push(c.enabled ? __("Enable cloud sync") : __("Cloud sync disabled"));
			if (c.quota && c.quota.total_bytes != null) {
				parts.push(`${__("Free")}: ${fmtBytes(c.quota.free_bytes)} / ${fmtBytes(c.quota.total_bytes)}`);
			}
			for (const jobName of ["cloud_sync", "backup"]) {
				const job = (s.jobs || {})[jobName];
				if (job && job.state === "running") parts.push(`${jobName}: ${__("Running")}`);
				else if (job && job.state === "done") parts.push(`${jobName}: ${__("Done")}`);
			}
			$state.text(parts.join(" · "));
			if (!cloudLoaded || document.activeElement === $page.find(".bc-refresh")[0]) {
				$page.find(".bc-enabled").prop("checked", !!c.enabled);
				$page.find(".bc-remote").val(c.remote || "gdrive");
				$page.find(".bc-folder").val(c.folder || "DukkanStore-Backups");
				$page.find(".bc-daily").val(c.daily);
				$page.find(".bc-weekly").val(c.weekly);
				$page.find(".bc-monthly").val(c.monthly);
			}
			cloudLoaded = true;
			const connect = c.connect || {};
			if (connect.state === "pending") {
				$auth.prop("hidden", false);
				if (connect.auth_url) $page.find(".bc-auth-link").attr("href", connect.auth_url);
				if (connect.message) setMsg(connect.message);
			} else {
				$auth.prop("hidden", true);
			}
			const l = s.local || {};
			$page
				.find(".bc-local")
				.text(
					`${__("Local retention")}: ${l.daily ?? "—"} / ${l.weekly ?? "—"} / ${l.monthly ?? "—"}`
				);
		}

		function loadCloud() {
			frappe.call({
				method: "dukkan_guard.backup_center.get_backup_cloud_status",
				callback(r) {
					renderCloud(r.message || {});
				},
				error() {
					renderCloud({});
				},
			});
		}

		function stopConnectPoll() {
			if (connectTimer) {
				clearInterval(connectTimer);
				connectTimer = null;
			}
		}

		function startConnectPoll() {
			stopConnectPoll();
			let ticks = 0;
			connectTimer = setInterval(() => {
				ticks += 1;
				runAction("cloud_connect_poll", {}, (res) => {
					if (res.state === "connected") {
						stopConnectPoll();
						setMsg(res.message || __("Google Drive connected."));
						loadCloud();
					} else if (res.state === "failed" || res.state === "timeout" || res.state === "error") {
						stopConnectPoll();
						setMsg(res.message || __("Connection failed. Start again."), true);
						loadCloud();
					} else if (res.auth_url) {
						$page.find(".bc-auth-link").attr("href", res.auth_url);
						$page.find(".bc-auth").prop("hidden", false);
						if (ticks >= 36) stopConnectPoll();
					} else if (ticks >= 36) {
						stopConnectPoll();
						loadCloud();
					}
				});
			}, 5000);
		}

		function runAction(action, payload, done) {
			frappe.call({
				method: "dukkan_guard.backup_center.request_backup_cloud_action",
				args: { action, payload: JSON.stringify(payload || {}) },
				callback(r) {
					const res = r.message || {};
					if (done) done(res);
					return res;
				},
				error(err) {
					setMsg((err && err.message) || __("Request failed."), true);
					if (done) done({ ok: false, state: "error" });
				},
			});
		}

		$page.find(".bc-connect").on("click", () => {
			runAction("cloud_connect_start", { scope: "drive.file" }, (res) => {
				if (res.state === "already_connected") {
					setMsg(res.message, true);
					loadCloud();
					return;
				}
				if (res.auth_url) {
					$page.find(".bc-auth-link").attr("href", res.auth_url);
					$page.find(".bc-auth").prop("hidden", false);
				}
				setMsg(res.message || "", !res.ok);
				startConnectPoll();
			});
		});
		$page.find(".bc-paste").on("click", () => {
			const token = $page.find(".bc-code").val().trim();
			if (!token) return;
			runAction("cloud_connect_paste", { token, scope: "drive.file" }, (res) => {
				$page.find(".bc-code").val("");
				setMsg(res.message || "", !res.ok);
				startConnectPoll();
			});
		});
		$page.find(".bc-disconnect").on("click", () => {
			frappe.confirm(__("Disconnect Google Drive on this store? Cloud sync will be disabled."), () => {
				runAction("cloud_disconnect", {}, (res) => {
					setMsg(res.message || "", !res.ok);
					stopConnectPoll();
					loadCloud();
				});
			});
		});
		$page.find(".bc-test").on("click", () => {
			runAction("cloud_test", {}, (res) => {
				setMsg(
					res.ok
						? `${res.message || __("Connection works.")}${res.quota && res.quota.free_bytes != null ? " · " + __("Free") + ": " + fmtBytes(res.quota.free_bytes) : ""}`
						: res.message || "",
					!res.ok
				);
				loadCloud();
			});
		});
		$page.find(".bc-sync").on("click", () => {
			runAction("cloud_sync_now", {}, (res) => {
				setMsg(res.message || "", !res.ok);
				loadCloud();
			});
		});
		$page.find(".bc-backup").on("click", () => {
			runAction("backup_now", {}, (res) => {
				setMsg(res.message || "", !res.ok);
				loadCloud();
			});
		});
		$page.find(".bc-refresh").on("click", () => loadCloud());
		$page.find(".bc-save").on("click", () => {
			const payload = {
				enabled: $page.find(".bc-enabled").is(":checked"),
				remote: $page.find(".bc-remote").val().trim(),
				folder: $page.find(".bc-folder").val().trim(),
				daily: parseInt($page.find(".bc-daily").val(), 10),
				weekly: parseInt($page.find(".bc-weekly").val(), 10),
				monthly: parseInt($page.find(".bc-monthly").val(), 10),
			};
			runAction("cloud_save_settings", payload, (res) => {
				setMsg(res.message || __("Cloud settings saved."), !res.ok);
				cloudLoaded = false;
				loadCloud();
			});
		});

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
		loadCloud();
	},
};
