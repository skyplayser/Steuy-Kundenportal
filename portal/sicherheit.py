"""Kopfzeilen für jede Antwort, nur https, echte Adresse der Besucher."""

import ipaddress
import logging
import re

from flask import Flask, request

SEITE_HTTP = (
    "<!doctype html><html lang=de><meta charset=utf-8><title>Nur über https</title>"
    "<p>Diese Seite ist nur über eine verschlüsselte Verbindung (https://) erreichbar.</p>"
)


def csp() -> str:
    return (
        "default-src 'none'; "
        "script-src 'self'; "
        "style-src 'self'; "
        "img-src 'self' data:; "
        "font-src 'self'; "
        "connect-src 'self'; "
        "frame-src 'self'; "
        "form-action 'self'; "
        "base-uri 'none'; "
        "frame-ancestors 'none'"
    )


class OhneLinkschluessel(logging.Filter):
    """Flask schreibt bei einem Fehler die aufgerufene Adresse ins Protokoll, und darin steht
    bei Kundenlinks der Schlüssel. Hier wird er unkenntlich gemacht."""

    MUSTER = re.compile(r"/b/[A-Za-z0-9_\-]+")

    def filter(self, eintrag: logging.LogRecord) -> bool:
        try:
            text = eintrag.getMessage()
        except Exception:  # noqa: BLE001 - ein kaputter Eintrag darf das Protokoll nicht stoppen
            return True
        if "/b/" in text:
            eintrag.msg, eintrag.args = self.MUSTER.sub("/b/***", text), None
        return True


def _privat(adresse: str | None) -> bool:
    try:
        return ipaddress.ip_address(adresse or "").is_private
    except ValueError:
        return False


def registriere(app: Flask) -> None:
    app.logger.addFilter(OhneLinkschluessel())
    # auch das Protokoll des Anwendungsservers: Dort landet, was die Anwendung nicht fängt
    for name in ("gunicorn.error", "werkzeug"):
        protokoll = logging.getLogger(name)
        if not any(isinstance(f, OhneLinkschluessel) for f in protokoll.filters):
            protokoll.addFilter(OhneLinkschluessel())
    app.extensions["portal_proxy_vermutet"] = False

    @app.before_request
    def proxy_bemerken():
        """nginx meldet, von wem die Verbindung kam und ob schon jemand davor eine Adresse
        eingetragen hatte. Kam sie aus dem eigenen Netz und brachte eine mit, steht vermutlich
        ein Reverse Proxy davor, der in nginx nicht eingetragen ist: Dann sähen alle Besucher
        gleich aus und teilten sich die Bremsen. steuy zeigt dazu einen Hinweis."""
        kopf = request.headers
        gegenstelle = kopf.get("X-Portal-Gegenstelle")
        if (
            gegenstelle
            and kopf.get("X-Portal-Vorher")
            and gegenstelle == request.remote_addr
            and _privat(gegenstelle)
            and not request.path.startswith("/sync/")
        ):
            app.extensions["portal_proxy_vermutet"] = True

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
