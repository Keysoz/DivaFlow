app_name = "dukkan_guard"
app_title = "Dukkan Guard"
app_publisher = "Dukkan"
app_description = "Server-side Dukkan business rules"
app_email = "ops@dukkan.local"
app_license = "mit"

# Apps
# ------------------

# required_apps = []

# DEC-105: only the Administrator / System Manager sees the Dukkan Guard tile on
# the Desk apps screen; every other user sees ERPNext and Dukkan. Staff open
# the guard from the Dukkan dashboard.
add_to_apps_screen = [
	{
		"name": app_name,
		"logo": (
			"data:image/svg+xml;base64,"
			"PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHdpZHRoPSI2NCIgaGVpZ2h0"
			"PSI2NCIgdmlld0JveD0iMCAwIDY0IDY0IiByb2xlPSJpbWciIGFyaWEtbGFiZWw9IkRpdmEgR3Vh"
			"cmQiPgogIDxyZWN0IHdpZHRoPSI2NCIgaGVpZ2h0PSI2NCIgcng9IjE0IiBmaWxsPSIjMTk3MWMy"
			"Ii8+CiAgPHBhdGggZD0iTTMyIDEzbDE1IDUuNXYxMC4yYzAgOS40LTYuMiAxNi44LTE1IDIxLjMt"
			"OC44LTQuNS0xNS0xMS45LTE1LTIxLjNWMTguNUwzMiAxM3oiIGZpbGw9IiNmZmZmZmYiIG9wYWNp"
			"dHk9IjAuOTYiLz4KICA8cGF0aCBkPSJNMjQuNSAzMS41bDUgNSAxMC0xMC41IiBmaWxsPSJub25l"
			"IiBzdHJva2U9IiMxOTcxYzIiIHN0cm9rZS13aWR0aD0iMy42IiBzdHJva2UtbGluZWNhcD0icm91"
			"bmQiIHN0cm9rZS1saW5lam9pbj0icm91bmQiLz4KPC9zdmc+Cg=="
		),
		"title": app_title,
		"route": "/desk/dukkan-guard",
		"has_permission": "dukkan_guard.permissions.can_see_admin_apps",
		"sequence_id": 3,
	}
]

# The dock, the rail down the left of the desk, is a document rather than a hook. Author it in
# Manage Dock on a developer-mode site and press Export to App, and it is written to
# `dukkan_guard/dock/dukkan_guard/dukkan_guard.json` for git to carry. An app that ships none has no
# rail: its sidebar gets a switcher in the header instead.
#
# A companion app, one that extends a host app rather than standing on its own, says so with
# `mount_on` on that same record, and its entries are appended to the host's rail. Mounting keeps
# the companion off the apps screen.

# DEC-106: non-admin staff land on the Dukkan dashboard after login.
get_website_user_home_page = "dukkan_guard.home.get_website_user_home_page"

# TASK-LIC-01: offline licensing. The banner warns about the trial and renewal;
# the before_request gate makes Dukkan surfaces read-only after the grace window
# while leaving ERPNext core and the license page reachable; the daily job keeps
# the anti-tamper heartbeat.
app_include_js = ["/assets/dukkan_guard/js/license_banner.js"]
boot_session = ["dukkan_guard.desk_api.boot_session"]
before_request = ["dukkan_guard.licensing.enforce_before_request"]
scheduler_events = {
	# DEC-176: keep the durable idempotency table bounded (30-day retention).
	"daily": ["dukkan_guard.licensing.daily", "dukkan_guard.idempotency.purge_expired"],
	# TASK-E-17 Phase 5: deduplicated backup health alerts.
	"hourly": ["dukkan_guard.backup_center.check_health"],
}

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
# app_include_css = "/assets/dukkan_guard/css/dukkan_guard.css"
# app_include_js = "/assets/dukkan_guard/js/dukkan_guard.js"

# include js, css files in header of web template
# web_include_css = "/assets/dukkan_guard/css/dukkan_guard.css"
# web_include_js = "/assets/dukkan_guard/js/dukkan_guard.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "dukkan_guard/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
# doctype_js = {"doctype" : "public/js/doctype.js"}
# doctype_list_js = {"doctype" : "public/js/doctype_list.js"}
# doctype_kanban_js = {"doctype" : "public/js/doctype_kanban.js"}
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Svg Icons
# ------------------
# include app icons in desk
# app_include_icons = "dukkan_guard/public/icons.svg"

# Home Pages
# ----------

# application home page (will override Website Settings)
# home_page = "login"

# website user home page (by Role)
# role_home_page = {
# 	"Role": "home_page"
# }

# Generators
# ----------

# automatically create page for each record of this doctype
# website_generators = ["Web Page"]

# automatically load and sync documents of this doctype from downstream apps
# importable_doctypes = [doctype_1]

# Jinja
# ----------

# add methods and filters to jinja environment
# jinja = {
# 	"methods": "dukkan_guard.utils.jinja_methods",
# 	"filters": "dukkan_guard.utils.jinja_filters"
# }

# Installation
# ------------

# before_install = "dukkan_guard.install.before_install"
# after_install = "dukkan_guard.install.after_install"

# Uninstallation
# ------------

# before_uninstall = "dukkan_guard.uninstall.before_uninstall"
# after_uninstall = "dukkan_guard.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "dukkan_guard.utils.before_app_install"
# after_app_install = "dukkan_guard.utils.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

# before_app_uninstall = "dukkan_guard.utils.before_app_uninstall"
# after_app_uninstall = "dukkan_guard.utils.after_app_uninstall"

# Build
# ------------------
# To hook into the build process

# after_build = "dukkan_guard.build.after_build"

# To hook into the build process of other apps
# The list of apps being built is passed as an argument

# after_app_build = "dukkan_guard.build.after_app_build"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "dukkan_guard.notifications.get_notification_config"

# Awesome Bar
# -----------
# Extra search results: list of dicts with label, description, route, index.
# route: ["List", "ToDo"], "/desk/docs/some/page", or "https://example.com"
# awesomebar_search = ["dukkan_guard.search.awesomebar_results"]

# Permissions
# -----------
# Permissions evaluated in scripted ways

# permission_query_conditions = {
# 	"Event": "frappe.desk.doctype.event.event.get_permission_query_conditions",
# }
#
# has_permission = {
# 	"Event": "frappe.desk.doctype.event.event.has_permission",
# }

# Document Events
# ---------------
# Hook on document methods and events

# doc_events = {
# 	"*": {
# 		"on_update": "method",
# 		"on_cancel": "method",
# 		"on_trash": "method"
# 	}
# }

# Scheduled Tasks
# ---------------

# scheduler_events = {
# 	"all": [
# 		"dukkan_guard.tasks.all"
# 	],
# 	"daily": [
# 		"dukkan_guard.tasks.daily"
# 	],
# 	"hourly": [
# 		"dukkan_guard.tasks.hourly"
# 	],
# 	"weekly": [
# 		"dukkan_guard.tasks.weekly"
# 	],
# 	"monthly": [
# 		"dukkan_guard.tasks.monthly"
# 	],
# }

# Testing
# -------

# before_tests = "dukkan_guard.install.before_tests"

# Extend DocType Class
# ------------------------------
#
# Specify custom mixins to extend the standard doctype controller.
# extend_doctype_class = {
# 	"Task": "dukkan_guard.custom.task.CustomTaskMixin"
# }

# Overriding Methods
# ------------------------------
#
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
# override_doctype_dashboards = {
# 	"Task": "dukkan_guard.task.get_dashboard_data"
# }

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

# Ignore links to specified DocTypes when deleting documents
# -----------------------------------------------------------

# ignore_links_on_delete = ["Communication", "ToDo"]

# Request Events
# ----------------
# before_request = ["dukkan_guard.utils.before_request"]
# after_request = ["dukkan_guard.utils.after_request"]

# Job Events
# ----------
# before_job = ["dukkan_guard.utils.before_job"]
# after_job = ["dukkan_guard.utils.after_job"]

# User Data Protection
# --------------------

# user_data_fields = [
# 	{
# 		"doctype": "{doctype_1}",
# 		"filter_by": "{filter_by}",
# 		"redact_fields": ["{field_1}", "{field_2}"],
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_2}",
# 		"filter_by": "{filter_by}",
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_3}",
# 		"strict": False,
# 	},
# 	{
# 		"doctype": "{doctype_4}"
# 	}
# ]

# Authentication and authorization
# --------------------------------

# auth_hooks = [
# 	"dukkan_guard.auth.validate"
# ]

# Automatically update python controller files with type annotations for this app.
# export_python_type_annotations = True

# default_log_clearing_doctypes = {
# 	"Logging DocType Name": 30  # days to retain logs
# }

# Translation
# ------------
# List of apps whose translatable strings should be excluded from this app's translations.
# ignore_translatable_strings_from = []


# Jinja
# -----
jinja = {
	"methods": "dukkan_guard.jinja_methods",
}

# Document events
# ---------------
doc_events = {
	"User": {
		"validate": "dukkan_guard.events.force_cairo_user_timezone",
	},
	"DefaultValue": {
		"validate": "dukkan_guard.events.force_cairo_default_timezone",
	},
	"Sales Invoice": {
		"validate": "dukkan_guard.events.validate_sales_invoice",
		"before_submit": "dukkan_guard.events.validate_sales_invoice",
	},
	"Sales Order": {
		"validate": "dukkan_guard.events.validate_sales_order",
		"before_submit": "dukkan_guard.events.validate_sales_order",
	},
	"Purchase Receipt": {
		"before_validate": "dukkan_guard.events.prepare_purchase_receipt",
		"on_submit": "dukkan_guard.desk_api.auto_create_from_purchase_receipt",
	},
	"Stock Entry": {
		"before_validate": "dukkan_guard.events.prepare_stock_entry",
	},
	"Purchase Invoice": {
		"before_validate": "dukkan_guard.events.prepare_purchase_invoice",
	},
	"Item": {
		"before_naming": "dukkan_guard.item_ids.assign_internal_item_id",
		"before_validate": "dukkan_guard.events.guard_stock_uom_change",
		"validate": "dukkan_guard.events.apply_quick_barcode",
		"after_insert": [
			"dukkan_guard.events.sync_quick_price",
			"dukkan_guard.events.sync_item_price_fields",
		],
		"on_update": [
			"dukkan_guard.events.sync_quick_price",
			"dukkan_guard.events.sync_item_price_fields",
			"dukkan_guard.events.post_opening_stock_on_update",
		],
	},
	"Item Price": {
		"on_update": "dukkan_guard.events.sync_nos_price",
	},
}

# Desk search (Ctrl+K). The framework calls each method with the typed text and
# merges the results into the search bar (DEC-87 search requirement).
awesomebar_search = ["dukkan_guard.desk_api.awesomebar_search"]

# DEC-154: default the mandatory company filter for the item-wise history
# reports instead of crashing when it arrives empty (no core edits).
override_doctype_class = {
	"Report": "dukkan_guard.report_override.DukkanReport",
}
# Backup Center uses the standard Frappe Page (`dukkan-backup-center`) whose
# page JS calls the whitelisted backup_center endpoints directly. The former
# custom_routes/whitelisted_methods blocks were never read by Frappe (DEC-185).

