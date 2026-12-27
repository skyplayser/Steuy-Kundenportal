"""Der Kopplungsschlüssel zwischen steuy und dem Portal.

Ohne Angabe in der Umgebung erzeugt das Portal beim ersten Start einen Schlüssel und legt ihn im
Datenordner ab (nur für den eigenen Nutzer lesbar). Diesen Schlüssel trägt man in steuy ein. Wer
ihn kennt, kann Belege ins Portal schieben und Ereignisse abholen. Deshalb steht er nie in einer
Antwort des Portals und nie im Protokoll: Protokolle werden aufgehoben und weitergereicht.
"""

import os
import secrets
from pathlib import Path

from flask import Flask

MIN_LAENGE = 32


def lade(app: Flask) -> str:
    fest = (app.config.get("KOPPLUNG") or "").strip()
    if fest:
        if len(fest) < MIN_LAENGE or len(set(fest)) < 10:
            raise RuntimeError(
                f"PORTAL_KOPPLUNG ist zu kurz oder zu einfach (mindestens {MIN_LAENGE} zufällige "
                "Zeichen). Am besten "
                "weglassen: Das Portal erzeugt dann selbst einen Schlüssel."
            )
        return fest
    datei = Path(app.config["DATEN"]) / "kopplung"
    if datei.is_file():
        schluessel = datei.read_text(encoding="ascii").strip()
        if len(schluessel) >= MIN_LAENGE:
            return schluessel
    schluessel = secrets.token_urlsafe(32)
    datei.parent.mkdir(parents=True, exist_ok=True)
    # Erst anlegen mit engen Rechten, dann schreiben: nie auch nur kurz für andere lesbar
    kennung = os.open(datei, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(kennung, 0o600)  # auch wenn die Datei schon mit weiteren Rechten da war
    with os.fdopen(kennung, "w", encoding="ascii") as ziel:
        ziel.write(schluessel + "\n")
    app.logger.warning(
        "Neuer Kopplungsschlüssel für steuy erzeugt. Anzeigen mit: "
        "docker compose exec portal cat /daten/kopplung (liegt in %s)",
        datei,
    )
    return schluessel
