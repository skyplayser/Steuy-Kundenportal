"""Was Kunden tun: Beleg per Link, Angebot annehmen und unterschreiben, Zahlung melden, Konto."""

import base64
import re
import time
from datetime import date, timedelta

import pytest

from portal import kunden
from portal.modelle import Beleg, Ereignis, Konto, Link, db
from tests.conftest import PDF, SCHLUESSEL, freischalten, lege_beleg, unterschrift

AN = "angebot-" + SCHLUESSEL


def arten(steuy):
    return [e["art"] for e in steuy.ereignisse()]


def ereignis(steuy, art):
    return next(e["daten"] for e in steuy.ereignisse() if e["art"] == art)


def stand(client, schluessel=None):
    """Das Kennzeichen des Angebots aus dem Formular, so wie der Browser es mitschickt."""
    seite = client.get(f"/b/{schluessel or AN}").get_data(as_text=True)
    return re.search(r'name="stand" value="([0-9a-f]{64})"', seite).group(1)


FALSCH = "00000000"


def zurueck(app, minuten):
    """Dreht die Zähler der Bremsen zurück, als wäre so viel Zeit vergangen."""
    from portal.modelle import Versuch

    with app.app_context():
        for versuch in db.session.query(Versuch).all():
            versuch.zeit = versuch.zeit - timedelta(minutes=minuten)
        db.session.commit()


def falscher(code):
    return FALSCH if code != FALSCH else "11111111"


# ---------- Link und Postleitzahl ----------


def test_unbekannter_link_verraet_nichts(client, rechnung):
    antwort = client.get("/b/gibt-es-nicht")
    assert antwort.status_code == 404
    seite = antwort.get_data(as_text=True)
    assert "nicht (mehr) gültig" in seite and "RE-2026-0042" not in seite


def test_postleitzahl_schuetzt_beleg_und_dateien(client, rechnung):
    seite = client.get(f"/b/{SCHLUESSEL}").get_data(as_text=True)
    assert "Postleitzahl" in seite and "RE-2026-0042" not in seite and "119,00" not in seite
    assert client.get(f"/b/{SCHLUESSEL}/datei/pdf").status_code == 302
    assert client.post(f"/b/{SCHLUESSEL}/bezahlt").status_code == 302
    assert freischalten(client, plz="99999").status_code == 401
    assert freischalten(client, plz=" ").status_code == 401
    assert freischalten(client, plz=" 50667 ").status_code == 302
    seite = client.get(f"/b/{SCHLUESSEL}").get_data(as_text=True)
    assert "RE-2026-0042" in seite and "119,00 €" in seite and "Beratung" in seite
    assert "DE02120300000000202051" in seite and "data:image/svg+xml;base64," in seite
    pdf = client.get(f"/b/{SCHLUESSEL}/datei/pdf?herunterladen=1")
    assert pdf.status_code == 200 and pdf.data == PDF
    assert pdf.headers["Content-Disposition"].startswith("attachment")
    assert client.get(f"/b/{SCHLUESSEL}/datei/xml").status_code == 404


def test_fuenf_falsche_postleitzahlen_sperren_fuer_diese_adresse(client, rechnung):
    for _ in range(5):
        assert freischalten(client, plz="00000").status_code == 401
    assert freischalten(client).status_code == 429
    # Von einer anderen Adresse kommt der echte Kunde weiter hinein
    assert freischalten(client, environ_base={"REMOTE_ADDR": "10.0.0.9"}).status_code == 302


def test_zwanzig_falsche_postleitzahlen_sperren_den_link_dauerhaft(app, client, steuy, rechnung):
    for i in range(kunden.MAX_PLZ_FEHLER):
        freischalten(client, plz=str(10000 + i), environ_base={"REMOTE_ADDR": f"10.1.0.{i}"})
    assert freischalten(client, environ_base={"REMOTE_ADDR": "10.9.9.9"}).status_code == 404
    with app.app_context():
        assert db.session.get(Link, "1").gesperrt is True
    assert ereignis(steuy, "plz_gesperrt")["beleg_id"] == 1


def test_gesperrter_und_entfernter_link(client, steuy, rechnung):
    freischalten(client)
    assert client.get(f"/b/{SCHLUESSEL}").status_code == 200
    steuy.ruf("DELETE", "/sync/v1/links/1")
    assert client.get(f"/b/{SCHLUESSEL}").status_code == 404
    assert client.get(f"/b/{SCHLUESSEL}/datei/pdf").status_code == 404


def test_abruf_wird_gemeldet(client, steuy, rechnung):
    freischalten(client)
    client.get(f"/b/{SCHLUESSEL}")
    client.get(f"/b/{SCHLUESSEL}")
    abrufe = [e for e in steuy.ereignisse() if e["art"] == "abruf"]
    assert len(abrufe) == 1 and abrufe[0]["daten"]["link"] == "1"


def test_ohne_postleitzahl_abfrage_direkt_sichtbar(client, steuy, rechnung):
    from tests.conftest import FIRMA

    steuy.ruf("PUT", "/sync/v1/firma", {**FIRMA, "plz_abfrage": False})
    assert "RE-2026-0042" in client.get(f"/b/{SCHLUESSEL}").get_data(as_text=True)


# ---------- Angebot ----------


def test_angebot_annehmen_mit_unterschrift(app, client, steuy, angebot):
    freischalten(client, AN)
    seite = client.get(f"/b/{AN}").get_data(as_text=True)
    assert "Angebot annehmen" in seite and "data-unterschrift" in seite
    kennzeichen = stand(client)
    antwort = client.post(
        f"/b/{AN}/entscheiden",
        data={
            "entscheidung": "annehmen",
            "name": "Max  Beispiel",
            "kommentar": "Gern im Januar",
            "verbindlich": "ja",
            "unterschrift": unterschrift(),
            "stand": kennzeichen,
        },
    )
    assert antwort.status_code == 302
    daten = ereignis(steuy, "angebot_entschieden")
    assert daten["entscheidung"] == "angenommen" and daten["name"] == "Max Beispiel"
    assert (
        daten["beleg_id"] == 2 and daten["link"] == "2" and daten["kommentar"] == "Gern im Januar"
    )
    bild = base64.b64decode(daten["unterschrift"])
    assert bild.startswith(b"\x89PNG") and len(bild) < 200 * 1024
    assert daten["pdf_sha256"] and daten["adresse"]
    seite = client.get(f"/b/{AN}").get_data(as_text=True)
    assert "Angenommen" in seite and "Angebot annehmen</button>" not in seite
    # Ein zweites Mal geht nicht
    client.post(f"/b/{AN}/entscheiden", data={"entscheidung": "ablehnen", "stand": kennzeichen})
    assert arten(steuy).count("angebot_entschieden") == 1
    with app.app_context():
        assert db.session.get(Beleg, 2).entschieden == "angenommen"


@pytest.mark.parametrize(
    ("daten", "meldung"),
    [
        ({"name": "Max", "unterschrift": unterschrift()}, "verbindlich"),
        ({"verbindlich": "ja", "unterschrift": unterschrift()}, "Namen"),
        ({"name": "Max", "verbindlich": "ja"}, "unterschreiben"),
        (
            {"name": "Max", "verbindlich": "ja", "unterschrift": unterschrift(leer=True)},
            "unterschreiben",
        ),
        (
            {"name": "Max", "verbindlich": "ja", "unterschrift": "data:image/png;base64,AAAA"},
            "nicht lesen",
        ),
        (
            {
                "name": "Max",
                "verbindlich": "ja",
                "unterschrift": "data:image/svg+xml;base64,PHN2Zz4=",
            },
            "unterschreiben",
        ),
    ],
)
def test_annehmen_braucht_name_bestaetigung_und_echte_unterschrift(
    app, client, steuy, angebot, daten, meldung
):
    freischalten(client, AN)
    antwort = client.post(
        f"/b/{AN}/entscheiden",
        data={
            "entscheidung": "annehmen",
            "kommentar": "bitte so lassen",
            "stand": stand(client),
            **daten,
        },
    )
    seite = antwort.get_data(as_text=True)
    # Die Seite kommt direkt zurück: Name und Nachricht stehen noch im Formular
    assert antwort.status_code == 422 and meldung in seite and "bitte so lassen" in seite
    assert "angebot_entschieden" not in arten(steuy)


def test_angebot_ablehnen_ohne_unterschrift(client, steuy, angebot):
    freischalten(client, AN)
    client.post(f"/b/{AN}/entscheiden", data={"entscheidung": "ablehnen", "stand": stand(client)})
    daten = ereignis(steuy, "angebot_entschieden")
    assert daten["entscheidung"] == "abgelehnt" and daten["unterschrift"] is None


def test_abgelaufenes_oder_beantwortetes_angebot(client, steuy, kunde):
    lege_beleg(
        steuy,
        beleg_id=3,
        schluessel="alt-" + SCHLUESSEL,
        art="angebot",
        nummer="AN-1",
        gueltig_bis=(date.today() - timedelta(days=1)).isoformat(),
    )
    freischalten(client, "alt-" + SCHLUESSEL)
    assert "abgelaufen" in client.get(f"/b/alt-{SCHLUESSEL}").get_data(as_text=True)
    client.post(
        f"/b/alt-{SCHLUESSEL}/entscheiden",
        data={"entscheidung": "annehmen", "name": "Max", "verbindlich": "ja"},
    )
    assert "angebot_entschieden" not in arten(steuy)


def test_rechnung_laesst_sich_nicht_annehmen(client, steuy, rechnung):
    freischalten(client)
    client.post(
        f"/b/{SCHLUESSEL}/entscheiden",
        data={"entscheidung": "annehmen", "name": "Max", "verbindlich": "ja"},
    )
    assert "angebot_entschieden" not in arten(steuy)


def test_steuy_bestaetigt_die_entscheidung(app, client, steuy, angebot):
    """Übernimmt steuy die Annahme, steht sie im Status, der Vermerk des Portals entfällt."""
    from tests.conftest import beleg_daten

    freischalten(client, AN)
    client.post(f"/b/{AN}/entscheiden", data={"entscheidung": "ablehnen"})
    steuy.ruf(
        "PUT",
        "/sync/v1/belege/2",
        beleg_daten(art="angebot", nummer="AN-2026-0007", status="abgelehnt"),
    )
    with app.app_context():
        beleg = db.session.get(Beleg, 2)
        assert beleg.status == "abgelehnt" and beleg.entschieden is None


# ---------- Zahlung melden ----------


def test_zahlung_melden_ist_nur_ein_hinweis(app, client, steuy, rechnung):
    freischalten(client)
    assert "Schon überwiesen?" in client.get(f"/b/{SCHLUESSEL}").get_data(as_text=True)
    antwort = client.post(
        f"/b/{SCHLUESSEL}/bezahlt",
        data={"datum": date.today().isoformat(), "hinweis": "vom Geschäftskonto"},
    )
    assert antwort.status_code == 302
    daten = ereignis(steuy, "zahlung_gemeldet")
    assert daten["betrag_cent"] == 11900 and daten["hinweis"] == "vom Geschäftskonto"
    seite = client.get(f"/b/{SCHLUESSEL}").get_data(as_text=True)
    assert "Zahlung gemeldet" in seite and "Ich habe bezahlt" not in seite
    # Die Rechnung bleibt offen, bis steuy den Eingang bucht
    with app.app_context():
        assert db.session.get(Beleg, 1).status == "offen"
    # Ein zweites Mal entsteht kein zweites Ereignis
    client.post(f"/b/{SCHLUESSEL}/bezahlt", data={"datum": date.today().isoformat()})
    assert arten(steuy).count("zahlung_gemeldet") == 1


def test_zahlung_melden_nicht_in_der_zukunft(client, steuy, rechnung):
    freischalten(client)
    morgen = (date.today() + timedelta(days=1)).isoformat()
    client.post(f"/b/{SCHLUESSEL}/bezahlt", data={"datum": morgen})
    assert "zahlung_gemeldet" not in arten(steuy)


def test_bezahlte_rechnung_ohne_meldung(client, steuy, kunde):
    lege_beleg(steuy, status="bezahlt", offen_cent=0, zu_zahlen_cent=0)
    freischalten(client)
    seite = client.get(f"/b/{SCHLUESSEL}").get_data(as_text=True)
    assert "vollständig bezahlt" in seite and "Schon überwiesen?" not in seite
    client.post(f"/b/{SCHLUESSEL}/bezahlt", data={})
    assert "zahlung_gemeldet" not in arten(steuy)


# ---------- Konto anlegen und anmelden ----------


def quittiere(steuy):
    """steuy hat alle Ereignisse verarbeitet."""
    offen = steuy.ereignisse()
    if offen:
        steuy.ruf("POST", "/sync/v1/ereignisse/erledigt", {"bis": offen[-1]["nr"]})


def beantworte_konto(steuy, ergebnis="angelegt"):
    """Was steuy tut, wenn ein Kunde den Code für sein neues Konto eingetippt hat: prüfen
    (hier: das gewünschte Ergebnis), Kunde mit Konto melden, den Vorgang beantworten."""
    from tests.conftest import KUNDE

    daten = ereignis(steuy, "konto_bestaetigen")
    if ergebnis == "angelegt":
        steuy.ruf("PUT", f"/sync/v1/kunden/{daten['kundennummer']}", {**KUNDE, "konto": True})
    antwort = steuy.ruf(
        "PUT",
        f"/sync/v1/kunden/{daten['kundennummer']}/konto",
        {"vorgang": daten["vorgang"], "ergebnis": ergebnis},
    )
    assert antwort.status_code == 200
    quittiere(steuy)
    return daten


def lege_konto_an(client, steuy, code="12345678"):
    """Der ganze Weg zum Konto: Link, Postleitzahl, „Konto anlegen“, Code eintippen, steuy
    bestätigt. Den Code kennt das Portal nicht, es reicht die Eingabe nur weiter."""
    assert freischalten(client).headers["Location"].endswith(f"/b/{SCHLUESSEL}/konto")
    seite = client.get(f"/b/{SCHLUESSEL}/konto").get_data(as_text=True)
    assert "Kundenkonto anlegen" in seite and "Als Gast fortfahren" in seite
    assert "max@kunde.example" not in seite and "m•••@kunde.example" in seite
    antwort = client.post(f"/b/{SCHLUESSEL}/konto", data={"wahl": "konto"})
    assert antwort.headers["Location"].endswith("/code")
    bitte = ereignis(steuy, "code_versenden")
    # Das Portal bittet nur um einen Code. Es erzeugt und kennt ihn nicht.
    assert bitte["kundennummer"] == 10001 and bitte["zweck"] == "konto" and "code" not in bitte
    antwort = client.post("/code", data={"code": f"{code[:4]} {code[4:]}"})
    assert antwort.headers["Location"].endswith("/code/pruefung")
    warten = client.get("/code/pruefung")
    assert warten.status_code == 200 and warten.headers["Refresh"] == "2"
    assert beantworte_konto(steuy)["code"] == code
    return client.get("/code/pruefung")


def test_konto_anlegen_nach_dem_link(app, client, steuy, rechnung):
    antwort = lege_konto_an(client, steuy)
    assert antwort.status_code == 302 and antwort.headers["Location"].endswith("/konto")
    # Im Cookie steht während des Anlegens kein Kundenlink
    assert SCHLUESSEL not in client.get_cookie("kundenportal").value
    seite = client.get("/konto").get_data(as_text=True)
    assert "Kundennummer 10001" in seite and "RE-2026-0042" in seite
    assert "Noch zu zahlen" in seite and "119,00 €" in seite
    with app.app_context():
        from portal.modelle import Kontoantrag

        assert db.session.get(Konto, 10001) is not None
        assert db.session.query(Kontoantrag).count() == 0


def test_falscher_kontocode_legt_kein_konto_an(app, client, steuy, rechnung):
    """Ob der Code stimmt, entscheidet steuy. Sagt steuy „falsch“, gibt es kein Konto."""
    freischalten(client)
    client.post(f"/b/{SCHLUESSEL}/konto", data={"wahl": "konto"})
    client.post("/code", data={"code": "00000000"})
    beantworte_konto(steuy, "falsch")
    antwort = client.get("/code/pruefung")
    assert antwort.headers["Location"].endswith("/code")
    assert "stimmt nicht" in client.get("/code").get_data(as_text=True)
    assert client.get("/konto").status_code == 302
    with app.app_context():
        assert db.session.get(Konto, 10001) is None


def test_hoechstens_fuenf_eingaben_je_kontovorgang(app, client, steuy, rechnung):
    freischalten(client)
    client.post(f"/b/{SCHLUESSEL}/konto", data={"wahl": "konto"})
    for i in range(5):
        adresse = {"REMOTE_ADDR": f"10.6.0.{i}"}
        antwort = client.post("/code", data={"code": "00000000"}, environ_base=adresse)
        assert antwort.headers["Location"].endswith("/code/pruefung")
        beantworte_konto(steuy, "falsch")
    assert client.post("/code", data={"code": "00000000"}).status_code == 401
    assert "konto_bestaetigen" not in arten(steuy)


def test_portal_allein_kann_kein_konto_anlegen(app, client, steuy, rechnung):
    """Ohne die Antwort von steuy bleibt der Vorgang in der Prüfung: kein Konto, keine
    Anmeldung. Auch eine Antwort zu einem fremden Vorgang ändert nichts."""
    freischalten(client)
    client.post(f"/b/{SCHLUESSEL}/konto", data={"wahl": "konto"})
    client.post("/code", data={"code": "12345678"})
    assert client.get("/code/pruefung").status_code == 200
    antwort = steuy.ruf(
        "PUT", "/sync/v1/kunden/10001/konto", {"vorgang": "x" * 24, "ergebnis": "angelegt"}
    )
    assert antwort.get_json() == {"ok": False}
    assert client.get("/konto").status_code == 302
    with app.app_context():
        assert db.session.get(Konto, 10001) is None


def test_pruefung_wartet_nicht_ewig(app, client, steuy, rechnung):
    from portal.modelle import Kontoantrag

    freischalten(client)
    client.post(f"/b/{SCHLUESSEL}/konto", data={"wahl": "konto"})
    client.post("/code", data={"code": "12345678"})
    with app.app_context():
        antrag = db.session.query(Kontoantrag).one()
        antrag.geprueft_seit = antrag.geprueft_seit - timedelta(seconds=120)
        db.session.commit()
    antwort = client.get("/code/pruefung")
    assert antwort.headers["Location"].endswith("/code")
    assert "dauert gerade länger" in client.get("/code").get_data(as_text=True)


def test_steuy_bestimmt_ob_es_ein_konto_gibt(app, steuy, rechnung):
    """Der Kunde kommt mit „konto“: Das Portal legt das Konto an (z. B. nach einer
    Neuinstallation). Ohne das Kennzeichen entfernt es das Konto."""
    from tests.conftest import KUNDE

    steuy.ruf("PUT", "/sync/v1/kunden/10001", {**KUNDE, "konto": True})
    with app.app_context():
        assert db.session.get(Konto, 10001) is not None
    # Ohne die Angabe (ältere steuy-Version) bleibt das Konto
    steuy.ruf("PUT", "/sync/v1/kunden/10001", KUNDE)
    with app.app_context():
        assert db.session.get(Konto, 10001) is not None
    steuy.ruf("PUT", "/sync/v1/kunden/10001", {**KUNDE, "konto": False})
    with app.app_context():
        assert db.session.get(Konto, 10001) is None
    # Ist für den Kunden kein Konto erlaubt, hilft auch das Kennzeichen nicht
    steuy.ruf("PUT", "/sync/v1/kunden/10001", {**KUNDE, "konto_erlaubt": False, "konto": True})
    with app.app_context():
        assert db.session.get(Konto, 10001) is None


def test_alles_entfernen_leert_das_portal(app, client, steuy, rechnung):
    lege_konto_an(client, steuy)
    assert steuy.ruf("DELETE", "/sync/v1/alles").status_code == 200
    assert app.test_client().get(f"/b/{SCHLUESSEL}").status_code == 404
    zustand = steuy.ruf("GET", "/sync/v1/zustand").get_json()
    assert (zustand["belege"], zustand["kunden"], zustand["konten"], zustand["links"]) == (0,) * 4
    assert client.get("/konto").status_code == 302


def test_als_gast_fortfahren(client, steuy, rechnung):
    freischalten(client)
    antwort = client.post(f"/b/{SCHLUESSEL}/konto", data={"wahl": "gast"})
    assert antwort.headers["Location"].endswith(f"/b/{SCHLUESSEL}")
    assert "code_versenden" not in arten(steuy)
    assert client.get("/konto").status_code == 302


def test_konto_gibt_es_je_kundennummer_nur_einmal(app, client, steuy, rechnung):
    lege_konto_an(client, steuy)
    zweiter = app.test_client()
    # Mit bestehendem Konto fragt das Portal nicht mehr, es geht direkt zum Beleg
    assert (
        freischalten(zweiter, environ_base={"REMOTE_ADDR": "10.0.0.7"})
        .headers["Location"]
        .endswith(f"/b/{SCHLUESSEL}")
    )
    antwort = zweiter.post(f"/b/{SCHLUESSEL}/konto", data={"wahl": "konto"})
    assert antwort.headers["Location"].endswith(f"/b/{SCHLUESSEL}")
    with app.app_context():
        assert db.session.query(Konto).count() == 1


def test_konto_nur_wenn_eingeschaltet_und_erlaubt(client, steuy, kunde):
    from tests.conftest import FIRMA, KUNDE

    steuy.ruf("PUT", "/sync/v1/kunden/10001", {**KUNDE, "konto_erlaubt": False})
    lege_beleg(steuy)
    assert freischalten(client).headers["Location"].endswith(f"/b/{SCHLUESSEL}")
    steuy.ruf("PUT", "/sync/v1/kunden/10001", KUNDE)
    steuy.ruf("PUT", "/sync/v1/firma", {**FIRMA, "konten_erlaubt": False})
    assert "Kundenkonto anlegen" not in client.get(f"/b/{SCHLUESSEL}").get_data(as_text=True)
    assert client.get("/anmelden").status_code == 404


def anmelden(client, steuy, email="max@kunde.example", **mehr):
    """Fordert einen Code an. Gibt ihn zurück, wenn das Portal wirklich einen neuen erzeugt hat."""
    vorher = {e["nr"] for e in steuy.ereignisse() if e["art"] == "code_versenden"}
    antwort = client.post("/anmelden", data={"email": email}, **mehr)
    neu = [
        e["daten"]["code"]
        for e in steuy.ereignisse()
        if e["art"] == "code_versenden" and e["nr"] not in vorher
    ]
    return antwort, (neu[-1] if neu else None)


def mit_konto(app, steuy):
    """Ein Kunde mit Konto, abgemeldet. Die Bremse für neue Codes ist zurückgesetzt."""
    client = app.test_client()
    lege_konto_an(client, steuy)
    client.post("/abmelden")
    with app.app_context():
        from portal.modelle import Versuch

        db.session.query(Versuch).delete()
        db.session.commit()
    quittiere(steuy)


def test_anmelden_mit_code_ohne_passwort(app, steuy, rechnung):
    mit_konto(app, steuy)
    client = app.test_client()
    antwort, code = anmelden(client, steuy, " MAX@kunde.example ")
    assert antwort.status_code == 302 and code
    assert client.get("/konto").status_code == 302  # ohne Code kein Zugang
    assert client.post("/code", data={"code": code}).headers["Location"].endswith("/konto")
    seite = client.get("/konto").get_data(as_text=True)
    assert "RE-2026-0042" in seite and "Abmelden" in seite
    # Belege des Kontos ohne Link und ohne Postleitzahl
    assert client.get("/konto/beleg/1").status_code == 200
    assert client.get("/konto/beleg/1/datei/pdf").data == PDF


def test_unbekannte_adresse_sieht_genauso_aus(app, steuy, rechnung):
    mit_konto(app, steuy)
    bekannt = app.test_client().post("/anmelden", data={"email": "max@kunde.example"})
    fremd_client = app.test_client()
    fremd, code = anmelden(fremd_client, steuy, "niemand@anderswo.example")
    assert (bekannt.status_code, bekannt.headers["Location"]) == (
        fremd.status_code,
        fremd.headers["Location"],
    )
    assert code is None
    seite = fremd_client.get("/code").get_data(as_text=True)
    assert "Wenn es zu dieser Adresse ein Kundenkonto gibt" in seite
    assert fremd_client.post("/code", data={"code": "12345678"}).status_code == 401


def test_kunde_ohne_konto_bekommt_keinen_anmeldecode(app, steuy, rechnung):
    _, code = anmelden(app.test_client(), steuy)
    assert code is None


def test_fuenf_eingaben_je_code_dann_ist_er_verbraucht(app, steuy, rechnung):
    mit_konto(app, steuy)
    client = app.test_client()
    _, code = anmelden(client, steuy)
    for i in range(kunden.MAX_CODE_EINGABEN):
        adresse = {"REMOTE_ADDR": f"10.2.0.{i}"}
        antwort = client.post("/code", data={"code": falscher(code)}, environ_base=adresse)
        assert antwort.status_code == 401
    assert client.post("/code", data={"code": code}).status_code == 401
    assert client.get("/konto").status_code == 302


def test_fremde_fehlversuche_sperren_den_kunden_nicht_aus(app, steuy, rechnung):
    """Wer nur die E-Mail-Adresse kennt, kann Codes anfordern und falsch raten, so oft er will:
    Er verbraucht nur die Versuche seiner eigenen Codes. Der Kunde meldet sich mit seinem Code
    in seinem Browser an, auch von einem neuen Gerät."""
    mit_konto(app, steuy)
    kunde = app.test_client()
    _, code = anmelden(kunde, steuy)
    for i in range(3):
        zurueck(app, 2)
        fremd = app.test_client()
        _, fremder_code = anmelden(fremd, steuy, environ_base={"REMOTE_ADDR": f"10.3.0.{i}"})
        for _ in range(kunden.MAX_CODE_EINGABEN + 2):
            fremd.post(
                "/code",
                data={"code": falscher(fremder_code)},
                environ_base={"REMOTE_ADDR": f"10.3.0.{i}"},
            )
    assert kunde.post("/code", data={"code": code}).headers["Location"].endswith("/konto")


def test_code_gilt_nur_im_browser_der_ihn_angefordert_hat(app, steuy, rechnung):
    """Zwei Browser fordern für denselben Kunden je einen Code an. Jeder Code geht nur dort,
    wo er angefordert wurde: Ein Fremder kann mit „seinem“ Code nicht die Anmeldung des Kunden
    abschließen und umgekehrt."""
    mit_konto(app, steuy)
    kunde, fremd = app.test_client(), app.test_client()
    _, code_kunde = anmelden(kunde, steuy)
    zurueck(app, 2)
    _, code_fremd = anmelden(fremd, steuy, environ_base={"REMOTE_ADDR": "10.3.1.1"})
    assert code_kunde and code_fremd and code_kunde != code_fremd
    # Beide Mails gehen raus: Jeder Browser braucht seinen eigenen Code
    codes = [e["daten"]["code"] for e in steuy.ereignisse() if e["art"] == "code_versenden"]
    assert codes == [code_kunde, code_fremd]
    assert kunde.post("/code", data={"code": code_fremd}).status_code == 401
    assert fremd.post("/code", data={"code": code_kunde}).status_code == 401
    assert kunde.post("/code", data={"code": code_kunde}).headers["Location"].endswith("/konto")


def test_bekanntes_geraet_bekommt_auch_dann_einen_code(app, steuy, rechnung):
    """Fremde können die Codes für neue Geräte für heute aufbrauchen. Der Browser des Kunden,
    der schon einmal angemeldet war, hat eigene Grenzen und kommt weiter hinein."""
    eigener = app.test_client()
    lege_konto_an(eigener, steuy)
    eigener.post("/abmelden")
    with app.app_context():
        from portal.modelle import Versuch

        db.session.query(Versuch).delete()
        db.session.commit()
    quittiere(steuy)
    for i in range(kunden.MAX_CODES_STUNDE):
        zurueck(app, 2)  # die Minutensperre überspringen, die Stundengrenze bleibt
        anmelden(app.test_client(), steuy, environ_base={"REMOTE_ADDR": f"10.4.0.{i}"})
    assert anmelden(app.test_client(), steuy)[1] is None  # für Fremde ist jetzt Schluss
    _, code = anmelden(eigener, steuy)
    assert code, "das bekannte Gerät bekommt trotz verbrauchter Grenze einen Code"
    assert ereignis_mit_code(steuy, code)["geraet_bekannt"] is True
    assert eigener.post("/code", data={"code": code}).headers["Location"].endswith("/konto")


def test_neue_mailadresse_macht_bekannte_geraete_zu_fremden(app, steuy, rechnung):
    from tests.conftest import KUNDE

    eigener = app.test_client()
    lege_konto_an(eigener, steuy)
    eigener.post("/abmelden")
    with (
        app.app_context(),
        app.test_request_context(
            headers={"Cookie": f"portal-geraet={eigener.get_cookie('portal-geraet').value}"}
        ),
    ):
        assert kunden._geraet_kennt(10001) is True
    steuy.ruf(
        "PUT", "/sync/v1/kunden/10001", {**KUNDE, "konto": True, "email": "neu@kunde.example"}
    )
    with (
        app.app_context(),
        app.test_request_context(
            headers={"Cookie": f"portal-geraet={eigener.get_cookie('portal-geraet').value}"}
        ),
    ):
        assert kunden._geraet_kennt(10001) is False


def ereignis_mit_code(steuy, code):
    return next(
        e["daten"]
        for e in steuy.ereignisse()
        if e["art"] == "code_versenden" and e["daten"].get("code") == code
    )


def test_hoechstens_zehn_codes_am_tag(app, steuy, rechnung):
    mit_konto(app, steuy)
    codes = []
    for i in range(kunden.MAX_CODES_TAG + 2):
        zurueck(app, 61)
        codes.append(
            anmelden(app.test_client(), steuy, environ_base={"REMOTE_ADDR": f"10.5.0.{i}"})[1]
        )
    assert len([c for c in codes if c]) == kunden.MAX_CODES_TAG


def test_code_ereignis_nennt_sein_ablaufdatum(app, steuy, rechnung):
    from datetime import datetime

    mit_konto(app, steuy)
    anmelden(app.test_client(), steuy)
    daten = ereignis(steuy, "code_versenden")
    assert datetime.fromisoformat(daten["gueltig_bis"]).tzinfo is not None


def test_sitzungscookie_verraet_weder_konto_noch_kundennummer(app, steuy, rechnung):
    """Das Cookie ist signiert, aber lesbar. Für bekannte und unbekannte Adressen steht
    dasselbe darin: die eingegebene Adresse, nie eine Kundennummer."""
    from flask.sessions import SecureCookieSessionInterface

    mit_konto(app, steuy)
    leser = SecureCookieSessionInterface().get_signing_serializer(app)

    def inhalt(email):
        client = app.test_client()
        client.post("/anmelden", data={"email": email})
        return leser.loads(client.get_cookie("kundenportal").value)["offen"]

    bekannt, fremd = inhalt("max@kunde.example"), inhalt("niemand@anderswo.example")
    assert set(bekannt) == set(fremd) and "nr" not in bekannt
    assert "10001" not in str(bekannt)


def test_altes_cookie_gilt_nach_neu_angelegtem_konto_nicht(app, steuy, rechnung):
    from tests.conftest import KUNDE

    client = app.test_client()
    lege_konto_an(client, steuy)
    assert client.get("/konto").status_code == 200
    altes = client.get_cookie("kundenportal").value
    # steuy nimmt das Konto zurück und gibt es später wieder frei
    steuy.ruf("PUT", "/sync/v1/kunden/10001", {**KUNDE, "konto_erlaubt": False})
    steuy.ruf("PUT", "/sync/v1/kunden/10001", {**KUNDE, "konto": True})
    with app.app_context():
        assert db.session.get(Konto, 10001) is not None
    dieb = app.test_client()
    dieb.set_cookie("kundenportal", altes, domain="localhost")
    assert dieb.get("/konto").status_code == 302


def test_code_gilt_nur_fuer_die_sitzung_die_ihn_angefordert_hat(app, steuy, rechnung):
    mit_konto(app, steuy)
    _, code = anmelden(app.test_client(), steuy)
    fremd = app.test_client()
    assert fremd.post("/code", data={"code": code}).status_code == 302  # zurück zum Anfang
    assert fremd.get("/konto").status_code == 302


def test_code_verfaellt(app, steuy, rechnung, monkeypatch):
    mit_konto(app, steuy)
    client = app.test_client()
    _, code = anmelden(client, steuy)
    echt = time.time
    monkeypatch.setattr(time, "time", lambda: echt() + 11 * 60)
    assert client.post("/code", data={"code": code}).status_code == 302
    assert client.get("/konto").status_code == 302


def test_hoechstens_ein_code_je_minute(app, steuy, rechnung):
    mit_konto(app, steuy)
    _, erster = anmelden(app.test_client(), steuy)
    _, zweiter = anmelden(app.test_client(), steuy)
    assert erster and zweiter is None


def test_abmelden_gilt_fuer_alle_geraete(app, steuy, rechnung):
    mit_konto(app, steuy)
    a, b = app.test_client(), app.test_client()
    _, code = anmelden(a, steuy)
    a.post("/code", data={"code": code})
    for cookie in a._cookies.values():
        b.set_cookie(cookie.key, cookie.value, domain="localhost", path=cookie.path or "/")
    assert b.get("/konto").status_code == 200
    a.post("/abmelden")
    assert b.get("/konto").status_code == 302


def test_fremder_beleg_ist_nicht_erreichbar(app, steuy, rechnung):
    """Ein Konto sieht nur die Belege seiner Kundennummer."""
    from tests.conftest import KUNDE

    steuy.ruf(
        "PUT", "/sync/v1/kunden/10002", {**KUNDE, "name": "Eva Fremd", "email": "eva@fremd.example"}
    )
    lege_beleg(
        steuy, beleg_id=5, schluessel="fremd-" + SCHLUESSEL, kundennummer=10002, nummer="RE-FREMD"
    )
    mit_konto(app, steuy)
    client = app.test_client()
    _, code = anmelden(client, steuy)
    client.post("/code", data={"code": code})
    assert "RE-FREMD" not in client.get("/konto").get_data(as_text=True)
    for pfad in ("/konto/beleg/5", "/konto/beleg/5/datei/pdf", "/konto/beleg/999"):
        assert client.get(pfad).status_code == 404
    assert client.post("/konto/beleg/5/bezahlt").status_code == 404


def test_anfrage_und_konto_loeschen(app, steuy, rechnung):
    mit_konto(app, steuy)
    client = app.test_client()
    _, code = anmelden(client, steuy)
    client.post("/code", data={"code": code})
    assert client.post("/konto/anfrage", data={"betreff": "Fotos", "text": " "}).status_code == 200
    assert (
        client.post(
            "/konto/anfrage", data={"betreff": "Fotos", "text": "Bitte ein Angebot"}
        ).status_code
        == 302
    )
    daten = ereignis(steuy, "anfrage")
    assert daten == {
        **daten,
        "kundennummer": 10001,
        "betreff": "Fotos",
        "text": "Bitte ein Angebot",
    }
    assert client.post("/konto/loeschen", data={}).status_code == 302
    assert client.get("/konto").status_code == 200
    client.post("/konto/loeschen", data={"sicher": "ja"})
    assert "konto_geloescht" in arten(steuy)
    assert client.get("/konto").status_code == 302
    with app.app_context():
        assert db.session.query(Konto).count() == 0


def test_steuy_nimmt_konto_zurueck(app, steuy, rechnung):
    from tests.conftest import KUNDE

    mit_konto(app, steuy)
    client = app.test_client()
    _, code = anmelden(client, steuy)
    client.post("/code", data={"code": code})
    steuy.ruf("PUT", "/sync/v1/kunden/10001", {**KUNDE, "konto_erlaubt": False})
    assert client.get("/konto").status_code == 302
    with app.app_context():
        assert db.session.query(Konto).count() == 0


# ---------- Schutz ----------


def test_kopfzeilen(client, rechnung):
    antwort = client.get(f"/b/{SCHLUESSEL}")
    k = antwort.headers
    assert "default-src 'none'" in k["Content-Security-Policy"]
    assert "frame-ancestors 'none'" in k["Content-Security-Policy"]
    assert k["Referrer-Policy"] == "same-origin" and "noindex" in k["X-Robots-Tag"]
    assert k["Cache-Control"] == "no-store" and k["X-Content-Type-Options"] == "nosniff"


def test_nur_ueber_https(app, rechnung):
    app.config["NUR_HTTPS"] = True
    try:
        client = app.test_client()
        antwort = client.get(f"/b/{SCHLUESSEL}")
        assert antwort.status_code == 403 and "https" in antwort.get_data(as_text=True)
        assert client.get("/gesund").status_code == 200
        assert client.get(f"/b/{SCHLUESSEL}", base_url="https://portal.example").status_code == 200
    finally:
        app.config["NUR_HTTPS"] = False


def test_formulare_brauchen_das_sicherheitszeichen(app, rechnung):
    app.config["WTF_CSRF_ENABLED"] = True
    try:
        client = app.test_client()
        assert client.post(f"/b/{SCHLUESSEL}", data={"plz": "50667"}).status_code == 400
        seite = client.get(f"/b/{SCHLUESSEL}").get_data(as_text=True)
        zeichen = re.search(r'name="csrf_token" value="([^"]+)"', seite).group(1)
        assert (
            client.post(
                f"/b/{SCHLUESSEL}", data={"plz": "50667", "csrf_token": zeichen}
            ).status_code
            == 302
        )
    finally:
        app.config["WTF_CSRF_ENABLED"] = False


def test_kundentext_wird_nie_als_html_ausgegeben(client, steuy, kunde):
    lege_beleg(steuy, titel="<script>alert(1)</script>", empfaenger_name="<b>x</b>")
    freischalten(client)
    seite = client.get(f"/b/{SCHLUESSEL}").get_data(as_text=True)
    assert "<script>alert(1)</script>" not in seite and "&lt;script&gt;" in seite


def test_keine_ereignisse_ohne_berechtigung(app, client, steuy, rechnung):
    """Ohne bestätigte Postleitzahl entsteht nichts, was steuy verarbeiten müsste."""
    client.post(f"/b/{SCHLUESSEL}/bezahlt", data={"datum": date.today().isoformat()})
    client.post(f"/b/{SCHLUESSEL}/entscheiden", data={"entscheidung": "annehmen"})
    client.post(f"/b/{SCHLUESSEL}/konto", data={"wahl": "konto"})
    with app.app_context():
        assert db.session.query(Ereignis).count() == 0


def test_startseite_und_rechtliches(client, firma):
    assert "Kundenportal" in client.get("/").get_data(as_text=True)
    assert "Hauptstraße 1" in client.get("/impressum").get_data(as_text=True)
    assert "nur, was für Ihre Belege" in client.get("/datenschutz").get_data(as_text=True)
    assert client.get("/logo").status_code == 404


# ---------- Funde der Prüfung ----------


def test_ohne_firmendaten_bleibt_die_postleitzahl_abfrage_an(app, steuy, client):
    """Belege angekommen, Firmendaten (noch) nicht: Dann gilt die vorsichtige Einstellung."""
    from tests.conftest import KUNDE

    assert steuy.ruf("PUT", "/sync/v1/kunden/10001", KUNDE).status_code == 200
    lege_beleg(steuy)
    seite = client.get(f"/b/{SCHLUESSEL}").get_data(as_text=True)
    assert "Postleitzahl" in seite and "RE-2026-0042" not in seite
    assert client.get(f"/b/{SCHLUESSEL}/datei/pdf").status_code == 302
    assert client.get("/anmelden").status_code == 404


def test_beleg_ohne_postleitzahl_fragt_die_des_kunden(client, steuy, kunde):
    lege_beleg(steuy, empfaenger_plz="")
    assert "Postleitzahl" in client.get(f"/b/{SCHLUESSEL}").get_data(as_text=True)
    assert freischalten(client, plz="99999").status_code == 401
    assert freischalten(client, plz="50667").status_code == 302


def test_seite_vor_der_postleitzahl_nennt_nur_die_belegart(client, steuy, kunde):
    lege_beleg(steuy, titel="Rechnung Hochzeit Familie Geheim")
    seite = client.get(f"/b/{SCHLUESSEL}").get_data(as_text=True)
    assert "Geheim" not in seite and "Ihre Rechnung" in seite


def test_annahme_gilt_nur_fuer_das_gesehene_angebot(app, client, steuy, angebot):
    """Der Kunde hat die Seite offen, steuy ändert das Angebot: Die Annahme wird abgelehnt."""
    freischalten(client, AN)
    daten = {
        "entscheidung": "annehmen",
        "name": "Max Beispiel",
        "verbindlich": "ja",
        "unterschrift": unterschrift(),
        "stand": stand(client),
    }
    with app.app_context():
        db.session.get(Beleg, 2).summe_cent = 99900
        db.session.commit()
    antwort = client.post(f"/b/{AN}/entscheiden", data=daten)
    assert antwort.status_code == 422 and "geändert" in antwort.get_data(as_text=True)
    assert "angebot_entschieden" not in arten(steuy)
    # Ohne Kennzeichen (altes oder fremdes Formular) ebenso
    del daten["stand"]
    assert client.post(f"/b/{AN}/entscheiden", data=daten).status_code == 422


def test_annahme_wartet_bis_das_neue_pdf_da_ist(app, client, steuy, angebot):
    """steuy hat den Beleg schon neu gemeldet, die Datei ist noch die alte."""
    freischalten(client, AN)
    with app.app_context():
        db.session.get(Beleg, 2).pdf_sha256 = "a" * 64
        db.session.commit()
    daten = {"entscheidung": "ablehnen", "stand": stand(client)}
    antwort = client.post(f"/b/{AN}/entscheiden", data=daten)
    assert antwort.status_code == 422 and "aktualisiert" in antwort.get_data(as_text=True)


def test_annahme_meldet_die_pruefsumme_der_ausgelieferten_datei(app, client, steuy, angebot):
    from portal import krypto

    freischalten(client, AN)
    client.post(f"/b/{AN}/entscheiden", data={"entscheidung": "ablehnen", "stand": stand(client)})
    daten = ereignis(steuy, "angebot_entschieden")
    assert daten["pdf_sha256"] == krypto.sha256(client.get(f"/b/{AN}/datei/pdf").data)


def test_viele_abrufe_fuellen_die_ereignisse_nicht(app, client, steuy, rechnung):
    freischalten(client)
    for _ in range(40):
        client.get(f"/b/{SCHLUESSEL}")
    abrufe = [e["daten"] for e in steuy.ereignisse() if e["art"] == "abruf"]
    assert len(abrufe) == 1 and abrufe[0]["abrufe"] == 40 and abrufe[0]["plz_geprueft"] is True


def test_unterschrift_mit_textbloecken_wird_gesaeubert_nicht_ausgepackt():
    """Ein PNG kann gepackte Textblöcke tragen, die beim Auspacken riesig werden. Sie werden
    entfernt, bevor das Bild eingelesen wird."""
    import struct
    import zlib

    from portal import bild

    roh = base64.b64decode(unterschrift().split(",", 1)[1])

    def block(art, inhalt):
        pruef = zlib.crc32(art + inhalt) & 0xFFFFFFFF
        return struct.pack(">I", len(inhalt)) + art + inhalt + struct.pack(">I", pruef)

    bombe = block(b"zTXt", b"x\x00\x00" + zlib.compress(b"A" * 5_000_000))
    profil = block(b"iCCP", b"x\x00\x00" + zlib.compress(b"B" * 5_000_000))
    praepariert = roh[:33] + bombe + profil + roh[33:]
    sauber = bild.nur_bildbloecke(praepariert)
    assert b"zTXt" not in sauber and b"iCCP" not in sauber and len(sauber) <= len(roh)
    fertig = bild.lies_unterschrift(
        "data:image/png;base64," + base64.b64encode(praepariert).decode()
    )
    assert fertig.startswith(b"\x89PNG") and b"zTXt" not in fertig
    for kaputt in (b"GIF89a", roh[:40], roh + b"<script>"):
        if kaputt.startswith(b"\x89PNG") and kaputt.endswith(b"<script>"):
            assert bild.nur_bildbloecke(kaputt) == roh  # Angehängtes fällt weg
        else:
            with pytest.raises(ValueError):
                bild.nur_bildbloecke(kaputt)


def test_riesige_belegnummer_im_konto_ist_einfach_nicht_gefunden(app, steuy, rechnung):
    client = app.test_client()
    lege_konto_an(client, steuy)
    assert client.get("/konto/beleg/999999999999999999999999999999").status_code == 404


def test_datum_filter_haelt_auch_unsinn_aus():
    assert kunden._datum(20260101) == "" and kunden._datum("kein Datum") == ""
    assert kunden._datum("2026-03-04") == "04.03.2026" and kunden._datum(None) == ""


def test_sitzungscookie_lax_und_ueber_https_mit_host_vorsatz(app, rechnung):
    """Lax: Der Klick auf den Link in der Webmail meldet niemanden ab. „__Host-“: Das Cookie
    lässt sich von keiner Nachbarseite unterschieben."""
    from portal import create_app
    from portal.config import TestConfig

    assert app.config["SESSION_COOKIE_SAMESITE"] == "Lax"

    class Https(TestConfig):
        NUR_HTTPS = True

    sicher = create_app(Https)
    assert sicher.config["SESSION_COOKIE_NAME"] == "__Host-kundenportal"
    assert sicher.config["SESSION_COOKIE_SECURE"] is True
    antwort = sicher.test_client().get("/", base_url="https://portal.example")
    cookie = antwort.headers.get("Set-Cookie", "")
    assert "Domain=" not in cookie


def test_sperrseite_nennt_die_wartezeit(client, rechnung):
    for _ in range(5):
        freischalten(client, plz="00000")
    seite = freischalten(client).get_data(as_text=True)
    assert "15 Minuten" in seite


def test_postleitzahl_versuch_wird_vor_dem_vergleich_gezaehlt(app, client, rechnung):
    """Der Zähler steigt in einem Schritt der Datenbank und fällt nur bei richtiger Eingabe."""
    freischalten(client, plz="00000")
    with app.app_context():
        assert db.session.get(Link, "1").fehlversuche == 1
    assert freischalten(client).status_code == 302
    with app.app_context():
        assert db.session.get(Link, "1").fehlversuche == 1


def test_linkschluessel_steht_nicht_im_protokoll_der_anwendung(app, caplog):
    import logging

    with caplog.at_level(logging.ERROR, logger=app.logger.name):
        app.logger.error("Exception on %s [GET]", "/b/GeheimerSchluessel42/datei/pdf")
    text = " ".join(e.getMessage() for e in caplog.records)
    assert "GeheimerSchluessel42" not in text and "/b/***/datei/pdf" in text


def test_portal_bemerkt_nicht_eingetragenen_proxy(app, steuy, client):
    assert steuy.ruf("GET", "/sync/v1/zustand").get_json()["proxy_vermutet"] is False
    # Direkter Besucher aus dem Internet, der sich eine Adresse ausdenkt: kein Hinweis
    kopf = {"X-Portal-Gegenstelle": "93.184.216.34", "X-Portal-Vorher": "1.2.3.4"}
    client.get("/", headers=kopf, environ_base={"REMOTE_ADDR": "93.184.216.34"})
    assert steuy.ruf("GET", "/sync/v1/zustand").get_json()["proxy_vermutet"] is False
    # Verbindung aus dem eigenen Netz, die schon eine Besucheradresse mitbringt
    kopf = {"X-Portal-Gegenstelle": "10.0.0.5", "X-Portal-Vorher": "198.51.100.7"}
    client.get("/", headers=kopf, environ_base={"REMOTE_ADDR": "10.0.0.5"})
    assert steuy.ruf("GET", "/sync/v1/zustand").get_json()["proxy_vermutet"] is True


# ---------- Prüfrunde 2 ----------


def test_nur_annehmen_oder_ablehnen_ist_eine_entscheidung(app, client, steuy, angebot):
    """Fehlt die Angabe oder steht etwas anderes darin, ist das keine Ablehnung."""
    freischalten(client, AN)
    kennzeichen = stand(client)
    for wahl in (None, "Annehmen", "", "ja"):
        daten = {"stand": kennzeichen, "name": "Max", "verbindlich": "ja"}
        if wahl is not None:
            daten["entscheidung"] = wahl
        assert client.post(f"/b/{AN}/entscheiden", data=daten).status_code == 422
    assert "angebot_entschieden" not in arten(steuy)
    with app.app_context():
        assert db.session.get(Beleg, 2).entschieden is None


def test_postleitzahl_mit_laenderkennzeichen_im_beleg(client, steuy, kunde):
    lege_beleg(steuy, empfaenger_plz="D-50667")
    assert freischalten(client, plz="50668").status_code == 401
    assert freischalten(client, plz="50667").status_code == 302


def test_postleitzahl_sperre_wird_genau_einmal_gemeldet(app, client, steuy, rechnung):
    for i in range(kunden.MAX_PLZ_FEHLER + 3):
        freischalten(client, plz=str(10000 + i), environ_base={"REMOTE_ADDR": f"10.1.0.{i}"})
    assert arten(steuy).count("plz_gesperrt") == 1


def test_zaehler_bucht_in_einem_schritt(app):
    from portal import bremse

    with app.app_context():
        ergebnisse = [bremse.buche("probe", (3, 60), (5, 24 * 60)) for _ in range(6)]
        assert ergebnisse == [True, True, True, False, False, False]
        assert bremse.anzahl("probe", 60) == 3


def test_jeder_abruf_bekommt_eine_neue_ereignisnummer(app, client, steuy, rechnung):
    """Sonst sähe steuy spätere Abrufe nicht mehr, wenn es das erste Ereignis schon gelesen,
    aber noch nicht quittiert hat."""
    freischalten(client)
    client.get(f"/b/{SCHLUESSEL}")
    erste = [e["nr"] for e in steuy.ereignisse() if e["art"] == "abruf"]
    client.get(f"/b/{SCHLUESSEL}")
    zweite = [e["nr"] for e in steuy.ereignisse() if e["art"] == "abruf"]
    assert len(erste) == len(zweite) == 1 and zweite[0] > erste[0]


def test_fehlerseite_ohne_datenbank_bleibt_in_der_anwendung(app, client, rechnung, monkeypatch):
    """Scheitert auch die Fehlerseite, kommt eine schlichte Seite. Der Fehler verlässt die
    Anwendung nicht, sonst stünde die Adresse mit dem Linkschlüssel im Protokoll des Servers."""

    def kaputt():
        raise RuntimeError("Datenbank weg")

    monkeypatch.setattr(kunden, "firma_daten", kaputt)
    antwort = client.get("/b/gibt-es-nicht")
    assert antwort.status_code in (404, 500)
    assert "nicht geklappt" in antwort.get_data(as_text=True)


def test_altes_datenschema_wird_verworfen_und_neu_angelegt(tmp_path):
    """Nach einem Update mit geänderten Tabellen beginnt das Portal leer (steuy überträgt von
    selbst alles neu). Die Kennung der Installation ist danach eine andere."""
    from sqlalchemy import text

    from portal import create_app
    from portal.config import TestConfig
    from portal.modelle import Kunde, Notiz

    class Datei(TestConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'portal.sqlite'}"

    erste = create_app(Datei)
    with erste.app_context():
        db.session.add(Kunde(nummer=1, name="Alt"))
        db.session.get(Notiz, "schema").wert = "0"
        db.session.execute(text("CREATE TABLE gibt_es_nicht_mehr (x INTEGER)"))
        db.session.commit()
        db.session.remove()
        db.engine.dispose()
    zweite = create_app(Datei)
    with zweite.app_context():
        assert db.session.query(Kunde).count() == 0
        from portal import SCHEMA

        assert db.session.get(Notiz, "schema").wert == SCHEMA
        db.session.remove()
        db.engine.dispose()
    # Ein weiterer Start lässt alles stehen
    dritte = create_app(Datei)
    with dritte.app_context():
        db.session.add(Kunde(nummer=2, name="Neu"))
        db.session.commit()
        db.session.remove()
        db.engine.dispose()
    with create_app(Datei).app_context():
        assert db.session.query(Kunde).count() == 1
        db.session.remove()
        db.engine.dispose()


# ---------- Prüfrunde 3 ----------


def test_spaete_antwort_von_steuy_fuehrt_trotzdem_ins_konto(app, client, steuy, rechnung):
    """steuy antwortet erst, nachdem das Portal das Warten aufgegeben hat. Das Konto gibt es
    dann: Der Kunde soll nicht mit „Code stimmt nicht“ davorstehen."""
    from portal.modelle import Kontoantrag

    freischalten(client)
    client.post(f"/b/{SCHLUESSEL}/konto", data={"wahl": "konto"})
    client.post("/code", data={"code": "12345678"})
    with app.app_context():
        antrag = db.session.query(Kontoantrag).one()
        antrag.geprueft_seit = antrag.geprueft_seit - timedelta(seconds=120)
        db.session.commit()
    assert client.get("/code/pruefung").headers["Location"].endswith("/code")
    beantworte_konto(steuy)  # jetzt erst
    antwort = client.get("/code")
    assert antwort.headers["Location"].endswith("/code/pruefung")
    assert client.get("/code/pruefung").headers["Location"].endswith("/konto")
    assert client.get("/konto").status_code == 200


def test_neue_mailadresse_beendet_auch_das_anlegen_eines_kontos(app, client, steuy, rechnung):
    from portal.modelle import Kontoantrag
    from tests.conftest import KUNDE

    freischalten(client)
    client.post(f"/b/{SCHLUESSEL}/konto", data={"wahl": "konto"})
    steuy.ruf("PUT", "/sync/v1/kunden/10001", {**KUNDE, "email": "neu@kunde.example"})
    with app.app_context():
        assert db.session.query(Kontoantrag).count() == 0


def test_angelegt_gilt_auch_nach_einer_weiteren_eingabe(app, client, steuy, rechnung):
    """Erste Eingabe läuft im Portal ab, der Kunde tippt noch einmal, steuy beantwortet erst
    die erste mit „falsch“ und dann die zweite mit „angelegt“: Das Konto zählt."""
    from portal.modelle import Kontoantrag

    freischalten(client)
    client.post(f"/b/{SCHLUESSEL}/konto", data={"wahl": "konto"})
    client.post("/code", data={"code": "11111111"})
    with app.app_context():
        antrag = db.session.query(Kontoantrag).one()
        vorgang = antrag.vorgang
        antrag.geprueft_seit = antrag.geprueft_seit - timedelta(seconds=120)
        db.session.commit()
    client.get("/code/pruefung")  # gibt das Warten auf
    client.post("/code", data={"code": "22222222"}, environ_base={"REMOTE_ADDR": "10.7.0.1"})
    from tests.conftest import KUNDE

    steuy.ruf("PUT", "/sync/v1/kunden/10001", {**KUNDE, "konto": True})
    for ergebnis in ("falsch", "angelegt"):
        steuy.ruf("PUT", "/sync/v1/kunden/10001/konto", {"vorgang": vorgang, "ergebnis": ergebnis})
    with app.app_context():
        assert db.session.get(Kontoantrag, vorgang).status == "angelegt"
    assert client.get("/code/pruefung").headers["Location"].endswith("/konto")
