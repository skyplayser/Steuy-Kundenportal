"""Die Schnittstelle für steuy: nur mit gültiger Signatur, nichts gilt zweimal."""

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


def test_viele_falsche_signaturen_werden_gebremst(app):
    fremd = Steuy(app, schluessel="ein-ganz-anderer-schluessel-0123456789abc")
    codes = [fremd.ruf("GET", "/sync/v1/zustand").status_code for _ in range(35)]
    assert codes[0] == 401 and codes[-1] == 429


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


def test_datei_nur_pdf_und_xml_und_mit_passender_pruefsumme(steuy, kunde):
    steuy.ruf("PUT", "/sync/v1/belege/1", beleg_daten())
    pfad = "/sync/v1/belege/1/dateien/pdf"
    assert steuy.ruf("PUT", pfad, roh=b"<html>", typ="text/html").status_code == 400
    assert steuy.ruf("PUT", pfad, roh=b"kein pdf", typ="application/pdf").status_code == 400
    falsch = steuy.ruf(
        "PUT", pfad, roh=PDF, typ="application/pdf", kopf={"X-Steuy-Sha256": "0" * 64}
    )
    assert falsch.status_code == 400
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
