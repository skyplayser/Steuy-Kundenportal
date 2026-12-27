"""Einstellungen aus der Umgebung. Das Portal braucht nur wenige: Es ruft nie nach draußen."""

import os


class Config:
    # Für Sitzungen und Formularschutz. Fehlt er, startet das Portal nicht.
    SECRET_KEY = os.environ.get("SECRET_KEY")
    # Ordner für Datenbank und Schlüssel (im Container ein Volume)
    DATEN = os.environ.get("PORTAL_DATEN", "instance")
    SQLALCHEMY_DATABASE_URI = os.environ.get("PORTAL_DATENBANK", "")
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True}
    # Kopplungsschlüssel mit steuy. Ohne Angabe erzeugt das Portal beim ersten Start einen und
    # legt ihn im Datenordner ab (portal/kopplung.py).
    KOPPLUNG = os.environ.get("PORTAL_KOPPLUNG", "")
    # Anzahl der Reverse Proxys direkt davor (für die echte Adresse der Besucher)
    PROXY_ANZAHL = int(os.environ.get("PROXY_ANZAHL", "0"))
    SESSION_COOKIE_HTTPONLY = True
    # Lax, nicht Strict: Bei Strict schickt der Browser nach dem Klick auf einen Link in der
    # Webmail kein Cookie mit, das Portal legte ein neues an, und der Kunde wäre abgemeldet.
    # Formulare schützt das Formularzeichen (CSRF), und Lax schickt bei fremden POSTs nichts.
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_NAME = "kundenportal"
    # Das Portal ist nur über https gedacht. Für Tests und das eigene Netz abschaltbar.
    NUR_HTTPS = os.environ.get("PORTAL_NUR_HTTPS", "1") != "0"
    WTF_CSRF_TIME_LIMIT = None
    # Kein Abgleich des Referers: Manche Browser senden keinen, dann ginge kein Formular.
    # Gegen untergeschobene Cookies schützt der Cookie-Name mit „__Host-“.
    WTF_CSRF_SSL_STRICT = False
    WTF_I18N_ENABLED = False
    MAX_CONTENT_LENGTH = 256 * 1024  # Kunden schicken nur kleine Formulare
    MAX_FORM_MEMORY_SIZE = 256 * 1024
    # steuy schiebt Dateien (PDF, Logo): eigene, größere Grenze nur für /sync/
    SYNC_MAX = 25 * 1024 * 1024
    # Anmeldung
    CODE_MINUTEN = 10
    SITZUNG_STUNDEN = 12


class TestConfig(Config):
    TESTING = True
    SECRET_KEY = "nur-fuer-tests-0123456789abcdef0123456789"
    KOPPLUNG = "kopplung-nur-fuer-tests-0123456789abcdef"
    WTF_CSRF_ENABLED = False
    NUR_HTTPS = False
    SQLALCHEMY_DATABASE_URI = "sqlite://"
