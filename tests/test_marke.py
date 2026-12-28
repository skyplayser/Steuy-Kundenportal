"""Farben aus dem Logo: immer lesbar, nie etwas anderes als Zahlen in der Formatvorlage."""

import io
import re

import pytest
from PIL import Image

from portal import marke


def _logo(farbe, grund=None) -> bytes:
    bild = Image.new("RGBA", (120, 60), grund or (0, 0, 0, 0))
    bild.paste(farbe, (20, 15, 100, 45))
    puffer = io.BytesIO()
    bild.save(puffer, format="PNG")
    return puffer.getvalue()


@pytest.mark.parametrize(
    "farbe",
    [
        "#c5e04f",
        "#ff0000",
        "#000080",
        "#ffcc00",
        "#ff88cc",
        "#0f7c80",
        "#777777",
        "#000000",
        "#fff",
    ],
)
def test_farben_sind_immer_lesbar(farbe):
    m = marke.aus_logo(_logo(farbe))
    assert marke.kontrast(m.knopf, m.knopf_text) >= 4.5
    assert marke.kontrast(m.hell, m.hell_text) >= 4.5
    assert marke.kontrast(m.hell, m.tinte_zwei) >= 4.5
    assert marke.kontrast(m.tief, marke.WEISS) >= 4.5


def test_hauptfarbe_kommt_aus_dem_logo():
    assert marke.aus_logo(_logo("#c5e04f")).knopf == (197, 224, 79)
    # Schwarz-Weiß, kaputt oder gar kein Logo: Petrol
    ohne = marke.aus_logo(None).knopf
    assert marke.aus_logo(_logo("#000000")).knopf == ohne
    assert marke.aus_logo(b"kein Bild").knopf == ohne


def test_helles_freigestelltes_logo_braucht_keine_unterlage():
    assert marke.aus_logo(_logo("#c5e04f")).logo_frei
    assert not marke.aus_logo(_logo("#101010")).logo_frei
    assert not marke.aus_logo(_logo("#c5e04f", "white")).logo_frei


def test_formatvorlage_enthaelt_nur_zahlen(client, steuy):
    steuy.ruf("PUT", "/sync/v1/firma/logo", roh=_logo("#c5e04f"), typ="image/png")
    antwort = client.get("/marke.css")
    assert antwort.status_code == 200 and antwort.mimetype == "text/css"
    text = antwort.get_data(as_text=True)
    assert re.fullmatch(r":root\{(--m-[a-z-]+:\d{1,3} \d{1,3} \d{1,3};){7}\}\n", text)
    assert "--m-knopf:197 224 79;" in text


def test_seiten_kommen_ohne_eingebettete_formate_aus(client):
    """Die CSP lässt weder „style“ noch „script“ in der Seite zu: Es bliebe wirkungslos."""
    for weg in ("/", "/anmelden", "/impressum", "/gibt-es-nicht"):
        seite = client.get(weg).get_data(as_text=True)
        assert " style=" not in seite and "<style" not in seite and "<script>" not in seite
