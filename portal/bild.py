"""Bilder von außen: die Unterschrift aus dem Zeichenfeld.

Ein PNG besteht aus Blöcken. Neben den Bilddaten gibt es Blöcke für Text und Farbprofile, die
gepackt sind und beim Auspacken riesig werden können. Davon kommt hier nichts durch: Vor dem
Einlesen bleiben nur die Blöcke übrig, die ein schlichtes Bild braucht.
"""

import base64
import io
import threading

from PIL import Image

# Größe der Unterschrift, wie sie im Formular ankommt (als Text kodiert). Das ganze Formular
# darf 256 kB haben; eine gezeichnete Unterschrift braucht davon einen Bruchteil.
MAX_UNTERSCHRIFT = 200 * 1024
KENNUNG = b"\x89PNG\r\n\x1a\n"
BILDBLOECKE = {b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS", b"gAMA", b"sRGB", b"pHYs"}
# Höchstens zwei Bilder gleichzeitig auspacken: Das begrenzt den Speicher unter Last
_GLEICHZEITIG = threading.BoundedSemaphore(2)


def nur_bildbloecke(daten: bytes) -> bytes:
    """Das PNG ohne alles, was kein Bild ist. Wirft ValueError, wenn es kein PNG ist."""
    if not daten.startswith(KENNUNG):
        raise ValueError("kein PNG")
    teile, stelle = [KENNUNG], len(KENNUNG)
    while stelle + 12 <= len(daten):
        laenge = int.from_bytes(daten[stelle : stelle + 4], "big")
        art = daten[stelle + 4 : stelle + 8]
        ende = stelle + 12 + laenge
        if ende > len(daten):
            break
        if art in BILDBLOECKE:
            teile.append(daten[stelle:ende])
        if art == b"IEND":
            return b"".join(teile)
        stelle = ende
    raise ValueError("unvollständiges PNG")


def lies_unterschrift(roh: str) -> bytes:
    """Die Unterschrift kommt als PNG aus dem Zeichenfeld. Sie wird neu eingelesen und neu
    gespeichert: Was kein schlichtes Bild ist, kommt nicht bis zu steuy."""
    vorsatz = "data:image/png;base64,"
    if not roh.startswith(vorsatz):
        raise ValueError("Bitte unterschreiben Sie im Feld.")
    if len(roh) > MAX_UNTERSCHRIFT:
        raise ValueError(
            "Die Unterschrift kam nicht als schlichtes Bild an. Manche Browser verfremden "
            "Zeichenfelder zum Schutz vor Wiedererkennung. Bitte schalten Sie diesen Schutz für "
            "diese Seite aus oder nehmen Sie einen anderen Browser."
        )
    try:
        daten = nur_bildbloecke(base64.b64decode(roh[len(vorsatz) :], validate=True))
        with _GLEICHZEITIG, Image.open(io.BytesIO(daten), formats=["PNG"]) as bild:
            if bild.width > 2000 or bild.height > 1000:
                raise ValueError
            bild = bild.convert("RGBA")
            # Auf Weiß legen und prüfen, dass überhaupt etwas gezeichnet wurde
            flaeche = Image.new("RGBA", bild.size, "white")
            flaeche.alpha_composite(bild)
            grau = flaeche.convert("L")
    except Exception as fehler:  # noqa: BLE001 - jede Art von kaputtem Bild
        raise ValueError("Die Unterschrift ließ sich nicht lesen. Bitte noch einmal.") from fehler
    if sum(grau.histogram()[:128]) < 150:
        raise ValueError("Bitte unterschreiben Sie im Feld.")
    puffer = io.BytesIO()
    grau.save(puffer, format="PNG", optimize=True)
    if puffer.tell() > MAX_UNTERSCHRIFT:
        raise ValueError("Die Unterschrift ist zu groß. Bitte noch einmal, mit weniger Strichen.")
    return puffer.getvalue()
