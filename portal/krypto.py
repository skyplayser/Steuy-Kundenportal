"""Prüfsummen, Signaturen und die Verschlüsselung der abgelegten Dateien."""

import base64
import hashlib
import hmac
import secrets

from cryptography.fernet import Fernet, InvalidToken
from flask import current_app


def sha256(daten: bytes | str) -> str:
    if isinstance(daten, str):
        daten = daten.encode()
    return hashlib.sha256(daten).hexdigest()


def gleich(a: str, b: str) -> bool:
    """Vergleich in gleichbleibender Zeit, auch für Text mit Umlauten."""
    return hmac.compare_digest(a.encode(), b.encode())


def schluesselhash(schluessel: str) -> str:
    """Prüfsumme eines Kundenlinks: Im Portal liegt nie der Schlüssel selbst."""
    return sha256("kundenlink\x00" + schluessel)


def _ableitung(zweck: str) -> bytes:
    geheim = current_app.config["SECRET_KEY"].encode()
    return hmac.new(geheim, zweck.encode(), hashlib.sha256).digest()


def kennzahl(bereich: str, wert: str) -> str:
    """Prüfsumme mit eigenem Bereich je Zweck (Zähler für Fehlversuche, Codes). Das Trennzeichen
    kann in keiner Eingabe vorkommen, so trifft niemand über ein Formularfeld einen fremden
    Zähler."""
    text = f"{bereich}\x00{wert}".encode("utf-8", "surrogatepass")
    return hmac.new(_ableitung("kennzahl"), text, hashlib.sha256).hexdigest()


def _fernet() -> Fernet:
    return Fernet(base64.urlsafe_b64encode(_ableitung("dateien")))


def verschluessele(daten: bytes) -> bytes:
    return _fernet().encrypt(daten)


def entschluessele(daten: bytes) -> bytes | None:
    try:
        return _fernet().decrypt(daten)
    except InvalidToken:
        return None


def neuer_code(stellen: int = 8) -> str:
    """Ziffern, gleichmäßig verteilt."""
    return f"{secrets.randbelow(10**stellen):0{stellen}d}"


def signatur(
    schluessel: str,
    methode: str,
    pfad: str,
    abfrage: str,
    zeit: str,
    einmal: str,
    inhalt_sha256: str,
    typ: str = "",
    name: str = "",
) -> str:
    """Signatur eines Aufrufs von steuy (siehe docs/architektur.md). Signiert sind Methode,
    Pfad, Abfrage, Zeit, Einmalwert, die Prüfsumme des Inhalts, sein Typ und der Dateiname.
    Kein Feld darf einen Zeilenumbruch enthalten: Sonst wäre die Aufteilung nicht eindeutig."""
    felder = [methode.upper(), pfad, abfrage, zeit, einmal, inhalt_sha256, typ, name]
    if any("\n" in f or "\r" in f for f in felder):
        raise ValueError("Zeilenumbruch in einem signierten Feld")
    text = "\n".join(felder)
    return hmac.new(schluessel.encode(), text.encode(), hashlib.sha256).hexdigest()
