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
			".dukkan-bc .bc-msg{margin:8px 0;min-height:18px}" +
			".dukkan-bc select{padding:4px 8px}" +
			".dukkan-bc .bc-prod{border-color:#b42318}" +
			".dukkan-bc .bc-danger-note{color:#b42318;font-weight:600}" +
			".dukkan-bc textarea{padding:4px 8px;font-family:monospace;font-size:12px;width:100%;max-width:520px}" +
			".dukkan-bc .bc-token-box{margin-top:10px;padding-top:10px;border-top:1px dashed var(--border-color,#dfe3ea)}";
		container.prepend(style);
		const $page = $(`
			<div class="dukkan-bc">
				<div class="cards"></div>
				<p class="hint cloud-hint"></p>
				<h3>${__("Local backup")}</h3>
				<div class="bc-cloud">
					<p class="hint">${__("Daily backup runs automatically at 02:00. Use Back up now for an extra local backup.")}</p>
					<div class="bc-actions">
						<button class="btn btn-primary btn-sm bc-local-backup">${__("Back up now")}</button>
						<button class="btn btn-default btn-sm bc-local-refresh">${__("Refresh")}</button>
					</div>
					<p class="bc-msg bc-local-msg"></p>
				</div>
				<h3>${__("Restore")}</h3>
				<div class="bc-cloud">
					<p class="hint">${__("Restore test runs in an isolated site and does not touch production.")}</p>
					<div class="bc-row">
						<label>${__("Choose a backup")}<select class="bc-restore-select"></select></label>
						<button class="btn btn-default btn-sm bc-restore-test">${__("Run restore test")}</button>
					</div>
					<div class="bc-prod" style="border:1px solid var(--border-color,#dfe3ea);border-radius:8px;padding:10px;margin-top:10px">
						<p class="bc-danger-note">${__("Production restore")}</p>
						<p class="hint">${__("Production restore takes a safety backup first, then replaces live data. This cannot be undone.")}</p>
						<div class="bc-row">
							<label>${__("Type dukkan.local to enable production restore")}
								<input type="text" class="bc-prod-confirm" autocomplete="off" placeholder="dukkan.local">
							</label>
							<button class="btn btn-danger btn-sm bc-restore-prod" disabled>${__("Restore production")}</button>
						</div>
					</div>
					<p class="bc-msg bc-restore-msg"></p>
				</div>
				<h3>${__("Google Drive cloud backup")}</h3>
				<div class="bc-cloud">
					<p class="bc-cloud-state">—</p>
					<div class="bc-auth" hidden>
						<p><a class="bc-auth-link" href="#" target="_blank" rel="noopener noreferrer">${__("Sign in with Google")}</a>
							<button type="button" class="btn btn-default btn-xs bc-copy-link">${__("Copy link")}</button></p>
						<p class="hint">${__("Open the link, sign in with the store Google account, approve access, then copy the code Google shows and paste it below. Keep this page open; it checks automatically.")}</p>
						<div class="bc-row">
							<label>${__("Paste the code from the Google redirect page")}
								<input type="text" class="bc-code" autocomplete="off" size="40">
							</label>
							<button class="btn btn-default btn-sm bc-paste">${__("Use this code")}</button>
						</div>
					</div>
					<div class="bc-token-box">
						<p class="hint">${__("Or paste a Google OAuth token JSON (access_token + refresh_token) created for this account. The token is stored only on the store host.")}</p>
						<div class="bc-row">
							<label>${__("OAuth token JSON")}
								<textarea class="bc-token" rows="2" autocomplete="off" spellcheck="false" placeholder='{"access_token":"...","refresh_token":"..."}'></textarea>
							</label>
							<button class="btn btn-default btn-sm bc-token-connect">${__("Connect with token")}</button>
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
						<label>${__("Remote name")}<select class="bc-remote"><option value="gdrive">gdrive</option></select></label>
						<label>${__("Drive folder")}<select class="bc-folder"><option value="">${__("Root folder")}</option></select></label>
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
		const cairoFmt = (() => {
			try {
				return new Intl.DateTimeFormat(frappe.boot && frappe.boot.lang === "ar" ? "ar-EG" : "en-GB", {
					timeZone: "Africa/Cairo",
					year: "numeric",
					month: "2-digit",
					day: "2-digit",
					hour: "2-digit",
					minute: "2-digit",
					hour12: false,
				});
			} catch (e) {
				return null;
			}
		})();
		const toCairo = (value, fallback) => {
			if (!value) return fallback || "";
			const text = String(value);
			const iso = /Z$|[+-]\d\d:\d\d$/.test(text)
				? text
				: text.replace(" ", "T") + "Z";
			const date = new Date(iso);
			if (isNaN(date.getTime()) || !cairoFmt) return fallback || text;
			return cairoFmt.format(date);
		};
		const cairoTime = (row, key) => {
			if (!row) return "";
			if (row[key + "_cairo"]) return row[key + "_cairo"];
			const raw = row[key + "_utc"] || row[key];
			return toCairo(raw, row.created_local || "");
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
		let foldersLoaded = false;

		function loadFolders(currentFolder) {
			if (foldersLoaded) return;
			foldersLoaded = true;
			runAction("cloud_list_folders", {}, (res) => {
				if (!res || !res.ok) {
					foldersLoaded = false;
					return;
				}
				const $folder = $page.find(".bc-folder");
				const selected = $folder.val() || currentFolder || "";
				$folder.empty().append($("<option>").val("").text(__("Root folder")));
				const seen = new Set([""]);
				for (const name of res.folders || []) {
					if (!name || seen.has(name)) continue;
					seen.add(name);
					$folder.append($("<option>").val(name).text(name));
				}
				if (selected && !seen.has(selected)) {
					$folder.append($("<option>").val(selected).text(selected));
				}
				$folder.val(selected || "");
			});
		}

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
			for (const jobName of ["cloud_sync", "backup", "restore_test", "restore_production"]) {
				const job = (s.jobs || {})[jobName];
				if (job && job.state === "running") parts.push(`${jobName}: ${__("Running")}`);
				else if (job && job.state === "done") parts.push(`${jobName}: ${__("Done")}`);
			}
			$state.text(parts.join(" · "));
			const remote = c.remote || "gdrive";
			const $remote = $page.find(".bc-remote");
			if (!$remote.find("option").filter(function () { return $(this).val() === remote; }).length) {
				$remote.append($("<option>").val(remote).text(remote));
			}
			const folder = c.folder || "DukkanStore-Backups";
			const $folder = $page.find(".bc-folder");
			if (!$folder.find("option").filter(function () { return $(this).val() === folder; }).length) {
				$folder.append($("<option>").val(folder).text(folder));
			}
			if (!cloudLoaded || document.activeElement === $page.find(".bc-refresh")[0]) {
				$page.find(".bc-enabled").prop("checked", !!c.enabled);
				$remote.val(remote);
				$folder.val(folder);
				$page.find(".bc-daily").val(c.daily);
				$page.find(".bc-weekly").val(c.weekly);
				$page.find(".bc-monthly").val(c.monthly);
			}
			if (c.connected && !foldersLoaded) loadFolders(folder);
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
						foldersLoaded = false;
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

		const $localMsg = $page.find(".bc-local-msg");
		const $restoreMsg = $page.find(".bc-restore-msg");
		const setPanelMsg = ($el, text, isFail) => {
			$el.text(text || "").toggleClass("fail", !!isFail);
		};

		// Poll a host-agent job until it finishes. Backups/restores run for
		// minutes on the host, so the button click only starts them; this
		// watcher reports Running/Done/Failed and refreshes the dashboard.
		function pollJob(job, $el, onDone) {
			let ticks = 0;
			const timer = setInterval(() => {
				ticks += 1;
				runAction("cloud_job_poll", { job }, (res) => {
					if (res.state === "done") {
						clearInterval(timer);
						setPanelMsg($el, `${__("Done")}${res.message ? " — " + res.message : ""}`, false);
						if (onDone) onDone();
					} else if (res.state === "failed" || res.state === "error") {
						clearInterval(timer);
						setPanelMsg($el, res.message || __("Request failed."), true);
						if (onDone) onDone();
					} else if (ticks >= 180) {
						clearInterval(timer);
						setPanelMsg($el, res.message || __("Running"), false);
					} else {
						setPanelMsg($el, __("Running"), false);
					}
				});
			}, 5000);
		}

		function startRestoreTest(backupId) {
			if (!backupId) return;
			frappe.confirm(__("Run an isolated restore test for this backup? Production is not touched."), () => {
				runAction("restore_test_run", { backup_id: backupId }, (res) => {
					setPanelMsg($restoreMsg, res.message || __("Restore test started."), !res.ok);
					if (res.ok && res.state === "running") {
						pollJob("restore_test", $restoreMsg, () => loadDashboard());
					}
				});
			});
		}

		$page.find(".bc-connect").on("click", () => {
			runAction("cloud_connect_start", { scope: "drive.file" }, (res) => {
				if (res.state === "already_connected") {
					setMsg(res.message, true);
					foldersLoaded = false;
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
		$page.find(".bc-copy-link").on("click", () => {
			const url = $page.find(".bc-auth-link").attr("href") || "";
			if (!url || url === "#") return;
			const done = () => setMsg(__("Sign-in link copied."));
			if (navigator.clipboard && navigator.clipboard.writeText) {
				navigator.clipboard.writeText(url).then(done).catch(() => setMsg(url));
			} else {
				setMsg(url);
			}
		});
		$page.find(".bc-token-connect").on("click", () => {
			const token = $page.find(".bc-token").val().trim();
			if (!token) {
				setMsg(__("Paste the Google OAuth token JSON."), true);
				return;
			}
			runAction("cloud_connect_token", { token, scope: "drive.file" }, (res) => {
				$page.find(".bc-token").val("");
				setMsg(res.message || "", !res.ok);
				if (res.ok) {
					stopConnectPoll();
					foldersLoaded = false;
				}
				loadCloud();
			});
		});
		$page.find(".bc-disconnect").on("click", () => {
			frappe.confirm(__("Disconnect Google Drive on this store? Cloud sync will be disabled."), () => {
				runAction("cloud_disconnect", {}, (res) => {
					setMsg(res.message || "", !res.ok);
					stopConnectPoll();
					foldersLoaded = false;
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

		$page.find(".bc-local-backup").on("click", () => {
			runAction("backup_now", {}, (res) => {
				setPanelMsg($localMsg, res.message || __("Backup started."), !res.ok);
				if (res.ok && res.state === "running") {
					pollJob("backup", $localMsg, () => {
						loadDashboard();
						loadCloud();
					});
				}
			});
		});
		$page.find(".bc-local-refresh").on("click", () => {
			loadDashboard();
			loadCloud();
		});
		$page.find(".bc-restore-test").on("click", () => {
			startRestoreTest($page.find(".bc-restore-select").val());
		});
		$page.on("click", ".bc-row-restore", (e) => {
			startRestoreTest($(e.currentTarget).attr("data-backup-id"));
		});
		$page.find(".bc-prod-confirm").on("input", (e) => {
			const ok = $(e.currentTarget).val().trim() === "dukkan.local";
			$page.find(".bc-restore-prod").prop("disabled", !ok);
		});
		$page.find(".bc-restore-prod").on("click", () => {
			const backupId = $page.find(".bc-restore-select").val();
			if (!backupId) return;
			frappe.confirm(
				__("Restore production from this backup? A safety backup runs first, then live data is replaced. This cannot be undone."),
				() => {
					runAction(
						"restore_production_run",
						{ backup_id: backupId, confirm_site: $page.find(".bc-prod-confirm").val().trim() },
						(res) => {
							setPanelMsg($restoreMsg, res.message || __("Production restore started."), !res.ok);
							$page.find(".bc-prod-confirm").val("");
							$page.find(".bc-restore-prod").prop("disabled", true);
							if (res.ok && res.state === "running") {
								pollJob("restore_production", $restoreMsg, () => loadDashboard());
							}
						}
					);
				}
			);
		});

		function loadDashboard() {
			frappe.call({
			method: "dukkan_guard.backup_center.get_backup_center_data",
			callback(r) {
				const d = r.message || {};
				const cards = $page.find(".cards");
				cards.empty();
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
					? `${esc(d.last_success.backup_id)} (${esc(cairoTime(d.last_success, "created"))})`
					: __("No backups recorded yet");
				cards.append(card(__("Last successful backup"), ls));
				const rt = d.last_restore_test
					? `${esc(d.last_restore_test.test_date)} — ${esc(d.last_restore_test.overall_result || "")}`
					: __("No restore test recorded");
				cards.append(card(__("Last restore test"), rt));

				const failures = d.recent_failures || [];
				const $fail = $page.find(".failures");
				$fail.empty();
				if (!failures.length) {
					$fail.append($("<p>").text(__("No failures recorded")));
				} else {
					const rows = failures
						.map(
							(f) =>
								`<tr><td>${esc(f.backup_id)}</td><td>${esc(cairoTime(f, "created"))}</td>` +
								`<td class="fail">${esc(f.local_status)}</td><td>${esc(f.error)}</td></tr>`
						)
						.join("");
					$fail.html(
						`<table><tr><th>${__("Backup ID")}</th><th>${__("Created")}</th><th>${__("Status")}</th><th>${__("Error")}</th></tr>${rows}</table>`
					);
				}

				const runs = d.runs || [];
				const $runs = $page.find(".runs");
				$runs.empty();
				// Populate the Restore picker (newest first, as returned).
				const $sel = $page.find(".bc-restore-select");
				const prevSel = $sel.val();
				$sel.empty();
				for (const r of runs) {
					if (!r.backup_id) continue;
					$sel.append(
						$("<option>")
							.val(r.backup_id)
							.text(`${r.backup_id} — ${cairoTime(r, "created") || r.created_local || ""} — ${r.local_status || ""}`)
					);
				}
				if (prevSel && $sel.find(`option[value="${prevSel}"]`).length) $sel.val(prevSel);
				if (!runs.length) {
					$runs.append($("<p>").text(__("No backups recorded yet")));
				} else {
					const rows = runs
						.map(
							(r) =>
								`<tr><td>${esc(r.backup_id)}</td><td>${esc(cairoTime(r, "created") || r.created_local)}</td>` +
								`<td>${esc(r.local_status)}</td><td>${esc(r.cloud_status)}</td><td>${esc(r.windows_status)}</td>` +
								`<td>${esc(r.size_bytes)}</td>` +
								`<td><button class="btn btn-xs btn-default bc-row-restore" data-backup-id="${esc(r.backup_id)}">${__("Restore test")}</button></td></tr>`
						)
						.join("");
					$runs.html(
						`<table><tr><th>${__("Backup ID")}</th><th>${__("Created")}</th><th>${__("Local")}</th>` +
							`<th>${__("Cloud")}</th><th>${__("Windows")}</th><th>${__("Size (bytes)")}</th><th></th></tr>${rows}</table>`
					);
				}
			},
			});
		}
		loadDashboard();
		loadCloud();
	},
};
