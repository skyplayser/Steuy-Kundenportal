# steuy-Kundenportal

Das Kundenportal zu [steuy](https://github.com/faolan-exe/Steuy), der selbst gehosteten Buchhaltung für Kleinunternehmer. Kunden öffnen hier ihre Belege, nehmen Angebote an, unterschreiben und melden Zahlungen. Das Portal läuft **getrennt von der Buchhaltung**: Es ist die einzige Stelle, die offen im Internet steht, und ein Einbruch ins Portal erreicht steuy nicht.

> Status: frühe Fassung. Das Portal ist gebaut und getestet, die Anbindung in steuy folgt.

## Was Kunden können

- **Beleg per Link:** Den Link aus der E-Mail öffnen, Postleitzahl eingeben, Rechnung oder Angebot mit Status ansehen, PDF und E-Rechnung laden.
- **Bezahlen:** QR-Code für die Banking-App, IBAN und Verwendungszweck zum Kopieren. Mit „Ich habe bezahlt“ Bescheid geben, dass das Geld unterwegs ist. Als bezahlt gilt die Rechnung erst, wenn du den Eingang in steuy bestätigst.
- **Angebot annehmen oder ablehnen**, auf Wunsch mit Unterschrift im Zeichenfeld (Finger, Stift oder Maus).
- **Kundenkonto, wenn du es einschaltest:** Nach der Postleitzahl wählt der Kunde „Konto anlegen“ oder „als Gast fortfahren“. Mit Konto sieht er alle Rechnungen, Angebote und Zahlungen und kann ein Angebot anfragen. Ein Konto gibt es je Kundennummer genau einmal.
- **Anmelden ohne Passwort:** E-Mail-Adresse eingeben, Code aus der Mail eintippen.

## Warum getrennt

```
Kunde ──https──▶ Kundenportal ◀──https── steuy (im eigenen Netz)
```

- **Nur steuy baut Verbindungen auf.** Es schiebt freigegebene Belege ins Portal und holt ab, was Kunden getan haben. Das Portal kennt weder die Adresse von steuy noch Zugangsdaten dafür und ruft nie nach draußen.
- **Im Portal liegt nur eine Kopie** dessen, was Kunden sehen dürfen. Keine Entwürfe, keine Ausgaben, keine Auswertungen.
- **steuy traut dem Portal nicht.** Was von dort kommt, wird geprüft wie jede Eingabe von außen. Eine Zahlungsmeldung ist nur ein Hinweis, gebucht wird in steuy.
- Das Portal hat **keine Mail-Zugangsdaten und keine Passwörter**. Anmeldecodes verschickt steuy.

Die Firewall darf jede Verbindung vom Portal ins eigene Netz sperren. Das Portal kann auch auf einem gemieteten Server stehen. Einzelheiten: [docs/architektur.md](docs/architektur.md).

## Installieren

Auf einem frischen Debian oder Ubuntu (eigener Container oder gemieteter Server), als root:

```sh
git clone <Adresse dieses Repositorys> /opt/kundenportal
```

```sh
sh /opt/kundenportal/scripts/installieren.sh
```

Das Skript installiert Docker und nginx, erzeugt die Zugangsdaten, baut und startet das Portal und sagt am Ende, wie du den **Kopplungsschlüssel** anzeigst. Den trägst du zusammen mit der Adresse des Portals in steuy ein (*Einstellungen → Kundenportal*). Schritt für Schritt: [docs/installation.md](docs/installation.md).

## Entwickeln

```sh
uv sync
```

```sh
uv run pytest
```

Lokal ansehen mit erfundenen Beispieldaten:

```sh
SECRET_KEY=$(python3 -c "import secrets; print(secrets.token_hex(32))") PORTAL_KOPPLUNG=kopplung-nur-lokal-zum-ansehen-0123456789 PORTAL_NUR_HTTPS=0 uv run flask --app 'portal:create_app()' run --port 5090
```

```sh
uv run python scripts/beispieldaten.py http://localhost:5090 kopplung-nur-lokal-zum-ansehen-0123456789
```

## Lizenz

[PolyForm Shield 1.0.0](LICENSE), wie steuy.

Idee und Konzeption: skyplayser. Umsetzung mit Claude AI.
