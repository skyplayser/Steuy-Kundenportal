"""Die Schnittstelle für steuy: nur mit gültiger Signatur, nichts gilt zweimal."""

import json
import time

import pytest

from portal import krypto
from portal.modelle import Beleg, Datei, Ereignis, Kunde, Link, db
from tests.conftest import FIRMA, KUNDE, PDF, SCHLUESSEL, Steuy, beleg_daten, lege_beleg


def test_ohne_signatur_geht_nichts(client, app):
    for methode, pfad in [
        ("PUT", "/sync/v1/firma"),
        ("PUT", "/sync/v1/kunden/1"),
        ("PUT", "/sync/v1/belege/1"),
        ("GET", "/sync/v1/ereignisse"),
        ("POST", "/sync/v1/ereignisse/erledigt"),
        ("GET", "/sync/v1/zustand"),
        ("DELETE", "/sync/v1/belege/1"),
    ]:
        antwort = client.open(pfad, method=methode, json={})
        assert antwort.status_code == 401, pfad
        assert "fehler" in antwort.get_json()


def test_falscher_schluessel_alte_zeit_und_wiederholung(app, steuy):
    fremd = Steuy(app, schluessel="ein-ganz-anderer-schluessel-0123456789abc")
    assert fremd.ruf("PUT", "/sync/v1/firma", FIRMA).status_code == 401
    # Zu alt oder aus der Zukunft
    for versatz in (-400, 400):
        alt = steuy.ruf("PUT", "/sync/v1/firma", FIRMA, zeit=int(time.time()) + versatz)
        assert alt.status_code == 401
    # Derselbe Aufruf ein zweites Mal (mitgeschnitten): abgelehnt
    einmal = "einmalwert-fuer-diesen-test-01"
    assert steuy.ruf("PUT", "/sync/v1/firma", FIRMA, einmal=einmal).status_code == 200
    assert steuy.ruf("PUT", "/sync/v1/firma", FIRMA, einmal=einmal).status_code == 409


def test_signatur_gilt_nur_fuer_genau_diesen_aufruf(app, steuy):
    """Anderer Pfad, andere Methode oder anderer Inhalt: Die Signatur passt nicht mehr."""
    import json

    inhalt = json.dumps(KUNDE).encode()
    kopf = steuy.kopf("PUT", "/sync/v1/kunden/10001", inhalt)
    client = app.test_client()
    anders = client.put(
        "/sync/v1/kunden/10002", data=inhalt, content_type="application/json", headers=kopf
    )
    assert anders.status_code == 401
    kopf = steuy.kopf("PUT", "/sync/v1/kunden/10001", inhalt)
    veraendert = client.put(
        "/sync/v1/kunden/10001",
        data=inhalt.replace(b"Max", b"Eva"),
        content_type="application/json",
        headers=kopf,
    )
    assert veraendert.status_code == 401
    with app.app_context():
        assert db.session.get(Kunde, 10001) is None and db.session.get(Kunde, 10002) is None


def test_falsche_signaturen_sperren_steuy_nicht_aus_und_schreiben_nichts(app, steuy):
    """Eine Sperre träfe steuy selbst, sobald jemand unter derselben Adresse Unsinn schickt.
    Wer nicht signieren kann, bekommt 401, ohne dass das Portal etwas speichert."""
    from portal.modelle import Einmalwert, Versuch

    fremd = Steuy(app, schluessel="ein-ganz-anderer-schluessel-0123456789abc")
    assert {fremd.ruf("GET", "/sync/v1/zustand").status_code for _ in range(60)} == {401}
    with app.app_context():
        assert db.session.query(Versuch).count() == 0
        assert db.session.query(Einmalwert).count() == 0
    assert steuy.ruf("GET", "/sync/v1/zustand").status_code == 200


def test_inhalt_wird_erst_nach_gueltiger_signatur_gelesen(app, monkeypatch):
    from portal import Anfrage

    gelesen = []
    echt = Anfrage.get_data

    def get_data(self, *args, **kwargs):
        gelesen.append(self.path)
        return echt(self, *args, **kwargs)

    monkeypatch.setattr(Anfrage, "get_data", get_data)
    fremd = Steuy(app, schluessel="ein-ganz-anderer-schluessel-0123456789abc")
    antwort = fremd.ruf(
        "PUT", "/sync/v1/belege/1/dateien/pdf", roh=b"x" * 500_000, typ="application/pdf"
    )
    assert antwort.status_code == 401 and gelesen == []


def test_inhalt_muss_zur_signierten_pruefsumme_passen(app, steuy, kunde):
    """Kopfzeilen mitgeschnitten, Inhalt ausgetauscht: abgelehnt."""
    inhalt = json.dumps(beleg_daten()).encode()
    kopf = steuy.kopf("PUT", "/sync/v1/belege/1", inhalt, typ="application/json")
    anders = json.dumps(beleg_daten(summe_cent=1)).encode()
    antwort = steuy.client.put(
        "/sync/v1/belege/1", data=anders, content_type="application/json", headers=kopf
    )
    assert antwort.status_code == 400
    with app.app_context():
        assert db.session.get(Beleg, 1) is None


@pytest.mark.parametrize(
    "kopf",
    [
        {"X-Steuy-Zeit": "²"},
        {"X-Steuy-Zeit": "9" * 5000},
        {"X-Steuy-Einmal": "kurz"},
        {"X-Steuy-Inhalt": "zz"},
        {"X-Steuy-Signatur": "0" * 63},
    ],
)
def test_kaputte_kopfzeilen_geben_401_nie_500(app, steuy, kopf):
    gut = steuy.kopf("GET", "/sync/v1/zustand")
    antwort = steuy.client.get("/sync/v1/zustand", headers={**gut, **kopf})
    assert antwort.status_code in (400, 401)


def test_typ_und_dateiname_sind_mitsigniert(app, steuy, kunde):
    steuy.ruf("PUT", "/sync/v1/belege/1", beleg_daten())
    pfad = "/sync/v1/belege/1/dateien/pdf"
    kopf = steuy.kopf("PUT", pfad, PDF, typ="application/pdf", name="rechnung.pdf")
    anderer_name = steuy.client.put(
        pfad, data=PDF, content_type="application/pdf", headers={**kopf, "X-Steuy-Name": "x.pdf"}
    )
    anderer_typ = steuy.client.put(
        pfad,
        data=PDF,
        content_type="application/xml",
        headers={**kopf, "X-Steuy-Name": "rechnung.pdf"},
    )
    assert (anderer_name.status_code, anderer_typ.status_code) == (401, 401)


@pytest.mark.parametrize(
    "pfad",
    [
        "/sync/v1/belege/99999999999999999999999999",
        "/sync/v1/kunden/99999999999999999999999999",
        "/sync/v1/ereignisse?nach=99999999999999999999999999",
    ],
)
def test_riesige_nummern_geben_keinen_serverfehler(steuy, pfad):
    methode = "GET" if "ereignisse" in pfad else "DELETE"
    assert steuy.ruf(methode, pfad).status_code in (200, 404)


@pytest.mark.parametrize("bis", [True, "3", 10**30, -1, None])
def test_erledigt_nur_mit_echter_nummer(steuy, bis):
    assert steuy.ruf("POST", "/sync/v1/ereignisse/erledigt", {"bis": bis}).status_code == 400


def test_wahrheitswert_ist_keine_kundennummer(steuy, kunde):
    assert steuy.ruf("PUT", "/sync/v1/belege/1", beleg_daten(kundennummer=True)).status_code == 400
    ohne = beleg_daten()
    del ohne["kundennummer"]
    assert steuy.ruf("PUT", "/sync/v1/belege/1", ohne).status_code == 400


@pytest.mark.parametrize(
    "aenderung",
    [
        {"zahlungen": [{"datum": 20260101, "betrag_cent": 100}]},
        {"zahlungen": ["x"]},
        {"positionen": [{"bezeichnung": 5}]},
        {"mahnungen": [{"nr": "eins"}]},
        {"status": "irgendwas"},
        {"pdf_sha256": "kein-hash"},
        {"nummer": "   "},
    ],
)
def test_beleg_mit_falschen_typen_wird_abgelehnt(steuy, kunde, aenderung):
    assert steuy.ruf("PUT", "/sync/v1/belege/1", beleg_daten(**aenderung)).status_code == 400


def test_positionen_behalten_nur_bekannte_felder_in_grenzen(app, steuy, kunde):
    position = {"bezeichnung": "B" * 5000, "betrag_cent": 100, "fremd": "x" * 20000}
    assert (
        steuy.ruf("PUT", "/sync/v1/belege/1", beleg_daten(positionen=[position])).status_code == 200
    )
    with app.app_context():
        gespeichert = db.session.get(Beleg, 1).positionen[0]
    assert "fremd" not in gespeichert and len(gespeichert["bezeichnung"]) == 300


def test_derselbe_schluessel_unter_zweiter_kennung_ist_ein_konflikt(steuy, rechnung):
    daten = {"schluessel_hash": krypto.schluesselhash("noch-einer"), "beleg_id": 1}
    assert steuy.ruf("PUT", "/sync/v1/links/a", daten).status_code == 200
    assert steuy.ruf("PUT", "/sync/v1/links/b", daten).status_code == 409


def test_kennung_mit_zeilenumbruch_wird_abgelehnt(steuy, rechnung):
    daten = {"schluessel_hash": krypto.schluesselhash("x"), "beleg_id": 1}
    assert steuy.ruf("PUT", "/sync/v1/links/abc%0A", daten).status_code in (400, 401, 404)


def test_logo_wird_neu_kodiert(app, steuy):
    import io

    from PIL import Image

    from portal.modelle import Firma

    puffer = io.BytesIO()
    Image.new("RGB", (40, 20), "red").save(puffer, format="PNG")
    roh = puffer.getvalue() + b"<script>alert(1)</script>"
    assert steuy.ruf("PUT", "/sync/v1/firma/logo", roh=roh, typ="image/png").status_code == 200
    with app.app_context():
        logo = db.session.get(Firma, 1).logo
    assert b"<script>" not in logo and logo.startswith(b"\x89PNG")
    assert (
        steuy.ruf("PUT", "/sync/v1/firma/logo", roh=b"GIF89a....", typ="image/gif").status_code
        == 400
    )


def test_neue_mailadresse_beendet_sitzungen_und_codes(app, steuy, kunde):
    from portal.modelle import Code, Konto, jetzt

    with app.app_context():
        db.session.add(Konto(kundennummer=10001))
        db.session.add(
            Code(zweck="anmelden", kundennummer=10001, code_hash="x" * 64, gueltig_bis=jetzt())
        )
        db.session.commit()
        vorher = db.session.get(Konto, 10001).sitzung_version
    daten = {"name": "Max Beispiel", "plz": "50667", "konto_erlaubt": True, "konto": True}
    steuy.ruf("PUT", "/sync/v1/kunden/10001", {**daten, "email": "neu@kunde.example"})
    with app.app_context():
        assert db.session.get(Konto, 10001).sitzung_version == vorher + 1
        assert db.session.query(Code).count() == 0


def test_alter_code_wird_nicht_mehr_ausgeliefert(app, steuy):
    from datetime import timedelta

    from portal.modelle import Ereignis, jetzt

    with app.app_context():
        db.session.add(
            Ereignis(
                art="code_versenden", daten={"code": "123456"}, zeit=jetzt() - timedelta(minutes=11)
            )
        )
        db.session.add(Ereignis(art="code_versenden", daten={"code": "654321"}))
        db.session.commit()
    codes = [e["daten"]["code"] for e in steuy.ereignisse()]
    assert codes == ["654321"]
    with app.app_context():
        assert db.session.query(Ereignis).count() == 1


def test_vermerke_lassen_sich_von_steuy_loeschen(app, steuy, rechnung):
    with app.app_context():
        beleg = db.session.get(Beleg, 1)
        beleg.entschieden, beleg.zahlung_gemeldet_am = "angenommen", beleg.aktualisiert_am
        db.session.commit()
    assert steuy.ruf("DELETE", "/sync/v1/belege/1/vermerke").status_code == 200
    with app.app_context():
        beleg = db.session.get(Beleg, 1)
        assert beleg.entschieden is None and beleg.zahlung_gemeldet_am is None


def test_beleg_datei_und_link_ankommen(app, steuy, kunde):
    lege_beleg(steuy)
    with app.app_context():
        beleg = db.session.get(Beleg, 1)
        assert (beleg.nummer, beleg.summe_cent, beleg.kundennummer) == (
            "RE-2026-0042",
            11900,
            10001,
        )
        datei = db.session.query(Datei).one()
        # Auf der Platte liegt nicht der Klartext
        assert datei.inhalt != PDF and krypto.entschluessele(datei.inhalt) == PDF
        link = db.session.query(Link).one()
        assert link.schluessel_hash == krypto.schluesselhash(SCHLUESSEL)
        assert SCHLUESSEL not in link.schluessel_hash
    zustand = steuy.ruf("GET", "/sync/v1/zustand").get_json()
    assert (zustand["belege"], zustand["kunden"], zustand["links"]) == (1, 1, 1)


@pytest.mark.parametrize(
    "aenderung",
    [
        {"art": "ausgabe"},
        {"summe_cent": "viel"},
        {"summe_cent": True},
        {"nummer": None},
        {"datum": "gestern"},
        {"kundennummer": 99999},
        {"positionen": "keine Liste"},
    ],
)
def test_unsinnige_belegdaten_werden_abgelehnt(steuy, kunde, aenderung):
    antwort = steuy.ruf("PUT", "/sync/v1/belege/1", beleg_daten(**aenderung))
    assert antwort.status_code == 400 and "fehler" in antwort.get_json()


def test_datei_nur_pdf_und_xml(steuy, kunde):
    steuy.ruf("PUT", "/sync/v1/belege/1", beleg_daten())
    pfad = "/sync/v1/belege/1/dateien/pdf"
    assert steuy.ruf("PUT", pfad, roh=b"<html>", typ="text/html").status_code == 400
    assert steuy.ruf("PUT", pfad, roh=b"kein pdf", typ="application/pdf").status_code == 400
    assert (
        steuy.ruf(
            "PUT", "/sync/v1/belege/1/dateien/skript", roh=PDF, typ="application/pdf"
        ).status_code
        == 400
    )
    assert (
        steuy.ruf(
            "PUT", "/sync/v1/belege/9/dateien/pdf", roh=PDF, typ="application/pdf"
        ).status_code
        == 404
    )


def test_gesperrter_link_bleibt_gesperrt(app, steuy, rechnung):
    daten = {"schluessel_hash": krypto.schluesselhash(SCHLUESSEL), "beleg_id": 1}
    assert steuy.ruf("PUT", "/sync/v1/links/1", {**daten, "gesperrt": True}).status_code == 200
    assert steuy.ruf("PUT", "/sync/v1/links/1", daten).status_code == 200
    with app.app_context():
        assert db.session.get(Link, "1").gesperrt is True
    # Dieselbe Kennung mit anderem Schlüssel: abgelehnt
    anders = {"schluessel_hash": krypto.schluesselhash("anderer"), "beleg_id": 1}
    assert steuy.ruf("PUT", "/sync/v1/links/1", anders).status_code == 409


def test_beleg_entfernen_nimmt_dateien_und_links_mit(app, steuy, rechnung):
    assert steuy.ruf("DELETE", "/sync/v1/belege/1").status_code == 200
    with app.app_context():
        assert db.session.query(Beleg).count() == 0
        assert db.session.query(Datei).count() == 0 and db.session.query(Link).count() == 0


def test_ereignisse_abholen_und_erledigen(app, steuy):
    assert steuy.ereignisse() == []
    with app.app_context():
        db.session.add(Ereignis(art="abruf", daten={"beleg_id": 1}))
        db.session.add(Ereignis(art="anfrage", daten={"text": "Hallo"}))
        db.session.commit()
    offene = steuy.ereignisse()
    assert [e["art"] for e in offene] == ["abruf", "anfrage"]
    assert steuy.ereignisse(nach=offene[0]["nr"])[0]["art"] == "anfrage"
    assert (
        steuy.ruf("POST", "/sync/v1/ereignisse/erledigt", {"bis": offene[0]["nr"]}).status_code
        == 200
    )
    assert [e["art"] for e in steuy.ereignisse()] == ["anfrage"]
    # Erledigtes ist gelöscht, nicht nur abgehakt
    with app.app_context():
        assert db.session.query(Ereignis).count() == 1


def test_warten_auf_ereignisse_endet_ohne_neues(steuy):
    start = time.monotonic()
    assert steuy.ereignisse(warten=1) == []
    assert 0.5 < time.monotonic() - start < 5


def test_grosse_dateien_nur_ueber_die_schnittstelle(app, steuy, kunde):
    steuy.ruf("PUT", "/sync/v1/belege/1", beleg_daten())
    gross = b"%PDF-1.4\n" + b"x" * 2_000_000
    assert (
        steuy.ruf(
            "PUT", "/sync/v1/belege/1/dateien/pdf", roh=gross, typ="application/pdf"
        ).status_code
        == 200
    )
    # Kunden dürfen nur kleine Formulare schicken
    assert app.test_client().post("/anmelden", data={"email": "x" * 400_000}).status_code == 413


def test_ereignisnummern_werden_nie_wiederverwendet(app, steuy):
    """Erledigte Ereignisse werden gelöscht. Die nächste Nummer muss trotzdem höher sein,
    sonst überspringt steuy das neue Ereignis."""
    from portal.modelle import Ereignis, db

    with app.app_context():
        db.session.add(Ereignis(art="abruf", daten={}))
        db.session.commit()
    erste = steuy.ruf("GET", "/sync/v1/ereignisse").get_json()
    assert [e["nr"] for e in erste["ereignisse"]] == [1] and erste["letzte"] == 1
    assert steuy.ruf("POST", "/sync/v1/ereignisse/erledigt", {"bis": 1}).status_code == 200
    with app.app_context():
        db.session.add(Ereignis(art="abruf", daten={}))
        db.session.commit()
    zweite = steuy.ruf("GET", "/sync/v1/ereignisse?nach=1").get_json()
    assert [e["nr"] for e in zweite["ereignisse"]] == [2] and zweite["letzte"] == 2


def test_instanz_bleibt_gleich_und_ist_zufaellig(app, steuy):
    a = steuy.ruf("GET", "/sync/v1/ereignisse").get_json()["instanz"]
    b = steuy.ruf("GET", "/sync/v1/zustand").get_json()["instanz"]
    assert a == b and len(a) == 32


def test_verworfene_zahlungsmeldung_laesst_sich_wiederholen(app, steuy, client):
    from portal.modelle import Beleg, db

    steuy.ruf("PUT", "/sync/v1/kunden/10001", {"name": "Café Sonnenschein", "plz": "50667"})
    assert steuy.ruf("PUT", "/sync/v1/belege/7", beleg_daten()).status_code == 200
    with app.app_context():
        beleg = db.session.get(Beleg, 7)
        beleg.zahlung_gemeldet_am = beleg.aktualisiert_am
        db.session.commit()
    steuy.ruf("PUT", "/sync/v1/belege/7", beleg_daten(zahlungsmeldung="verworfen"))
    with app.app_context():
        beleg = db.session.get(Beleg, 7)
        assert beleg.zahlung_gemeldet_am is None and beleg.zahlung_nicht_gefunden is True
    # steuy kennt eine offene Meldung, das Portal nicht mehr: Der Vermerk kommt zurück
    steuy.ruf("PUT", "/sync/v1/belege/7", beleg_daten(zahlungsmeldung="offen"))
    with app.app_context():
        beleg = db.session.get(Beleg, 7)
        assert beleg.zahlung_gemeldet_am is not None and beleg.zahlung_nicht_gefunden is False


def test_antwort_mit_ereignissen_bleibt_unter_der_groessengrenze(app, steuy):
    """Viele große Ereignisse (Unterschriften) kommen in mehreren Abrufen, nicht in einem."""
    from portal import abgleich
    from portal.modelle import Ereignis

    with app.app_context():
        for _ in range(12):
            db.session.add(
                Ereignis(art="angebot_entschieden", daten={"unterschrift": "x" * 250_000})
            )
        db.session.commit()
    erste = steuy.ereignisse()
    assert 1 <= len(erste) < 12
    assert sum(len(e["daten"]["unterschrift"]) for e in erste) <= abgleich.MAX_ABRUF
    rest = steuy.ereignisse(nach=erste[-1]["nr"])
    assert rest and rest[0]["nr"] == erste[-1]["nr"] + 1
