"""Was Kunden sehen und tun: Beleg per Link, Angebot annehmen und unterschreiben, Zahlung
melden, Konto ohne Passwort. Jede Aktion wird zum Ereignis, das steuy abholt."""

import base64
import io
import ipaddress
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
from PIL import Image
from segno import helpers
from sqlalchemy import select, update

from portal import bremse, krypto
from portal.abgleich import melde
from portal.modelle import Beleg, Code, Datei, Firma, Konto, Kunde, Link, db, jetzt, mit_zone

bp = Blueprint("kunden", __name__)

MAX_PLZ_FEHLER = 20  # danach ist ein Link dauerhaft gesperrt
MAX_UNTERSCHRIFT = 200 * 1024
SITZUNG_LINKS = "links"  # Kennungen der Links, deren Postleitzahl bestätigt ist
SITZUNG_KONTO = "konto"
SITZUNG_OFFEN = "offen"  # laufende Code-Eingabe
GLEICHE_ANTWORT = "Wenn es zu dieser Adresse ein Kundenkonto gibt, ist ein Code unterwegs."


# ---------- Hilfen ----------


def firma_daten() -> Firma:
    return db.session.get(Firma, 1) or Firma(id=1, daten={})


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


def zustand(beleg: Beleg, heute: date | None = None) -> Zustand:
    heute = heute or date.today()
    if beleg.art == "angebot":
        if beleg.status == "angenommen" or beleg.entschieden == "angenommen":
            return Zustand("Angenommen", "ok")
        if beleg.status == "abgelehnt" or beleg.entschieden == "abgelehnt":
            return Zustand("Abgelehnt", "neutral")
        if beleg.gueltig_bis and beleg.gueltig_bis < heute:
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
    if beleg.faellig_am and beleg.faellig_am < heute and beleg.offen_cent > 0:
        return Zustand("Überfällig", "fehler")
    if beleg.status == "teilbezahlt":
        return Zustand("Teilweise bezahlt", "warnung")
    return Zustand("Offen", "offen")


def kann_entscheiden(beleg: Beleg) -> bool:
    return (
        beleg.art == "angebot"
        and beleg.status == "offen"
        and beleg.entschieden is None
        and not (beleg.gueltig_bis and beleg.gueltig_bis < date.today())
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


def _plz_noetig(link: Link) -> bool:
    return bool(firma_daten().plz_abfrage and _plz(link.beleg.empfaenger_plz))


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
    beleg = db.session.get(Beleg, beleg_id)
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
    hat nur wenige tausend mögliche Werte, mit wechselnden Adressen wäre sie sonst zu raten."""
    je_link = krypto.kennzahl("plz-link", f"{link.kennung}:{adresse_normal(request.remote_addr)}")
    je_absender = absender("plz")
    if bremse.gesperrt(je_link, 5, 15) or bremse.gesperrt(je_absender, 20, 15):
        abort(429, "Zu viele Versuche. Bitte in 15 Minuten erneut versuchen.")
    richtig = krypto.gleich(_plz(eingabe), _plz(link.beleg.empfaenger_plz))
    if not richtig:
        bremse.merke(je_link)
        bremse.merke(je_absender)
        db.session.execute(
            update(Link)
            .where(Link.kennung == link.kennung)
            .values(fehlversuche=Link.fehlversuche + 1)
        )
        db.session.flush()
        db.session.refresh(link)
        if link.fehlversuche >= MAX_PLZ_FEHLER:
            link.gesperrt = True
            melde("plz_gesperrt", link=link.kennung, beleg_id=link.beleg_id)
    db.session.commit()
    return richtig


# ---------- Seiten: Beleg ----------


def _beleg_seite(z: Zugang):
    firma = firma_daten()
    beleg = z.beleg
    arten = {d.art for d in beleg.dateien}
    return render_template(
        "beleg.html",
        firma=firma,
        b=beleg,
        z=z,
        zustand=zustand(beleg),
        kann_entscheiden=kann_entscheiden(beleg),
        kann_zahlung_melden=kann_zahlung_melden(beleg),
        hat_pdf="pdf" in arten,
        hat_xml="xml" in arten,
        mahnungen=[m for m in beleg.mahnungen if f"mahnung-{m.get('nr')}" in arten],
        qr=_qr(firma, beleg) if beleg.art == "rechnung" and beleg.offen_cent > 0 else None,
        konto=aktuelles_konto(),
        konto_moeglich=_konto_moeglich(beleg),
        heute=date.today(),
    )


def _datei(z: Zugang, art: str) -> Response:
    datei = db.session.execute(
        select(Datei).where(Datei.beleg_id == z.beleg.id, Datei.art == art)
    ).scalar_one_or_none()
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
            "Content-Security-Policy": "default-src 'none'; frame-ancestors 'self'",
            "X-Frame-Options": "SAMEORIGIN",
        },
    )


def _lies_unterschrift(roh: str) -> bytes:
    """Die Unterschrift kommt als PNG aus dem Zeichenfeld. Sie wird neu eingelesen und neu
    gespeichert: Was kein schlichtes Bild ist, kommt nicht bis zu steuy."""
    vorsatz = "data:image/png;base64,"
    if not roh.startswith(vorsatz) or len(roh) > MAX_UNTERSCHRIFT * 2:
        raise ValueError("Bitte unterschreiben Sie im Feld.")
    try:
        daten = base64.b64decode(roh[len(vorsatz) :], validate=True)
        with Image.open(io.BytesIO(daten)) as bild:
            if bild.format != "PNG" or bild.width > 2000 or bild.height > 1000:
                raise ValueError
            bild = bild.convert("RGBA")
    except Exception as fehler:  # noqa: BLE001 - jede Art von kaputtem Bild
        raise ValueError("Die Unterschrift ließ sich nicht lesen. Bitte noch einmal.") from fehler
    # Auf Weiß legen und prüfen, dass überhaupt etwas gezeichnet wurde
    flaeche = Image.new("RGBA", bild.size, "white")
    flaeche.alpha_composite(bild)
    grau = flaeche.convert("L")
    dunkel = sum(grau.histogram()[:128])
    if dunkel < 150:
        raise ValueError("Bitte unterschreiben Sie im Feld.")
    puffer = io.BytesIO()
    grau.save(puffer, format="PNG", optimize=True)
    if puffer.tell() > MAX_UNTERSCHRIFT:
        raise ValueError("Die Unterschrift ist zu groß. Bitte noch einmal.")
    return puffer.getvalue()


def _entscheiden(z: Zugang):
    beleg = z.beleg
    if not kann_entscheiden(beleg):
        flash("Dieses Angebot kann nicht mehr online angenommen werden.")
        return redirect(z.url())
    annehmen = request.form.get("entscheidung") == "annehmen"
    name = " ".join(request.form.get("name", "").split())[:200]
    kommentar = request.form.get("kommentar", "").strip()[:2000]
    unterschrift = None
    try:
        if annehmen and request.form.get("verbindlich") != "ja":
            raise ValueError("Bitte bestätigen Sie, dass Sie das Angebot verbindlich annehmen.")
        if annehmen and not name:
            raise ValueError("Bitte geben Sie Ihren Namen an.")
        if annehmen and beleg.unterschrift_verlangt:
            unterschrift = _lies_unterschrift(request.form.get("unterschrift", ""))
    except ValueError as fehler:
        flash(str(fehler))
        return redirect(z.url() + "#entscheidung")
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
        pdf_sha256=beleg.pdf_sha256,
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
        datum = date.today()
    if datum > date.today() or datum < date.today() - timedelta(days=120):
        flash("Bitte ein Datum aus den letzten Wochen angeben, nicht in der Zukunft.")
        return redirect(z.url() + "#bezahlt")
    geaendert = db.session.execute(
        update(Beleg)
        .where(Beleg.id == beleg.id, Beleg.zahlung_gemeldet_am.is_(None))
        .values(zahlung_gemeldet_am=jetzt())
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
    link.abrufe += 1
    if link.abrufe == 1 or link.abrufe % 10 == 0:
        melde("abruf", link=link.kennung, beleg_id=link.beleg_id, abrufe=link.abrufe)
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
    name, _, rest = email.partition("@")
    return f"{name[:1]}{'•' * max(len(name) - 1, 2)}@{rest}"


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
        if not _sende_code("konto", kunde):
            flash("Gerade wurden zu viele Codes angefordert. Bitte später noch einmal.")
            return redirect(z.url())
        session[SITZUNG_OFFEN] = {
            "zweck": "konto",
            "nr": kunde.nummer,
            "bis": time.time() + current_app.config["CODE_MINUTEN"] * 60,
            "weiter": z.url(),
            "an": _maskiert(kunde.email),
        }
        return redirect(url_for("kunden.code"))
    return render_template(
        "konto_frage.html", firma=firma_daten(), z=z, an=_maskiert(kunde.email), kunde=kunde
    )


# ---------- Anmelden ohne Passwort ----------


def _sende_code(zweck: str, kunde: Kunde) -> bool:
    """Neuen Code erzeugen und steuy bitten, ihn zu verschicken. Höchstens einer je Minute und
    fünf je Stunde für einen Kunden, sonst False."""
    je_kunde = krypto.kennzahl("code-kunde", str(kunde.nummer))
    if bremse.gesperrt(je_kunde, 1, 1) or bremse.gesperrt(je_kunde, 5, 60):
        return False
    code = krypto.neuer_code()
    db.session.execute(
        Code.__table__.delete().where(Code.kundennummer == kunde.nummer, Code.zweck == zweck)
    )
    db.session.add(
        Code(
            zweck=zweck,
            kundennummer=kunde.nummer,
            code_hash=krypto.kennzahl(f"code-{zweck}", f"{kunde.nummer}:{code}"),
            gueltig_bis=jetzt() + timedelta(minutes=current_app.config["CODE_MINUTEN"]),
        )
    )
    bremse.merke(je_kunde)
    # Den Code selbst kennt nur dieses Ereignis. steuy verschickt ihn mit festem Text an die
    # Adresse, die es zu dieser Kundennummer kennt, und meldet das Ereignis dann als erledigt
    # (damit ist der Code auch hier gelöscht).
    melde("code_versenden", kundennummer=kunde.nummer, code=code, zweck=zweck)
    db.session.commit()
    return True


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
        kunde = None
        if email:
            kunde = (
                db.session.execute(
                    select(Kunde)
                    .join(Konto, Konto.kundennummer == Kunde.nummer)
                    .where(Kunde.email == email)
                )
                .scalars()
                .first()
            )
        if kunde is not None:
            _sende_code("anmelden", kunde)
        db.session.commit()
        # Immer dieselbe Antwort und derselbe nächste Schritt: Ob es das Konto gibt, verrät
        # das Portal nicht.
        session[SITZUNG_OFFEN] = {
            "zweck": "anmelden",
            "nr": kunde.nummer if kunde else None,
            "bis": time.time() + current_app.config["CODE_MINUTEN"] * 60,
            "weiter": url_for("kunden.konto"),
            "an": email,
        }
        flash(GLEICHE_ANTWORT)
        return redirect(url_for("kunden.code"))
    return render_template("anmelden.html", firma=firma)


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
    fehler = None
    if request.method == "POST":
        eingabe = "".join(z for z in request.form.get("code", "") if z.isdigit())[:6]
        je_absender = absender("code")
        if bremse.gesperrt(je_absender, 20, 15):
            abort(429, "Zu viele Versuche. Bitte in 15 Minuten erneut versuchen.")
        nummer, zweck = offen.get("nr"), offen.get("zweck")
        eintrag = None
        if isinstance(nummer, int):
            eintrag = db.session.execute(
                select(Code).where(Code.kundennummer == nummer, Code.zweck == zweck)
            ).scalar_one_or_none()
        gueltig = (
            eintrag is not None
            and mit_zone(eintrag.gueltig_bis) > jetzt()
            and eintrag.versuche < 5
            and len(eingabe) == 6
            and krypto.gleich(
                eintrag.code_hash, krypto.kennzahl(f"code-{zweck}", f"{nummer}:{eingabe}")
            )
        )
        if not gueltig:
            bremse.merke(je_absender)
            if eintrag is not None:
                eintrag.versuche += 1
                if eintrag.versuche >= 5:
                    db.session.delete(eintrag)  # fünf falsche Versuche: Der Code ist verbraucht
            db.session.commit()
            fehler = "Der Code stimmt nicht oder ist abgelaufen."
        else:
            db.session.delete(eintrag)
            konto = db.session.get(Konto, nummer)
            if zweck == "konto":
                kunde = db.session.get(Kunde, nummer)
                if konto is not None or kunde is None or not kunde.konto_erlaubt:
                    db.session.commit()
                    session.pop(SITZUNG_OFFEN, None)
                    flash(
                        "Für diese Kundennummer gibt es schon ein Konto. Bitte melden Sie sich an."
                    )
                    return redirect(url_for("kunden.anmelden"))
                konto = Konto(kundennummer=nummer)
                db.session.add(konto)
                db.session.flush()
                melde("konto_angelegt", kundennummer=nummer)
                flash("Ihr Kundenkonto ist angelegt. Sie sind angemeldet.")
            if konto is None:
                db.session.commit()
                fehler = "Der Code stimmt nicht oder ist abgelaufen."
            else:
                ziel = offen.get("weiter") or url_for("kunden.konto")
                _melde_an(konto)
                db.session.commit()
                return redirect(
                    ziel
                    if isinstance(ziel, str) and ziel.startswith("/") and not ziel.startswith("//")
                    else url_for("kunden.konto")
                )
    return (
        render_template("code.html", firma=firma, an=offen.get("an"), fehler=fehler),
        401 if fehler else 200,
    )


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
        elif bremse.gesperrt(je_konto, 5, 24 * 60):
            flash("Heute sind schon mehrere Anfragen eingegangen. Bitte melden Sie sich direkt.")
        else:
            bremse.merke(je_konto)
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
    return wert.strftime("%d.%m.%Y") if wert else ""


def registriere(app: Flask) -> None:
    app.jinja_env.filters["euro"] = _euro
    app.jinja_env.filters["datum"] = _datum
    app.jinja_env.globals["aktuelles_konto"] = aktuelles_konto
