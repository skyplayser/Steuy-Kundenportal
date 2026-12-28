"""Was Kunden sehen und tun: Beleg per Link, Angebot annehmen und unterschreiben, Zahlung
melden, Konto ohne Passwort. Jede Aktion wird zum Ereignis, das steuy abholt."""

import base64
import io
import ipaddress
import secrets
import time
from dataclasses import dataclass
from datetime import date, timedelta

import segno
from flask import (
    Blueprint,
    Flask,
    Response,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from itsdangerous import BadSignature, URLSafeTimedSerializer
from segno import helpers
from sqlalchemy import delete, select, update

from portal import bremse, krypto, marke
from portal.abgleich import MAX_ID, melde
from portal.bild import lies_unterschrift
from portal.modelle import (
    Beleg,
    Code,
    Datei,
    Ereignis,
    Firma,
    Konto,
    Kontoantrag,
    Kunde,
    Link,
    db,
    heute,
    jetzt,
    mit_zone,
)

bp = Blueprint("kunden", __name__)

MAX_PLZ_FEHLER = 20  # danach ist ein Link dauerhaft gesperrt
CODE_STELLEN = 8
# Falsche Code-Eingaben je Kunde und Tag. Bei acht Stellen und höchstens fünf gültigen Codes
# zugleich liegt die Trefferchance eines Angreifers damit unter eins zu einer Million am Tag.
MAX_CODE_EINGABEN = 5  # je angefordertem Code
MAX_CODES_STUNDE = 5
MAX_CODES_TAG = 10
GERAET_TAGE = 180
BELEGARTEN = {
    "rechnung": "Rechnung",
    "angebot": "Angebot",
    "korrektur": "Rechnungskorrektur",
    "lieferschein": "Lieferschein",
}
SITZUNG_LINKS = "links"  # Kennungen der Links, deren Postleitzahl bestätigt ist
SITZUNG_KONTO = "konto"
SITZUNG_OFFEN = "offen"  # laufende Code-Eingabe
GLEICHE_ANTWORT = "Wenn es zu dieser Adresse ein Kundenkonto gibt, ist ein Code unterwegs."


# ---------- Hilfen ----------


def firma_daten() -> Firma:
    # Noch nichts von steuy angekommen: Dann gilt die vorsichtige Einstellung (Postleitzahl
    # abfragen, keine Konten), nicht „alles offen“
    return db.session.get(Firma, 1) or Firma(
        id=1, daten={}, plz_abfrage=True, konten_erlaubt=False, anfragen_erlaubt=False
    )


def adresse_normal(ip: str | None) -> str:
    """Bei IPv6 zählt das Netz eines Anschlusses, sonst hätte er beliebig viele Adressen."""
    try:
        adresse = ipaddress.ip_address((ip or "").split("%")[0])
    except ValueError:
        return ip or "unbekannt"
    if isinstance(adresse, ipaddress.IPv6Address):
        if adresse.ipv4_mapped:
            return str(adresse.ipv4_mapped)
        return str(ipaddress.ip_network(f"{adresse}/64", strict=False).network_address)
    return str(adresse)


def absender(bereich: str) -> str:
    return krypto.kennzahl(f"absender-{bereich}", adresse_normal(request.remote_addr))


def _plz(text: str | None) -> str:
    return "".join((text or "").split()).upper()


@dataclass(frozen=True)
class Zustand:
    text: str
    art: str


def zustand(beleg: Beleg, tag: date | None = None) -> Zustand:
    tag = tag or heute()
    if beleg.art == "angebot":
        if beleg.status == "angenommen" or beleg.entschieden == "angenommen":
            return Zustand("Angenommen", "ok")
        if beleg.status == "abgelehnt" or beleg.entschieden == "abgelehnt":
            return Zustand("Abgelehnt", "neutral")
        if beleg.gueltig_bis and beleg.gueltig_bis < tag:
            return Zustand("Abgelaufen", "neutral")
        return Zustand("Offen", "offen")
    if beleg.art == "korrektur":
        return Zustand("Rechnungskorrektur", "neutral")
    if beleg.art == "lieferschein":
        return Zustand("Lieferschein", "neutral")
    if beleg.status == "storniert":
        return Zustand("Storniert", "neutral")
    if beleg.status == "bezahlt":
        return Zustand("Bezahlt", "ok")
    if beleg.zahlung_gemeldet_am and beleg.offen_cent > 0:
        return Zustand("Zahlung gemeldet", "warnung")
    if beleg.faellig_am and beleg.faellig_am < tag and beleg.offen_cent > 0:
        return Zustand("Überfällig", "fehler")
    if beleg.status == "teilbezahlt":
        return Zustand("Teilweise bezahlt", "warnung")
    return Zustand("Offen", "offen")


def kann_entscheiden(beleg: Beleg) -> bool:
    return (
        beleg.art == "angebot"
        and beleg.status == "offen"
        and beleg.entschieden is None
        and not (beleg.gueltig_bis and beleg.gueltig_bis < heute())
    )


def kann_zahlung_melden(beleg: Beleg) -> bool:
    return (
        beleg.art == "rechnung"
        and beleg.status in ("offen", "teilbezahlt")
        and beleg.offen_cent > 0
        and beleg.zahlung_gemeldet_am is None
    )


def _qr(firma: Firma, beleg: Beleg) -> str | None:
    """QR-Code für die Banking-App (EPC), als Bild in der Seite. Nur mit IBAN und offenem Betrag."""
    d = firma.daten or {}
    betrag = beleg.zu_zahlen_cent or beleg.offen_cent
    if not d.get("iban") or betrag <= 0 or betrag > 99999999999:
        return None
    try:
        code = helpers.make_epc_qr(
            name=(d.get("kontoinhaber") or d.get("name") or "")[:70],
            iban=d["iban"].replace(" ", ""),
            amount=betrag / 100,
            text=(beleg.verwendungszweck or beleg.nummer)[:140],
            bic=(d.get("bic") or "").replace(" ", "") or None,
        )
    except (ValueError, segno.DataOverflowError):
        return None
    puffer = io.BytesIO()
    code.save(puffer, kind="svg", xmldecl=False, svgns=True, omitsize=True, border=2)
    return "data:image/svg+xml;base64," + base64.b64encode(puffer.getvalue()).decode()


# ---------- Zugang: per Link oder per Konto ----------


@dataclass
class Zugang:
    """Wie jemand an einen Beleg kommt. Die Seiten sind dieselben, nur die Adressen nicht."""

    beleg: Beleg
    link: Link | None = None
    schluessel: str | None = None
    konto: Konto | None = None

    def url(self, ziel: str = "beleg", **mehr) -> str:
        if self.link is not None:
            return url_for(f"kunden.link_{ziel}", schluessel=self.schluessel, **mehr)
        return url_for(f"kunden.konto_{ziel}", beleg_id=self.beleg.id, **mehr)

    @property
    def kennung(self) -> dict:
        if self.link is not None:
            return {"link": self.link.kennung}
        return {"konto": self.konto.kundennummer}


def _finde_link(schluessel: str) -> Link:
    if not schluessel or len(schluessel) > 100:
        abort(404)
    link = db.session.execute(
        select(Link).where(Link.schluessel_hash == krypto.schluesselhash(schluessel))
    ).scalar_one_or_none()
    # Unbekannt und gesperrt sehen gleich aus
    if link is None or link.gesperrt:
        abort(404)
    return link


def _plz_soll(beleg: Beleg) -> str:
    """Die Postleitzahl, die der Kunde nennen muss: die auf dem Beleg, sonst die des Kunden."""
    return _plz(beleg.empfaenger_plz) or _plz(beleg.kunde.plz if beleg.kunde else None)


def _plz_passt(eingabe: str | None, soll: str) -> bool:
    """Vergleich in gleichbleibender Zeit. Steht die Postleitzahl mit Länderkennzeichen im
    Beleg („D-50667“), genügt die Zahl."""
    eingabe = _plz(eingabe).replace("-", "")
    soll = soll.replace("-", "")
    genau = krypto.gleich(eingabe, soll)
    ohne_land = soll.lstrip("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
    kurz = krypto.gleich(eingabe, ohne_land) if ohne_land.isdigit() and ohne_land else False
    return genau or kurz


def _plz_noetig(link: Link) -> bool:
    return bool(firma_daten().plz_abfrage is not False and _plz_soll(link.beleg))


def _frei(link: Link) -> bool:
    return not _plz_noetig(link) or link.kennung in session.get(SITZUNG_LINKS, [])


def _per_link(schluessel: str) -> Zugang:
    link = _finde_link(schluessel)
    if not _frei(link):
        abort(redirect(url_for("kunden.link_beleg", schluessel=schluessel)))
    return Zugang(beleg=link.beleg, link=link, schluessel=schluessel)


def aktuelles_konto() -> Konto | None:
    stand = session.get(SITZUNG_KONTO)
    if not isinstance(stand, dict):
        return None
    konto = db.session.get(Konto, stand.get("nr")) if isinstance(stand.get("nr"), int) else None
    grenze = current_app.config["SITZUNG_STUNDEN"] * 3600
    if (
        konto is None
        or stand.get("v") != konto.sitzung_version
        or not isinstance(stand.get("seit"), int | float)
        or time.time() - stand["seit"] > grenze
        or not firma_daten().konten_erlaubt
    ):
        session.pop(SITZUNG_KONTO, None)
        return None
    return konto


def _per_konto(beleg_id: int) -> Zugang:
    konto = aktuelles_konto()
    if konto is None:
        abort(redirect(url_for("kunden.anmelden")))
    beleg = db.session.get(Beleg, beleg_id) if 0 < beleg_id < MAX_ID else None
    # Fremde und unbekannte Belege sehen gleich aus
    if beleg is None or beleg.kundennummer != konto.kundennummer:
        abort(404)
    return Zugang(beleg=beleg, konto=konto)


def _melde_an(konto: Konto) -> None:
    links = session.get(SITZUNG_LINKS, [])
    session.clear()
    session[SITZUNG_LINKS] = links
    session[SITZUNG_KONTO] = {
        "nr": konto.kundennummer,
        "v": konto.sitzung_version,
        "seit": time.time(),
    }
    konto.zuletzt_am = jetzt()


# ---------- Postleitzahl ----------


def pruefe_plz(link: Link, eingabe: str) -> bool:
    """Vergleicht in gleichbleibender Zeit. Fünf Versuche je Link und Adresse in 15 Minuten,
    und nach insgesamt 20 falschen Eingaben ist der Link dauerhaft gesperrt: Die Postleitzahl
    hat nur wenige tausend mögliche Werte, mit wechselnden Adressen wäre sie sonst zu raten.

    Gezählt wird, bevor verglichen wird, in einem einzigen Schritt der Datenbank: Viele
    gleichzeitige Eingaben bekommen so nicht mehr Versuche als nacheinander."""
    je_link = krypto.kennzahl("plz-link", f"{link.kennung}:{adresse_normal(request.remote_addr)}")
    je_absender = absender("plz")
    if bremse.gesperrt(je_link, 5, 15) or bremse.gesperrt(je_absender, 20, 15):
        abort(429, "Zu viele Versuche. Bitte in 15 Minuten erneut versuchen.")
    gebucht = db.session.execute(
        update(Link)
        .where(
            Link.kennung == link.kennung,
            Link.gesperrt.is_(False),
            Link.fehlversuche < MAX_PLZ_FEHLER,
        )
        .values(fehlversuche=Link.fehlversuche + 1)
    ).rowcount
    db.session.commit()
    if not gebucht:
        abort(404)
    if _plz_passt(eingabe, _plz_soll(link.beleg)):
        # Richtig: Der eben gebuchte Versuch zählt nicht
        db.session.execute(
            update(Link)
            .where(Link.kennung == link.kennung, Link.fehlversuche > 0)
            .values(fehlversuche=Link.fehlversuche - 1)
        )
        db.session.commit()
        return True
    bremse.merke(je_link)
    bremse.merke(je_absender)
    # Gemeldet wird die Sperre genau einmal: von dem Aufruf, der sie setzt
    gesperrt = db.session.execute(
        update(Link)
        .where(
            Link.kennung == link.kennung,
            Link.gesperrt.is_(False),
            Link.fehlversuche >= MAX_PLZ_FEHLER,
        )
        .values(gesperrt=True)
    ).rowcount
    if gesperrt:
        melde("plz_gesperrt", link=link.kennung, beleg_id=link.beleg_id)
    db.session.commit()
    db.session.refresh(link)
    return False


# ---------- Seiten: Beleg ----------


def _dateien(beleg: Beleg) -> dict[str, str]:
    """Dateiart → Prüfsumme, ohne die Inhalte zu laden."""
    return dict(
        db.session.execute(select(Datei.art, Datei.sha256).where(Datei.beleg_id == beleg.id)).all()
    )


def _stand(beleg: Beleg, dateien: dict[str, str]) -> str:
    """Kennzeichen dessen, was der Kunde vor sich hat: Summe und genau das PDF, das er
    herunterladen kann. Steht im Formular, damit eine Annahme nur für diesen Stand gilt."""
    return krypto.kennzahl(
        "angebot-stand", f"{beleg.id}:{beleg.summe_cent}:{dateien.get('pdf', '')}"
    )


def _beleg_seite(z: Zugang, eingaben: dict | None = None, status: int = 200):
    firma = firma_daten()
    beleg = z.beleg
    dateien = _dateien(beleg)
    return (
        render_template(
            "beleg.html",
            firma=firma,
            b=beleg,
            z=z,
            zustand=zustand(beleg),
            kann_entscheiden=kann_entscheiden(beleg),
            kann_zahlung_melden=kann_zahlung_melden(beleg),
            hat_pdf="pdf" in dateien,
            hat_xml="xml" in dateien,
            mahnungen=[m for m in beleg.mahnungen if f"mahnung-{m.get('nr')}" in dateien],
            qr=_qr(firma, beleg) if beleg.art == "rechnung" and beleg.offen_cent > 0 else None,
            konto=aktuelles_konto(),
            konto_moeglich=_konto_moeglich(beleg),
            heute=heute(),
            stand=_stand(beleg, dateien),
            eingaben=eingaben or {},
        ),
        status,
    )


def _datei(z: Zugang, art: str) -> Response:
    datei = (
        db.session.execute(select(Datei).where(Datei.beleg_id == z.beleg.id, Datei.art == art))
        .scalars()
        .first()
    )
    inhalt = krypto.entschluessele(datei.inhalt) if datei else None
    if inhalt is None:
        abort(404)
    herunterladen = request.args.get("herunterladen") == "1" or datei.mime != "application/pdf"
    name = "".join(z_ for z_ in datei.name if z_.isalnum() or z_ in "-_.") or "beleg.pdf"
    return Response(
        inhalt,
        mimetype="application/pdf" if datei.mime == "application/pdf" else "text/plain",
        headers={
            "Content-Disposition": f"{'attachment' if herunterladen else 'inline'}; "
            f'filename="{name.encode("ascii", "ignore").decode() or "beleg"}"',
            "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
        },
    )


def _entscheiden(z: Zugang):
    beleg = z.beleg
    if not kann_entscheiden(beleg):
        flash("Dieses Angebot kann nicht mehr online angenommen werden.")
        return redirect(z.url())
    wahl = request.form.get("entscheidung")
    annehmen = wahl == "annehmen"
    name = " ".join(request.form.get("name", "").split())[:200]
    kommentar = request.form.get("kommentar", "").strip()[:2000]
    dateien = _dateien(beleg)
    unterschrift = None
    try:
        if wahl not in ("annehmen", "ablehnen"):
            raise ValueError("Bitte wählen Sie „Angebot annehmen“ oder „Ablehnen“.")
        # Die Annahme gilt nur für genau das Angebot, das der Kunde vor sich hatte
        if beleg.pdf_sha256 and dateien.get("pdf") != beleg.pdf_sha256:
            raise ValueError(
                "Das Angebot wird gerade aktualisiert. Bitte laden Sie die Seite in einer "
                "Minute neu."
            )
        if not krypto.gleich(request.form.get("stand", ""), _stand(beleg, dateien)):
            raise ValueError(
                "Das Angebot wurde inzwischen geändert. Bitte sehen Sie es sich noch einmal an."
            )
        if annehmen and request.form.get("verbindlich") != "ja":
            raise ValueError("Bitte bestätigen Sie, dass Sie das Angebot verbindlich annehmen.")
        if annehmen and not name:
            raise ValueError("Bitte geben Sie Ihren Namen an.")
        if annehmen and beleg.unterschrift_verlangt:
            unterschrift = lies_unterschrift(request.form.get("unterschrift", ""))
    except ValueError as fehler:
        # Die Seite direkt zeigen, damit Name und Nachricht nicht verloren gehen
        flash(str(fehler))
        return _beleg_seite(z, eingaben={"name": name, "kommentar": kommentar}, status=422)
    # Genau eine Entscheidung zählt, auch bei zwei gleichzeitigen Klicks
    geaendert = db.session.execute(
        update(Beleg)
        .where(Beleg.id == beleg.id, Beleg.entschieden.is_(None), Beleg.status == "offen")
        .values(entschieden="angenommen" if annehmen else "abgelehnt", entschieden_am=jetzt())
    ).rowcount
    if not geaendert:
        db.session.rollback()
        flash("Dieses Angebot wurde schon beantwortet.")
        return redirect(z.url())
    melde(
        "angebot_entschieden",
        beleg_id=beleg.id,
        entscheidung="angenommen" if annehmen else "abgelehnt",
        name=name,
        kommentar=kommentar,
        unterschrift=base64.b64encode(unterschrift).decode() if unterschrift else None,
        # Prüfsumme der Datei, die das Portal dem Kunden wirklich ausgeliefert hat
        pdf_sha256=dateien.get("pdf"),
        summe_cent=beleg.summe_cent,
        programm=(request.user_agent.string or "")[:200],
        **z.kennung,
    )
    db.session.commit()
    flash(
        "Vielen Dank! Das Angebot ist angenommen, wir melden uns."
        if annehmen
        else "Danke für Ihre Rückmeldung. Das Angebot ist abgelehnt."
    )
    return redirect(z.url())


def _zahlung_melden(z: Zugang):
    beleg = z.beleg
    if not kann_zahlung_melden(beleg):
        flash("Für diesen Beleg ist keine Zahlungsmeldung möglich.")
        return redirect(z.url())
    try:
        datum = date.fromisoformat(request.form.get("datum", "")[:10])
    except ValueError:
        datum = heute()
    if datum > heute() or datum < heute() - timedelta(days=120):
        flash("Bitte ein Datum aus den letzten Wochen angeben, nicht in der Zukunft.")
        return redirect(z.url() + "#bezahlt")
    geaendert = db.session.execute(
        update(Beleg)
        .where(Beleg.id == beleg.id, Beleg.zahlung_gemeldet_am.is_(None))
        .values(zahlung_gemeldet_am=jetzt(), zahlung_nicht_gefunden=False)
    ).rowcount
    if geaendert:
        melde(
            "zahlung_gemeldet",
            beleg_id=beleg.id,
            datum=datum.isoformat(),
            betrag_cent=beleg.zu_zahlen_cent or beleg.offen_cent,
            hinweis=request.form.get("hinweis", "").strip()[:300],
            **z.kennung,
        )
    db.session.commit()
    flash("Danke! Wir prüfen den Zahlungseingang und bestätigen ihn dann hier.")
    return redirect(z.url())


# ---------- Routen: per Link ----------


@bp.route("/b/<schluessel>", methods=["GET", "POST"])
def link_beleg(schluessel: str):
    link = _finde_link(schluessel)
    if not _frei(link):
        fehler = None
        if request.method == "POST":
            eingabe = request.form.get("plz", "")
            if not eingabe.strip():
                fehler = "Bitte die Postleitzahl eingeben."
            elif pruefe_plz(link, eingabe):
                session[SITZUNG_LINKS] = [*session.get(SITZUNG_LINKS, [])[-20:], link.kennung]
                if _konto_moeglich(link.beleg):
                    return redirect(url_for("kunden.link_konto", schluessel=schluessel))
                return redirect(url_for("kunden.link_beleg", schluessel=schluessel))
            elif link.gesperrt:
                abort(404)
            else:
                fehler = "Die Postleitzahl stimmt nicht."
        return (
            render_template("plz.html", firma=firma_daten(), b=link.beleg, fehler=fehler),
            401 if fehler else 200,
        )
    if request.method == "POST":
        return redirect(url_for("kunden.link_beleg", schluessel=schluessel))
    db.session.execute(
        update(Link).where(Link.kennung == link.kennung).values(abrufe=Link.abrufe + 1)
    )
    db.session.refresh(link)
    # Höchstens ein Ereignis je Link wartet auf steuy: Wer die Seite tausendmal lädt, füllt
    # damit nichts
    # Das wartende Ereignis wird ersetzt, nicht geändert: So bekommt es eine neue Nummer, und
    # steuy sieht es auch dann, wenn es das alte schon gelesen, aber nicht quittiert hatte.
    db.session.execute(
        delete(Ereignis).where(Ereignis.art == "abruf", Ereignis.link == link.kennung)
    )
    melde(
        "abruf",
        link=link.kennung,
        beleg_id=link.beleg_id,
        abrufe=link.abrufe,
        plz_geprueft=_plz_noetig(link),
    )
    db.session.commit()
    return _beleg_seite(Zugang(beleg=link.beleg, link=link, schluessel=schluessel))


@bp.get("/b/<schluessel>/datei/<art>")
def link_datei(schluessel: str, art: str):
    return _datei(_per_link(schluessel), art)


@bp.post("/b/<schluessel>/entscheiden")
def link_entscheiden(schluessel: str):
    return _entscheiden(_per_link(schluessel))


@bp.post("/b/<schluessel>/bezahlt")
def link_bezahlt(schluessel: str):
    return _zahlung_melden(_per_link(schluessel))


# ---------- Konto anlegen: nach dem Link, mit Code an die hinterlegte Adresse ----------


def _konto_moeglich(beleg: Beleg) -> bool:
    """Konten sind eingeschaltet, der Kunde hat eine Nummer und eine Adresse, und es gibt für
    diese Kundennummer noch kein Konto (das geht nur einmal)."""
    kunde = beleg.kunde
    return bool(
        firma_daten().konten_erlaubt
        and kunde is not None
        and kunde.konto_erlaubt
        and kunde.email
        and db.session.get(Konto, kunde.nummer) is None
        and aktuelles_konto() is None
    )


def _maskiert(email: str) -> str:
    """Zeigt nur den ersten Buchstaben und die Domain, nicht die Länge des Namens."""
    name, _, rest = email.partition("@")
    return f"{name[:1]}•••@{rest}"


@bp.route("/b/<schluessel>/konto", methods=["GET", "POST"])
def link_konto(schluessel: str):
    """Nach der Postleitzahl: Konto anlegen oder als Gast weiter."""
    z = _per_link(schluessel)
    if not _konto_moeglich(z.beleg):
        return redirect(z.url())
    kunde = z.beleg.kunde
    if request.method == "POST":
        if request.form.get("wahl") != "konto":
            return redirect(z.url())
        vorgang = _fordere_kontocode(kunde)
        if vorgang is None:
            flash("Gerade wurden zu viele Codes angefordert. Bitte später noch einmal.")
            return redirect(z.url())
        session[SITZUNG_OFFEN] = {
            "zweck": "konto",
            "vorgang": vorgang,
            "bis": time.time() + current_app.config["CODE_MINUTEN"] * 60,
            # Kein Link im Cookie: Nach dem Anlegen geht es in die Übersicht des Kontos
            "an": _maskiert(kunde.email),
        }
        return redirect(url_for("kunden.code"))
    return render_template(
        "konto_frage.html", firma=firma_daten(), z=z, an=_maskiert(kunde.email), kunde=kunde
    )


# ---------- Anmelden ohne Passwort ----------


def _geraete() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="portal-geraet")


def _geraet_name() -> str:
    return "__Host-portal-geraet" if current_app.config.get("NUR_HTTPS") else "portal-geraet"


def _bekannte_kunden() -> list[str]:
    try:
        wert = _geraete().loads(
            request.cookies.get(_geraet_name(), ""), max_age=GERAET_TAGE * 86400
        )
    except BadSignature:
        return []
    return [k for k in wert if isinstance(k, str)][:5] if isinstance(wert, list) else []


def _geraet_kennung(konto: Konto) -> str:
    return krypto.kennzahl("geraet", f"{konto.kundennummer}:{konto.geraete_wert}")


def _geraet_kennt(nummer: int) -> bool:
    """Dieser Browser war bei diesem Kunden schon einmal angemeldet. Er bekommt eigene
    Grenzen: Wer nur die E-Mail-Adresse kennt, kann den echten Kunden so nicht aussperren.
    Das gilt nur, solange das Konto dasselbe ist und dieselbe E-Mail-Adresse hat."""
    konto = db.session.get(Konto, nummer)
    return konto is not None and _geraet_kennung(konto) in _bekannte_kunden()


def _merke_geraet(antwort, konto: Konto):
    kennung = _geraet_kennung(konto)
    liste = [kennung, *[k for k in _bekannte_kunden() if k != kennung]][:5]
    antwort.set_cookie(
        _geraet_name(),
        _geraete().dumps(liste),
        max_age=GERAET_TAGE * 86400,
        secure=bool(current_app.config.get("NUR_HTTPS")),
        httponly=True,
        samesite="Lax",
        path="/",
    )
    return antwort


def _code_erlaubt(kunde: Kunde) -> bool:
    """Für einen Kunden höchstens ein Code je Minute, fünf je Stunde und zehn am Tag. Ein
    Browser, der bei diesem Kunden schon angemeldet war, hat eigene Grenzen. Prüft und zählt in
    einem Schritt."""
    bekannt = _geraet_kennt(kunde.nummer)
    je_kunde = krypto.kennzahl("code-geraet" if bekannt else "code-kunde", str(kunde.nummer))
    return bremse.buche(je_kunde, (1, 1), (MAX_CODES_STUNDE, 60), (MAX_CODES_TAG, 24 * 60))


def _fordere_kontocode(kunde: Kunde) -> str | None:
    """Der Kunde will ein Konto anlegen. Das Portal bittet steuy um einen Code und merkt sich
    nur den Vorgang: Den Code erzeugt, verschickt und prüft steuy selbst. Gibt die Kennung des
    Vorgangs zurück, oder None, wenn gerade zu viele Codes angefordert wurden."""
    if not _code_erlaubt(kunde):
        return None
    gueltig_bis = jetzt() + timedelta(minutes=current_app.config["CODE_MINUTEN"])
    db.session.execute(delete(Kontoantrag).where(Kontoantrag.gueltig_bis < jetzt()))
    vorgang = secrets.token_urlsafe(18)
    db.session.add(Kontoantrag(vorgang=vorgang, kundennummer=kunde.nummer, gueltig_bis=gueltig_bis))
    melde(
        "code_versenden",
        kundennummer=kunde.nummer,
        zweck="konto",
        gueltig_bis=gueltig_bis.isoformat(),
    )
    db.session.commit()
    return vorgang


def _sitzung(kennzeichen: str) -> str:
    return krypto.kennzahl("code-sitzung", kennzeichen)


def _sende_code(kunde: Kunde, kennzeichen: str) -> bool:
    """Neuen Code für die Anmeldung erzeugen und steuy bitten, ihn zu verschicken. Der Code
    gilt nur in dem Browser, der ihn angefordert hat (`kennzeichen` steht in dessen Sitzung).
    False, wenn gerade zu viele Codes angefordert wurden."""
    bekannt = _geraet_kennt(kunde.nummer)
    if not _code_erlaubt(kunde):
        return False
    code = krypto.neuer_code(CODE_STELLEN)
    gueltig_bis = jetzt() + timedelta(minutes=current_app.config["CODE_MINUTEN"])
    # Abgelaufene Codes räumen. Ein früherer, noch gültiger Code bleibt gültig: Fordert ein
    # Fremder einen neuen an, wird der des Kunden dadurch nicht wertlos.
    db.session.execute(delete(Code).where(Code.gueltig_bis < jetzt()))
    db.session.add(
        Code(
            zweck="anmelden",
            kundennummer=kunde.nummer,
            code_hash=krypto.kennzahl("code-anmelden", f"{kunde.nummer}:{code}"),
            sitzung=_sitzung(kennzeichen),
            gueltig_bis=gueltig_bis,
        )
    )
    # Den Code selbst kennt nur dieses Ereignis. steuy verschickt ihn mit festem Text an die
    # Adresse, die es zu dieser Kundennummer kennt, und meldet das Ereignis dann als erledigt
    # (damit ist der Code auch hier gelöscht).
    melde(
        "code_versenden",
        kundennummer=kunde.nummer,
        code=code,
        zweck="anmelden",
        gueltig_bis=gueltig_bis.isoformat(),
        geraet_bekannt=bekannt,
    )
    db.session.commit()
    return True


def _konto_zu(email: str) -> Kunde | None:
    """Der Kunde mit Konto zu dieser Adresse. steuy erlaubt ein Konto nur, wenn die Adresse
    bei genau einem Kunden steht; die Reihenfolge ist trotzdem festgelegt."""
    if not email:
        return None
    return (
        db.session.execute(
            select(Kunde)
            .join(Konto, Konto.kundennummer == Kunde.nummer)
            .where(Kunde.email == email, Kunde.konto_erlaubt.is_(True))
            .order_by(Kunde.nummer)
        )
        .scalars()
        .first()
    )


@bp.route("/anmelden", methods=["GET", "POST"])
def anmelden():
    firma = firma_daten()
    if not firma.konten_erlaubt:
        abort(404)
    if aktuelles_konto() is not None:
        return redirect(url_for("kunden.konto"))
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()[:254]
        je_absender = absender("anmelden")
        if bremse.gesperrt(je_absender, 10, 60):
            abort(429, "Zu viele Versuche. Bitte in einer Stunde erneut versuchen.")
        bremse.merke(je_absender)
        kennzeichen = secrets.token_urlsafe(18)
        kunde = _konto_zu(email)
        if kunde is not None:
            _sende_code(kunde, kennzeichen)
        else:
            # Unbekannte Adresse: ungefähr dieselbe Arbeit, damit die Antwortzeit nichts verrät
            krypto.kennzahl("code-anmelden", f"0:{krypto.neuer_code(CODE_STELLEN)}")
            bremse.buche(krypto.kennzahl("code-leer", email), (1, 1), (5, 60), (10, 24 * 60))
        db.session.commit()
        # Immer dieselbe Antwort, derselbe nächste Schritt und dasselbe Cookie: Ob es das
        # Konto gibt, verrät das Portal nicht. (Das Cookie ist signiert, aber lesbar. Deshalb
        # steht darin nur die eingegebene Adresse, nie eine Kundennummer.)
        session[SITZUNG_OFFEN] = {
            "zweck": "anmelden",
            "email": email,
            "anfrage": kennzeichen,
            "bis": time.time() + current_app.config["CODE_MINUTEN"] * 60,
            "weiter": url_for("kunden.konto"),
            "an": email,
        }
        flash(GLEICHE_ANTWORT)
        return redirect(url_for("kunden.code"))
    return render_template("anmelden.html", firma=firma)


def _pruefe_code(kunde: Kunde, eingabe: str, kennzeichen) -> bool:
    """Prüft einen Anmeldecode. Er gilt nur in dem Browser, der ihn angefordert hat, und jeder
    Code verträgt fünf Eingaben, gezählt in einem Schritt der Datenbank, bevor verglichen wird.
    Wer fremde Adressen durchprobiert, verbraucht so nur die Versuche seiner eigenen Codes und
    sperrt niemanden aus."""
    if len(eingabe) != CODE_STELLEN or not isinstance(kennzeichen, str) or not kennzeichen:
        return False
    meine = (
        (Code.kundennummer == kunde.nummer)
        & (Code.zweck == "anmelden")
        & (Code.sitzung == _sitzung(kennzeichen))
    )
    pruefsummen = (
        db.session.execute(
            update(Code)
            .where(meine, Code.gueltig_bis > jetzt(), Code.versuche < MAX_CODE_EINGABEN)
            .values(versuche=Code.versuche + 1)
            .returning(Code.code_hash)
            .execution_options(synchronize_session=False)
        )
        .scalars()
        .all()
    )
    db.session.commit()
    soll = krypto.kennzahl("code-anmelden", f"{kunde.nummer}:{eingabe}")
    if not any([krypto.gleich(p, soll) for p in pruefsummen]):
        return False
    db.session.execute(delete(Code).where(meine))
    db.session.commit()
    return True


@bp.route("/code", methods=["GET", "POST"])
def code():
    firma = firma_daten()
    offen = session.get(SITZUNG_OFFEN)
    if not isinstance(offen, dict) or offen.get("bis", 0) < time.time():
        session.pop(SITZUNG_OFFEN, None)
        flash("Der Code ist abgelaufen. Bitte fordern Sie einen neuen an.")
        return redirect(
            url_for("kunden.anmelden") if firma.konten_erlaubt else url_for("kunden.start")
        )
    if offen.get("zweck") == "konto":
        antrag = db.session.get(Kontoantrag, str(offen.get("vorgang")))
        if antrag is not None and antrag.status == "angelegt":
            # steuy hat inzwischen bestätigt (die Antwort kam spät): direkt ins Konto
            return redirect(url_for("kunden.code_pruefung"))
    fehler = None
    if request.method == "POST":
        eingabe = "".join(z for z in request.form.get("code", "") if z.isdigit())[:CODE_STELLEN]
        je_absender = absender("code")
        if bremse.gesperrt(je_absender, 20, 15):
            abort(429, "Zu viele Versuche. Bitte in 15 Minuten erneut versuchen.")
        zweck = offen.get("zweck")
        if zweck == "konto":
            # Die Eingabe geht zur Prüfung an steuy. Höchstens fünf je Vorgang, in einem
            # Schritt der Datenbank gezählt.
            weitergereicht = len(eingabe) == CODE_STELLEN and firma.konten_erlaubt
            if weitergereicht:
                weitergereicht = db.session.execute(
                    update(Kontoantrag)
                    .where(
                        Kontoantrag.vorgang == str(offen.get("vorgang")),
                        Kontoantrag.status.in_(("offen", "falsch")),
                        Kontoantrag.eingaben < 5,
                        Kontoantrag.gueltig_bis > jetzt(),
                    )
                    .values(
                        eingaben=Kontoantrag.eingaben + 1, status="pruefung", geprueft_seit=jetzt()
                    )
                    # allein die Datenbank entscheidet, nicht ein schon geladenes Objekt
                    .execution_options(synchronize_session=False)
                ).rowcount
                db.session.expire_all()
            if weitergereicht:
                antrag = db.session.get(Kontoantrag, offen["vorgang"])
                melde(
                    "konto_bestaetigen",
                    kundennummer=antrag.kundennummer,
                    code=eingabe,
                    vorgang=antrag.vorgang,
                )
                db.session.commit()
                return redirect(url_for("kunden.code_pruefung"))
            bremse.merke(je_absender)
            db.session.commit()
            fehler = "Der Code stimmt nicht oder ist abgelaufen."
        else:
            kunde = None
            if firma.konten_erlaubt and isinstance(offen.get("email"), str):
                kunde = _konto_zu(offen["email"])
            konto = db.session.get(Konto, kunde.nummer) if kunde is not None else None
            if konto is None or not _pruefe_code(kunde, eingabe, offen.get("anfrage")):
                bremse.merke(je_absender)
                db.session.commit()
                fehler = "Der Code stimmt nicht oder ist abgelaufen."
            else:
                _melde_an(konto)
                db.session.commit()
                return _merke_geraet(redirect(_ziel(offen)), konto)
    return (
        render_template("code.html", firma=firma, an=offen.get("an"), fehler=fehler),
        401 if fehler else 200,
    )


def _ziel(offen: dict) -> str:
    ziel = offen.get("weiter")
    if isinstance(ziel, str) and ziel.startswith("/") and not ziel.startswith("//"):
        return ziel
    return url_for("kunden.konto")


@bp.get("/code/pruefung")
def code_pruefung():
    """Zwischenseite, während steuy den Code für das neue Konto prüft. Das dauert in der Regel
    ein, zwei Sekunden; die Seite lädt sich so lange von selbst neu."""
    offen = session.get(SITZUNG_OFFEN)
    antrag = None
    if isinstance(offen, dict) and offen.get("zweck") == "konto":
        antrag = db.session.get(Kontoantrag, str(offen.get("vorgang")))
    if antrag is None:
        session.pop(SITZUNG_OFFEN, None)
        return redirect(url_for("kunden.start"))
    if antrag.status == "angelegt":
        konto = db.session.get(Konto, antrag.kundennummer)
        db.session.delete(antrag)
        session.pop(SITZUNG_OFFEN, None)
        if konto is None:
            db.session.commit()
            flash("Das Konto konnte gerade nicht angelegt werden. Bitte später noch einmal.")
            return redirect(_ziel(offen))
        _melde_an(konto)
        db.session.commit()
        flash("Ihr Kundenkonto ist angelegt. Sie sind angemeldet.")
        return _merke_geraet(redirect(_ziel(offen)), konto)
    if antrag.status == "falsch":
        flash("Der Code stimmt nicht oder ist abgelaufen.")
        return redirect(url_for("kunden.code"))
    if antrag.status == "pruefung" and jetzt() - mit_zone(antrag.geprueft_seit) > timedelta(
        seconds=90
    ):
        # steuy ist gerade nicht erreichbar: nicht ewig warten lassen
        antrag.status = "offen"
        db.session.commit()
        flash(
            "Die Prüfung dauert gerade länger. Bitte versuchen Sie es in ein paar Minuten noch "
            "einmal."
        )
        return redirect(url_for("kunden.code"))
    if antrag.status == "offen":
        return redirect(url_for("kunden.code"))
    antwort = current_app.make_response(render_template("pruefung.html", firma=firma_daten()))
    antwort.headers["Refresh"] = "2"
    return antwort


@bp.post("/abmelden")
def abmelden():
    konto = aktuelles_konto()
    if konto is not None:
        konto.sitzung_version += 1  # gilt für alle Geräte dieses Kontos
        db.session.commit()
    session.clear()
    flash("Sie sind abgemeldet.")
    return redirect(url_for("kunden.start"))


# ---------- Konto ----------


@bp.get("/")
def start():
    if aktuelles_konto() is not None:
        return redirect(url_for("kunden.konto"))
    return render_template("start.html", firma=firma_daten())


@bp.get("/konto")
def konto():
    k = aktuelles_konto()
    if k is None:
        return redirect(
            url_for("kunden.anmelden") if firma_daten().konten_erlaubt else url_for("kunden.start")
        )
    belege = list(
        db.session.execute(
            select(Beleg)
            .where(Beleg.kundennummer == k.kundennummer)
            .order_by(Beleg.datum.desc().nulls_last(), Beleg.id.desc())
        ).scalars()
    )
    zahlungen = sorted(
        (
            {**z, "beleg": b}
            for b in belege
            for z in b.zahlungen
            if isinstance(z.get("betrag_cent"), int)
        ),
        key=lambda z: str(z.get("datum") or ""),
        reverse=True,
    )
    return render_template(
        "konto.html",
        firma=firma_daten(),
        konto=k,
        rechnungen=[b for b in belege if b.art in ("rechnung", "korrektur")],
        angebote=[b for b in belege if b.art == "angebot"],
        andere=[b for b in belege if b.art == "lieferschein"],
        zahlungen=zahlungen,
        zustand=zustand,
        offen_cent=sum(
            b.offen_cent for b in belege if b.art == "rechnung" and b.status != "storniert"
        ),
    )


@bp.get("/konto/beleg/<int:beleg_id>")
def konto_beleg(beleg_id: int):
    return _beleg_seite(_per_konto(beleg_id))


@bp.get("/konto/beleg/<int:beleg_id>/datei/<art>")
def konto_datei(beleg_id: int, art: str):
    return _datei(_per_konto(beleg_id), art)


@bp.post("/konto/beleg/<int:beleg_id>/entscheiden")
def konto_entscheiden(beleg_id: int):
    return _entscheiden(_per_konto(beleg_id))


@bp.post("/konto/beleg/<int:beleg_id>/bezahlt")
def konto_bezahlt(beleg_id: int):
    return _zahlung_melden(_per_konto(beleg_id))


@bp.route("/konto/anfrage", methods=["GET", "POST"])
def konto_anfrage():
    k = aktuelles_konto()
    firma = firma_daten()
    if k is None:
        return redirect(url_for("kunden.anmelden"))
    if not firma.anfragen_erlaubt:
        abort(404)
    if request.method == "POST":
        betreff = " ".join(request.form.get("betreff", "").split())[:120]
        text = request.form.get("text", "").strip()[:3000]
        je_konto = krypto.kennzahl("anfrage", str(k.kundennummer))
        if not text:
            flash("Bitte beschreiben Sie kurz, was Sie brauchen.")
        elif not bremse.buche(je_konto, (5, 24 * 60)):
            flash("Heute sind schon mehrere Anfragen eingegangen. Bitte melden Sie sich direkt.")
        else:
            melde("anfrage", kundennummer=k.kundennummer, betreff=betreff, text=text)
            db.session.commit()
            flash("Danke für Ihre Anfrage. Wir melden uns mit einem Angebot.")
            return redirect(url_for("kunden.konto"))
    return render_template("anfrage.html", firma=firma, konto=k)


@bp.post("/konto/loeschen")
def konto_loeschen():
    k = aktuelles_konto()
    if k is None:
        return redirect(url_for("kunden.start"))
    if request.form.get("sicher") != "ja":
        flash("Bitte bestätigen Sie das Löschen mit dem Haken.")
        return redirect(url_for("kunden.konto") + "#konto")
    melde("konto_geloescht", kundennummer=k.kundennummer)
    db.session.execute(Code.__table__.delete().where(Code.kundennummer == k.kundennummer))
    db.session.execute(delete(Kontoantrag).where(Kontoantrag.kundennummer == k.kundennummer))
    db.session.delete(k)
    db.session.commit()
    session.clear()
    flash(
        "Ihr Kundenkonto ist gelöscht. Ihre Belege erreichen Sie weiter über die Links in "
        "unseren E-Mails."
    )
    return redirect(url_for("kunden.start"))


# ---------- Rechtliches und Logo ----------


@bp.get("/impressum")
def impressum():
    return render_template("text.html", firma=firma_daten(), titel="Impressum", feld="impressum")


@bp.get("/datenschutz")
def datenschutz():
    return render_template(
        "text.html", firma=firma_daten(), titel="Datenschutz", feld="datenschutz"
    )


@bp.get("/logo")
def logo():
    firma = firma_daten()
    if not firma.logo:
        abort(404)
    return Response(
        firma.logo, mimetype=firma.logo_mime, headers={"Cache-Control": "public, max-age=3600"}
    )


@bp.get("/marke.css")
def marke_css():
    """Die Farben der Firma. Eigene Datei statt „style“ in der Seite: Das verbietet die CSP."""
    return Response(
        marke.aus_logo(firma_daten().logo).css(),
        mimetype="text/css",
        headers={"Cache-Control": "public, max-age=3600"},
    )


# ---------- Darstellung ----------


def _euro(cent) -> str:
    if not isinstance(cent, int):
        return ""
    vorzeichen = "−" if cent < 0 else ""
    euro, rest = divmod(abs(cent), 100)
    return f"{vorzeichen}{euro:,}".replace(",", ".") + f",{rest:02d} €"


def _datum(wert) -> str:
    if isinstance(wert, str):
        try:
            wert = date.fromisoformat(wert[:10])
        except ValueError:
            return ""
    return wert.strftime("%d.%m.%Y") if isinstance(wert, date) else ""


def registriere(app: Flask) -> None:
    app.jinja_env.filters["euro"] = _euro
    app.jinja_env.filters["datum"] = _datum
    app.jinja_env.globals["aktuelles_konto"] = aktuelles_konto
    app.jinja_env.globals["belegarten"] = BELEGARTEN
    app.jinja_env.globals["marke_von"] = lambda firma: marke.aus_logo(firma.logo)
