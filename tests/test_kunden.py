"""Was Kunden tun: Beleg per Link, Angebot annehmen und unterschreiben, Zahlung melden, Konto."""

import base64
import re
import time
from datetime import date, timedelta

import pytest

from portal import kunden
from portal.modelle import Beleg, Code, Ereignis, Konto, Link, db
from tests.conftest import PDF, SCHLUESSEL, freischalten, lege_beleg, unterschrift

AN = "angebot-" + SCHLUESSEL


def arten(steuy):
    return [e["art"] for e in steuy.ereignisse()]


def ereignis(steuy, art):
    return next(e["daten"] for e in steuy.ereignisse() if e["art"] == art)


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
    antwort = client.post(
        f"/b/{AN}/entscheiden",
        data={
            "entscheidung": "annehmen",
            "name": "Max  Beispiel",
            "kommentar": "Gern im Januar",
            "verbindlich": "ja",
            "unterschrift": unterschrift(),
        },
    )
    assert antwort.status_code == 302
    daten = ereignis(steuy, "angebot_entschieden")
    assert daten["entscheidung"] == "angenommen" and daten["name"] == "Max Beispiel"
    assert (
        daten["beleg_id"] == 2 and daten["link"] == "2" and daten["kommentar"] == "Gern im Januar"
    )
    bild = base64.b64decode(daten["unterschrift"])
    assert bild.startswith(b"\x89PNG") and len(bild) < kunden.MAX_UNTERSCHRIFT
    assert daten["pdf_sha256"] and daten["adresse"]
    seite = client.get(f"/b/{AN}").get_data(as_text=True)
    assert "Angenommen" in seite and "Angebot annehmen</button>" not in seite
    # Ein zweites Mal geht nicht
    client.post(f"/b/{AN}/entscheiden", data={"entscheidung": "ablehnen"})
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
    client.post(f"/b/{AN}/entscheiden", data={"entscheidung": "annehmen", **daten})
    assert meldung in client.get(f"/b/{AN}").get_data(as_text=True)
    assert "angebot_entschieden" not in arten(steuy)


def test_angebot_ablehnen_ohne_unterschrift(client, steuy, angebot):
    freischalten(client, AN)
    client.post(f"/b/{AN}/entscheiden", data={"entscheidung": "ablehnen"})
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


def lege_konto_an(client, steuy):
    assert freischalten(client).headers["Location"].endswith(f"/b/{SCHLUESSEL}/konto")
    seite = client.get(f"/b/{SCHLUESSEL}/konto").get_data(as_text=True)
    assert "Kundenkonto anlegen" in seite and "Als Gast fortfahren" in seite
    assert "max@kunde.example" not in seite and "m••@kunde.example" in seite
    antwort = client.post(f"/b/{SCHLUESSEL}/konto", data={"wahl": "konto"})
    assert antwort.headers["Location"].endswith("/code")
    daten = ereignis(steuy, "code_versenden")
    assert daten["kundennummer"] == 10001 and re.fullmatch(r"\d{6}", daten["code"])
    return daten["code"]


def test_konto_anlegen_nach_dem_link(app, client, steuy, rechnung):
    code = lege_konto_an(client, steuy)
    assert (
        client.post("/code", data={"code": "000000" if code != "000000" else "111111"}).status_code
        == 401
    )
    antwort = client.post("/code", data={"code": f"{code[:3]} {code[3:]}"})
    assert antwort.status_code == 302 and antwort.headers["Location"].endswith(f"/b/{SCHLUESSEL}")
    assert "konto_angelegt" in arten(steuy)
    seite = client.get("/konto").get_data(as_text=True)
    assert "Kundennummer 10001" in seite and "RE-2026-0042" in seite and "offen 119,00" in seite
    with app.app_context():
        assert db.session.get(Konto, 10001) is not None and db.session.query(Code).count() == 0


def test_als_gast_fortfahren(client, steuy, rechnung):
    freischalten(client)
    antwort = client.post(f"/b/{SCHLUESSEL}/konto", data={"wahl": "gast"})
    assert antwort.headers["Location"].endswith(f"/b/{SCHLUESSEL}")
    assert "code_versenden" not in arten(steuy)
    assert client.get("/konto").status_code == 302


def test_konto_gibt_es_je_kundennummer_nur_einmal(app, client, steuy, rechnung):
    client.post("/code", data={"code": lege_konto_an(client, steuy)})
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


def anmelden(client, steuy, email="max@kunde.example"):
    vorher = len([e for e in steuy.ereignisse() if e["art"] == "code_versenden"])
    antwort = client.post("/anmelden", data={"email": email})
    codes = [e["daten"]["code"] for e in steuy.ereignisse() if e["art"] == "code_versenden"]
    return antwort, (codes[-1] if len(codes) > vorher else None)


def mit_konto(app, steuy):
    """Ein Kunde mit Konto, abgemeldet. Die Bremse für neue Codes ist zurückgesetzt."""
    client = app.test_client()
    client.post("/code", data={"code": lege_konto_an(client, steuy)})
    client.post("/abmelden")
    with app.app_context():
        from portal.modelle import Versuch

        db.session.query(Versuch).delete()
        db.session.commit()
    steuy.ruf("POST", "/sync/v1/ereignisse/erledigt", {"bis": steuy.ereignisse()[-1]["nr"]})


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
    assert fremd_client.post("/code", data={"code": "123456"}).status_code == 401


def test_kunde_ohne_konto_bekommt_keinen_anmeldecode(app, steuy, rechnung):
    _, code = anmelden(app.test_client(), steuy)
    assert code is None


def test_fuenf_falsche_codes_verbrauchen_den_code(app, steuy, rechnung):
    mit_konto(app, steuy)
    client = app.test_client()
    _, code = anmelden(client, steuy)
    falsch = "000000" if code != "000000" else "111111"
    for _ in range(5):
        assert client.post("/code", data={"code": falsch}).status_code == 401
    assert client.post("/code", data={"code": code}).status_code == 401
    assert client.get("/konto").status_code == 302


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
