"""steuy-Kundenportal: die einzige Stelle von steuy, die offen im Internet steht."""

from pathlib import Path

from flask import Flask, Request, jsonify, render_template, request
from flask_wtf import CSRFProtect
from werkzeug.exceptions import HTTPException

from portal.config import Config
from portal.modelle import db

VERSION = "0.1.0"
csrf = CSRFProtect()


class Anfrage(Request):
    """Kunden schicken nur kleine Formulare. Größer darf nur steuy über /sync/ schicken, und
    was dort ankommt, zählt erst nach geprüfter Signatur."""

    @property
    def max_content_length(self) -> int | None:
        from flask import current_app

        if self.path.startswith("/sync/"):
            return current_app.config["SYNC_MAX"]
        return current_app.config["MAX_CONTENT_LENGTH"]

    @max_content_length.setter
    def max_content_length(self, _wert) -> None:
        raise AttributeError("Die Größe regelt portal/__init__.py.")


def _eigen(fehler: HTTPException) -> bool:
    return bool(fehler.description) and fehler.description != type(fehler).description


def create_app(config: type[Config] = Config) -> Flask:
    app = Flask(__name__)
    app.request_class = Anfrage
    app.config.from_object(config)
    if not app.config.get("SECRET_KEY") or len(app.config["SECRET_KEY"]) < 32:
        raise RuntimeError(
            "SECRET_KEY fehlt oder ist zu kurz (mindestens 32 Zeichen). Erzeugen mit: "
            'python3 -c "import secrets; print(secrets.token_hex(32))"'
        )
    daten = Path(app.config["DATEN"])
    if not app.config.get("SQLALCHEMY_DATABASE_URI"):
        daten.mkdir(parents=True, exist_ok=True)
        app.config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{(daten / 'portal.sqlite').resolve()}"
    app.config["SESSION_COOKIE_SECURE"] = bool(app.config.get("NUR_HTTPS"))
    if app.config.get("NUR_HTTPS"):
        # „__Host-“: Der Browser nimmt das Cookie nur über https und nur für genau diesen
        # Namen an. Eine Nachbarseite unter derselben Domain kann es nicht unterschieben.
        app.config["SESSION_COOKIE_NAME"] = "__Host-kundenportal"

    from portal import abgleich, kopplung, kunden, sicherheit

    app.config["KOPPLUNG_SCHLUESSEL"] = kopplung.lade(app)
    db.init_app(app)
    csrf.init_app(app)
    sicherheit.registriere(app)
    app.register_blueprint(abgleich.bp)
    csrf.exempt(abgleich.bp)  # dort schützt die Signatur von steuy, nicht ein Formularzeichen
    app.register_blueprint(kunden.bp)
    kunden.registriere(app)

    with app.app_context():
        _sqlite_einstellen()
        db.create_all()

    @app.get("/gesund")
    def gesund():
        from sqlalchemy import text

        db.session.execute(text("SELECT 1"))
        return jsonify(status="ok")

    @app.errorhandler(HTTPException)
    def fehlerseite(fehler: HTTPException):
        if request.path.startswith("/sync/"):
            return jsonify(fehler=fehler.description or fehler.name), fehler.code
        return (
            render_template(
                "fehler.html",
                code=fehler.code,
                firma=kunden.firma_daten(),
                # Nur eigene Texte zeigen (z. B. „in einer Stunde“), nie die englischen
                # Standardtexte
                hinweis=fehler.description if fehler.code == 429 and _eigen(fehler) else None,
            ),
            fehler.code,
        )

    return app


def _sqlite_einstellen() -> None:
    """Mehrere Anfragen zugleich vertragen (WAL), Fremdschlüssel durchsetzen."""
    from sqlalchemy import event

    if db.engine.dialect.name != "sqlite":
        return

    @event.listens_for(db.engine, "connect")
    def beim_verbinden(verbindung, _eintrag):
        zeiger = verbindung.cursor()
        zeiger.execute("PRAGMA foreign_keys=ON")
        zeiger.execute("PRAGMA busy_timeout=5000")
        # Mit WAL sicher und deutlich weniger Schreiblast auf der Platte
        zeiger.execute("PRAGMA synchronous=NORMAL")
        zeiger.close()

    with db.engine.connect() as verbindung:
        if ":memory:" not in str(db.engine.url) and str(db.engine.url) != "sqlite://":
            verbindung.exec_driver_sql("PRAGMA journal_mode=WAL")
        verbindung.exec_driver_sql("PRAGMA foreign_keys=ON")
