"""Was das Portal speichert: nur die Kopie dessen, was Kunden sehen dürfen, dazu Konten,
Anmeldecodes und die Ereignisse, die steuy noch abholen muss."""

import secrets
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Basis(DeclarativeBase):
    pass


db = SQLAlchemy(model_class=Basis)


def jetzt() -> datetime:
    return datetime.now(UTC)


def heute() -> date:
    """Der heutige Tag in Deutschland. Der Container läuft in UTC: Ohne das wäre kurz nach
    Mitternacht noch „gestern“, und eine heutige Überweisung läge „in der Zukunft“."""
    return datetime.now(ZoneInfo("Europe/Berlin")).date()


def mit_zone(wert: datetime | None) -> datetime | None:
    """SQLite gibt Zeiten ohne Zone zurück. Gespeichert wird immer UTC."""
    if wert is not None and wert.tzinfo is None:
        return wert.replace(tzinfo=UTC)
    return wert


class Firma(db.Model):
    """Genau eine Zeile: Wer hinter dem Portal steht, und was eingeschaltet ist."""

    __tablename__ = "firma"

    id: Mapped[int] = mapped_column(primary_key=True)
    daten: Mapped[dict] = mapped_column(JSON, default=dict)
    logo: Mapped[bytes | None] = mapped_column(LargeBinary)
    logo_mime: Mapped[str | None] = mapped_column(String(30))
    konten_erlaubt: Mapped[bool] = mapped_column(Boolean, default=False)
    anfragen_erlaubt: Mapped[bool] = mapped_column(Boolean, default=False)
    plz_abfrage: Mapped[bool] = mapped_column(Boolean, default=True)
    aktualisiert_am: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Kunde(db.Model):
    __tablename__ = "kunde"

    nummer: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    email: Mapped[str | None] = mapped_column(String(254), index=True)
    plz: Mapped[str | None] = mapped_column(String(10))
    konto_erlaubt: Mapped[bool] = mapped_column(Boolean, default=False)


class Beleg(db.Model):
    """Rechnung, Angebot, Korrektur oder Lieferschein, so wie steuy ihn freigegeben hat."""

    __tablename__ = "beleg"

    id: Mapped[int] = mapped_column(primary_key=True)  # die Nummer des Belegs in steuy
    kundennummer: Mapped[int | None] = mapped_column(ForeignKey("kunde.nummer"), index=True)
    art: Mapped[str] = mapped_column(String(20))
    nummer: Mapped[str] = mapped_column(String(40))
    titel: Mapped[str] = mapped_column(String(120), default="")
    datum: Mapped[date | None] = mapped_column(Date)
    faellig_am: Mapped[date | None] = mapped_column(Date)
    gueltig_bis: Mapped[date | None] = mapped_column(Date)
    summe_cent: Mapped[int] = mapped_column(Integer, default=0)
    offen_cent: Mapped[int] = mapped_column(Integer, default=0)
    zu_zahlen_cent: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(20))
    empfaenger_name: Mapped[str] = mapped_column(String(200), default="")
    empfaenger_plz: Mapped[str | None] = mapped_column(String(10))
    verwendungszweck: Mapped[str] = mapped_column(String(140), default="")
    hinweis: Mapped[str] = mapped_column(String(600), default="")  # z. B. § 19 UStG
    bezug: Mapped[str] = mapped_column(String(40), default="")  # Korrektur: Nummer der Rechnung
    positionen: Mapped[list] = mapped_column(JSON, default=list)
    zahlungen: Mapped[list] = mapped_column(JSON, default=list)
    mahnungen: Mapped[list] = mapped_column(JSON, default=list)
    unterschrift_verlangt: Mapped[bool] = mapped_column(Boolean, default=False)
    pdf_sha256: Mapped[str | None] = mapped_column(String(64))
    # Was der Kunde hier getan hat, bis steuy es bestätigt (dann steht es im Status)
    entschieden: Mapped[str | None] = mapped_column(String(12))
    entschieden_am: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    zahlung_gemeldet_am: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # steuy hat die gemeldete Zahlung nicht gefunden: Der Kunde sieht einen Hinweis und kann
    # erneut melden
    zahlung_nicht_gefunden: Mapped[bool] = mapped_column(Boolean, default=False)
    aktualisiert_am: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    dateien: Mapped[list["Datei"]] = relationship(
        back_populates="beleg", cascade="all, delete-orphan"
    )
    links: Mapped[list["Link"]] = relationship(back_populates="beleg", cascade="all, delete-orphan")
    kunde: Mapped[Kunde | None] = relationship()


class Datei(db.Model):
    """PDF, E-Rechnung oder Mahnung zu einem Beleg. Der Inhalt liegt verschlüsselt."""

    __tablename__ = "datei"
    __table_args__ = (UniqueConstraint("beleg_id", "art", name="datei_je_art"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    beleg_id: Mapped[int] = mapped_column(ForeignKey("beleg.id", ondelete="CASCADE"), index=True)
    art: Mapped[str] = mapped_column(String(30))  # pdf, xml, mahnung-<nr>
    name: Mapped[str] = mapped_column(String(200))
    mime: Mapped[str] = mapped_column(String(60))
    sha256: Mapped[str] = mapped_column(String(64))
    # Erst laden, wenn die Datei wirklich ausgeliefert wird (nicht bei jeder Belegseite)
    inhalt: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)

    beleg: Mapped[Beleg] = relationship(back_populates="dateien")


class Link(db.Model):
    """Persönlicher Link zu genau einem Beleg. Gespeichert ist nur die Prüfsumme."""

    __tablename__ = "link"

    kennung: Mapped[str] = mapped_column(String(40), primary_key=True)  # Kennung aus steuy
    schluessel_hash: Mapped[str] = mapped_column(String(64), unique=True)
    beleg_id: Mapped[int] = mapped_column(ForeignKey("beleg.id", ondelete="CASCADE"), index=True)
    gesperrt: Mapped[bool] = mapped_column(Boolean, default=False)
    fehlversuche: Mapped[int] = mapped_column(Integer, default=0)
    abrufe: Mapped[int] = mapped_column(Integer, default=0)

    beleg: Mapped[Beleg] = relationship(back_populates="links")


class Konto(db.Model):
    """Kundenkonto: je Kundennummer höchstens eins. Kein Passwort, Anmeldung per Code."""

    __tablename__ = "konto"

    kundennummer: Mapped[int] = mapped_column(ForeignKey("kunde.nummer"), primary_key=True)
    angelegt_am: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=jetzt)
    zuletzt_am: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Zählt hoch, wenn alle Sitzungen enden sollen (Abmelden, neue Adresse). Beginnt zufällig:
    # Wird ein Konto gelöscht und neu angelegt, gilt kein Cookie des alten wieder.
    sitzung_version: Mapped[int] = mapped_column(Integer, default=lambda: secrets.randbits(30))
    # Daran hängt, welche Browser als „schon einmal angemeldet“ gelten. Ein neuer Wert (neue
    # E-Mail-Adresse, neu angelegtes Konto) macht alle bisherigen wieder zu Fremden.
    geraete_wert: Mapped[str] = mapped_column(String(32), default=lambda: secrets.token_hex(16))

    kunde: Mapped[Kunde] = relationship()


class Code(db.Model):
    """Einmalcode für die Anmeldung. Hier liegt nur die Prüfsumme. Der Code selbst steht bis
    zur Abholung durch steuy im Ereignis „code_versenden“ und wird danach gelöscht. (Den Code
    für ein neues Konto erzeugt steuy, siehe Kontoantrag.)"""

    __tablename__ = "code"

    id: Mapped[int] = mapped_column(primary_key=True)
    zweck: Mapped[str] = mapped_column(String(12))  # anmelden, konto
    kundennummer: Mapped[int] = mapped_column(Integer, index=True)
    code_hash: Mapped[str] = mapped_column(String(64))
    # Prüfsumme des Kennzeichens im Browser, der den Code angefordert hat: Der Code gilt nur
    # dort, und falsche Eingaben verbrauchen nur die Versuche dieses einen Codes.
    sitzung: Mapped[str] = mapped_column(String(64), index=True, default="")
    gueltig_bis: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    versuche: Mapped[int] = mapped_column(Integer, default=0)
    erstellt_am: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=jetzt)


class Kontoantrag(db.Model):
    """Ein Kunde legt gerade ein Konto an. Den Code dafür erzeugt, verschickt und prüft steuy:
    Das Portal kennt ihn nie und reicht nur weiter, was der Kunde eintippt. So kann auch ein
    Portal in fremder Hand kein Konto vortäuschen, und ein Konto öffnet alle Belege des Kunden.
    Hier steht nur, wie weit der Vorgang ist."""

    __tablename__ = "kontoantrag"

    vorgang: Mapped[str] = mapped_column(String(40), primary_key=True)
    kundennummer: Mapped[int] = mapped_column(Integer, index=True)
    erstellt_am: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=jetzt)
    gueltig_bis: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    eingaben: Mapped[int] = mapped_column(Integer, default=0)
    # offen: wartet auf die Eingabe. pruefung: steuy prüft. angelegt, falsch: Antwort von steuy.
    status: Mapped[str] = mapped_column(String(10), default="offen")
    geprueft_seit: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Ereignis(db.Model):
    """Was Kunden getan haben. steuy holt die Ereignisse ab und meldet sie als erledigt."""

    __tablename__ = "ereignis"
    # Nummern werden nie zweimal vergeben, auch nicht nach dem Löschen erledigter Ereignisse.
    # steuy merkt sich die letzte verarbeitete Nummer: Eine wiederverwendete ginge verloren.
    __table_args__ = {"sqlite_autoincrement": True}

    nr: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    art: Mapped[str] = mapped_column(String(30))
    # Wen es betrifft, zum Wiederfinden (z. B. um einen überholten Code zurückzuziehen)
    kundennummer: Mapped[int | None] = mapped_column(Integer, index=True)
    link: Mapped[str | None] = mapped_column(String(40), index=True)
    daten: Mapped[dict] = mapped_column(JSON, default=dict)
    zeit: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=jetzt)
    erledigt: Mapped[bool] = mapped_column(Boolean, default=False, index=True)


class Versuch(db.Model):
    """Zähler für Fehlversuche (Postleitzahl, Code, Anmeldung) und Bremsen."""

    __tablename__ = "versuch"

    id: Mapped[int] = mapped_column(primary_key=True)
    kennzahl: Mapped[str] = mapped_column(String(64), index=True)
    zeit: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=jetzt, index=True)


class Einmalwert(db.Model):
    """Schon gesehene Einmalwerte der Aufrufe von steuy (Schutz vor Wiederholung)."""

    __tablename__ = "einmalwert"

    wert: Mapped[str] = mapped_column(String(64), primary_key=True)
    zeit: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=jetzt, index=True)


class Notiz(db.Model):
    """Kleine Werte des Portals selbst, z. B. der Stand des Datenschemas."""

    __tablename__ = "notiz"

    name: Mapped[str] = mapped_column(String(40), primary_key=True)
    wert: Mapped[str] = mapped_column(Text)
