"""Zähler für Fehlversuche: Postleitzahl, Anmeldecode, Signatur, Code-Anforderung."""

from datetime import timedelta

from sqlalchemy import delete, func, select

from portal.modelle import Versuch, db, jetzt


def anzahl(kennzahl: str, minuten: int) -> int:
    seit = jetzt() - timedelta(minutes=minuten)
    return db.session.scalar(
        select(func.count())
        .select_from(Versuch)
        .where(Versuch.kennzahl == kennzahl, Versuch.zeit >= seit)
    )


def gesperrt(kennzahl: str, grenze: int, minuten: int) -> bool:
    return anzahl(kennzahl, minuten) >= grenze


def merke(kennzahl: str) -> None:
    """Einen Versuch zählen (ohne Commit). Räumt nebenbei auf, was älter als ein Tag ist."""
    db.session.execute(delete(Versuch).where(Versuch.zeit < jetzt() - timedelta(days=1)))
    db.session.add(Versuch(kennzahl=kennzahl))
