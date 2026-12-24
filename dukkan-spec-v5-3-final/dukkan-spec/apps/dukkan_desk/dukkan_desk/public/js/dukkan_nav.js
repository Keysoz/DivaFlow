/* Dukkan Desk navigation buttons (DEC-160).
 *
 * Loaded through `app_include_js` by the `dukkan_desk` app. Adds Previous/Next
 * page buttons to the Desk page head so staff can move back and forward
 * through the app without hunting for the browser controls. Frappe's router
 * already listens to `popstate` and re-renders, so the buttons just call
 * `window.history.back()` / `window.history.forward()`.
 *
 * The browser does not expose whether back/forward entries exist, so a small
 * per-tab index stored on `history.state` (and the highest index in
 * `sessionStorage`) drives the disabled state. `history.replaceState` keeps
 * any existing state object intact.
 */
(function () {
	"use strict";

	const STATE_KEY = "dukkanNavIndex";
	const MAX_STORAGE_KEY = "dukkanNavMaxIndex";

	function parse_index(value) {
		return typeof value === "number" && Number.isInteger(value) && value >= 0 ? value : null;
	}

	function read_max() {
		try {
			const raw = window.sessionStorage.getItem(MAX_STORAGE_KEY);
			const parsed = parseInt(raw || "0", 10);
			return Number.isInteger(parsed) && parsed >= 0 ? parsed : 0;
		} catch (error) {
			return 0;
		}
	}

	function write_max(value) {
		try {
			window.sessionStorage.setItem(MAX_STORAGE_KEY, String(value));
		} catch (error) {
			// Private mode or storage disabled: the buttons still navigate.
		}
	}

	function state_index() {
		const state = window.history.state;
		return state && typeof state === "object" ? parse_index(state[STATE_KEY]) : null;
	}

	function mark_history(index) {
		const current = window.history.state;
		const state =
			current && typeof current === "object" ? Object.assign({}, current) : {};
		state[STATE_KEY] = index;
		try {
			window.history.replaceState(state, "", window.location.href);
		} catch (error) {
			// A browser can refuse replaceState on opaque origins; navigation
			// still works through the buttons.
		}
	}

	let current_index = state_index();
	if (current_index === null) current_index = 0;
	let max_index = Math.max(read_max(), current_index);
	write_max(max_index);
	mark_history(current_index);

	// A popstate (browser back/forward or our buttons) arrives before Frappe's
	// router finishes re-rendering; remember it so the route change handler
	// does not count the traversal as a new push.
	let popped = false;
	let pop_index = null;
	let pop_timer = null;

	window.addEventListener(
		"popstate",
		() => {
			popped = true;
			pop_index = state_index();
			if (pop_index !== null) current_index = pop_index;
			update_buttons();
			schedule_decoration();
			if (pop_timer) clearTimeout(pop_timer);
			pop_timer = setTimeout(() => {
				popped = false;
				pop_index = null;
				pop_timer = null;
			}, 1500);
		},
		true
	);

	function make_button(kind, icon, label) {
		return $(
			`<button type="button" class="btn btn-default icon-btn dukkan-nav-btn dukkan-nav-${kind}">` +
				`${frappe.utils.icon(icon, "sm")}</button>`
		).attr({ title: label, "aria-label": label });
	}

	function ensure_buttons() {
		if (!document.body) return;
		const areas = document.querySelectorAll(".page-head .title-area");
		if (!areas.length) {
			// Fallback for pages without a standard page head (DEC-183): borrow
			// the page-head itself, or the main section, so the buttons still
			// render instead of silently disappearing.
			// Never attach to the document body: a transient load would leave
			// a stray duplicate once the real title area renders.
			const fallback =
				document.querySelector(".page-head") ||
				document.querySelector(".layout-main-section");
			if (fallback && !fallback.querySelector(":scope > .dukkan-nav")) {
				const $group = $('<span class="dukkan-nav" role="group"></span>').attr(
					"aria-label",
					__("Page navigation")
				);
				$group.append(
					make_button("back", "arrow-left", __("Previous page")),
					make_button("forward", "arrow-right", __("Next page"))
				);
				$(fallback).prepend($group);
			}
			update_buttons();
			return;
		}
		areas.forEach((area) => {
			if (area.querySelector(":scope > .dukkan-nav")) return;
			const $group = $('<span class="dukkan-nav" role="group"></span>').attr(
				"aria-label",
				__("Page navigation")
			);
			$group.append(
				make_button("back", "arrow-left", __("Previous page")),
				make_button("forward", "arrow-right", __("Next page"))
			);
			$(area).prepend($group);
		});
		// A real title area now exists; drop any fallback nav left in the main
		// section from a transient render so buttons never multiply.
		document.querySelectorAll(".layout-main-section > .dukkan-nav").forEach((el) => el.remove());
		update_buttons();
	}

	function update_buttons() {
		document.querySelectorAll(".dukkan-nav-back").forEach((button) => {
			button.disabled = current_index <= 0;
		});
		document.querySelectorAll(".dukkan-nav-forward").forEach((button) => {
			button.disabled = current_index >= max_index;
		});
	}

	let decorating = false;

	function schedule_decoration() {
		if (decorating) return;
		decorating = true;
		setTimeout(() => {
			decorating = false;
			ensure_buttons();
		}, 30);
	}

	$(document).on("click", ".dukkan-nav-back", function (event) {
		event.preventDefault();
		window.history.back();
	});

	$(document).on("click", ".dukkan-nav-forward", function (event) {
		event.preventDefault();
		window.history.forward();
	});

	$(document).on("page-change", schedule_decoration);

	let last_url = window.location.href;

	function sync_route() {
		const url = window.location.href;
		if (popped) {
			popped = false;
			if (pop_index !== null) current_index = pop_index;
			pop_index = null;
			if (pop_timer) {
				clearTimeout(pop_timer);
				pop_timer = null;
			}
		} else if (url !== last_url) {
			current_index += 1;
			max_index = current_index;
			write_max(max_index);
			mark_history(current_index);
		} else {
			mark_history(current_index);
		}
		last_url = url;
		update_buttons();
		schedule_decoration();
	}

	if (frappe.router && typeof frappe.router.on === "function") {
		frappe.router.on("change", sync_route);
	} else {
		// Fallback for non-SPA pages: count document navigations by URL.
		$(document).on("page-change", sync_route);
	}

	if (document.body) {
		const observer = new MutationObserver(schedule_decoration);
		observer.observe(document.body, { childList: true, subtree: true });
		ensure_buttons();
	} else {
		document.addEventListener("DOMContentLoaded", ensure_buttons);
	}
})();
