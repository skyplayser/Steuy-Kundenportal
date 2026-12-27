"""Gemeinsames für die Tests: eine frische Datenbank je Test und signierte Aufrufe wie von steuy.
Alle Namen und Werte sind erfunden."""

import io
import json
import secrets
import time
from datetime import date, timedelta

import pytest
from PIL import Image

from portal import create_app, krypto
from portal.config import TestConfig
from portal.modelle import db

SCHLUESSEL = "kundenlink-nur-fuer-tests-0123456789"
FIRMA = {
    "name": "Musterwerkstatt",
    "inhaber": "Erika Mustermann",
    "strasse": "Hauptstraße 1",
    "plz": "12345",
    "ort": "Musterstadt",
    "email": "kontakt@musterwerkstatt.example",
    "telefon": "0123 456789",
    "iban": "DE02120300000000202051",
    "bic": "BYLADEM1001",
    "kontoinhaber": "Erika Mustermann",
    "impressum": "Musterwerkstatt, Hauptstraße 1, 12345 Musterstadt",
    "datenschutz": "Wir speichern nur, was für Ihre Belege nötig ist.",
    "konten_erlaubt": True,
    "anfragen_erlaubt": True,
    "plz_abfrage": True,
}
KUNDE = {
    "name": "Max Beispiel",
    "email": "max@kunde.example",
    "plz": "50667",
    "konto_erlaubt": True,
}
PDF = b"%PDF-1.4\n% erfundener Beleg\n%%EOF\n"


@pytest.fixture
def app():
    app = create_app(TestConfig)
    app.config["WARTE_SCHRITT"] = 0.01
    with app.app_context():
        db.drop_all()
        db.create_all()
    yield app
    with app.app_context():
        db.session.remove()
        db.drop_all()


@pytest.fixture
def client(app):
    return app.test_client()


class Steuy:
    """Ruft die Schnittstelle so auf, wie steuy es tut: mit Zeit, Einmalwert und Signatur."""

    def __init__(self, app, schluessel=None):
        self.client = app.test_client()
        self.schluessel = schluessel or app.config["KOPPLUNG_SCHLUESSEL"]

    def kopf(self, methode, pfad, inhalt=b"", zeit=None, einmal=None, typ="", name=""):
        zeit = str(int(time.time()) if zeit is None else zeit)
        einmal = einmal or secrets.token_urlsafe(18)
        weg, _, abfrage = pfad.partition("?")
        pruefsumme = krypto.sha256(inhalt)
        return {
            "X-Steuy-Zeit": zeit,
            "X-Steuy-Einmal": einmal,
            "X-Steuy-Inhalt": pruefsumme,
            "X-Steuy-Signatur": krypto.signatur(
                self.schluessel, methode, weg, abfrage, zeit, einmal, pruefsumme, typ, name
            ),
        }

    def ruf(self, methode, pfad, daten=None, roh=None, typ=None, kopf=None, **mehr):
        if roh is not None:
            inhalt = roh
        elif daten is not None:
            inhalt, typ = json.dumps(daten).encode(), "application/json"
        else:
            inhalt = b""
        name = (kopf or {}).get("X-Steuy-Name", "")
        kopfzeilen = {
            **self.kopf(methode, pfad, inhalt, typ=typ or "", name=name, **mehr),
            **(kopf or {}),
        }
        return self.client.open(
            pfad, method=methode, data=inhalt, content_type=typ, headers=kopfzeilen
        )

    def ereignisse(self, nach=0, warten=0):
        antwort = self.ruf("GET", f"/sync/v1/ereignisse?nach={nach}&warten={warten}")
        assert antwort.status_code == 200, antwort.get_data(as_text=True)
        return antwort.get_json()["ereignisse"]


@pytest.fixture
def steuy(app):
    return Steuy(app)


def beleg_daten(**mehr):
    daten = {
        "art": "rechnung",
        "nummer": "RE-2026-0042",
        "titel": "Rechnung",
        "kundennummer": 10001,
        "datum": date.today().isoformat(),
        "faellig_am": (date.today() + timedelta(days=14)).isoformat(),
        "summe_cent": 11900,
        "offen_cent": 11900,
        "zu_zahlen_cent": 11900,
        "status": "offen",
        "empfaenger_name": "Max Beispiel",
        "empfaenger_plz": "50667",
        "verwendungszweck": "RE-2026-0042",
        "hinweis": "Gemäß § 19 UStG wird keine Umsatzsteuer berechnet.",
        "positionen": [
            {
                "typ": "artikel",
                "bezeichnung": "Beratung",
                "beschreibung": "vor Ort",
                "menge": "2",
                "einheit": "Std.",
                "einzelpreis_cent": 5950,
                "betrag_cent": 11900,
            }
        ],
        "zahlungen": [],
        "mahnungen": [],
        "pdf_sha256": krypto.sha256(PDF),
    }
    daten.update(mehr)
    return daten


@pytest.fixture
def firma(steuy):
    assert steuy.ruf("PUT", "/sync/v1/firma", FIRMA).status_code == 200


@pytest.fixture
def kunde(steuy, firma):
    assert steuy.ruf("PUT", "/sync/v1/kunden/10001", KUNDE).status_code == 200


def lege_beleg(steuy, beleg_id=1, schluessel=SCHLUESSEL, kennung=None, **mehr):
    assert steuy.ruf("PUT", f"/sync/v1/belege/{beleg_id}", beleg_daten(**mehr)).status_code == 200
    antwort = steuy.ruf(
        "PUT",
        f"/sync/v1/belege/{beleg_id}/dateien/pdf",
        roh=PDF,
        typ="application/pdf",
        kopf={"X-Steuy-Name": "Rechnung-RE-2026-0042.pdf"},
    )
    assert antwort.status_code == 200
    if schluessel:
        antwort = steuy.ruf(
            "PUT",
            f"/sync/v1/links/{kennung or beleg_id}",
            {"schluessel_hash": krypto.schluesselhash(schluessel), "beleg_id": beleg_id},
        )
        assert antwort.status_code == 200
    return beleg_id


@pytest.fixture
def rechnung(steuy, kunde):
    return lege_beleg(steuy)


@pytest.fixture
def angebot(steuy, kunde):
    return lege_beleg(
        steuy,
        beleg_id=2,
        schluessel="angebot-" + SCHLUESSEL,
        art="angebot",
        nummer="AN-2026-0007",
        titel="Angebot",
        faellig_am=None,
        gueltig_bis=(date.today() + timedelta(days=30)).isoformat(),
        offen_cent=0,
        zu_zahlen_cent=0,
        unterschrift_verlangt=True,
    )


def freischalten(client, schluessel=SCHLUESSEL, plz="50667", **mehr):
    return client.post(f"/b/{schluessel}", data={"plz": plz}, **mehr)


def unterschrift(leer=False) -> str:
    """Ein PNG wie aus dem Zeichenfeld: durchsichtig, mit ein paar Strichen."""
    import base64

    from PIL import ImageDraw

    bild = Image.new("RGBA", (900, 300), (0, 0, 0, 0))
    if not leer:
        stift = ImageDraw.Draw(bild)
        stift.line([(60, 200), (200, 80), (320, 220), (480, 90), (700, 210)], fill="black", width=4)
    puffer = io.BytesIO()
    bild.save(puffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(puffer.getvalue()).decode()
