"""Schnittstelle für steuy: Belege hineinschieben, Ereignisse abholen (docs/architektur.md).

Nur steuy ruft hier an, und nur mit gültiger Signatur. Das Portal selbst ruft nie zurück.
"""

import io
import json
import re
import secrets
import time
from datetime import date, timedelta
from functools import wraps

from flask import Blueprint, abort, current_app, jsonify, request
from PIL import Image
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from werkzeug.exceptions import HTTPException

from portal import krypto
from portal.modelle import (
    Beleg,
    Code,
    Datei,
    Einmalwert,
    Ereignis,
    Firma,
    Konto,
    Kontoantrag,
    Kunde,
    Link,
    db,
    jetzt,
    mit_zone,
)

bp = Blueprint("abgleich", __name__, url_prefix="/sync/v1")

ZEITFENSTER = 300  # Sekunden, die eine Signatur gilt
MAX_WARTEN = 25
CODE_MINUTEN = 10  # wie in portal/kunden.py: so lange gilt ein Code
MAX_EREIGNISSE = 100
MAX_ABRUF = 2 * 1024 * 1024  # Bytes je Antwort an steuy
MAX_LOGO = 2 * 1024 * 1024
MAX_LOGO_PIXEL = 16_000_000
ARTEN = ("rechnung", "angebot", "korrektur", "lieferschein")
STATUS = ("offen", "teilbezahlt", "bezahlt", "storniert", "angenommen", "abgelehnt", "abgelaufen")
DATEIART = re.compile(r"pdf|xml|mahnung-[0-9]{1,9}")
MIME = {"application/pdf", "application/xml", "text/xml"}
EINMAL = re.compile(r"[A-Za-z0-9_-]{16,64}")
HEX64 = re.compile(r"[0-9a-f]{64}")
KENNUNG = re.compile(r"[A-Za-z0-9_-]{1,40}")
ZEIT = re.compile(r"[0-9]{1,12}")
MAX_ID = 2**53  # größer wird in steuy keine Nummer; schützt vor Überlauf in der Datenbank


def _mime() -> str:
    return (request.content_type or "").split(";")[0].strip().lower()


def _signatur_gueltig() -> bool:
    """Prüft die Signatur allein aus den Kopfzeilen. Der Inhalt wird dafür nicht gelesen:
    Wer nicht steuy ist, bekommt hier weder Rechenzeit noch Speicher noch einen Schreibzugriff."""
    kopf = request.headers
    zeit = kopf.get("X-Steuy-Zeit", "")
    einmal = kopf.get("X-Steuy-Einmal", "")
    inhalt = kopf.get("X-Steuy-Inhalt", "")
    gegeben = kopf.get("X-Steuy-Signatur", "")
    if not (
        ZEIT.fullmatch(zeit)
        and EINMAL.fullmatch(einmal)
        and HEX64.fullmatch(inhalt)
        and HEX64.fullmatch(gegeben)
    ):
        return False
    if abs(time.time() - int(zeit)) > ZEITFENSTER:
        return False
    try:
        erwartet = krypto.signatur(
            current_app.config["KOPPLUNG_SCHLUESSEL"],
            request.method,
            request.path,
            request.query_string.decode("ascii"),
            zeit,
            einmal,
            inhalt,
            _mime(),
            kopf.get("X-Steuy-Name", ""),
        )
    except (ValueError, UnicodeError):
        return False
    return krypto.gleich(gegeben, erwartet)


def signiert(funktion):
    """Lässt nur Aufrufe durch, die steuy mit dem Kopplungsschlüssel signiert hat. Abgelehnt
    wird auch, was zu alt ist oder schon einmal ankam (mitgeschnittene Aufrufe).

    Eine Sperre nach Fehlversuchen gibt es hier bewusst nicht: Ein Schlüssel mit 256 Bit lässt
    sich nicht erraten, eine Sperre träfe aber steuy selbst, sobald jemand unter derselben
    Adresse Unsinn schickt. Die Menge der Aufrufe begrenzt nginx."""

    @wraps(funktion)
    def pruefen(*args, **kwargs):
        if not _signatur_gueltig():
            abort(401)
        # Erst jetzt den Inhalt lesen und mit der signierten Prüfsumme vergleichen
        if not krypto.gleich(krypto.sha256(request.get_data()), request.headers["X-Steuy-Inhalt"]):
            abort(400, "Der Inhalt passt nicht zur Signatur.")
        # Einmalwert merken: Derselbe Aufruf gilt kein zweites Mal
        einmal = request.headers["X-Steuy-Einmal"]
        if db.session.get(Einmalwert, einmal) is not None:
            abort(409)
        db.session.add(Einmalwert(wert=einmal))
        db.session.execute(
            delete(Einmalwert).where(Einmalwert.zeit < jetzt() - timedelta(seconds=2 * ZEITFENSTER))
        )
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            abort(409)
        return funktion(*args, **kwargs)

    return pruefen


@bp.before_request
def _nummern_im_rahmen():
    """Nummern in der Adresse, die größer sind als die Datenbank fassen kann: gibt es nicht."""
    for wert in (request.view_args or {}).values():
        if isinstance(wert, int) and wert >= MAX_ID:
            abort(404)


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
    if not isinstance(wert, str):
        abort(400, f"{feld}: Datum erwartet.")
    try:
        return date.fromisoformat(wert[:10])
    except ValueError:
        abort(400, f"{feld}: Datum erwartet.")


def _nummer(wert) -> bool:
    """Eine Nummer aus steuy: ganze Zahl, kein Wahrheitswert, nicht größer als dort möglich."""
    return isinstance(wert, int) and not isinstance(wert, bool) and 0 < wert < MAX_ID


# Was in den Listen eines Belegs stehen darf: Feld → Länge (Text), "zahl" oder "datum".
# Alles andere fällt weg. So kann kein Eintrag die Kundenseite zum Absturz bringen.
POSITION = {
    "typ": 20, "bezeichnung": 300, "beschreibung": 1000, "menge": 20, "einheit": 30,
    "einzelpreis_cent": "zahl", "rabatt": 20, "betrag_cent": "zahl",
}  # fmt: skip
ZAHLUNG = {"datum": "datum", "betrag_cent": "zahl"}
MAHNUNG = {"nr": "zahl", "bezeichnung": 80, "datum": "datum"}


def _liste(daten: dict, feld: str, hoechstens: int, felder: dict) -> list:
    wert = daten.get(feld) or []
    if not isinstance(wert, list) or len(wert) > hoechstens:
        abort(400, f"{feld}: Liste erwartet.")
    liste = []
    for eintrag in wert:
        if not isinstance(eintrag, dict):
            abort(400, f"{feld}: Einträge müssen Objekte sein.")
        sauber = {}
        for name, art in felder.items():
            if art == "zahl":
                sauber[name] = _zahl(eintrag, name)
            elif art == "datum":
                tag = _datum(eintrag, name)
                sauber[name] = tag.isoformat() if tag else None
            else:
                sauber[name] = _text(eintrag, name, art)
        liste.append(sauber)
    return liste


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
    # Neu kodieren statt durchreichen: Das entfernt Metadaten und angehängte Daten und
    # begrenzt die Größe. Ausgeliefert wird nur, was das Portal selbst geschrieben hat.
    try:
        with Image.open(io.BytesIO(inhalt)) as bild:
            form = bild.format
            if form not in ("PNG", "JPEG"):
                abort(400, "Nur PNG und JPEG.")
            if bild.width * bild.height > MAX_LOGO_PIXEL:
                abort(400, "Das Logo ist zu groß.")
            bild.load()
            bild.info.clear()  # Farbprofil und alle anderen Beigaben bleiben draußen
            bild.thumbnail((1600, 1600))
            puffer = io.BytesIO()
            if form == "PNG":
                (
                    bild if bild.mode in ("RGB", "RGBA", "L", "LA", "P") else bild.convert("RGBA")
                ).save(puffer, format="PNG", optimize=True)
            else:
                bild.convert("RGB").save(puffer, format="JPEG", quality=88)
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001 - jede Art von kaputtem Bild
        abort(400, "Kein lesbares Bild.")
    firma = _firma()
    firma.logo = puffer.getvalue()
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
    if not kunde.name:
        abort(400, "name fehlt.")
    email = _text(eingabe, "email", 254).lower()
    email_alt = kunde.email
    kunde.email = email or None
    kunde.plz = _text(eingabe, "plz", 10) or None
    kunde.konto_erlaubt = eingabe.get("konto_erlaubt") is True
    konto = db.session.get(Konto, nummer)
    # Ob es ein Konto gibt, sagt steuy (dort wurde der Code geprüft). Das Portal richtet sich
    # danach: anlegen, wenn es fehlt, entfernen, wenn es nicht mehr sein soll.
    # (Fehlt die Angabe, bleibt ein bestehendes Konto, solange es erlaubt ist.)
    gewollt = eingabe.get("konto") if "konto" in eingabe else konto is not None
    soll = gewollt is True and kunde.konto_erlaubt and bool(kunde.email)
    if konto is None and soll:
        db.session.add(Konto(kundennummer=nummer))
    elif konto is not None and not soll:
        db.session.delete(konto)
        db.session.execute(delete(Code).where(Code.kundennummer == nummer))
        db.session.execute(delete(Kontoantrag).where(Kontoantrag.kundennummer == nummer))
    elif email_alt is not None and email_alt != kunde.email:
        # Andere Adresse: Wer noch über die alte angemeldet ist oder dorthin einen Code
        # bekommen hat, ist draußen
        db.session.execute(delete(Code).where(Code.kundennummer == nummer))
        db.session.execute(delete(Kontoantrag).where(Kontoantrag.kundennummer == nummer))
        if konto is not None:
            konto.sitzung_version += 1
            konto.geraete_wert = secrets.token_hex(16)
    db.session.commit()
    return jsonify(ok=True)


@bp.put("/kunden/<int:nummer>/konto")
@signiert
def konto_ergebnis(nummer: int):
    """steuy hat den Code geprüft, den ein Kunde für sein neues Konto eingetippt hat."""
    eingabe = _json()
    vorgang = _text(eingabe, "vorgang", 64, pflicht=True)
    ergebnis = eingabe.get("ergebnis")
    if ergebnis not in ("angelegt", "falsch"):
        abort(400, "ergebnis: angelegt oder falsch erwartet.")
    antrag = db.session.get(Kontoantrag, vorgang)
    if antrag is None or antrag.kundennummer != nummer or antrag.status == "angelegt":
        return jsonify(ok=False)  # unbekannt oder schon erledigt
    # „angelegt“ gilt immer, auch spät oder nach einer weiteren Eingabe: Hat steuy das Konto
    # angelegt, soll der Kunde nicht mit „Code stimmt nicht“ davorstehen. „falsch“ gilt nur,
    # solange das Portal auf genau diese Antwort wartet.
    if ergebnis == "falsch" and antrag.status != "pruefung":
        return jsonify(ok=False)
    if ergebnis == "angelegt":
        kunde = db.session.get(Kunde, nummer)
        if kunde is None or not kunde.konto_erlaubt or not kunde.email:
            ergebnis = "falsch"
        elif db.session.get(Konto, nummer) is None:
            db.session.add(Konto(kundennummer=nummer))
    antrag.status = ergebnis
    db.session.commit()
    return jsonify(ok=True)


@bp.delete("/kunden/<int:nummer>")
@signiert
def kunde_entfernen(nummer: int):
    db.session.execute(delete(Konto).where(Konto.kundennummer == nummer))
    db.session.execute(delete(Code).where(Code.kundennummer == nummer))
    db.session.execute(delete(Kontoantrag).where(Kontoantrag.kundennummer == nummer))
    db.session.execute(update(Beleg).where(Beleg.kundennummer == nummer).values(kundennummer=None))
    db.session.execute(delete(Kunde).where(Kunde.nummer == nummer))
    db.session.commit()
    return jsonify(ok=True)


@bp.delete("/alles")
@signiert
def alles_entfernen():
    """steuy trennt die Verbindung: Alles, was von dort kam, und alles, was Kunden hier angelegt
    haben, wird gelöscht. Übrig bleibt ein leeres Portal."""
    for modell in (Datei, Link, Beleg, Konto, Code, Kontoantrag, Ereignis, Kunde, Firma):
        db.session.execute(delete(modell))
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
    if "kundennummer" not in eingabe:
        abort(400, "kundennummer fehlt (ohne Kunde: null).")
    kundennummer = eingabe["kundennummer"]
    if kundennummer is not None and (
        not _nummer(kundennummer) or db.session.get(Kunde, kundennummer) is None
    ):
        abort(400, "Unbekannter Kunde: erst den Kunden übertragen.")
    beleg = db.session.get(Beleg, beleg_id)
    if beleg is None:
        beleg = Beleg(id=beleg_id)
        db.session.add(beleg)
    pdf_alt, offen_alt = beleg.pdf_sha256, beleg.offen_cent
    beleg.kundennummer = kundennummer
    beleg.art = art
    beleg.nummer = _text(eingabe, "nummer", 40, pflicht=True)
    if not beleg.nummer:
        abort(400, "nummer fehlt.")
    beleg.titel = _text(eingabe, "titel", 120)
    beleg.datum = _datum(eingabe, "datum")
    beleg.faellig_am = _datum(eingabe, "faellig_am")
    beleg.gueltig_bis = _datum(eingabe, "gueltig_bis")
    beleg.summe_cent = _zahl(eingabe, "summe_cent")
    beleg.offen_cent = _zahl(eingabe, "offen_cent")
    beleg.zu_zahlen_cent = _zahl(eingabe, "zu_zahlen_cent")
    beleg.status = _text(eingabe, "status", 20, pflicht=True)
    if beleg.status not in STATUS:
        abort(400, "Unbekannter Status.")
    beleg.empfaenger_name = _text(eingabe, "empfaenger_name", 200)
    beleg.empfaenger_plz = _text(eingabe, "empfaenger_plz", 10) or None
    beleg.verwendungszweck = _text(eingabe, "verwendungszweck", 140)
    beleg.hinweis = _text(eingabe, "hinweis", 600)
    beleg.bezug = _text(eingabe, "bezug", 40)
    beleg.positionen = _liste(eingabe, "positionen", 500, POSITION)
    beleg.zahlungen = _liste(eingabe, "zahlungen", 200, ZAHLUNG)
    beleg.mahnungen = _liste(eingabe, "mahnungen", 20, MAHNUNG)
    beleg.unterschrift_verlangt = eingabe.get("unterschrift_verlangt") is True
    beleg.pdf_sha256 = _text(eingabe, "pdf_sha256", 64) or None
    if beleg.pdf_sha256 and not HEX64.fullmatch(beleg.pdf_sha256):
        abort(400, "pdf_sha256: Prüfsumme erwartet.")
    beleg.aktualisiert_am = jetzt()
    # Hat steuy die Entscheidung oder Zahlung übernommen, ist der Vermerk hier erledigt
    # (oder das Angebot ist ein anderes als das, zu dem der Kunde sich geäußert hat)
    if beleg.status in ("angenommen", "abgelehnt") or (
        pdf_alt is not None and beleg.pdf_sha256 != pdf_alt
    ):
        beleg.entschieden = beleg.entschieden_am = None
    if offen_alt is not None and beleg.offen_cent != offen_alt:
        beleg.zahlung_gemeldet_am = None  # Es ist etwas eingegangen: Der Rest ist neu zu melden
    meldung = eingabe.get("zahlungsmeldung")
    if beleg.status in ("bezahlt", "storniert") or beleg.offen_cent <= 0:
        beleg.zahlung_gemeldet_am = None
        beleg.zahlung_nicht_gefunden = False
    elif meldung == "verworfen":
        # In steuy geprüft und nicht gefunden: Der Kunde darf erneut melden
        beleg.zahlung_gemeldet_am = None
        beleg.zahlung_nicht_gefunden = True
    elif meldung == "offen":
        beleg.zahlung_gemeldet_am = beleg.zahlung_gemeldet_am or jetzt()
        beleg.zahlung_nicht_gefunden = False
    elif meldung == "bestaetigt":
        # Eine Teilzahlung ist gebucht: Der Rest lässt sich wieder melden
        beleg.zahlung_gemeldet_am = None
        beleg.zahlung_nicht_gefunden = False
    db.session.commit()
    return jsonify(ok=True)


@bp.delete("/belege/<int:beleg_id>/vermerke")
@signiert
def vermerke_entfernen(beleg_id: int):
    """steuy hat eine Annahme oder Zahlungsmeldung nicht übernommen (z. B. weil das Angebot
    inzwischen ein anderes ist). Der Vermerk verschwindet, der Kunde kann neu entscheiden."""
    db.session.execute(
        update(Beleg)
        .where(Beleg.id == beleg_id)
        .values(entschieden=None, entschieden_am=None, zahlung_gemeldet_am=None)
    )
    db.session.commit()
    return jsonify(ok=True)


@bp.delete("/belege/<int:beleg_id>")
@signiert
def beleg_entfernen(beleg_id: int):
    # Direkt löschen, ohne die (großen) Dateien erst zu laden
    db.session.execute(delete(Datei).where(Datei.beleg_id == beleg_id))
    db.session.execute(delete(Link).where(Link.beleg_id == beleg_id))
    db.session.execute(delete(Beleg).where(Beleg.id == beleg_id))
    db.session.commit()
    return jsonify(ok=True)


@bp.put("/belege/<int:beleg_id>/dateien/<art>")
@signiert
def datei_setzen(beleg_id: int, art: str):
    if not DATEIART.fullmatch(art):
        abort(400, "Unbekannte Dateiart.")
    beleg = db.session.get(Beleg, beleg_id) or abort(404)
    inhalt = request.get_data()
    mime = _mime()
    if mime not in MIME or not inhalt:
        abort(400, "Nur PDF und XML.")
    if mime == "application/pdf" and not inhalt.startswith(b"%PDF"):
        abort(400, "Kein PDF.")
    pruefsumme = request.headers["X-Steuy-Inhalt"]  # in signiert() mit dem Inhalt verglichen
    name = (
        "".join(z for z in request.headers.get("X-Steuy-Name", "") if z.isalnum() or z in "-_.")[
            :150
        ]
        or f"{art}.{'pdf' if mime == 'application/pdf' else 'xml'}"
    )
    datei = (
        db.session.execute(select(Datei).where(Datei.beleg_id == beleg.id, Datei.art == art))
        .scalars()
        .first()
    )
    if datei is None:
        datei = Datei(beleg_id=beleg.id, art=art)
        db.session.add(datei)
    datei.name, datei.mime, datei.sha256 = name, mime, pruefsumme
    datei.inhalt = krypto.verschluessele(inhalt)
    try:
        db.session.commit()
    except IntegrityError:  # zwei gleichzeitige Übertragungen derselben Datei
        db.session.rollback()
        abort(409, "Diese Datei wird gerade übertragen.")
    return jsonify(ok=True, sha256=pruefsumme)


@bp.delete("/belege/<int:beleg_id>/dateien/<art>")
@signiert
def datei_entfernen(beleg_id: int, art: str):
    if not DATEIART.fullmatch(art):
        abort(400, "Unbekannte Dateiart.")
    db.session.execute(delete(Datei).where(Datei.beleg_id == beleg_id, Datei.art == art))
    db.session.commit()
    return jsonify(ok=True)


# ---------- Kundenlinks ----------


@bp.put("/links/<kennung>")
@signiert
def link_setzen(kennung: str):
    if not KENNUNG.fullmatch(kennung):
        abort(400, "Ungültige Kennung.")
    eingabe = _json()
    pruefsumme = _text(eingabe, "schluessel_hash", 64, pflicht=True)
    if not HEX64.fullmatch(pruefsumme):
        abort(400, "Prüfsumme erwartet.")
    beleg_id = eingabe.get("beleg_id")
    if not _nummer(beleg_id) or db.session.get(Beleg, beleg_id) is None:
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
    try:
        db.session.commit()
    except IntegrityError:  # derselbe Schlüssel unter einer zweiten Kennung
        db.session.rollback()
        abort(409, "Dieser Schlüssel gehört schon zu einer anderen Kennung.")
    return jsonify(ok=True)


@bp.delete("/links/<kennung>")
@signiert
def link_entfernen(kennung: str):
    if not KENNUNG.fullmatch(kennung):
        abort(400, "Ungültige Kennung.")
    db.session.execute(delete(Link).where(Link.kennung == kennung))
    db.session.commit()
    return jsonify(ok=True)


# ---------- Ereignisse ----------


def _offene(nach: int) -> list[Ereignis]:
    # Ein Code, den steuy nicht rechtzeitig abgeholt hat, gilt nicht mehr: nicht ausliefern,
    # nicht aufheben (sonst ginge er Stunden später noch per Mail hinaus)
    db.session.execute(
        delete(Ereignis).where(
            Ereignis.art == "code_versenden",
            Ereignis.zeit < jetzt() - timedelta(minutes=CODE_MINUTEN),
        )
    )
    db.session.commit()
    offene = db.session.execute(
        select(Ereignis)
        .where(Ereignis.nr > nach, Ereignis.erledigt.is_(False))
        .order_by(Ereignis.nr)
        .limit(MAX_EREIGNISSE)
    ).scalars()
    # Eine Antwort bleibt unter der Größe, die steuy annimmt (Unterschriften sind groß): Was
    # nicht mehr hineinpasst, kommt mit dem nächsten Abruf
    auswahl, groesse = [], 0
    for ereignis in offene:
        groesse += len(json.dumps(ereignis.daten))
        if auswahl and groesse > MAX_ABRUF:
            break
        auswahl.append(ereignis)
    return auswahl


@bp.get("/ereignisse")
@signiert
def ereignisse():
    """Wartet bis zu `warten` Sekunden auf Neues. So erfährt steuy nach Sekunden, was Kunden
    getan haben, obwohl das Portal nie selbst anruft."""
    nach = min(max(request.args.get("nach", 0, type=int) or 0, 0), MAX_ID)
    warten = min(max(request.args.get("warten", 0, type=int) or 0, 0), MAX_WARTEN)
    ende = time.monotonic() + warten
    while True:
        offene = _offene(nach)
        if offene or time.monotonic() >= ende:
            break
        db.session.rollback()  # sonst sähe die nächste Abfrage denselben Stand
        time.sleep(current_app.config.get("WARTE_SCHRITT", 1.0))
    return jsonify(
        instanz=instanz(),
        letzte=letzte_nummer(),
        ereignisse=[
            {"nr": e.nr, "art": e.art, "daten": e.daten, "zeit": mit_zone(e.zeit).isoformat()}
            for e in offene
        ],
    )


def instanz() -> str:
    """Kennung dieser Installation, beim ersten Aufruf gewürfelt. Ändert sie sich, weiß steuy:
    Das Portal wurde neu aufgesetzt, dort liegt nichts mehr, alles ist neu zu übertragen."""
    from portal.modelle import Notiz

    eintrag = db.session.get(Notiz, "instanz")
    if eintrag is None:
        eintrag = Notiz(name="instanz", wert=secrets.token_hex(16))
        db.session.add(eintrag)
        db.session.commit()
    return eintrag.wert


def letzte_nummer() -> int:
    """Die höchste je vergebene Ereignisnummer. Liegt sie unter dem, was steuy schon gesehen
    hat, wurde hier ein älterer Stand zurückgespielt: steuy liest dann von vorn."""
    from sqlalchemy import text

    zeile = db.session.execute(
        text("SELECT seq FROM sqlite_sequence WHERE name = 'ereignis'")
    ).first()
    return int(zeile[0]) if zeile else 0


@bp.post("/ereignisse/erledigt")
@signiert
def ereignisse_erledigt():
    bis = _json().get("bis")
    if not _nummer(bis):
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
        instanz=instanz(),
        proxy_vermutet=bool(current_app.extensions.get("portal_proxy_vermutet")),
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
    nummer, link = daten.get("kundennummer"), daten.get("link")
    db.session.add(
        Ereignis(
            art=art,
            daten=daten,
            kundennummer=nummer if isinstance(nummer, int) else None,
            link=link if isinstance(link, str) else None,
        )
    )
