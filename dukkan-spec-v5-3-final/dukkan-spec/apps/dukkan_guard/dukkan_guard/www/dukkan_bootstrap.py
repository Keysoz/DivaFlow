"""One-time bootstrap login for the Windows installer.

Serves `/dukkan-bootstrap?token=...`: the token is minted inside the backend
container by `dukkan_guard.api.create_bootstrap_login_token` (the installer
runs `bench execute` there, which already requires local admin access), so
the owner lands in the setup wizard signed in as Administrator instead of
hunting for ADMIN_PASSWORD.txt and typing it into the login form. The
token is stored hashed, expires in minutes, and is burned on first use.
"""

from __future__ import annotations

import frappe


def get_context(context: dict) -> None:
	context.no_cache = 1

	from dukkan_guard.api import _consume_bootstrap_token

	token = str(frappe.form_dict.get("token") or "")
	if not _consume_bootstrap_token(token):
		context.bootstrap_ok = False
		return

	context.bootstrap_ok = True
	from frappe.auth import LoginManager

	LoginManager().login_as("Administrator")
	frappe.local.flags.redirect_location = "/dukkan-setup"
	raise frappe.Redirect
