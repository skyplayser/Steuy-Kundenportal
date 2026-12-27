"""Füllt ein lokal laufendes Portal mit erfundenen Beispieldaten, so wie steuy es täte.

Aufruf:  uv run python scripts/beispieldaten.py http://localhost:5090 <Kopplungsschlüssel>
Nur zum Ansehen und Entwickeln. Die Links stehen am Ende in der Ausgabe.
"""

import hashlib
import hmac
import json
import secrets
import sys
import time
import urllib.request
from datetime import date, timedelta


def sha256(daten: bytes) -> str:
    return hashlib.sha256(daten).hexdigest()


def ruf(basis, schluessel, methode, pfad, daten=None, roh=None, typ="application/json", kopf=None):
    inhalt = roh if roh is not None else (json.dumps(daten).encode() if daten is not None else b"")
    zeit, einmal = str(int(time.time())), secrets.token_urlsafe(18)
    weg, _, abfrage = pfad.partition("?")
    name = (kopf or {}).get("X-Steuy-Name", "")
    # Signiert: Methode, Pfad, Abfrage, Zeit, Einmalwert, Prüfsumme des Inhalts, Typ, Dateiname
    text = "\n".join([methode, weg, abfrage, zeit, einmal, sha256(inhalt), typ, name])
    anfrage = urllib.request.Request(basis + pfad, data=inhalt or None, method=methode)  # noqa: S310
    anfrage.add_header("Content-Type", typ)
    anfrage.add_header("X-Steuy-Zeit", zeit)
    anfrage.add_header("X-Steuy-Einmal", einmal)
    anfrage.add_header("X-Steuy-Inhalt", sha256(inhalt))
    anfrage.add_header(
        "X-Steuy-Signatur", hmac.new(schluessel.encode(), text.encode(), hashlib.sha256).hexdigest()
    )
    for name, wert in (kopf or {}).items():
        anfrage.add_header(name, wert)
    with urllib.request.urlopen(anfrage, timeout=10) as antwort:  # noqa: S310
        return json.loads(antwort.read())


def nur_zum_ausprobieren(basis: str) -> None:
    """Die Beispiellinks haben feste, bekannte Schlüssel. Auf einem Portal im Internet wären
    das offene Türen: Das Skript arbeitet deshalb nur gegen ein Portal auf diesem Rechner."""
    import ipaddress
    import urllib.parse

    host = urllib.parse.urlsplit(basis).hostname or ""
    try:
        adresse = ipaddress.ip_address(host)
        # dieser Rechner selbst, oder das abgeschottete Netz des Containers (docker-compose.yml)
        lokal = adresse.is_loopback or adresse in ipaddress.ip_network("172.31.250.0/29")
    except ValueError:
        lokal = host == "localhost"
    if not lokal:
        sys.exit(
            "Beispieldaten gibt es nur für ein Portal auf diesem Rechner (feste Linkschlüssel)."
        )


def main() -> None:
    basis, schluessel = sys.argv[1].rstrip("/"), sys.argv[2]
    nur_zum_ausprobieren(basis)
    heute = date.today()
    pdf = b"%PDF-1.4\n% Beispiel\n%%EOF\n"
    ruf(basis, schluessel, "PUT", "/sync/v1/firma", {
        "name": "Musterwerkstatt", "inhaber": "Erika Mustermann", "strasse": "Hauptstraße 1",
        "plz": "12345", "ort": "Musterstadt", "email": "kontakt@musterwerkstatt.example",
        "telefon": "0123 456789", "iban": "DE02120300000000202051", "bic": "BYLADEM1001",
        "kontoinhaber": "Erika Mustermann",
        "impressum": "Musterwerkstatt\nErika Mustermann\nHauptstraße 1\n12345 Musterstadt",
        "datenschutz": "Wir speichern nur, was für Ihre Belege nötig ist.",
        "konten_erlaubt": True, "anfragen_erlaubt": True, "plz_abfrage": True,
    })  # fmt: skip
    ruf(basis, schluessel, "PUT", "/sync/v1/kunden/10001", {
        "name": "Max Beispiel", "email": "max@kunde.example", "plz": "50667", "konto_erlaubt": True,
    })  # fmt: skip
    position = {
        "typ": "artikel", "bezeichnung": "Fotoshooting", "beschreibung": "halber Tag, vor Ort",
        "menge": "1", "einheit": "Stk.", "einzelpreis_cent": 45000, "betrag_cent": 45000,
    }  # fmt: skip
    belege = [
        (1, "rechnung", "RE-2026-0042", "offen", 45000, 45000, {}),
        (2, "angebot", "AN-2026-0007", "offen", 45000, 0, {"unterschrift_verlangt": True}),
        (3, "rechnung", "RE-2026-0031", "bezahlt", 12000, 0, {
            "zahlungen": [{"datum": (heute - timedelta(days=20)).isoformat(), "betrag_cent": 12000,
                           "art": "Überweisung"}],
        }),
    ]  # fmt: skip
    for nr, art, nummer, status, summe, offen, mehr in belege:
        ruf(basis, schluessel, "PUT", f"/sync/v1/belege/{nr}", {
            "art": art, "nummer": nummer, "titel": "Angebot" if art == "angebot" else "Rechnung",
            "kundennummer": 10001, "datum": (heute - timedelta(days=nr * 3)).isoformat(),
            "faellig_am": (heute + timedelta(days=10)).isoformat() if art == "rechnung" else None,
            "gueltig_bis": (heute + timedelta(days=30)).isoformat() if art == "angebot" else None,
            "summe_cent": summe, "offen_cent": offen, "zu_zahlen_cent": offen, "status": status,
            "empfaenger_name": "Max Beispiel", "empfaenger_plz": "50667",
            "verwendungszweck": nummer, "positionen": [{**position, "einzelpreis_cent": summe,
                                                         "betrag_cent": summe}],
            "hinweis": "Gemäß § 19 UStG wird keine Umsatzsteuer berechnet.",
            "pdf_sha256": sha256(pdf), **mehr,
        })  # fmt: skip
        ruf(basis, schluessel, "PUT", f"/sync/v1/belege/{nr}/dateien/pdf", roh=pdf,
            typ="application/pdf", kopf={"X-Steuy-Name": f"{nummer}.pdf"})  # fmt: skip
        link = f"beispiel-link-{nr}-0123456789abcdef"
        ruf(basis, schluessel, "PUT", f"/sync/v1/links/{nr}", {
            "schluessel_hash": sha256(("kundenlink\x00" + link).encode()), "beleg_id": nr,
        })  # fmt: skip
        print(f"{nummer}: {basis}/b/{link}   (Postleitzahl 50667)")


if __name__ == "__main__":
    main()
