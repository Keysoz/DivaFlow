/* Dukkan license banner (TASK-LIC-01).
 *
 * Loaded on every Desk page through `app_include_js`. It asks the server for the
 * license status and shows a bottom bar for the trial's last days and for a
 * renewal or expiry. The text comes from the server (already localized), so this
 * file has no hard-coded user-facing English or Arabic.
 */
(function () {
	"use strict";

	if (!/^\/(app|desk)(\/|$)/.test(window.location.pathname)) {
		return;
	}

	var BAR_ID = "dukkan-license-banner";

	function render(status) {
		if (!status || !status.show_banner || document.getElementById(BAR_ID)) {
			return;
		}
		var bar = document.createElement("div");
		bar.id = BAR_ID;
		bar.setAttribute("role", "status");
		bar.style.cssText = [
			"position:fixed",
			"inset-inline:0",
			"bottom:0",
			"z-index:1100",
			"display:flex",
			"gap:12px",
			"align-items:center",
			"justify-content:center",
			"flex-wrap:wrap",
			"padding:10px 16px",
			"background:#1864ab",
			"color:#fff",
			"font-size:13px",
			"box-shadow:0 -2px 10px rgba(0,0,0,.18)",
		].join(";");

		var text = document.createElement("span");
		text.textContent = status.message || "";
		bar.appendChild(text);

		var link = document.createElement("a");
		link.href = "/dukkan-license";
		link.textContent = status.action_label || "";
		link.style.cssText = "color:#fff;font-weight:700;text-decoration:underline";
		bar.appendChild(link);

		var close = document.createElement("button");
		close.type = "button";
		close.textContent = "\u00d7";
		close.setAttribute("aria-label", "close");
		close.style.cssText = [
			"background:transparent",
			"border:0",
			"color:#fff",
			"font-size:18px",
			"line-height:1",
			"cursor:pointer",
			"padding:0 4px",
		].join(";");
		close.addEventListener("click", function () {
			bar.remove();
		});
		bar.appendChild(close);

		document.body.appendChild(bar);
	}

	fetch("/api/method/dukkan_guard.api.get_license_status", {
		credentials: "same-origin",
		headers: { Accept: "application/json" },
	})
		.then(function (response) {
			return response.ok ? response.json() : null;
		})
		.then(function (payload) {
			render(payload && payload.message);
		})
		.catch(function () {
			/* Licensing must never break the desk; stay silent on errors. */
		});
})();
