"""Farben der Firma aus ihrem Logo: So sieht jedes Portal nach der Firma aus, ohne dass jemand
etwas einstellen muss. Aus dem Logo kommen nur Zahlen, nie Text: In die Formatvorlage kann
darüber nichts Fremdes gelangen."""

import colorsys
import hashlib
import io
from dataclasses import dataclass
from functools import lru_cache

from PIL import Image

Farbe = tuple[int, int, int]
PETROL: Farbe = (15, 124, 128)  # ohne Logo oder bei einem Logo ohne Farbe
WEISS: Farbe = (255, 255, 255)
FAECHER = 36  # Farbkreis in Schritten von 10 Grad


@dataclass(frozen=True)
class Marke:
    knopf: Farbe  # Flächen auf hellem Grund, so nah am Logo wie möglich
    knopf_text: Farbe
    hell: Farbe  # auf der dunklen Bühne gut zu sehen
    hell_text: Farbe
    tief: Farbe  # Schrift und Links auf Weiß gut zu lesen
    tinte: Farbe  # fast schwarz, mit einem Hauch der Firmenfarbe
    tinte_zwei: Farbe
    logo_frei: bool  # Logo steht ohne weiße Unterlage auf der dunklen Bühne
    kennung: str  # ändert sich mit dem Logo, damit Browser nichts Altes zeigen

    def css(self) -> str:
        werte = {
            "knopf": self.knopf,
            "knopf-text": self.knopf_text,
            "hell": self.hell,
            "hell-text": self.hell_text,
            "tief": self.tief,
            "tinte": self.tinte,
            "tinte-zwei": self.tinte_zwei,
        }
        zeilen = "".join(f"--m-{n}:{r} {g} {b};" for n, (r, g, b) in werte.items())
        return f":root{{{zeilen}}}\n"


def _leuchtkraft(farbe: Farbe) -> float:
    teile = [
        w / 12.92 if (w := kanal / 255) <= 0.04045 else ((w + 0.055) / 1.055) ** 2.4
        for kanal in farbe
    ]
    return 0.2126 * teile[0] + 0.7152 * teile[1] + 0.0722 * teile[2]


def kontrast(eine: Farbe, andere: Farbe) -> float:
    """Verhältnis nach WCAG, 1 bis 21. Ab 4,5 ist normale Schrift gut lesbar."""
    hell, dunkel = sorted((_leuchtkraft(eine), _leuchtkraft(andere)), reverse=True)
    return (hell + 0.05) / (dunkel + 0.05)


def _aus_hls(ton: float, helligkeit: float, kraft: float) -> Farbe:
    r, g, b = colorsys.hls_to_rgb(ton, helligkeit, kraft)
    return round(r * 255), round(g * 255), round(b * 255)


def _bis_lesbar(farbe: Farbe, grund: Farbe, ziel: float, schritt: float) -> Farbe:
    """Macht eine Farbe heller oder dunkler, bis sie sich vom Grund genug abhebt."""
    ton, helligkeit, kraft = colorsys.rgb_to_hls(*(k / 255 for k in farbe))
    while kontrast(farbe, grund) < ziel and 0 < helligkeit < 1:
        helligkeit = min(1.0, max(0.0, helligkeit + schritt))
        farbe = _aus_hls(ton, helligkeit, kraft)
    return farbe


def _hauptfarbe(punkte: list[tuple[int, int, int, int]]) -> Farbe | None:
    """Die kräftigste Farbe des Logos. Grau, Schwarz und Weiß zählen nicht."""
    faecher: list[list[float]] = [[0.0, 0.0, 0.0, 0.0] for _ in range(FAECHER)]
    farbig = 0
    for r, g, b, _ in punkte:
        ton, saettigung, wert = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
        if saettigung < 0.25 or wert < 0.2:
            continue
        farbig += 1
        gewicht = saettigung * wert
        fach = faecher[int(ton * FAECHER) % FAECHER]
        for stelle, zahl in enumerate((gewicht, r * gewicht, g * gewicht, b * gewicht)):
            fach[stelle] += zahl
    if not punkte or farbig < len(punkte) * 0.02:
        return None
    gewicht, r, g, b = max(faecher, key=lambda fach: fach[0])
    return round(r / gewicht), round(g / gewicht), round(b / gewicht)


@lru_cache(maxsize=4)
def aus_logo(logo: bytes | None) -> Marke:
    punkte: list[tuple[int, int, int, int]] = []
    alle = 1
    if logo:
        try:
            with Image.open(io.BytesIO(logo), formats=["PNG", "JPEG"]) as bild:
                klein = bild.convert("RGBA")
                klein.thumbnail((160, 160))
            roh = klein.tobytes()
            alle = len(roh) // 4
            punkte = [
                (roh[i], roh[i + 1], roh[i + 2], roh[i + 3])
                for i in range(0, len(roh), 4)
                if roh[i + 3] > 128
            ]
        except Exception:  # noqa: BLE001 - ohne lesbares Logo gilt die Grundfarbe
            punkte = []
    farbe = _hauptfarbe(punkte) or PETROL
    ton, _, kraft = colorsys.rgb_to_hls(*(k / 255 for k in farbe))
    tinte = _aus_hls(ton, 0.055, min(kraft, 0.28))
    schrift = tinte if kontrast(tinte, farbe) >= kontrast(WEISS, farbe) else WEISS
    # Freigestellt und hell genug: Dann braucht das Logo auf der dunklen Bühne keine Unterlage
    sichtbar = sum(1 for p in punkte if kontrast(p[:3], tinte) >= 3)
    frei = bool(punkte) and len(punkte) < alle * 0.9 and sichtbar >= len(punkte) * 0.9
    return Marke(
        knopf=_bis_lesbar(farbe, schrift, 4.5, 0.02 if schrift == tinte else -0.02),
        knopf_text=schrift,
        hell=_bis_lesbar(farbe, tinte, 6, 0.02),
        hell_text=tinte,
        tief=_bis_lesbar(farbe, WEISS, 5, -0.02),
        tinte=tinte,
        tinte_zwei=_aus_hls(ton, 0.115, min(kraft, 0.3)),
        logo_frei=frei,
        kennung=hashlib.sha256(logo or b"ohne").hexdigest()[:12],
    )
