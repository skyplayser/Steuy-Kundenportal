"""Zähler für Fehlversuche: Postleitzahl, Anmeldecode, Signatur, Code-Anforderung."""

from datetime import timedelta

from sqlalchemy import delete, func, insert, literal, select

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


def buche(kennzahl: str, *grenzen: tuple[int, int]) -> bool:
    """Zählt einen Vorgang, wenn er noch unter allen Grenzen liegt (Anzahl, Minuten), in einem
    einzigen Schritt der Datenbank. Prüfen und Zählen getrennt ließe bei vielen gleichzeitigen
    Aufrufen mehr durch als erlaubt."""
    nun = jetzt()
    db.session.execute(delete(Versuch).where(Versuch.zeit < nun - timedelta(days=1)))
    unter_allen = [
        select(func.count())
        .select_from(Versuch)
        .where(Versuch.kennzahl == kennzahl, Versuch.zeit >= nun - timedelta(minutes=minuten))
        .scalar_subquery()
        < grenze
        for grenze, minuten in grenzen
    ]
    zeile = select(literal(kennzahl, Versuch.kennzahl.type), literal(nun, Versuch.zeit.type)).where(
        *unter_allen
    )
    gebucht = db.session.execute(insert(Versuch).from_select(["kennzahl", "zeit"], zeile)).rowcount
    db.session.commit()
    return bool(gebucht)
