"""Local web UI for the Dukkan vendor console (VEN-01).

Listens on ``127.0.0.1`` by default. The console keeps the customer ledger, signs
keys with the vendor private key and exports the one-line key file. It is not part
of the store image and is never shipped to customers. A vendor running it inside
a VM can set ``host`` in ``config.json`` (or pass ``--host``) to open it from the
host browser on a trusted network; the packaged service stays on loopback.
"""

from __future__ import annotations

import re
import secrets
import sqlite3
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, cast

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import or_, select
from sqlalchemy.orm import Session, selectinload
from starlette.middleware.sessions import SessionMiddleware

from dukkan_vendor import config, keys, ledger
from dukkan_vendor.db import Database
from dukkan_vendor.i18n import LANGUAGES, direction, translate
from dukkan_vendor.models import Customer, Installation, License, Payment
from dukkan_vendor.security import verify_password
from licensing_signer import SignerError, load_private_key, public_key_hex_from_file
from rules_engine import licensing as rules

PACKAGE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = PACKAGE_DIR / "templates"
STATIC_DIR = PACKAGE_DIR / "static"
INSTALLATION_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
PREFIX_PATTERN = re.compile(r"^[A-Z0-9-]{2,20}$")
REVEAL_SESSION_KEY = "revealed_licenses"


def _session(request: Request) -> dict[str, Any]:
    return cast(dict[str, Any], getattr(request, "session", {}))


def _language(request: Request) -> str:
    value = _session(request).get("lang")
    return value if value in LANGUAGES else "ar"


def _flash(
    request: Request,
    level: str,
    key: str | None = None,
    values: dict[str, Any] | None = None,
    text: str | None = None,
) -> None:
    _session(request)["flash"] = {
        "level": level,
        "key": key,
        "values": values or {},
        "text": text,
    }


def _pop_flash(request: Request) -> dict[str, str] | None:
    data = _session(request).pop("flash", None)
    if not isinstance(data, dict):
        return None
    language = _language(request)
    message = data.get("text") or translate(
        str(data.get("key") or "flash.error"), language, **dict(data.get("values") or {})
    )
    return {"level": str(data.get("level") or "ok"), "text": message}


def _csrf_token(request: Request) -> str:
    session = _session(request)
    token = session.get("csrf")
    if not isinstance(token, str) or not token:
        token = secrets.token_urlsafe(32)
        session["csrf"] = token
    return token


async def _check_csrf(request: Request, token: str) -> None:
    expected = _session(request).get("csrf")
    if not isinstance(expected, str) or not token or not secrets.compare_digest(expected, token):
        raise HTTPException(status_code=400, detail=translate("errors.csrf", _language(request)))


def _render(
    request: Request,
    templates: Jinja2Templates,
    name: str,
    **context: Any,
) -> HTMLResponse:
    language = _language(request)
    base: dict[str, Any] = {
        "request": request,
        "lang": language,
        "dir": direction(language),
        "t": lambda key, **values: translate(key, language, **values),
        "csrf_token": _csrf_token(request),
        "user": _session(request).get("user"),
        "path": request.url.path,
        "flash": _pop_flash(request),
        "mask_key": ledger.mask_key,
        "egp": ledger.format_egp,
        "state_label": lambda state: translate(f"licenses.status_{state}", language),
        "term_label": lambda row: (
            translate("licenses.perpetual", language) if row.lifetime else str(row.until)
        ),
        "today": date.today(),
        "payment_methods": keys.PAYMENT_METHODS,
    }
    base.update(context)
    return cast(HTMLResponse, templates.TemplateResponse(request, name, base))


def _get_customer(session: Session, customer_id: int, language: str) -> Customer:
    customer = session.get(Customer, customer_id)
    if customer is None:
        raise HTTPException(status_code=404, detail=translate("errors.not_found", language))
    return customer


def _get_installation(session: Session, installation_id: int, language: str) -> Installation:
    installation = session.get(
        Installation, installation_id, options=[selectinload(Installation.customer)]
    )
    if installation is None:
        raise HTTPException(status_code=404, detail=translate("errors.not_found", language))
    return installation


def _get_license(session: Session, license_id: int, language: str) -> License:
    row = session.get(License, license_id)
    if row is None:
        raise HTTPException(status_code=404, detail=translate("errors.not_found", language))
    return row


def _load_signing_key(settings: config.Settings) -> Ed25519PrivateKey:
    return load_private_key(settings.private_key_path)


def _backup_database(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(source) as origin, sqlite3.connect(destination) as target:
        origin.backup(target)


def create_app(settings: config.Settings) -> FastAPI:
    """Build the console app. Tests pass their own settings and temp home."""
    app = FastAPI(title="Dukkan Vendor Console", docs_url=None, redoc_url=None)
    app.state.settings = settings
    app.state.db = Database(settings.db_path)
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.middleware("http")
    async def require_login(request: Request, call_next: Any) -> Response:
        path = request.url.path
        if path.startswith(("/static/", "/login", "/healthz")) or path == "/favicon.ico":
            return cast(Response, await call_next(request))
        if not _session(request).get("user"):
            return RedirectResponse("/login", status_code=303)
        return cast(Response, await call_next(request))

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> HTMLResponse:
        response = _render(
            request,
            templates,
            "error.html",
            detail=str(exc.detail),
        )
        response.status_code = exc.status_code
        return response

    def current_settings() -> config.Settings:
        return cast(config.Settings, app.state.settings)

    def db() -> Database:
        return cast(Database, app.state.db)

    # ------------------------------------------------------------------ auth
    @app.get("/login", response_class=HTMLResponse)
    def login_page(request: Request) -> Response:
        if _session(request).get("user"):
            return RedirectResponse("/", status_code=303)
        return _render(request, templates, "login.html")

    @app.post("/login")
    async def login(
        request: Request,
        password: str = Form(...),
        csrf_token: str = Form(...),
    ) -> Response:
        await _check_csrf(request, csrf_token)
        if not verify_password(current_settings().password_hash, password):
            _flash(request, "error", "login.error")
            return RedirectResponse("/login", status_code=303)
        session = _session(request)
        session["user"] = "vendor"
        session.pop("csrf", None)
        return RedirectResponse("/", status_code=303)

    @app.post("/logout")
    async def logout(request: Request, csrf_token: str = Form(...)) -> Response:
        await _check_csrf(request, csrf_token)
        _session(request).clear()
        return RedirectResponse("/login", status_code=303)

    @app.get("/lang/{code}")
    def set_language(request: Request, code: str, next: str = "/") -> Response:
        if code in LANGUAGES:
            _session(request)["lang"] = code
        target = next if next.startswith("/") and not next.startswith("//") else "/"
        return RedirectResponse(target, status_code=303)

    @app.get("/healthz")
    def health() -> dict[str, str]:
        return {"status": "ok", "app": "dukkan-vendor-console"}

    # ------------------------------------------------------------- dashboard
    @app.get("/", response_class=HTMLResponse)
    def dashboard(request: Request) -> HTMLResponse:
        today = date.today()
        with db().session() as session:
            counts = ledger.dashboard_counts(session, today)
            recent = list(
                session.scalars(select(License).order_by(License.id.desc()).limit(8)).all()
            )
            due = list(
                session.scalars(
                    select(License)
                    .where(
                        License.superseded_by.is_(None),
                        License.until >= today,
                        License.until <= today + timedelta(days=60),
                    )
                    .order_by(License.until)
                    .limit(10)
                ).all()
            )
            rows = [
                {"license": item, "installation": session.get(Installation, item.installation_pk)}
                for item in recent
            ]
        return _render(
            request,
            templates,
            "dashboard.html",
            counts=counts,
            recent=rows,
            due=due,
        )

    # ------------------------------------------------------------- customers
    @app.get("/customers", response_class=HTMLResponse)
    def customers(request: Request, q: str = "") -> HTMLResponse:
        term = q.strip()
        with db().session() as session:
            statement = select(Customer).order_by(Customer.id.desc())
            if term:
                like = f"%{term}%"
                statement = statement.where(
                    or_(
                        Customer.name_ar.ilike(like),
                        Customer.name_en.ilike(like),
                        Customer.phone.ilike(like),
                    )
                )
            rows = list(session.scalars(statement.limit(200)).all())
            installation_counts = {customer.id: len(customer.installations) for customer in rows}
        return _render(
            request,
            templates,
            "customers.html",
            customers=rows,
            q=term,
            installation_counts=installation_counts,
        )

    @app.get("/customers/new", response_class=HTMLResponse)
    def customer_form(request: Request) -> HTMLResponse:
        return _render(request, templates, "customer_form.html")

    @app.post("/customers/new")
    async def customer_create(
        request: Request,
        name_ar: str = Form(""),
        name_en: str = Form(""),
        phone: str = Form(""),
        email: str = Form(""),
        tax_id: str = Form(""),
        address: str = Form(""),
        notes: str = Form(""),
        csrf_token: str = Form(...),
    ) -> Response:
        await _check_csrf(request, csrf_token)
        if not (name_ar.strip() or name_en.strip()):
            _flash(request, "error", "customers.error_name")
            return RedirectResponse("/customers/new", status_code=303)
        with db().session() as session:
            customer = Customer(
                name_ar=name_ar.strip(),
                name_en=name_en.strip(),
                phone=phone.strip(),
                email=email.strip(),
                tax_id=tax_id.strip(),
                address=address.strip(),
                notes=notes.strip(),
            )
            session.add(customer)
            session.flush()
            customer_id = customer.id
        _flash(request, "ok", "flash.customer_added")
        return RedirectResponse(f"/customers/{customer_id}", status_code=303)

    @app.get("/customers/{customer_id}", response_class=HTMLResponse)
    def customer_detail(request: Request, customer_id: int) -> HTMLResponse:
        today = date.today()
        with db().session() as session:
            customer = _get_customer(session, customer_id, _language(request))
            installations = [
                {
                    "installation": installation,
                    "license": ledger.current_license(session, installation.id),
                }
                for installation in customer.installations
            ]
            payments = list(
                session.scalars(
                    select(Payment)
                    .where(Payment.customer_id == customer.id)
                    .options(selectinload(Payment.license))
                    .order_by(Payment.id.desc())
                ).all()
            )
        return _render(
            request,
            templates,
            "customer_detail.html",
            customer=customer,
            installations=installations,
            payments=payments,
            today=today,
        )

    @app.post("/customers/{customer_id}/installations")
    async def installation_create(
        request: Request,
        customer_id: int,
        installation_id: str = Form(...),
        label: str = Form(""),
        site_url: str = Form(""),
        notes: str = Form(""),
        csrf_token: str = Form(...),
    ) -> Response:
        await _check_csrf(request, csrf_token)
        language = _language(request)
        value = installation_id.strip()
        if not INSTALLATION_ID_PATTERN.match(value):
            _flash(request, "error", "customers.error_installation")
            return RedirectResponse(f"/customers/{customer_id}", status_code=303)
        with db().session() as session:
            customer = _get_customer(session, customer_id, language)
            existing = session.scalars(
                select(Installation).where(Installation.installation_id == value)
            ).first()
            if existing is not None:
                _flash(request, "error", "customers.error_duplicate")
                return RedirectResponse(f"/customers/{customer_id}", status_code=303)
            installation = Installation(
                customer_id=customer.id,
                installation_id=value,
                label=label.strip(),
                site_url=site_url.strip(),
                notes=notes.strip(),
            )
            session.add(installation)
            session.flush()
            new_id = installation.id
        _flash(request, "ok", "flash.installation_added")
        return RedirectResponse(f"/installations/{new_id}", status_code=303)

    # --------------------------------------------------------- installations
    @app.get("/installations/{installation_pk}", response_class=HTMLResponse)
    def installation_detail(request: Request, installation_pk: int) -> HTMLResponse:
        today = date.today()
        settings_now = current_settings()
        with db().session() as session:
            installation = _get_installation(session, installation_pk, _language(request))
            history = ledger.licenses_for(session, installation.id)
            current = history[0] if history else None
            suggested_until = ledger.default_until(today, current.until if current else None)
        return _render(
            request,
            templates,
            "installation_detail.html",
            installation=installation,
            current=current,
            history=history,
            suggested_until=suggested_until,
            editions=rules.EDITIONS,
            default_edition=settings_now.default_edition,
            default_features=",".join(settings_now.default_features),
            default_grace=settings_now.grace_days,
            today=today,
        )

    @app.post("/installations/{installation_pk}/issue")
    async def installation_issue(
        request: Request,
        installation_pk: int,
        edition: str = Form(...),
        until: str = Form(""),
        lifetime: str = Form(""),
        grace_days: str = Form("14"),
        users: str = Form(""),
        branches: str = Form(""),
        terminals: str = Form(""),
        features: str = Form(""),
        license_id: str = Form(""),
        notes: str = Form(""),
        csrf_token: str = Form(...),
    ) -> Response:
        await _check_csrf(request, csrf_token)
        language = _language(request)
        settings_now = current_settings()
        try:
            is_lifetime = lifetime.strip().lower() in {"1", "true", "on", "yes"}
            if is_lifetime:
                parsed_until = None
            else:
                if not until.strip():
                    raise ledger.LedgerError("An end date is required for an annual license.")
                parsed_until = ledger.parse_date(until, translate("installations.until", language))
            parsed_grace = ledger.parse_optional_int(
                grace_days, translate("installations.grace_days", language)
            )
            feature_list = [item.strip() for item in features.split(",") if item.strip()]
            with db().session() as session:
                installation = _get_installation(session, installation_pk, language)
                private_key = _load_signing_key(settings_now)
                row = ledger.issue_license(
                    session,
                    installation=installation,
                    private_key=private_key,
                    edition=edition,
                    until=parsed_until,
                    lifetime=is_lifetime,
                    grace_days=parsed_grace if parsed_grace is not None else rules.GRACE_DAYS,
                    limits={
                        "users": ledger.parse_optional_int(
                            users, translate("installations.users", language)
                        ),
                        "branches": ledger.parse_optional_int(
                            branches, translate("installations.branches", language)
                        ),
                        "terminals": ledger.parse_optional_int(
                            terminals, translate("installations.terminals", language)
                        ),
                    },
                    features=feature_list,
                    license_id=license_id.strip() or None,
                    prefix=settings_now.license_prefix,
                    notes=notes.strip(),
                )
                new_row_id = row.id
        except (ledger.LedgerError, SignerError) as exc:
            _flash(request, "error", text=str(exc))
            return RedirectResponse(f"/installations/{installation_pk}", status_code=303)
        _flash(request, "ok", "flash.license_issued")
        return RedirectResponse(f"/licenses/{new_row_id}", status_code=303)

    # -------------------------------------------------------------- licenses
    @app.get("/licenses", response_class=HTMLResponse)
    def licenses(request: Request, q: str = "", state: str = "") -> HTMLResponse:
        today = date.today()
        term = q.strip()
        with db().session() as session:
            statement = select(License).order_by(License.id.desc())
            if term:
                like = f"%{term}%"
                statement = statement.where(
                    or_(
                        License.license_id.ilike(like),
                        License.customer_name.ilike(like),
                        License.installation_id.ilike(like),
                    )
                )
            rows = list(session.scalars(statement.limit(500)).all())
        if state:
            rows = [row for row in rows if row.state(today) == state]
        return _render(
            request,
            templates,
            "licenses.html",
            licenses=rows,
            q=term,
            state=state,
            today=today,
        )

    @app.get("/licenses/{license_pk}", response_class=HTMLResponse)
    def license_detail(request: Request, license_pk: int) -> HTMLResponse:
        language = _language(request)
        with db().session() as session:
            row = _get_license(session, license_pk, language)
            installation = session.get(Installation, row.installation_pk)
            verified, error = ledger.verify_license(row, current_settings().expected_public_key_hex)
        return _render(
            request,
            templates,
            "license_detail.html",
            license=row,
            installation=installation,
            verified=verified,
            verify_error=error,
            revealed=license_pk in _session(request).get(REVEAL_SESSION_KEY, []),
            state=row.state(date.today()),
        )

    @app.post("/licenses/{license_pk}/reveal")
    async def license_reveal(
        request: Request, license_pk: int, csrf_token: str = Form(...)
    ) -> Response:
        await _check_csrf(request, csrf_token)
        revealed = set(_session(request).get(REVEAL_SESSION_KEY, []))
        revealed.add(license_pk)
        _session(request)[REVEAL_SESSION_KEY] = sorted(revealed)
        return RedirectResponse(f"/licenses/{license_pk}/key", status_code=303)

    @app.get("/licenses/{license_pk}/key", response_class=HTMLResponse)
    def license_key(request: Request, license_pk: int) -> Response:
        language = _language(request)
        if license_pk not in _session(request).get(REVEAL_SESSION_KEY, []):
            return RedirectResponse(f"/licenses/{license_pk}", status_code=303)
        with db().session() as session:
            row = _get_license(session, license_pk, language)
            installation = session.get(Installation, row.installation_pk)
        return _render(
            request,
            templates,
            "license_key.html",
            license=row,
            installation=installation,
        )

    @app.get("/licenses/{license_pk}/download")
    def license_download(request: Request, license_pk: int) -> Response:
        language = _language(request)
        if license_pk not in _session(request).get(REVEAL_SESSION_KEY, []):
            return RedirectResponse(f"/licenses/{license_pk}", status_code=303)
        with db().session() as session:
            row = _get_license(session, license_pk, language)
        filename = re.sub(r"[^A-Za-z0-9._-]", "_", row.license_id) + ".key"
        return PlainTextResponse(
            row.key_text + "\n",
            media_type="text/plain",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.post("/licenses/{license_pk}/reissue")
    async def license_reissue(
        request: Request, license_pk: int, csrf_token: str = Form(...)
    ) -> Response:
        await _check_csrf(request, csrf_token)
        language = _language(request)
        settings_now = current_settings()
        try:
            with db().session() as session:
                row = _get_license(session, license_pk, language)
                private_key = _load_signing_key(settings_now)
                new_row = ledger.reissue_license(
                    session,
                    license_row=row,
                    private_key=private_key,
                    prefix=settings_now.license_prefix,
                )
                new_row_id = new_row.id
        except (ledger.LedgerError, SignerError) as exc:
            _flash(request, "error", text=str(exc))
            return RedirectResponse(f"/licenses/{license_pk}", status_code=303)
        _flash(request, "ok", "flash.key_reissued")
        return RedirectResponse(f"/licenses/{new_row_id}", status_code=303)

    # -------------------------------------------------------------- payments
    @app.get("/payments", response_class=HTMLResponse)
    def payments(request: Request) -> HTMLResponse:
        with db().session() as session:
            rows = list(
                session.scalars(
                    select(Payment)
                    .options(selectinload(Payment.customer), selectinload(Payment.license))
                    .order_by(Payment.id.desc())
                    .limit(300)
                ).all()
            )
            customers = list(session.scalars(select(Customer).order_by(Customer.name_ar)).all())
            licenses = list(
                session.scalars(select(License).order_by(License.id.desc()).limit(200)).all()
            )
            total_minor = sum(row.amount_minor for row in rows)
        return _render(
            request,
            templates,
            "payments.html",
            payments=rows,
            customers=customers,
            licenses=licenses,
            total_minor=total_minor,
        )

    @app.post("/payments")
    async def payment_create(
        request: Request,
        customer_id: str = Form(...),
        license_pk: str = Form(""),
        amount: str = Form(...),
        method: str = Form(...),
        reference: str = Form(""),
        paid_on: str = Form(""),
        notes: str = Form(""),
        csrf_token: str = Form(...),
    ) -> Response:
        await _check_csrf(request, csrf_token)
        language = _language(request)
        try:
            amount_minor = ledger.parse_amount_to_minor(amount)
            paid_date = (
                ledger.parse_date(paid_on, translate("payments.paid_on", language))
                if paid_on.strip()
                else date.today()
            )
            if method not in keys.PAYMENT_METHODS:
                raise ledger.LedgerError(translate("errors.payment_method", language))
            with db().session() as session:
                customer = _get_customer(session, int(customer_id), language)
                license_value = int(license_pk) if license_pk.strip() else None
                if license_value is not None and session.get(License, license_value) is None:
                    raise ledger.LedgerError(translate("errors.not_found", language))
                session.add(
                    Payment(
                        customer_id=customer.id,
                        license_pk=license_value,
                        amount_minor=amount_minor,
                        method=method,
                        reference=reference.strip(),
                        paid_on=paid_date,
                        notes=notes.strip(),
                    )
                )
        except (ledger.LedgerError, ValueError) as exc:
            _flash(request, "error", text=str(exc))
            return RedirectResponse("/payments", status_code=303)
        _flash(request, "ok", "flash.payment_added")
        return RedirectResponse("/payments", status_code=303)

    # -------------------------------------------------------------- settings
    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request) -> HTMLResponse:
        settings_now = current_settings()
        derived: str | None = None
        key_error: str | None = None
        try:
            derived = public_key_hex_from_file(settings_now.private_key_path)
        except SignerError as exc:
            key_error = str(exc)
        return _render(
            request,
            templates,
            "settings.html",
            settings=settings_now,
            derived_key=derived,
            key_error=key_error,
            key_match=derived == settings_now.expected_public_key_hex,
            editions=rules.EDITIONS,
        )

    @app.post("/settings")
    async def settings_save(
        request: Request,
        private_key_path: str = Form(...),
        export_dir: str = Form(...),
        default_edition: str = Form(...),
        license_prefix: str = Form(...),
        grace_days: str = Form(...),
        csrf_token: str = Form(...),
    ) -> Response:
        await _check_csrf(request, csrf_token)
        language = _language(request)
        try:
            edition = default_edition.strip().lower()
            if edition not in rules.EDITIONS:
                raise ledger.LedgerError(translate("settings.error_edition", language))
            prefix = license_prefix.strip().upper()
            if not PREFIX_PATTERN.match(prefix):
                raise ledger.LedgerError(translate("settings.error_prefix", language))
            grace = int(grace_days)
            if grace < 0 or grace > 90:
                raise ledger.LedgerError(translate("settings.error_grace", language))
            if not private_key_path.strip() or not export_dir.strip():
                raise ledger.LedgerError(translate("settings.error_paths", language))
        except (ledger.LedgerError, ValueError) as exc:
            _flash(request, "error", text=str(exc))
            return RedirectResponse("/settings", status_code=303)
        updated = replace(
            current_settings(),
            private_key_path=Path(private_key_path.strip()),
            export_dir=Path(export_dir.strip()),
            default_edition=edition,
            license_prefix=prefix,
            grace_days=grace,
        )
        config.write_config(updated)
        app.state.settings = updated
        _flash(request, "ok", "flash.settings_saved")
        return RedirectResponse("/settings", status_code=303)

    @app.post("/settings/backup")
    async def settings_backup(request: Request, csrf_token: str = Form(...)) -> Response:
        await _check_csrf(request, csrf_token)
        settings_now = current_settings()
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        target = settings_now.backup_dir / f"ledger-{stamp}.db"
        try:
            _backup_database(settings_now.db_path, target)
        except (OSError, sqlite3.Error) as exc:
            _flash(
                request,
                "error",
                text=f"{translate('settings.backup_failed', _language(request))} {exc}",
            )
            return RedirectResponse("/settings", status_code=303)
        _flash(
            request,
            "ok",
            "settings.backup_done",
            text=f"{translate('settings.backup_done', _language(request))} {target}",
        )
        return RedirectResponse("/settings", status_code=303)

    # SessionMiddleware must be added last so it is the outermost layer: the
    # login middleware above reads `request.session`.
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.session_secret,
        session_cookie="dukkan_vendor_session",
        same_site="lax",
        https_only=False,
    )

    return app


def run(settings: config.Settings, host: str | None = None, port: int | None = None) -> None:
    import uvicorn

    uvicorn.run(
        create_app(settings),
        host=host or settings.host,
        port=port or settings.port,
        log_level="info",
    )
