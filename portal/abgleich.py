"""Schnittstelle für steuy: Belege hineinschieben, Ereignisse abholen (docs/architektur.md).

Nur steuy ruft hier an, und nur mit gültiger Signatur. Das Portal selbst ruft nie zurück.
"""

import io
import re
import time
from datetime import date, timedelta
from functools import wraps

from flask import Blueprint, abort, current_app, jsonify, request
from PIL import Image
from sqlalchemy import delete, select, update

from portal import bremse, krypto
from portal.modelle import (
    Beleg,
    Code,
    Datei,
    Einmalwert,
    Ereignis,
    Firma,
    Konto,
    Kunde,
    Link,
    db,
    jetzt,
)

bp = Blueprint("abgleich", __name__, url_prefix="/sync/v1")

ZEITFENSTER = 300  # Sekunden, die eine Signatur gilt
MAX_WARTEN = 25
MAX_EREIGNISSE = 100
MAX_LOGO = 2 * 1024 * 1024
ARTEN = ("rechnung", "angebot", "korrektur", "lieferschein")
DATEIART = re.compile(r"^(pdf|xml|mahnung-[0-9]{1,9})$")
MIME = {"application/pdf", "application/xml", "text/xml"}
EINMAL = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
KENNUNG = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


def signiert(funktion):
    """Lässt nur Aufrufe durch, die steuy mit dem Kopplungsschlüssel signiert hat. Abgelehnt
    wird auch, was zu alt ist oder schon einmal ankam (mitgeschnittene Aufrufe)."""

    @wraps(funktion)
    def pruefen(*args, **kwargs):
        absender = krypto.kennzahl("sync", request.remote_addr or "unbekannt")
        if bremse.gesperrt(absender, grenze=30, minuten=15):
            abort(429)
        zeit = request.headers.get("X-Steuy-Zeit", "")
        einmal = request.headers.get("X-Steuy-Einmal", "")
        gegeben = request.headers.get("X-Steuy-Signatur", "")
        pfad = request.full_path if request.query_string else request.path
        erwartet = krypto.signatur(
            current_app.config["KOPPLUNG_SCHLUESSEL"],
            request.method,
            pfad,
            zeit,
            einmal,
            request.get_data(),
        )
        gueltig = (
            zeit.isdigit()
            and abs(time.time() - int(zeit)) <= ZEITFENSTER
            and bool(EINMAL.match(einmal))
            and len(gegeben) == 64
            and krypto.gleich(gegeben, erwartet)
        )
        if not gueltig:
            bremse.merke(absender)
            db.session.commit()
            abort(401)
        # Einmalwert merken: Derselbe Aufruf gilt kein zweites Mal
        if db.session.get(Einmalwert, einmal) is not None:
            abort(409)
        db.session.add(Einmalwert(wert=einmal))
        db.session.execute(
            delete(Einmalwert).where(Einmalwert.zeit < jetzt() - timedelta(seconds=2 * ZEITFENSTER))
        )
        db.session.commit()
        return funktion(*args, **kwargs)

    return pruefen


def _json() -> dict:
    daten = request.get_json(silent=True)
    if not isinstance(daten, dict):
        abort(400, "JSON-Objekt erwartet.")
    return daten


def _text(daten: dict, feld: str, laenge: int, pflicht: bool = False) -> str:
    wert = daten.get(feld)
    if wert is None and not pflicht:
        return ""
    if not isinstance(wert, str):
        abort(400, f"{feld}: Text erwartet.")
    return wert.strip()[:laenge]


def _zahl(daten: dict, feld: str) -> int:
    wert = daten.get(feld, 0)
    if isinstance(wert, bool) or not isinstance(wert, int) or abs(wert) > 10**13:
        abort(400, f"{feld}: ganze Zahl erwartet.")
    return wert


def _datum(daten: dict, feld: str) -> date | None:
    wert = daten.get(feld)
    if wert in (None, ""):
        return None
    try:
        return date.fromisoformat(str(wert)[:10])
    except ValueError:
        abort(400, f"{feld}: Datum erwartet.")


def _liste(daten: dict, feld: str, hoechstens: int) -> list:
    wert = daten.get(feld) or []
    if not isinstance(wert, list) or len(wert) > hoechstens:
        abort(400, f"{feld}: Liste erwartet.")
    return [e for e in wert if isinstance(e, dict)]


# ---------- Firma ----------


FIRMENFELDER = (
    "name", "inhaber", "strasse", "plz", "ort", "email", "telefon", "web",
    "iban", "bic", "bank", "kontoinhaber", "impressum", "datenschutz",
)  # fmt: skip


def _firma() -> Firma:
    firma = db.session.get(Firma, 1)
    if firma is None:
        firma = Firma(id=1, daten={})
        db.session.add(firma)
    return firma


@bp.put("/firma")
@signiert
def firma_setzen():
    eingabe = _json()
    firma = _firma()
    laengen = {"impressum": 5000, "datenschutz": 20000}
    firma.daten = {f: _text(eingabe, f, laengen.get(f, 200)) for f in FIRMENFELDER}
    firma.konten_erlaubt = eingabe.get("konten_erlaubt") is True
    firma.anfragen_erlaubt = eingabe.get("anfragen_erlaubt") is True
    firma.plz_abfrage = eingabe.get("plz_abfrage") is not False
    firma.aktualisiert_am = jetzt()
    db.session.commit()
    return jsonify(ok=True)


@bp.put("/firma/logo")
@signiert
def logo_setzen():
    inhalt = request.get_data()
    if not inhalt or len(inhalt) > MAX_LOGO:
        abort(413)
    try:
        with Image.open(io.BytesIO(inhalt)) as bild:
            form = bild.format
            bild.verify()
    except Exception:  # noqa: BLE001 - jede Art von kaputtem Bild
        abort(400, "Kein lesbares Bild.")
    if form not in ("PNG", "JPEG"):
        abort(400, "Nur PNG und JPEG.")
    firma = _firma()
    firma.logo = inhalt
    firma.logo_mime = "image/png" if form == "PNG" else "image/jpeg"
    db.session.commit()
    return jsonify(ok=True)


@bp.delete("/firma/logo")
@signiert
def logo_entfernen():
    firma = _firma()
    firma.logo = firma.logo_mime = None
    db.session.commit()
    return jsonify(ok=True)


# ---------- Kunden ----------


@bp.put("/kunden/<int:nummer>")
@signiert
def kunde_setzen(nummer: int):
    eingabe = _json()
    kunde = db.session.get(Kunde, nummer)
    if kunde is None:
        kunde = Kunde(nummer=nummer)
        db.session.add(kunde)
    kunde.name = _text(eingabe, "name", 200, pflicht=True)
    email = _text(eingabe, "email", 254).lower()
    kunde.email = email or None
    kunde.plz = _text(eingabe, "plz", 10) or None
    kunde.konto_erlaubt = eingabe.get("konto_erlaubt") is True
    konto = db.session.get(Konto, nummer)
    if konto is not None and (not kunde.konto_erlaubt or not kunde.email):
        # Konto nicht mehr erlaubt oder keine Adresse mehr: Das Konto endet
        db.session.delete(konto)
        db.session.execute(delete(Code).where(Code.kundennummer == nummer))
    db.session.commit()
    return jsonify(ok=True)


@bp.delete("/kunden/<int:nummer>")
@signiert
def kunde_entfernen(nummer: int):
    db.session.execute(delete(Konto).where(Konto.kundennummer == nummer))
    db.session.execute(delete(Code).where(Code.kundennummer == nummer))
    db.session.execute(update(Beleg).where(Beleg.kundennummer == nummer).values(kundennummer=None))
    db.session.execute(delete(Kunde).where(Kunde.nummer == nummer))
    db.session.commit()
    return jsonify(ok=True)


# ---------- Belege ----------


@bp.put("/belege/<int:beleg_id>")
@signiert
def beleg_setzen(beleg_id: int):
    eingabe = _json()
    art = _text(eingabe, "art", 20, pflicht=True)
    if art not in ARTEN:
        abort(400, "Unbekannte Belegart.")
    kundennummer = eingabe.get("kundennummer")
    if kundennummer is not None and (
        not isinstance(kundennummer, int) or db.session.get(Kunde, kundennummer) is None
    ):
        abort(400, "Unbekannter Kunde: erst den Kunden übertragen.")
    beleg = db.session.get(Beleg, beleg_id)
    if beleg is None:
        beleg = Beleg(id=beleg_id)
        db.session.add(beleg)
    status_alt = beleg.status
    beleg.kundennummer = kundennummer
    beleg.art = art
    beleg.nummer = _text(eingabe, "nummer", 40, pflicht=True)
    beleg.titel = _text(eingabe, "titel", 120)
    beleg.datum = _datum(eingabe, "datum")
    beleg.faellig_am = _datum(eingabe, "faellig_am")
    beleg.gueltig_bis = _datum(eingabe, "gueltig_bis")
    beleg.summe_cent = _zahl(eingabe, "summe_cent")
    beleg.offen_cent = _zahl(eingabe, "offen_cent")
    beleg.zu_zahlen_cent = _zahl(eingabe, "zu_zahlen_cent")
    beleg.status = _text(eingabe, "status", 20, pflicht=True)
    beleg.empfaenger_name = _text(eingabe, "empfaenger_name", 200)
    beleg.empfaenger_plz = _text(eingabe, "empfaenger_plz", 10) or None
    beleg.verwendungszweck = _text(eingabe, "verwendungszweck", 140)
    beleg.hinweis = _text(eingabe, "hinweis", 600)
    beleg.bezug = _text(eingabe, "bezug", 40)
    beleg.positionen = _liste(eingabe, "positionen", 500)
    beleg.zahlungen = _liste(eingabe, "zahlungen", 200)
    beleg.mahnungen = _liste(eingabe, "mahnungen", 20)
    beleg.unterschrift_verlangt = eingabe.get("unterschrift_verlangt") is True
    beleg.pdf_sha256 = _text(eingabe, "pdf_sha256", 64) or None
    beleg.aktualisiert_am = jetzt()
    # Hat steuy die Entscheidung oder Zahlung übernommen, ist der Vermerk hier erledigt
    if beleg.status in ("angenommen", "abgelehnt") or beleg.status != status_alt:
        beleg.entschieden = beleg.entschieden_am = None
    if beleg.status in ("bezahlt", "storniert") or beleg.offen_cent <= 0:
        beleg.zahlung_gemeldet_am = None
    db.session.commit()
    return jsonify(ok=True)


@bp.delete("/belege/<int:beleg_id>")
@signiert
def beleg_entfernen(beleg_id: int):
    beleg = db.session.get(Beleg, beleg_id)
    if beleg is not None:
        db.session.delete(beleg)
        db.session.commit()
    return jsonify(ok=True)


@bp.put("/belege/<int:beleg_id>/dateien/<art>")
@signiert
def datei_setzen(beleg_id: int, art: str):
    if not DATEIART.match(art):
        abort(400, "Unbekannte Dateiart.")
    beleg = db.session.get(Beleg, beleg_id) or abort(404)
    inhalt = request.get_data()
    mime = (request.content_type or "").split(";")[0].strip().lower()
    if mime not in MIME or not inhalt:
        abort(400, "Nur PDF und XML.")
    if mime == "application/pdf" and not inhalt.startswith(b"%PDF"):
        abort(400, "Kein PDF.")
    pruefsumme = krypto.sha256(inhalt)
    if request.headers.get("X-Steuy-Sha256", pruefsumme) != pruefsumme:
        abort(400, "Die Prüfsumme stimmt nicht: Die Datei kam beschädigt an.")
    name = (
        "".join(z for z in request.headers.get("X-Steuy-Name", "") if z.isalnum() or z in "-_.")[
            :150
        ]
        or f"{art}.{'pdf' if mime == 'application/pdf' else 'xml'}"
    )
    datei = db.session.execute(
        select(Datei).where(Datei.beleg_id == beleg.id, Datei.art == art)
    ).scalar_one_or_none()
    if datei is None:
        datei = Datei(beleg_id=beleg.id, art=art)
        db.session.add(datei)
    datei.name, datei.mime, datei.sha256 = name, mime, pruefsumme
    datei.inhalt = krypto.verschluessele(inhalt)
    db.session.commit()
    return jsonify(ok=True, sha256=pruefsumme)


@bp.delete("/belege/<int:beleg_id>/dateien/<art>")
@signiert
def datei_entfernen(beleg_id: int, art: str):
    db.session.execute(delete(Datei).where(Datei.beleg_id == beleg_id, Datei.art == art))
    db.session.commit()
    return jsonify(ok=True)


# ---------- Kundenlinks ----------


@bp.put("/links/<kennung>")
@signiert
def link_setzen(kennung: str):
    if not KENNUNG.match(kennung):
        abort(400, "Ungültige Kennung.")
    eingabe = _json()
    pruefsumme = _text(eingabe, "schluessel_hash", 64, pflicht=True)
    if not HEX64.match(pruefsumme):
        abort(400, "Prüfsumme erwartet.")
    beleg_id = eingabe.get("beleg_id")
    if not isinstance(beleg_id, int) or db.session.get(Beleg, beleg_id) is None:
        abort(400, "Unbekannter Beleg: erst den Beleg übertragen.")
    link = db.session.get(Link, kennung)
    if link is None:
        link = Link(kennung=kennung, schluessel_hash=pruefsumme)
        db.session.add(link)
    elif link.schluessel_hash != pruefsumme:
        abort(409, "Diese Kennung gehört zu einem anderen Schlüssel.")
    link.beleg_id = beleg_id
    # Eine Sperre hebt nur ein neuer Link auf, nie ein erneutes Übertragen desselben
    link.gesperrt = link.gesperrt or eingabe.get("gesperrt") is True
    db.session.commit()
    return jsonify(ok=True)


@bp.delete("/links/<kennung>")
@signiert
def link_entfernen(kennung: str):
    db.session.execute(delete(Link).where(Link.kennung == kennung))
    db.session.commit()
    return jsonify(ok=True)


# ---------- Ereignisse ----------


def _offene(nach: int) -> list[Ereignis]:
    return list(
        db.session.execute(
            select(Ereignis)
            .where(Ereignis.nr > nach, Ereignis.erledigt.is_(False))
            .order_by(Ereignis.nr)
            .limit(MAX_EREIGNISSE)
        ).scalars()
    )


@bp.get("/ereignisse")
@signiert
def ereignisse():
    """Wartet bis zu `warten` Sekunden auf Neues. So erfährt steuy nach Sekunden, was Kunden
    getan haben, obwohl das Portal nie selbst anruft."""
    nach = request.args.get("nach", 0, type=int) or 0
    warten = min(max(request.args.get("warten", 0, type=int) or 0, 0), MAX_WARTEN)
    ende = time.monotonic() + warten
    while True:
        offene = _offene(nach)
        if offene or time.monotonic() >= ende:
            break
        db.session.rollback()  # sonst sähe die nächste Abfrage denselben Stand
        time.sleep(current_app.config.get("WARTE_SCHRITT", 1.0))
    return jsonify(
        ereignisse=[
            {"nr": e.nr, "art": e.art, "daten": e.daten, "zeit": e.zeit.isoformat()} for e in offene
        ]
    )


@bp.post("/ereignisse/erledigt")
@signiert
def ereignisse_erledigt():
    bis = _json().get("bis")
    if not isinstance(bis, int):
        abort(400, "bis: Nummer erwartet.")
    # Erledigtes wird gelöscht: Das Portal hält nichts länger als nötig (Codes, Unterschriften)
    db.session.execute(delete(Ereignis).where(Ereignis.nr <= bis))
    db.session.commit()
    return jsonify(ok=True)


@bp.get("/zustand")
@signiert
def zustand():
    from sqlalchemy import func

    from portal import VERSION

    def anzahl(modell):
        return db.session.scalar(select(func.count()).select_from(modell))

    return jsonify(
        version=VERSION,
        belege=anzahl(Beleg),
        kunden=anzahl(Kunde),
        konten=anzahl(Konto),
        links=anzahl(Link),
        offene_ereignisse=db.session.scalar(
            select(func.count()).select_from(Ereignis).where(Ereignis.erledigt.is_(False))
        ),
    )


def melde(art: str, **daten) -> None:
    """Ein Ereignis für steuy vormerken (ohne Commit). Die Adresse des Besuchers kommt mit."""
    daten.setdefault("adresse", request.remote_addr or "unbekannt")
    db.session.add(Ereignis(art=art, daten=daten))
