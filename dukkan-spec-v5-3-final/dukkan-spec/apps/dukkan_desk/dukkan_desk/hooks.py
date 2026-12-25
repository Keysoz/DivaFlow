import hashlib
import os

app_name = "dukkan_desk"
app_title = "Dukkan Desk"
app_publisher = "Dukkan"
app_description = "Dukkan Desk keyboard, focus and workflow layer"
app_email = "ops@dukkan.local"
app_license = "mit"


def _asset_url(asset_path: str) -> str:
    """Return the asset path with a content-hash ``?v=`` query (DEC-146).

    Frappe renders ``app_include_*`` URLs verbatim but adds no version
    query, and nginx serves these files with max-age caching — so without
    ``?v=`` a browser keeps serving the previous stylesheet indefinitely
    (the 70vw width, sidebar pill and hero rules once vanished for exactly
    this reason while the repository files were already correct). Hashing
    the file content makes every change a new URL automatically.
    """
    relative = asset_path.removeprefix("/assets/dukkan_desk/")
    local_path = os.path.join(os.path.dirname(__file__), "public", relative)
    try:
        with open(local_path, "rb") as handle:
            digest = hashlib.sha1(handle.read()).hexdigest()[:8]
    except OSError:
        return asset_path
    return f"{asset_path}?v={digest}"


# Client-only app: the Desk loads these files on every page. Server permissions,
# money and stock rules stay in dukkan_guard (DEC-85).
# DEC-131: the Desk theme is CSS variables + stable Desk classes only; it
# ships through this governed client app, never by editing ERPNext core.
app_include_css = _asset_url("/assets/dukkan_desk/css/dukkan_desk.css")
# DEC-107: the Supplier/Customer quick entries drop email, postal code and
# state, and pre-fill Cairo/Egypt.
app_include_js = [
    _asset_url("/assets/dukkan_desk/js/dukkan_desk.js"),
    _asset_url("/assets/dukkan_desk/js/dukkan_nav.js"),
    _asset_url("/assets/dukkan_desk/js/party_quick_entry.js"),
    _asset_url("/assets/dukkan_desk/js/dukkan_party_pay.js"),
]
