"""Kopfzeilen für jede Antwort, nur https, echte Adresse der Besucher."""

import secrets

from flask import Flask, g, request

SEITE_HTTP = (
    "<!doctype html><html lang=de><meta charset=utf-8><title>Nur über https</title>"
    "<p>Diese Seite ist nur über eine verschlüsselte Verbindung (https://) erreichbar.</p>"
)


def nonce() -> str:
    if "csp_nonce" not in g:
        g.csp_nonce = secrets.token_urlsafe(16)
    return g.csp_nonce


def csp() -> str:
    return (
        "default-src 'none'; "
        f"script-src 'self' 'nonce-{nonce()}'; "
        "style-src 'self'; "
        "img-src 'self' data:; "
        "font-src 'self'; "
        "connect-src 'self'; "
        "frame-src 'self'; "
        "form-action 'self'; "
        "base-uri 'none'; "
        "frame-ancestors 'none'"
    )


def registriere(app: Flask) -> None:
    app.jinja_env.globals["csp_nonce"] = nonce

    if app.config.get("PROXY_ANZAHL"):
        from werkzeug.middleware.proxy_fix import ProxyFix

        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=app.config["PROXY_ANZAHL"], x_proto=1)

    @app.before_request
    def nur_https():
        # Über http geht nichts hinaus: kein Formular, kein Beleg, kein Kundenlink
        if app.config.get("NUR_HTTPS") and not request.is_secure and request.endpoint != "gesund":
            return SEITE_HTTP, 403, {"Cache-Control": "no-store"}
        return None

    @app.after_request
    def kopfzeilen(antwort):
        k = antwort.headers
        k.setdefault("Content-Security-Policy", csp())
        k.setdefault("X-Content-Type-Options", "nosniff")
        k.setdefault("X-Frame-Options", "DENY")
        # Der Schlüssel steht in der Adresse: nie an fremde Seiten weitergeben
        k.setdefault("Referrer-Policy", "same-origin")
        k.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        k.setdefault("Cross-Origin-Resource-Policy", "same-origin")
        k.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        k.setdefault("X-Robots-Tag", "noindex, nofollow")
        if request.endpoint != "static":
            k.setdefault("Cache-Control", "no-store")
        if request.is_secure:
            k.setdefault("Strict-Transport-Security", "max-age=31536000")
        return antwort
