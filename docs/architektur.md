# Aufbau und Sicherheit des steuy-Kundenportals

Das Kundenportal ist die einzige Stelle von steuy, die offen im Internet steht. Es ist so gebaut, dass ein Einbruch ins Portal die Buchhaltung dahinter nicht erreicht.

## Grundsatz: steuy holt und bringt

```
Kunde ──https──▶ Kundenportal ◀──https── steuy (Buchhaltung, im eigenen Netz)
                 (öffentlich)            baut jede Verbindung selbst auf
```

- **Nur steuy baut Verbindungen auf.** Es schiebt freigegebene Belege ins Portal und holt ab, was Kunden dort getan haben. Das Portal hat keine Zugangsdaten für steuy und braucht dessen Adresse nicht. (Der Webserver davor sieht sie bei jedem Abgleich, und wer `/sync/` auf die Adresse von steuy beschränkt, trägt sie dort ein. Das ist die Adresse, unter der steuy ins Internet geht, kein Zugang.)
- **Das Portal ruft nie nach draußen, und es kann es auch nicht.** Kein Mailversand, keine Abrufe, keine Datenbank außerhalb des Containers. Der Container hängt in einem abgeschotteten Netz ohne Weg ins Internet oder ins eigene Netz; erreichbar ist er nur für den Webserver auf demselben Rechner. Das Portal kann auch auf einem gemieteten Server stehen.
- **Das Portal hält nur eine Kopie** dessen, was Kunden sehen dürfen: Belege mit einem Kundenlink (er entsteht in steuy mit dem Versand, schon beim Öffnen des Versanddialogs, oder von Hand) und für Kunden mit Konto ihre Rechnungen, Angebote und Zahlungen. Entwürfe, Ausgaben, Auswertungen und andere Kunden sind dort nie.
- **steuy traut dem Portal nicht.** Alles, was von dort kommt, ist eine Eingabe von außen: geprüft, begrenzt, nie ausgeführt. Eine Zahlungsmeldung ist nur ein Hinweis, gebucht wird in steuy von Hand. Eine Annahme gilt nur für ein Angebot, das in steuy offen ist.

### Was ein Angreifer mit einem gehackten Portal kann und was nicht

| Kann | Kann nicht |
|---|---|
| die Kopien der freigegebenen Belege lesen | steuy oder das eigene Netz erreichen |
| Kundenaktionen vortäuschen (Angebot annehmen, Zahlung melden) | Buchungen anlegen, ändern oder löschen |
| Anmeldecodes anfordern (steuy verschickt nur feste Texte an bekannte Kundenadressen, begrenzt) | Mails an Kunden mit eigenem Inhalt verschicken. (Mails an den Inhaber zitieren, was ein Kunde eingetippt hat, als Zitat gekennzeichnet.) |
| sehen, was im Portal liegt: Belege mit Kundenlink und die Belege von Kunden mit Konto | ein Kundenkonto vortäuschen, um an die übrigen Belege eines Kunden zu kommen |
| das Portal lahmlegen | die Buchhaltung lahmlegen |

Deshalb meldet steuy jede übernommene Entscheidung und jedes neue Kundenkonto per Mail an den Inhaber, und in steuy lässt sich das Portal mit einem Klick trennen (steuy leert es dabei). Wird ein Portal neu verbunden, leert steuy es vor der ersten Übertragung: Dort bleibt nichts liegen, was steuy nicht selbst hingelegt hat.

Meldungen nimmt steuy nur zu Kunden an, die es selbst ins Portal gelegt hat. Eine Kundennummer zu erraten bringt nichts.

Für alles, was aus dem Portal kommt, hat steuy eigene Obergrenzen je Kunde, je Beleg und insgesamt. Ein Portal in fremder Hand kann steuy deshalb weder mit Mails noch mit Daten fluten; kommen sehr viele ungültige Meldungen, hält steuy die Verbindung an und sagt dem Inhaber Bescheid. Jeder Aufruf von steuy hat eine harte Gesamtfrist: Ein Portal, das nicht oder nur tröpfelnd antwortet, hält in steuy nichts auf.

## Verbindung zwischen steuy und Portal

steuy ist der Client, das Portal der Server. Alle Aufrufe unter `/sync/v1/`, nur mit gültiger Signatur.

**Koppeln:** Beim ersten Start erzeugt das Portal einen Kopplungsschlüssel (256 Bit) und legt ihn in seinem Datenordner ab. Er steht in keinem Protokoll und in keiner Antwort des Portals; anzeigen lässt er sich nur auf dem Rechner selbst (`docker compose exec portal cat /daten/kopplung`). Neuer Schlüssel: Datei löschen, Portal neu starten, in steuy neu eintragen. In steuy trägt man unter *Einstellungen → Kundenportal* die Adresse des Portals und diesen Schlüssel ein.

**Signatur:** Jede Anfrage trägt `X-Steuy-Zeit` (Sekunden), `X-Steuy-Einmal` (Zufallswert), `X-Steuy-Inhalt` (SHA-256 des Inhalts) und `X-Steuy-Signatur`. Die Signatur ist HMAC-SHA256 über acht Zeilen: Methode, Pfad, Abfrage (der Teil nach dem `?`), Zeit, Einmalwert, Prüfsumme des Inhalts, Inhaltstyp und Dateiname (`X-Steuy-Name`). Das Portal lehnt ab, was älter als fünf Minuten ist oder dessen Einmalwert es schon gesehen hat. So hilft ein mitgeschnittener Aufruf nicht.

Geprüft wird in dieser Reihenfolge: erst die Signatur allein aus den Kopfzeilen, dann erst wird der Inhalt gelesen und mit der signierten Prüfsumme verglichen. Wer nicht steuy ist, bekommt 401, ohne dass das Portal Daten annimmt oder etwas speichert. Eine Sperre nach Fehlversuchen gibt es hier bewusst nicht: Der Schlüssel ist nicht zu erraten, eine Sperre träfe aber steuy selbst, sobald jemand unter derselben Adresse Unsinn schickt. Die Menge der Aufrufe bremst der Webserver.

**Aufrufe**

| Aufruf | Zweck |
|---|---|
| `PUT /sync/v1/firma` | Name, Anschrift, Kontakt, Logo, Bankverbindung, Schalter (Konten erlaubt, Anfragen erlaubt) |
| `PUT /sync/v1/kunden/<nr>` | Kunde: Nummer, Name, E-Mail, Postleitzahl, ob ein Konto erlaubt ist und ob es eins gibt (`konto`) |
| `PUT /sync/v1/kunden/<nr>/konto` | Antwort auf die Eingabe des Konto-Codes: angelegt oder falsch |
| `DELETE /sync/v1/alles` | steuy trennt die Verbindung: Das Portal löscht alles, was von steuy kam, und alle Konten |
| `PUT /sync/v1/belege/<id>` | Beleg: Art, Nummer, Daten, Beträge, Status, Positionen, Zahlungen, Mahnungen, ob eine Unterschrift verlangt ist |
| `PUT /sync/v1/belege/<id>/dateien/<art>` | PDF, E-Rechnung, Mahnung |
| `DELETE /sync/v1/belege/<id>/vermerke` | steuy hat eine Annahme oder Zahlungsmeldung nicht übernommen: Vermerk löschen, der Kunde kann neu entscheiden |
| `PUT /sync/v1/links/<kennung>` | Kundenlink: Prüfsumme des Schlüssels, Beleg, gesperrt oder nicht |
| `DELETE …` | zurückziehen (Beleg storniert, Link gesperrt, Kunde entfernt) |
| `GET /sync/v1/ereignisse?nach=<nr>&warten=25` | wartet bis zu 25 Sekunden auf neue Ereignisse (Kunde hat etwas getan) |
| `POST /sync/v1/ereignisse/erledigt` | bis zu dieser Nummer verarbeitet |
| `GET /sync/v1/zustand` | Version, Kennung der Installation, Anzahl Belege, Kunden, Konten, Links und offener Ereignisse, Hinweis auf einen nicht eingetragenen Reverse Proxy |

Ereignisnummern steigen immer weiter und werden nie zweimal vergeben, auch nicht nachdem erledigte Ereignisse gelöscht sind. Mit den Ereignissen nennt das Portal die Kennung seiner Installation und die höchste vergebene Nummer: Wurde es neu aufgesetzt oder ein älterer Stand zurückgespielt, merkt steuy das und überträgt alles neu bzw. liest von vorn.

Der Beleg trägt auch den Stand der Zahlungsmeldung in steuy (`zahlungsmeldung`: offen, bestaetigt, verworfen). So verschwindet „Zahlung gemeldet“ wieder, wenn steuy die Zahlung gebucht oder nicht gefunden hat.

steuy wartet in einer Schleife auf Ereignisse. So kommen Kundenaktionen nach Sekunden an, obwohl das Portal nie selbst anruft.

**Ereignisse** (vom Portal an steuy, jedes mit Zeit, Adresse des Kunden und Kennung des Links oder Kontos)

| Ereignis | Inhalt | steuy macht daraus |
|---|---|---|
| `abruf` | Beleg angesehen, wie oft, ob mit Postleitzahl (je Link wartet höchstens eins) | Zähler am Beleg |
| `angebot_entschieden` | angenommen oder abgelehnt, Name, Nachricht, Unterschrift (PNG), Summe und Prüfsumme des PDFs, das das Portal dem Kunden ausgeliefert hat | Status des Angebots, Protokoll, Mail an den Inhaber. Passt die Prüfsumme nicht zum Angebot in steuy, gilt die Annahme nicht. |
| `zahlung_gemeldet` | Beleg, Datum, Betrag, Hinweis | Hinweis „Kunde meldet Zahlung“, zu bestätigen |
| `anfrage` | Text einer Angebotsanfrage | Eintrag unter „Anfragen“, Mail an den Inhaber |
| `code_versenden` (Anmelden) | Kundennummer, Code, gültig bis, ob der Browser bekannt ist | Mail mit festem Text an die hinterlegte Adresse des Kunden. Abgelaufene Codes liefert das Portal nicht mehr aus, und steuy verschickt sie nicht. |
| `code_versenden` (Konto anlegen) | Kundennummer, gültig bis, **kein Code** | steuy erzeugt den Code selbst, merkt sich seine Prüfsumme und verschickt ihn |
| `konto_bestaetigen` | Kundennummer, was der Kunde eingetippt hat, Kennung des Vorgangs | steuy prüft die Eingabe (fünf Versuche je Code), legt bei Treffer das Konto an und antwortet dem Portal |
| `konto_geloescht` | Kundennummer: Der Kunde hat sein Konto gelöscht | Vermerk am Kunden, seine übrigen Belege verschwinden aus dem Portal |
| `plz_gesperrt` | Link nach zu vielen falschen Postleitzahlen gesperrt | Mail an den Inhaber |

## Was Kunden tun können

**Mit dem Link aus der E-Mail** (ohne Konto): Postleitzahl eingeben, Beleg mit Status ansehen, PDF und E-Rechnung laden, Zahlungsdaten mit QR-Code, bei Angeboten annehmen oder ablehnen, wenn verlangt mit Unterschrift, bei Rechnungen „Ich habe bezahlt“ melden.

**Konto oder Gast:** Sind Konten eingeschaltet und gibt es für die Kundennummer noch keins, fragt das Portal nach der Postleitzahl: Konto anlegen oder als Gast weiter. Ein Konto gibt es je Kundennummer genau einmal.

**Mit Konto:** alle eigenen Rechnungen, Angebote und Zahlungen, Angebot anfragen, Konto löschen.

**Anmelden ohne Passwort:** Der Kunde gibt seine E-Mail-Adresse ein und bekommt einen Code. Den Code erzeugt das Portal, die Mail verschickt steuy. Das Portal hat keine Mail-Zugangsdaten und speichert keine Passwörter.

**Konto anlegen:** Hier erzeugt und prüft steuy den Code, nicht das Portal. Ein neues Konto öffnet dem Portal alle Belege dieses Kunden, auch die nie verschickten. Das darf nur geschehen, wenn wirklich der Kunde vor dem Bildschirm sitzt, also jemand, der die Mail an die hinterlegte Adresse lesen kann. Das Portal kennt den Code nie: Es reicht nur weiter, was der Kunde eintippt, und zeigt für ein, zwei Sekunden „Wir prüfen Ihren Code“, bis steuy geantwortet hat. Es gilt immer nur der neueste Code, mit fünf Eingaben. Ob es zu einem Kunden ein Konto gibt, bestimmt allein steuy und teilt es dem Portal mit jedem Kundenstand mit. Nach einer Neuinstallation des Portals sind die Konten deshalb von selbst wieder da.

## Schutz im Portal selbst

- Kundenlink: 192 Bit Zufall, im Portal liegt nur die Prüfsumme. Postleitzahl als zweite Hürde, nach 20 falschen Eingaben ist der Link dauerhaft gesperrt. Gefragt wird die Postleitzahl des Belegs, sonst die des Kunden. Kennt steuy zu beiden keine, gibt es keine Abfrage: Dann schützt allein der Link.
- Anmeldecode: acht Ziffern, zehn Minuten gültig. Er gilt nur in dem Browser, der ihn angefordert hat, und verträgt fünf Eingaben, gezählt in einem Schritt der Datenbank, bevor verglichen wird. Je Kunde gibt es höchstens einen neuen Code je Minute, fünf je Stunde und zehn am Tag. steuy hat zusätzlich eigene Grenzen für alle Kunden zusammen (getrennt für Anmeldung von neuen Geräten, von bekannten Geräten und für neue Konten). Wer raten will, hat damit höchstens fünfzig Versuche am Tag bei hundert Millionen Möglichkeiten.
- Falsche Eingaben treffen nur den eigenen Code. Wer bloß die E-Mail-Adresse eines Kunden kennt, kann ihn so nicht aussperren. Er kann die Codes für **neue** Geräte für den Tag aufbrauchen (der Kunde bekommt dann bis zu zehn unerwünschte Mails). Ein Browser, der bei diesem Kunden schon angemeldet war, hat eigene Grenzen und kommt weiter hinein, im Portal wie beim Mailversand in steuy. Ein neu angeforderter Code macht einen noch gültigen älteren nicht wertlos.
- Unbekannte Adressen bekommen dieselbe Antwort, denselben nächsten Schritt und dasselbe Cookie wie bekannte. Im Cookie steht bei der Anmeldung keine Kundennummer und nie ein Kundenlink.
- Sitzung: Cookie nur über https, nicht für Skripte lesbar, mit dem Vorsatz `__Host-` (keine Nachbarseite kann es unterschieben), SameSite=Lax (der Klick aus der Webmail meldet niemanden ab). Abmelden, eine neue E-Mail-Adresse und das Zurückziehen des Kontos beenden alle Sitzungen; ein neu angelegtes Konto macht kein altes Cookie wieder gültig. Mit einer neuen E-Mail-Adresse gilt auch kein Browser mehr als „schon einmal angemeldet“.
- Angebot annehmen: Die Annahme gilt nur für genau den Stand, den der Kunde vor sich hatte (Summe und PDF). Hat sich das Angebot inzwischen geändert, wird sie abgelehnt.
- Jedes Formular mit Sicherheitszeichen, strenge Inhaltsregeln (kein fremdes Skript, kein Einbetten), keine Suchmaschinen.
- Anfragen höchstens 256 kB, Unterschriften darin höchstens rund 150 kB und nur als PNG. Vor dem Einlesen bleiben nur die Bildblöcke übrig (keine gepackten Texte oder Farbprofile), danach wird das Bild neu gespeichert. Kunden laden sonst nichts hoch.
- Alles, was steuy schickt, wird auf Typ und Länge geprüft; das Logo wird neu kodiert. Aus dem Logo leitet das Portal auch seine Farben ab (`portal/marke.py`): Hauptfarbe, dazu passende Schrift- und Hintergrundfarben mit geprüftem Kontrast. In die Formatvorlage `/marke.css` gelangen nur Zahlen. Ohne Logo oder bei einem Logo ohne Farbe gilt Petrol.
- PDFs, E-Rechnungen und Mahnungen liegen verschlüsselt in der Datenbank. Der Schlüssel dazu steht in der `.env` auf demselben Rechner: Das schützt eine gestohlene Datenbankdatei oder Sicherung ohne `.env`, nicht vor jemandem, der den ganzen Rechner übernommen hat. Namen, Adressen, Positionen, das Logo und noch nicht abgeholte Ereignisse (darunter bis zur Abholung Anmeldecodes und Unterschriften) liegen unverschlüsselt in der Datenbank.
- Container ohne Sonderrechte, Programm nur lesbar, höchstens 512 MB Speicher, in einem abgeschotteten Netz ohne Weg nach draußen und ohne veröffentlichten Port. Den eigenen Rechner (nginx, ssh) erreicht der Container weiterhin; deshalb gehört das Portal auf einen eigenen Container oder Server, auf dem sonst nichts läuft.
- Davor nginx: Bremse je Adresse für Formulare, Seiten und den Abgleich, kleine Größengrenzen, Kundenlinks in keinem Protokoll. Besucheradressen von einem Reverse Proxy gelten nur, wenn er ausdrücklich eingetragen ist.

## Updates des Portals

Das Portal hält nur eine Kopie. Ändern sich mit einer neuen Version seine Tabellen, verwirft es beim Start den alten Bestand und beginnt leer. steuy bemerkt das an der neuen Kennung der Installation und überträgt von selbst alles noch einmal, auch welche Kunden ein Konto haben. Kunden müssen sich danach nur neu anmelden. Schon verschickte Links funktionieren weiter. Der Kopplungsschlüssel liegt in einer eigenen Datei und bleibt.

## Was bewusst fehlt

- Keine Verwaltungsoberfläche im Portal: Alles stellt man in steuy ein.
- Keine Online-Zahlung: Das Portal zeigt die Bankdaten, bezahlt wird per Überweisung.
- Kein Zugriff des Portals auf steuy, auch nicht lesend.
