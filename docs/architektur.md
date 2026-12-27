# Aufbau und Sicherheit des steuy-Kundenportals

Das Kundenportal ist die einzige Stelle von steuy, die offen im Internet steht. Es ist so gebaut, dass ein Einbruch ins Portal die Buchhaltung dahinter nicht erreicht.

## Grundsatz: steuy holt und bringt

```
Kunde ──https──▶ Kundenportal ◀──https── steuy (Buchhaltung, im eigenen Netz)
                 (öffentlich)            baut jede Verbindung selbst auf
```

- **Nur steuy baut Verbindungen auf.** Es schiebt freigegebene Belege ins Portal und holt ab, was Kunden dort getan haben. Das Portal kennt weder die Adresse von steuy noch Zugangsdaten dafür.
- **Das Portal ruft nie nach draußen.** Kein Mailversand, keine Abrufe, keine Datenbank außerhalb des Containers. Die Firewall darf jede Verbindung vom Portal ins eigene Netz sperren. Das Portal kann auch auf einem gemieteten Server stehen.
- **Das Portal hält nur eine Kopie** dessen, was Kunden sehen dürfen: Belege, die verschickt wurden, und für Kunden mit Konto ihre Rechnungen, Angebote und Zahlungen. Entwürfe, Ausgaben, Auswertungen und andere Kunden sind dort nie.
- **steuy traut dem Portal nicht.** Alles, was von dort kommt, ist eine Eingabe von außen: geprüft, begrenzt, nie ausgeführt. Eine Zahlungsmeldung ist nur ein Hinweis, gebucht wird in steuy von Hand. Eine Annahme gilt nur für ein Angebot, das in steuy offen ist.

### Was ein Angreifer mit einem gehackten Portal kann und was nicht

| Kann | Kann nicht |
|---|---|
| die Kopien der freigegebenen Belege lesen | steuy oder das eigene Netz erreichen |
| Kundenaktionen vortäuschen (Angebot annehmen, Zahlung melden) | Buchungen anlegen, ändern oder löschen |
| Anmeldecodes anfordern (steuy verschickt nur feste Texte an bekannte Kundenadressen, begrenzt) | Mails mit eigenem Inhalt verschicken |
| das Portal lahmlegen | die Buchhaltung lahmlegen |

Deshalb meldet steuy jede Entscheidung aus dem Portal per Mail an den Inhaber, und in steuy lässt sich das Portal mit einem Klick trennen.

## Verbindung zwischen steuy und Portal

steuy ist der Client, das Portal der Server. Alle Aufrufe unter `/sync/v1/`, nur mit gültiger Signatur.

**Koppeln:** Beim ersten Start erzeugt das Portal einen Kopplungsschlüssel (256 Bit) und zeigt ihn einmal im Protokoll des Containers. In steuy trägt man unter *Einstellungen → Kundenportal* die Adresse des Portals und diesen Schlüssel ein.

**Signatur:** Jede Anfrage trägt `X-Steuy-Zeit` (Sekunden), `X-Steuy-Einmal` (Zufallswert) und `X-Steuy-Signatur` = HMAC-SHA256 über Methode, Pfad, Zeit, Einmalwert und SHA-256 des Inhalts. Das Portal lehnt ab, was älter als fünf Minuten ist oder dessen Einmalwert es schon gesehen hat. So hilft ein mitgeschnittener Aufruf nicht.

**Aufrufe**

| Aufruf | Zweck |
|---|---|
| `PUT /sync/v1/firma` | Name, Anschrift, Kontakt, Logo, Bankverbindung, Schalter (Konten erlaubt, Anfragen erlaubt) |
| `PUT /sync/v1/kunden/<nr>` | Kunde: Nummer, Name, E-Mail, Postleitzahl, ob ein Konto erlaubt ist |
| `PUT /sync/v1/belege/<id>` | Beleg: Art, Nummer, Daten, Beträge, Status, Positionen, Zahlungen, Mahnungen, ob eine Unterschrift verlangt ist |
| `PUT /sync/v1/belege/<id>/dateien/<art>` | PDF, E-Rechnung, Mahnung (Inhalt mit Prüfsumme) |
| `PUT /sync/v1/links/<kennung>` | Kundenlink: Prüfsumme des Schlüssels, Beleg, gesperrt oder nicht |
| `DELETE …` | zurückziehen (Beleg storniert, Link gesperrt, Kunde entfernt) |
| `GET /sync/v1/ereignisse?nach=<nr>&warten=25` | wartet bis zu 25 Sekunden auf neue Ereignisse (Kunde hat etwas getan) |
| `POST /sync/v1/ereignisse/erledigt` | bis zu dieser Nummer verarbeitet |
| `GET /sync/v1/zustand` | Version, Anzahl Belege, älteste offene Ereignisnummer (für die Anzeige in steuy) |

steuy wartet in einer Schleife auf Ereignisse. So kommen Kundenaktionen nach Sekunden an, obwohl das Portal nie selbst anruft.

**Ereignisse** (vom Portal an steuy, jedes mit Zeit, Adresse des Kunden und Kennung des Links oder Kontos)

| Ereignis | Inhalt | steuy macht daraus |
|---|---|---|
| `abruf` | Beleg angesehen | Zähler am Beleg |
| `angebot_entschieden` | angenommen oder abgelehnt, Name, Nachricht, Unterschrift (PNG), Prüfsumme des PDFs | Status des Angebots, Protokoll, Mail an den Inhaber |
| `zahlung_gemeldet` | Beleg, Datum, Betrag, Hinweis | Hinweis „Kunde meldet Zahlung“, zu bestätigen |
| `anfrage` | Text einer Angebotsanfrage | Eintrag unter „Anfragen“, Mail an den Inhaber |
| `code_versenden` | Kundennummer, Code | Mail mit festem Text an die hinterlegte Adresse des Kunden |
| `konto_angelegt`, `konto_geloescht` | Kundennummer | Vermerk am Kunden |
| `plz_gesperrt` | Link nach zu vielen falschen Postleitzahlen gesperrt | Mail an den Inhaber |

## Was Kunden tun können

**Mit dem Link aus der E-Mail** (ohne Konto): Postleitzahl eingeben, Beleg mit Status ansehen, PDF und E-Rechnung laden, Zahlungsdaten mit QR-Code, bei Angeboten annehmen oder ablehnen, wenn verlangt mit Unterschrift, bei Rechnungen „Ich habe bezahlt“ melden.

**Konto oder Gast:** Sind Konten eingeschaltet und gibt es für die Kundennummer noch keins, fragt das Portal nach der Postleitzahl: Konto anlegen oder als Gast weiter. Ein Konto gibt es je Kundennummer genau einmal.

**Mit Konto:** alle eigenen Rechnungen, Angebote und Zahlungen, Angebot anfragen, Konto löschen.

**Anmelden ohne Passwort:** Der Kunde gibt seine E-Mail-Adresse ein und bekommt einen Code. Den Code erzeugt das Portal, die Mail verschickt steuy. Das Portal hat keine Mail-Zugangsdaten und speichert keine Passwörter.

## Schutz im Portal selbst

- Kundenlink: 192 Bit Zufall, im Portal liegt nur die Prüfsumme. Postleitzahl als zweite Hürde, nach 20 falschen Eingaben ist der Link dauerhaft gesperrt.
- Anmeldecode: sechs Ziffern, zehn Minuten gültig, fünf Versuche, höchstens ein neuer Code je Minute und fünf je Stunde und Adresse. Unbekannte Adressen bekommen dieselbe Antwort wie bekannte.
- Sitzung: Cookie nur über https, nicht für Skripte lesbar, nur für dieselbe Seite. Abmelden und Kontoänderungen beenden alle Sitzungen.
- Jedes Formular mit Sicherheitszeichen, strenge Inhaltsregeln (kein fremdes Skript, kein Einbetten), keine Suchmaschinen.
- Anfragen höchstens 256 kB, Unterschriften höchstens 200 kB und nur als PNG, das neu eingelesen wird. Kunden laden sonst nichts hoch.
- Dateien liegen verschlüsselt auf der Platte (Schlüssel aus der Umgebung des Containers).
- Container ohne Sonderrechte, Programm nur lesbar, kein Netz nach draußen. Davor nginx mit Bremse je Adresse.

## Was bewusst fehlt

- Keine Verwaltungsoberfläche im Portal: Alles stellt man in steuy ein.
- Keine Online-Zahlung: Das Portal zeigt die Bankdaten, bezahlt wird per Überweisung.
- Kein Zugriff des Portals auf steuy, auch nicht lesend.
