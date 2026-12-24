/* Dukkan Overview renderer (DEC-139, refined DEC-140).
 *
 * One Workspace Custom Block mounts this file inside its shadow root; the
 * block document holds a copy of this text, so it stays data applied through
 * infra/erpnext-config. Everything is read-only: the two endpoints
 * (custom_reports.analytics.get_overview / get_chart) do the permission
 * checks and the money arithmetic, and send Decimal strings. This file only
 * formats those strings; it never adds money with Number().
 *
 * Rules honoured here:
 *  - Arabic RTL primary, English LTR, every string through __().
 *  - Real data only: zeros and permissions come from the server; a hidden
 *    card is hidden because the server sent null, never because of a guess.
 *  - Brand-neutral: ERPNext Espresso tokens only (--surface-*, --ink-*,
 *    --outline-*), so light/dark follow the Desk theme (owner decision 5).
 *  - Analytics always sits below Quick Actions at every breakpoint.
 */
(function () {
	"use strict";

	const host = root_element.querySelector("[data-dukkan-flow]");
	if (!host) return;

	const METHOD = "custom_reports.analytics.";
	const RTL =
		(document.documentElement.getAttribute("dir") === "rtl") ||
		String((frappe.boot && frappe.boot.lang) || "").toLowerCase().startsWith("ar");
	const USER = (frappe.boot && frappe.boot.user) || {};
	const USER_NAME = USER.full_name || USER.name || "";
	// DEC-141: the same renderer serves the dashboard and, in analytics
	// mode, the expanded Analytics workspace page.
	const ANALYTICS_MODE = host.dataset.mode === "analytics";

	const PRESET_LABELS = {
		today: __("Today"),
		yesterday: __("Yesterday"),
		last_7_days: __("Last 7 Days"),
		this_month: __("This Month"),
		last_month: __("Last Month"),
		this_quarter: __("This Quarter"),
		custom: __("Custom"),
	};

	const state = {
		preset: "this_month",
		start: null,
		end: null,
		overview: null,
		request: 0,
	};

	// ------------------------------------------------------------------
	// Small helpers. Nothing here touches a monetary value.
	// ------------------------------------------------------------------
	function esc(value) {
		return frappe.utils.escape_html(value === null || value === undefined ? "" : String(value));
	}

	function t(text, args) {
		return args ? __(text, args) : __(text);
	}

	function icon(name, extra) {
		const paths = ICONS[name] || "";
		return (
			'<svg class="df-icon ' +
			(extra || "") +
			'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" ' +
			'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">' +
			paths +
			"</svg>"
		);
	}

	const ICONS = {
		cart: '<circle cx="9" cy="21" r="1"/><circle cx="20" cy="21" r="1"/><path d="M1 1h4l2.7 13.4a2 2 0 0 0 2 1.6h9.7a2 2 0 0 0 2-1.6L23 6H6"/>',
		calendar:
			'<rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18"/>',
		box: '<path d="M21 8a2 2 0 0 0-1-1.7l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.7l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z"/><path d="m3.3 7 8.7 5 8.7-5M12 22V12"/>',
		users:
			'<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.9M16 3.1a4 4 0 0 1 0 7.8"/>',
		wallet:
			'<path d="M19 7V4a1 1 0 0 0-1-1H5a2 2 0 0 0 0 4h15a1 1 0 0 1 1 1v4h-3a2 2 0 0 0 0 4h3v3a1 1 0 0 1-1 1H5a2 2 0 0 1-2-2V5"/><path d="M18 12a2 2 0 0 0 0 4h4v-4Z"/>',
		bell: '<path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.9 1.9 0 0 0 3.4 0"/>',
		bolt: '<path d="M13 2 3 14h9l-1 8 10-12h-9l1-8Z"/>',
		"file-plus":
			'<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4M9 15h6M12 12v6"/>',
		"package-check":
			'<path d="m16 16 2 2 4-4"/><path d="M21 10V8a2 2 0 0 0-1-1.7l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.7l7 4a2 2 0 0 0 2 0l2-1.1M3.3 7l8.7 5 8.7-5M12 22V12"/>',
		monitor: '<rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8M12 17v4"/>',
		"chevron-down": '<path d="m6 9 6 6 6-6"/>',
		"arrow-right": '<path d="M5 12h14M12 5l7 7-7 7"/>',
		"trending-up": '<path d="m22 7-8.5 8.5-5-5L2 17"/><path d="M16 7h6v6"/>',
		"trending-down": '<path d="m22 17-8.5-8.5-5 5L2 7"/><path d="M16 17h6v-6"/>',
		chart: '<path d="M3 3v18h18"/><path d="M18 17V9M13 17V5M8 17v-3"/>',
		shield: '<path d="M20 13c0 5-3.5 7.5-8 9-4.5-1.5-8-4-8-9V5l8-3 8 3Z"/><path d="m9 12 2 2 4-4"/>',
		receipt:
			'<path d="M5 2h14v20l-2-1.5L15 22l-2-1.5L11 22l-2-1.5L7 22l-2-1.5Z"/><path d="M8 7h8M8 11h8M8 15h5"/>',
		user: '<path d="M19 21v-2a4 4 0 0 0-4-4H9a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/>',
		"user-plus":
			'<path d="M2 21v-2a4 4 0 0 0 4-4h4"/><circle cx="10" cy="7" r="4"/><path d="M19 8v6M22 11h-6"/>',
		clipboard:
			'<rect x="8" y="2" width="8" height="4" rx="1"/><path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"/><path d="M9 12h6M9 16h4"/>',
		book: '<path d="M4 19.5v-15A2.5 2.5 0 0 1 6.5 2H20v20H6.5a2.5 2.5 0 0 1 0-5H20"/>',
		search: '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>',
		settings:
			'<path d="M12.2 2h-.4a2 2 0 0 0-2 2v.4a2 2 0 0 1-1 1.7l-.4.2a2 2 0 0 1-2 0l-.3-.2a2 2 0 0 0-2.7.7l-.2.4a2 2 0 0 0 .7 2.7l.3.2a2 2 0 0 1 1 1.7v.4a2 2 0 0 1-1 1.7l-.3.2a2 2 0 0 0-.7 2.7l.2.4a2 2 0 0 0 2.7.7l.3-.2a2 2 0 0 1 2 0l.4.2a2 2 0 0 1 1 1.7v.4a2 2 0 0 0 2 2h.4a2 2 0 0 0 2-2v-.4a2 2 0 0 1 1-1.7l.4-.2a2 2 0 0 1 2 0l.3.2a2 2 0 0 0 2.7-.7l.2-.4a2 2 0 0 0-.7-2.7l-.3-.2a2 2 0 0 1-1-1.7v-.4a2 2 0 0 1 1-1.7l.3-.2a2 2 0 0 0 .7-2.7l-.2-.4a2 2 0 0 0-2.7-.7l-.3.2a2 2 0 0 1-2 0l-.4-.2a2 2 0 0 1-1-1.7V4a2 2 0 0 0-2-2Z"/><circle cx="12" cy="12" r="3"/>',
		upload:
			'<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="m17 8-5-5-5 5"/><path d="M12 3v12"/>',
		share:
			'<circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/><circle cx="18" cy="19" r="3"/><path d="m15.41 6.51-6.82 3.98"/><path d="m8.59 13.51 6.83 3.98"/>',
	};

	/* Group a Decimal string without converting it to a float. */
	function money(value) {
		const text = String(value === null || value === undefined ? "0" : value).trim();
		const negative = text.charAt(0) === "-";
		const body = negative ? text.slice(1) : text;
		const parts = body.split(".");
		const whole = (parts[0] || "0").replace(/\B(?=(\d{3})+(?!\d))/g, ",");
		const fraction = ((parts[1] || "") + "00").slice(0, 2);
		return (negative ? "-" : "") + whole + "." + fraction;
	}

	function currency(value) {
		const code = (state.overview && state.overview.currency) || "EGP";
		return t(code) + " " + money(value);
	}

	/* Compact display (DEC-140): shift the decimal point of the server's
	   Decimal string with character maths only, never with a numeric conversion.
	   The exact amount stays in the `title` tooltip (see render_kpis). */
	function increment_digits(digits) {
		let carry = 1;
		let out = digits;
		for (let i = out.length - 1; i >= 0 && carry; i--) {
			const next = String.fromCharCode(out.charCodeAt(i) + carry);
			carry = next === ":" ? 1 : 0;
			out = out.slice(0, i) + (carry ? "0" : next) + out.slice(i + 1);
		}
		return carry ? "1" + out : out;
	}

	function decimal_parts(value) {
		const text = String(value === null || value === undefined ? "0" : value).trim();
		const negative = text.charAt(0) === "-";
		const body = negative ? text.slice(1) : text;
		const parts = body.split(".");
		return { negative: negative, whole: (parts[0] || "0").replace(/^0+(?=\d)/, ""), fraction: parts[1] || "" };
	}

	function scaled_decimal(value, places) {
		const parsed = decimal_parts(value);
		const all = parsed.whole + parsed.fraction;
		const point = parsed.whole.length - places;
		let whole;
		let fraction;
		if (point <= 0) {
			whole = "0";
			fraction = "0".repeat(-point) + all;
		} else {
			whole = all.slice(0, point) || "0";
			fraction = all.slice(point);
		}
		let kept = (fraction + "00").slice(0, 2);
		if (fraction.charAt(2) >= "5") {
			if (kept === "99") {
				whole = increment_digits(whole);
				kept = "00";
			} else {
				kept = increment_digits(kept.padStart(2, "0")).slice(-2);
			}
		}
		whole = whole.replace(/^0+(?=\d)/, "") || "0";
		return (parsed.negative ? "-" : "") + whole + "." + kept;
	}

	function compact_money(value) {
		const parsed = decimal_parts(value);
		const digits = parsed.whole.replace(/^0+(?=\d)/, "").length;
		if (digits <= 3) return money(value);
		if (digits <= 6) return scaled_decimal(value, 3) + " " + t("K");
		if (digits <= 9) return scaled_decimal(value, 6) + " " + t("M");
		return scaled_decimal(value, 9) + " " + t("B");
	}

	function compact_currency(value) {
		const code = (state.overview && state.overview.currency) || "EGP";
		return t(code) + " " + compact_money(value);
	}

	function count(value) {
		return String(value === null || value === undefined ? "0" : value);
	}

	function kpi_value(kpi) {
		return kpi.kind === "money" ? currency(kpi.value) : count(kpi.value);
	}

	function kpi_display(kpi) {
		return kpi.kind === "money" ? compact_currency(kpi.value) : count(kpi.value);
	}

	function percent(value) {
		return String(value === null || value === undefined ? "" : value);
	}

	function range_label() {
		const resolved = state.overview && state.overview.range;
		if (!resolved) return PRESET_LABELS[state.preset] || "";
		const start = frappe.datetime.str_to_user(resolved.start);
		const end = frappe.datetime.str_to_user(resolved.end);
		if (resolved.start === resolved.end) return start;
		return start + " – " + end;
	}

	function delta_label() {
		if (state.preset === "today" || state.preset === "yesterday") return t("vs yesterday");
		if (state.preset === "this_month" || state.preset === "last_month") return t("vs last month");
		return t("vs previous period");
	}

	/* Percentage shares are geometry, not money: the numerator and the
	   denominator are the server's Decimal strings. */
	function share(value, total) {
		const whole = Number(total);
		if (!whole) return "0";
		return ((Number(value) / whole) * 100).toFixed(1);
	}

	function error_message(error) {
		try {
			const messages = JSON.parse((error && error._server_messages) || "[]");
			if (messages.length) {
				const first = JSON.parse(messages[0]);
				if (first && first.message) return frappe.utils.strip_html(first.message);
			}
		} catch (parse_error) {
			/* fall through to the generic message */
		}
		return (error && (error.message || error.statusText)) || t("Something went wrong.");
	}

	function show_error(error) {
		const message = error_message(error);
		const body = host.querySelector("[data-error]");
		if (!body) return;
		body.hidden = false;
		body.querySelector("[data-error-text]").textContent = message;
	}

	// ------------------------------------------------------------------
	// Static shells (DEC-140/141, hero DEC-146): the dashboard is a framed
	// hero (header + KPIs on the reference blue panel), then the single
	// alerts bar, Quick Actions and the icon sections; analytics lives on
	// its own expanded workspace page (analytics mode). Navigation is in
	// the sidebar.
	// ------------------------------------------------------------------
	const shell_head = [
		'<section class="df-hero">',
		'<header class="df-head">',
		'  <div class="df-welcome">',
		'    <h1 class="df-title" data-greeting></h1>',
		'    <p class="df-subtitle" data-subtitle></p>',
		"  </div>",
		'  <div class="df-range" data-range>',
		'    <label class="df-range-icon" for="df-range-select">' + icon("calendar") + "</label>",
		'    <select id="df-range-select" class="df-range-select" data-range-select></select>',
		'    <form class="df-range-custom" data-range-form hidden>',
		'      <input type="date" name="start" data-range-start required>',
		'      <span class="df-range-dash" aria-hidden="true">–</span>',
		'      <input type="date" name="end" data-range-end required>',
		'      <button type="submit" class="df-btn df-btn--primary">' + t("Apply") + "</button>",
		"    </form>",
		"  </div>",
		"</header>",
		'<div class="df-error" data-error hidden role="alert">',
		icon("bell"),
		'  <span data-error-text></span>',
		'  <button type="button" class="df-btn" data-retry>' + t("Retry") + "</button>",
		"</div>",
		'<section class="df-kpis" data-kpis aria-label="' + esc(t("Key figures")) + '"></section>',
		"</section>",
		'<div class="df-alerts" data-alerts role="status" hidden></div>',
		'<section class="df-actions" data-actions aria-labelledby="df-actions-title" hidden>',
		'  <h2 class="df-section-title" id="df-actions-title">' + icon("bolt") + "<span>" + t("Quick Actions") + "</span></h2>",
		'  <div class="df-action-grid" data-action-grid></div>',
		"</section>",
		'<div data-tile-sections></div>',
	].join("\n");

	const shell_analytics = [
		'<section class="df-hero">',
		'<header class="df-head">',
		'  <div class="df-welcome">',
		'    <h1 class="df-title" data-greeting></h1>',
		'    <p class="df-subtitle" data-subtitle></p>',
		"  </div>",
		'  <div class="df-range" data-range>',
		'    <label class="df-range-icon" for="df-range-select">' + icon("calendar") + "</label>",
		'    <select id="df-range-select" class="df-range-select" data-range-select></select>',
		'    <form class="df-range-custom" data-range-form hidden>',
		'      <input type="date" name="start" data-range-start required>',
		'      <span class="df-range-dash" aria-hidden="true">–</span>',
		'      <input type="date" name="end" data-range-end required>',
		'      <button type="submit" class="df-btn df-btn--primary">' + t("Apply") + "</button>",
		"    </form>",
		"  </div>",
		"</header>",
		'<div class="df-error" data-error hidden role="alert">',
		icon("bell"),
		'  <span data-error-text></span>',
		'  <button type="button" class="df-btn" data-retry>' + t("Retry") + "</button>",
		"</div>",
		"</section>",
		'<section class="df-analytics" id="analytics" data-analytics aria-labelledby="df-analytics-title">',
		'  <h2 class="df-section-title" id="df-analytics-title">' + icon("chart") + "<span>" + t("Analytics & Insights") + "</span></h2>",
		'  <div class="df-panel-grid" data-panel-grid></div>',
		"</section>",
	].join("\n");

	function render_shell() {
		host.classList.toggle("df-rtl", RTL);
		host.classList.toggle("df-ltr", !RTL);
		host.setAttribute("dir", RTL ? "rtl" : "ltr");
		host.classList.toggle("df-mode-analytics", ANALYTICS_MODE);
		host.innerHTML = ANALYTICS_MODE ? shell_analytics : shell_head;

		const select = host.querySelector("[data-range-select]");
		Object.keys(PRESET_LABELS).forEach((key) => {
			const option = document.createElement("option");
			option.value = key;
			option.textContent = PRESET_LABELS[key];
			select.appendChild(option);
		});
		select.value = state.preset;

		host.querySelector("[data-greeting]").textContent = ANALYTICS_MODE
			? t("Analytics & Insights")
			: USER_NAME
				? t("Welcome back, {0}!", [USER_NAME])
				: t("Welcome back!");
		host.querySelector("[data-subtitle]").textContent = t("Here's what's happening at {0} today", [
			t("Dukkan"),
		]);
		render_skeleton();
	}

	function render_skeleton() {
		const kpis = host.querySelector("[data-kpis]");
		if (!kpis) {
			const grid_only = host.querySelector("[data-panel-grid]");
			if (grid_only) {
				grid_only.innerHTML = PANELS.map(
					(panel) =>
						'<article class="df-panel df-card"><header class="df-panel-head">' +
						'<span class="df-panel-title-row">' +
						icon(panel.icon) +
						"<h3>" +
						esc(panel.title()) +
						"</h3></span></header>" +
						'<div class="df-panel-body"><span class="df-skeleton df-skeleton--chart"></span></div></article>'
				).join("");
			}
			return;
		}
		kpis.innerHTML = Array.from({ length: 5 })
			.map(
				() =>
					'<div class="df-kpi df-card"><span class="df-skeleton df-skeleton--chip"></span>' +
					'<div class="df-kpi-copy"><span class="df-skeleton df-skeleton--line"></span>' +
					'<span class="df-skeleton df-skeleton--value"></span></div></div>'
			)
			.join("");
		const grid = host.querySelector("[data-panel-grid]");
		if (!grid) return;
		grid.innerHTML = PANELS.map(
			(panel) =>
				'<article class="df-panel df-card"><header class="df-panel-head">' +
				'<span class="df-panel-title-row">' +
				icon(panel.icon) +
				"<h3>" +
				esc(panel.title()) +
				"</h3></span></header>" +
				'<div class="df-panel-body"><span class="df-skeleton df-skeleton--chart"></span></div></article>'
		).join("");
	}

	// ------------------------------------------------------------------
	// Overview: greeting, KPIs, alerts, actions, panels.
	// ------------------------------------------------------------------
	function render_overview() {
		const overview = state.overview;
		if (!overview) return;
		host.querySelector("[data-subtitle]").textContent = t(
			"Here's what's happening at {0} today",
			[overview.company.label]
		);
		const select = host.querySelector("[data-range-select]");
		select.value = state.preset;
		select.title = range_label();
		if (ANALYTICS_MODE) {
			render_panels(overview.can);
			load_charts();
			return;
		}
		render_kpis(overview.kpis);
		render_alerts(overview.alerts, overview.warnings);
		render_actions(overview.can);
		render_tiles(overview.can);
		load_charts();
	}

	const KPI_ORDER = ["sales_today", "sales_range", "stock_value", "active_customers", "receivables"];

	function kpi_meta(key) {
		switch (key) {
			case "sales_today":
				return { label: t("Today's Sales"), icon: "cart", tone: "teal", delta: true };
			case "sales_range":
				return {
					label: PRESET_LABELS[state.preset] || t("This Month"),
					icon: "calendar",
					tone: "blue",
					delta: true,
				};
			case "stock_value":
				return { label: t("Stock Value"), icon: "box", tone: "green", delta: false };
			case "active_customers":
				return { label: t("Active Customers"), icon: "users", tone: "purple", delta: true };
			case "receivables":
				return { label: t("Receivables"), icon: "wallet", tone: "orange", delta: false };
			default:
				return { label: key, icon: "box", tone: "teal", delta: false };
		}
	}

	function delta_markup(kpi) {
		if (kpi.delta_percent === null || kpi.delta_percent === undefined) return "";
		const up = kpi.delta_direction === "up";
		const flat = kpi.delta_direction === "flat";
		const name = flat ? "arrow-right" : up ? "trending-up" : "trending-down";
		const tone = flat ? "flat" : up ? "up" : "down";
		const value = percent(kpi.delta_percent).replace("-", "");
		return (
			'<p class="df-kpi-delta df-kpi-delta--' +
			tone +
			'">' +
			icon(name) +
			"<span>" +
			esc(value) +
			"%</span><span class=\"df-kpi-delta-label\">" +
			esc(delta_label()) +
			"</span></p>"
		);
	}

	function render_kpis(kpis) {
		const grid = host.querySelector("[data-kpis]");
		grid.innerHTML = KPI_ORDER.filter((key) => kpis && kpis[key])
			.map((key) => {
				const kpi = kpis[key];
				const meta = kpi_meta(key);
				return (
					'<article class="df-kpi df-card" data-kpi="' +
					key +
					'"><span class="df-kpi-chip df-kpi-chip--' +
					meta.tone +
					'">' +
					icon(meta.icon) +
					'</span><div class="df-kpi-copy"><p class="df-kpi-label">' +
					esc(meta.label) +
					'</p><p class="df-kpi-value" dir="ltr" title="' +
					esc(kpi_value(kpi)) +
					'">' +
					esc(kpi_display(kpi)) +
					"</p>" +
					(meta.delta ? delta_markup(kpi) : "") +
					"</div></article>"
				);
			})
			.join("");
		if (!grid.children.length) {
			grid.innerHTML = '<p class="df-empty">' + esc(t("No key figures are available for your role.")) + "</p>";
		}
	}

	function alert_items(alerts) {
		if (!alerts) return [];
		const items = [];
		if (alerts.unbilled_receipts) {
			items.push({
				count: alerts.unbilled_receipts,
				label: t("purchase receipts awaiting supplier invoices"),
				href: "/desk/purchase-receipt?status=" + encodeURIComponent("To Bill"),
			});
		}
		if (alerts.low_stock) {
			items.push({
				count: alerts.low_stock,
				label: t("low-stock items"),
				href: "/desk/query-report/Dukkan%20Low%20Stock",
			});
		}
		if (alerts.overdue_invoices) {
			items.push({
				count: alerts.overdue_invoices,
				label: t("overdue customer balances"),
				href: "/desk/sales-invoice?status=Overdue",
			});
		}
		if (alerts.pending_approvals) {
			items.push({
				count: alerts.pending_approvals,
				label: t("pending Dukkan Guard approvals"),
				href: "/desk/dukkan-override-approval?status=Pending",
			});
		}
		return items;
	}

	/* One bar below the KPIs (DEC-140): alert categories as chips, then any
	   configuration warnings inline. A warning says the server could not
	   evaluate a metric (for example no store warehouse is configured), so a
	   hidden all-clear would be a lie; it never gets a second strip. */
	function render_alerts(alerts, warnings) {
		const banner = host.querySelector("[data-alerts]");
		if (!banner) return;
		const items = alert_items(alerts);
		const messages = (warnings || []).filter(Boolean);
		if (!items.length && !messages.length) {
			banner.hidden = true;
			banner.innerHTML = "";
			return;
		}
		const heading = items.length
			? items.length === 1
				? t("1 item requires attention:")
				: t("{0} items require attention:", [items.length])
			: t("Configuration notice:");
		const chips = items
			.map(
				(item) =>
					'<a class="df-alert-chip" href="' +
					esc(item.href) +
					'"><span aria-hidden="true">•</span> ' +
					esc(item.count + " " + item.label) +
					"</a>"
			)
			.join("");
		const notes = messages
			.map(
				(message) =>
					'<span class="df-alert-warning"><span aria-hidden="true">•</span> ' + esc(message) + "</span>"
			)
			.join("");
		const more = items.length
			? '<button type="button" class="df-alerts-more" data-alerts-more>' +
				esc(t("View Details")) +
				icon("arrow-right") +
				"</button>"
			: "";
		banner.innerHTML =
			icon("bell") +
			'<strong class="df-alerts-title">' +
			esc(heading) +
			"</strong>" +
			'<div class="df-alerts-list">' +
			chips +
			notes +
			"</div>" +
			more;
		banner.hidden = false;
		banner.style.setProperty("--df-alert-total", String(items.length));
	}

	// DEC-172: New Sales Invoice is the first Quick Action tile.
	const ACTIONS = [
		{
			key: "sell",
			label: () => t("New Sales Invoice"),
			hint: () => t("Create invoice"),
			icon: "file-plus",
			tone: "blue",
			href: "/desk/sales-invoice/new",
			can: (can) => can.sales,
		},
		{
			key: "purchase",
			label: () => t("New Purchase"),
			hint: () => t("Create purchase order"),
			icon: "cart",
			tone: "purple",
			href: "/desk/purchase-invoice/new",
			can: (can) => can.purchasing,
		},
		{
			key: "receive",
			label: () => t("Receive Goods"),
			hint: () => t("Update stock"),
			icon: "box",
			tone: "green",
			href: "/desk/purchase-receipt/new",
			can: (can) => can.purchasing,
		},
		{
			key: "pos",
			label: () => t("Open POS"),
			hint: () => t("Start selling"),
			icon: "monitor",
			tone: "cyan",
			href: "/pos/",
			can: (can) => can.sales,
		},
	];

	function render_actions(can) {
		const section = host.querySelector("[data-actions]");
		const grid = host.querySelector("[data-action-grid]");
		const allowed = ACTIONS.filter((action) => action.can(can));
		if (!allowed.length) {
			section.hidden = true;
			return;
		}
		grid.innerHTML = allowed
			.map(
				(action) =>
					'<a class="df-action df-action--' +
					esc(action.tone || "teal") +
					'" href="' +
					esc(action.href) +
					'" target="_blank" rel="noopener">' +
					icon(action.icon) +
					'<span class="df-action-title">' +
					esc(action.label()) +
					'</span><span class="df-action-hint">' +
					esc(action.hint()) +
					"</span></a>"
			)
			.join("");
		section.hidden = false;
	}


	/* Icon sections (DEC-141): the daily destinations per area, in the same
	   tinted-tile style as Quick Actions. Each tile is gated by the server
	   capability map; the destination itself re-checks permissions. */
	const TILE_SECTIONS = [
		{
			key: "sales",
			title: () => t("Sales"),
			icon: "cart",
			tone: "blue",
			can: (can) => can.sales,
			tiles: [
				{ label: () => t("New Sales Invoice"), icon: "file-plus", href: "/desk/sales-invoice/new", can: (can) => can.sales },
				{ label: () => t("Sales Invoices"), icon: "receipt", href: "/desk/sales-invoice", can: (can) => can.sales },
				{ label: () => t("Share Invoices"), icon: "share", href: "/desk/dukkan-invoices", can: (can) => can.sales },
				{ label: () => t("New Customer"), icon: "user-plus", href: "/desk/customer/new", quick: "customer", can: (can) => can.sales },
				{ label: () => t("Customers"), icon: "users", href: "/desk/customer", can: (can) => can.sales },
				{ label: () => t("Product Info"), icon: "search", href: "/product_info", can: () => true },
			],
		},
		{
			key: "purchasing",
			title: () => t("Purchasing"),
			icon: "cart",
			tone: "purple",
			can: (can) => can.purchasing,
			tiles: [
				{ label: () => t("New Purchase Invoice"), icon: "file-plus", href: "/desk/purchase-invoice/new", can: (can) => can.purchasing },
				{ label: () => t("Purchase Invoices"), icon: "receipt", href: "/desk/purchase-invoice", can: (can) => can.purchasing },
				{ label: () => t("New Purchase Receipt"), icon: "package-check", href: "/desk/purchase-receipt/new", can: (can) => can.purchasing },
				{ label: () => t("Purchase Receipts"), icon: "clipboard", href: "/desk/purchase-receipt", can: (can) => can.purchasing },
				{ label: () => t("New Supplier"), icon: "user-plus", href: "/desk/supplier/new", quick: "supplier", can: (can) => can.purchasing },
				{ label: () => t("Suppliers"), icon: "users", href: "/desk/supplier", can: (can) => can.purchasing },
			],
		},
		{
			key: "inventory",
			title: () => t("Inventory Operations / عمليات المخزون"),
			icon: "box",
			tone: "green",
			can: () => true,
			tiles: [
				{ label: () => t("New Item"), icon: "file-plus", href: "/desk/item/new", quick: "item", can: (can) => can.inventory },
				{ label: () => t("Items"), icon: "box", href: "/desk/item", can: (can) => can.inventory },
				{ label: () => t("Import Items"), icon: "upload", href: "/desk/dukkan-item-import", can: (can) => can.inventory },
				{ label: () => t("New Stock Reconciliation"), icon: "clipboard", href: "/desk/stock-reconciliation/new", can: (can) => can.inventory },
				{ label: () => t("Stock Reconciliation"), icon: "clipboard", href: "/desk/stock-reconciliation", can: (can) => can.inventory },
				{ label: () => t("Inventory Operations / عمليات المخزون"), icon: "clipboard", href: "/desk/dukkan-ops", can: () => true },
			],
		},
		{
			key: "accounts",
			title: () => t("Accounts"),
			icon: "wallet",
			tone: "orange",
			can: (can) => can.accounts,
			tiles: [
				{ label: () => t("New Payment Entry"), icon: "wallet", href: "/desk/payment-entry/new", can: (can) => can.accounts },
				{ label: () => t("New Journal Entry"), icon: "book", href: "/desk/journal-entry/new", can: (can) => can.accounts },
				{ label: () => t("Party Statement"), icon: "receipt", href: "/desk/query-report/Party%20Statement", can: (can) => can.accounts },
			],
		},
	];

	function render_tiles(can) {
		const wrap = host.querySelector("[data-tile-sections]");
		if (!wrap) return;
		wrap.innerHTML = TILE_SECTIONS.map((section) => {
			if (!section.can(can)) return "";
			const tiles = section.tiles.filter((tile) => tile.can(can));
			if (!tiles.length) return "";
			const title_id = "df-tiles-" + section.key + "-title";
			return (
				'<section class="df-tiles" aria-labelledby="' +
				title_id +
				'"><h2 class="df-section-title" id="' +
				title_id +
				'">' +
				icon(section.icon) +
				"<span>" +
				esc(section.title()) +
				"</span></h2>" +
				'<div class="df-tile-grid">' +
				tiles
					.map(
						(tile) =>
							'<a class="df-action df-tile df-action--' +
							esc(section.tone) +
							'" href="' +
							esc(tile.href) +
							'" target="_blank" rel="noopener"' +
							(tile.quick ? ' data-quick-entry="' + esc(tile.quick) + '"' : "") +
							">" +
							icon(tile.icon) +
							'<span class="df-action-title">' +
							esc(tile.label()) +
							"</span></a>"
					)
					.join("") +
				"</div></section>"
			);
		}).join("");
	}

	const PANELS = [
		{
			key: "sales_trend",
			title: () => t("Sales Trend"),
			icon: "chart",
			can: (can) => can.sales,
		},
		{
			key: "sales_by_item_group",
			title: () => t("Sales by Item Group"),
			icon: "box",
			can: (can) => can.sales,
		},
		{
			key: "payment_modes",
			title: () => t("Payment Modes"),
			icon: "wallet",
			can: (can) => can.accounts,
		},
		{
			key: "top_customers",
			title: () => t("Top Customers"),
			icon: "users",
			can: (can) => can.sales,
		},
		{
			key: "top_suppliers",
			title: () => t("Top Suppliers"),
			icon: "cart",
			can: (can) => can.purchasing,
		},
		{
			key: "receivables_ageing",
			title: () => t("Receivables Ageing"),
			icon: "wallet",
			can: (can) => can.accounts && can.sales,
		},
	];

	function render_panels(can) {
		const section = host.querySelector("[data-analytics]");
		const grid = host.querySelector("[data-panel-grid]");
		const allowed = PANELS.filter((panel) => panel.can(can));
		if (!allowed.length) {
			section.hidden = true;
			return;
		}
		grid.innerHTML = allowed
			.map(
				(panel) =>
					'<article class="df-panel df-card" data-panel="' +
					panel.key +
					'"><header class="df-panel-head"><span class="df-panel-title-row">' +
					icon(panel.icon) +
					"<h3>" +
					esc(panel.title()) +
					'</h3></span><span class="df-panel-sub">' +
					esc(range_label()) +
					"</span></header>" +
					'<div class="df-panel-body">' +
					skeleton() +
					"</div></article>"
			)
			.join("");
		section.hidden = false;
	}

	function skeleton() {
		return '<span class="df-skeleton df-skeleton--chart"></span>';
	}

	// ------------------------------------------------------------------
	// Panels: bar, donut, list and the ageing variant.
	// ------------------------------------------------------------------
	function chart_parts(data) {
		const labels = (data && data.labels) || [];
		const dataset = ((data && data.datasets) || [])[0] || { values: [] };
		const values = dataset.values || [];
		return { labels: labels, values: values, total: (data && data.total) || "0.00" };
	}

	function empty_panel(message) {
		return '<p class="df-empty">' + esc(message || t("No data for this period")) + "</p>";
	}

	function render_panel(panel, data) {
		if (panel.key === "receivables_ageing") return render_ageing(data);
		if (!data) return empty_panel(t("Could not load this panel"));
		const parts = chart_parts(data);
		if (!parts.labels.length) return empty_panel();
		if (data.type === "bar") return render_bars(parts);
		if (data.type === "donut") return render_donut(parts);
		return render_list(parts, data.type === "list");
	}

	function render_bars(parts) {
		const count = parts.labels.length;
		const values = parts.values.map((value) => Number(value));
		const max = Math.max.apply(null, values.concat([0])) || 1;
		const width = 640;
		const height = 220;
		const left = 8;
		const right = 8;
		const top = 12;
		const baseline = 176;
		const slot = (width - left - right) / Math.max(count, 1);
		const barWidth = Math.max(4, Math.min(34, slot * 0.55));
		const step = Math.max(1, Math.ceil(count / 8));

		const bars = parts.labels
			.map((label, index) => {
				const value = values[index] || 0;
				const barHeight = Math.max(value > 0 ? 2 : 0, (value / max) * (baseline - top));
				const x = left + slot * index + (slot - barWidth) / 2;
				const y = baseline - barHeight;
				const showLabel = index % step === 0 || index === count - 1;
				return (
					'<g class="df-bar"><title>' +
					esc(label + ": " + currency(parts.values[index])) +
					"</title>" +
					'<rect class="df-bar-shape" x="' +
					x.toFixed(1) +
					'" y="' +
					y.toFixed(1) +
					'" width="' +
					barWidth.toFixed(1) +
					'" height="' +
					barHeight.toFixed(1) +
					'" rx="4"/>' +
					(showLabel
						? '<text class="df-axis-label" x="' +
						  (x + barWidth / 2).toFixed(1) +
						  '" y="' +
						  (baseline + 20) +
						  '" text-anchor="middle">' +
						  esc(label) +
						  "</text>"
						: "") +
					"</g>"
				);
			})
			.join("");

		const gridlines = [0.25, 0.5, 0.75, 1]
			.map((ratio) => {
				const y = baseline - ratio * (baseline - top);
				return (
					'<line class="df-grid" x1="' +
					left +
					'" x2="' +
					(width - right) +
					'" y1="' +
					y.toFixed(1) +
					'" y2="' +
					y.toFixed(1) +
					'"/>'
				);
			})
			.join("");

		return (
			'<div class="df-chart" dir="ltr"><svg viewBox="0 0 ' +
			width +
			" " +
			height +
			'" role="img" aria-label="' +
			esc(t("Sales Trend")) +
			'">' +
			gridlines +
			'<line class="df-axis" x1="' +
			left +
			'" x2="' +
			(width - right) +
			'" y1="' +
			baseline +
			'" y2="' +
			baseline +
			'"/>' +
			bars +
			"</svg></div>"
		);
	}

	const SEGMENT_CLASSES = [
		"df-seg--teal",
		"df-seg--blue",
		"df-seg--green",
		"df-seg--amber",
		"df-seg--purple",
		"df-seg--orange",
		"df-seg--cyan",
		"df-seg--red",
	];

	function donut_svg(parts) {
		const radius = 52;
		const circumference = 2 * Math.PI * radius;
		const values = parts.values.map((value) => Math.max(0, Number(value)));
		// The denominator is the server's total, so the browser never adds
		// amounts of its own.
		const scale = Math.abs(Number(parts.total)) || 1;
		let offset = 0;
		const segments = values
			.map((value, index) => {
				const length = Math.min(circumference, (value / scale) * circumference);
				const segment =
					'<circle class="df-donut-seg ' +
					SEGMENT_CLASSES[index % SEGMENT_CLASSES.length] +
					'" cx="64" cy="64" r="' +
					radius +
					'" stroke-dasharray="' +
					length.toFixed(2) +
					" " +
					(circumference - length).toFixed(2) +
					'" stroke-dashoffset="' +
					(-offset).toFixed(2) +
					'"><title>' +
					esc((parts.labels[index] || "") + ": " + currency(parts.values[index])) +
					"</title></circle>";
				offset += length;
				return segment;
			})
			.join("");
		return (
			'<svg class="df-donut" viewBox="0 0 128 128" role="img" aria-label="' +
			esc(t("Share of the total")) +
			'"><g transform="rotate(-90 64 64)">' +
			'<circle class="df-donut-track" cx="64" cy="64" r="' +
			radius +
			'"/>' +
			segments +
			"</g></svg>"
		);
	}

	function render_donut(parts) {
		if (!parts.values.length) return empty_panel();
		const total = Number(parts.total);
		if (!total) return empty_panel();
		const legend = parts.labels
			.map((label, index) => {
				const value = parts.values[index] || "0";
				return legend_row(label, share(value, parts.total) + "%", index);
			})
			.join("");
		return (
			'<div class="df-donut-wrap" dir="ltr">' +
			donut_svg(parts) +
			'<ul class="df-legend">' +
			legend +
			"</ul></div>"
		);
	}

	function legend_row(label, display, index) {
		return (
			'<li class="df-legend-row"><span class="df-legend-dot ' +
			SEGMENT_CLASSES[(index || 0) % SEGMENT_CLASSES.length] +
			'"></span><span class="df-legend-name">' +
			esc(label || t("Other")) +
			'</span><span class="df-legend-value" dir="ltr">' +
			esc(display) +
			"</span></li>"
		);
	}

	function render_list(parts) {
		if (!parts.labels.length) return empty_panel();
		const rows = parts.labels
			.slice(0, 6)
			.map((label, index) => {
				const value = parts.values[index] || "0";
				return (
					'<li class="df-list-row"><span class="df-list-name" title="' +
					esc(label || t("Other")) +
					'">' +
					esc(label || t("Other")) +
					'</span><span class="df-list-value" dir="ltr">' +
					esc(currency(value)) +
					"</span></li>"
				);
			})
			.join("");
		return '<ul class="df-list">' + rows + "</ul>";
	}

	function render_ageing(data) {
		if (!data || data.permitted === false) return empty_panel(t("You cannot see this report."));
		const parts = chart_parts(data);
		if (!parts.labels.length) return empty_panel();
		const legend = parts.labels
			.map((label, index) => legend_row(label, currency(parts.values[index] || "0"), index))
			.join("");
		const credits =
			data.credits && data.credits !== "0.00"
				? '<p class="df-panel-note">' + esc(t("Customer credits not included")) + ": " + esc(currency(data.credits)) + "</p>"
				: "";
		// Each bucket prints the report's own money total, not a share: the
		// ageing list is a balance sheet, so percentages would mislead.
		return (
			'<div class="df-donut-wrap df-donut-wrap--balances" dir="ltr">' +
			donut_svg(parts) +
			'<ul class="df-legend">' +
			legend +
			"</ul></div>" +
			credits
		);
	}

	// ------------------------------------------------------------------
	// Data loading.
	// ------------------------------------------------------------------
	function load_charts() {
		if (!ANALYTICS_MODE) return;
		const request = state.request;
		const resolved = state.overview.range;
		PANELS.forEach((panel) => {
			if (!state.overview.can || !panel.can(state.overview.can)) return;
			const card = host.querySelector('[data-panel="' + panel.key + '"] .df-panel-body');
			if (!card) return;
			frappe
				.xcall(METHOD + "get_chart", {
					key: panel.key,
					start: resolved.start,
					end: resolved.end,
				})
				.then((data) => {
					if (request !== state.request) return;
					card.innerHTML = render_panel(panel, data);
				})
				.catch((error) => {
					if (request !== state.request) return;
					card.innerHTML = empty_panel(error_message(error) || t("Could not load this panel"));
				});
		});
	}

	function load() {
		const request = ++state.request;
		const error = host.querySelector("[data-error]");
		if (error) error.hidden = true;
		host.setAttribute("aria-busy", "true");
		frappe
			.xcall(METHOD + "get_overview", {
				preset: state.preset,
				start: state.start,
				end: state.end,
			})
			.then((overview) => {
				if (request !== state.request) return;
				state.overview = overview;
				render_overview();
			})
			.catch((failure) => {
				if (request !== state.request) return;
				show_error(failure);
			})
			.finally(() => {
				if (request === state.request) host.removeAttribute("aria-busy");
			});
	}

	// ------------------------------------------------------------------
	// Events.
	// ------------------------------------------------------------------
	function show_details_dialog() {
		const items = alert_items(state.overview && state.overview.alerts);
		if (!items.length) return;
		const rows = items
			.map(
				(item) =>
					'<tr><td style="padding:6px 0;">' +
					esc(item.label) +
					'</td><td style="padding:6px 0;text-align:end;font-weight:600;">' +
					esc(item.count) +
					'</td><td style="padding:6px 0;text-align:end;"><a href="' +
					esc(item.href) +
					'">' +
					esc(t("Open")) +
					"</a></td></tr>"
			)
			.join("");
		frappe.msgprint({
			title: t("Items requiring attention"),
			indicator: "orange",
			message: '<table style="width:100%;border-collapse:collapse;">' + rows + "</table>",
		});
	}

	host.addEventListener("change", function (event) {
		if (!event.target.matches("[data-range-select]")) return;
		state.preset = event.target.value;
		const form = host.querySelector("[data-range-form]");
		if (state.preset === "custom") {
			form.hidden = false;
			const start = form.querySelector("[data-range-start]");
			if (!start.value) start.value = (state.overview && state.overview.range.start) || "";
			const end = form.querySelector("[data-range-end]");
			if (!end.value) end.value = (state.overview && state.overview.range.end) || "";
			start.focus();
			return;
		}
		form.hidden = true;
		state.start = null;
		state.end = null;
		load();
	});

	host.addEventListener("submit", function (event) {
		if (!event.target.matches("[data-range-form]")) return;
		event.preventDefault();
		const start = event.target.querySelector("[data-range-start]").value;
		const end = event.target.querySelector("[data-range-end]").value;
		if (!start || !end || end < start) {
			frappe.show_alert({ message: t("Pick a valid date range."), indicator: "orange" });
			return;
		}
		state.preset = "custom";
		state.start = start;
		state.end = end;
		load();
	});

	host.addEventListener("click", function (event) {
		// DEC-183: New Customer / New Supplier / New Item tiles open the same
		// quick-entry dialogs as the list Add buttons instead of the full form.
		const quick = event.target.closest("[data-quick-entry]");
		if (quick) {
			const kind = quick.getAttribute("data-quick-entry");
			if (kind === "item") {
				if (typeof window.dukkan_open_item_dialog === "function") {
					event.preventDefault();
					event.stopPropagation();
					window.dukkan_open_item_dialog();
					return;
				}
			} else if (kind === "customer" || kind === "supplier") {
				if (typeof frappe.new_doc === "function") {
					event.preventDefault();
					event.stopPropagation();
					frappe.new_doc(kind === "customer" ? "Customer" : "Supplier");
					return;
				}
			}
		}
		if (event.target.closest("[data-alerts-more]")) {
			event.preventDefault();
			show_details_dialog();
			return;
		}
		if (event.target.closest("[data-retry]")) {
			event.preventDefault();
			load();
		}
	});

	/* The sidebar Analytics item points at /desk/dukkan#analytics
	   (DEC-140); bring that section into view when the hash arrives or is
	   already present once the panels render. */
	function scroll_to_analytics(force) {
		// The sidebar click sets a window flag because the Desk router strips
		// the hash in the SPA and the block may remount before data arrives.
		const wanted =
			force || window.location.hash === "#analytics" || window.__dukkanflow_seek_analytics;
		if (!wanted) return;
		const section = host.querySelector("[data-analytics]");
		if (!section || section.hidden) return;
		window.__dukkanflow_seek_analytics = false;
		const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
		section.scrollIntoView({ behavior: reduced ? "auto" : "smooth", block: "start" });
	}

	window.addEventListener("hashchange", function () {
		scroll_to_analytics(false);
	});
	document.addEventListener("click", function (event) {
		const anchor =
			event.target && event.target.closest
				? event.target.closest('a[href$="#analytics"]')
				: null;
		if (!anchor) return;
		window.__dukkanflow_seek_analytics = true;
		window.setTimeout(function () {
			scroll_to_analytics(true);
		}, 400);
		window.setTimeout(function () {
			scroll_to_analytics(true);
		}, 2000);
		window.setTimeout(function () {
			scroll_to_analytics(true);
		}, 4500);
	});

	// ------------------------------------------------------------------
	// Mount.
	// ------------------------------------------------------------------
	render_shell();
	load();
})();
