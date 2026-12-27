# Kundenportal installieren

Das Portal braucht wenig: 1 CPU, 1 GB RAM, 5 GB Platte. Es läuft in einem eigenen Container oder auf einem gemieteten Server, auf dem sonst nichts läuft, und **nicht** im selben Container wie steuy.

## Wo es stehen soll

| Ort | Wann |
|---|---|
| **Gemieteter Server (empfohlen)** | Dein eigenes Netz bleibt nach außen ganz zu. steuy ruft von innen das Portal an, mehr braucht es nicht. |
| **Eigener Container im Heimnetz** | Du leitest die Ports 443 und 80 auf diesen Container weiter (80 braucht certbot für das Zertifikat; Besucher werden von dort nur auf https umgeleitet). Lege ihn in ein eigenes Netz (DMZ oder VLAN), aus dem keine Verbindung ins restliche Heimnetz erlaubt ist. |

Das Portal selbst baut keine Verbindungen auf und kann es auch nicht: Sein Container hängt in einem abgeschotteten Netz. Der Rechner darum herum braucht nach draußen nur, was Updates und das Zertifikat brauchen (Paketquellen des Betriebssystems, Docker Hub, ghcr.io, PyPI, Let's Encrypt). Alles andere darfst du in der Firewall sperren, vor allem jede Verbindung ins eigene Netz.

## 1. Installieren

Als root auf dem frischen Debian oder Ubuntu:

```sh
apt-get update && apt-get install -y git
```

```sh
git clone https://github.com/skyplayser/Steuy-Kundenportal.git /opt/kundenportal
```

```sh
sh /opt/kundenportal/scripts/installieren.sh
```

## 2. Domain und HTTPS

Lege im DNS einen Namen an, der auf den Server zeigt (z. B. `portal.meinefirma.de`). Dann:

```sh
apt-get install -y certbot python3-certbot-nginx
```

```sh
certbot --nginx -d portal.meinefirma.de
```

```sh
sh /opt/kundenportal/scripts/webserver-einrichten.sh
```

certbot trägt Zertifikat und Namen in `/etc/nginx/sites-available/kundenportal` ein. Diese Datei gehört dir und bleibt bei Updates erhalten. Der dritte Befehl sorgt dafür, dass auch die Umleitung von http auf https keine Kundenlinks protokolliert. Das Portal antwortet nur über https, über http kommt nur ein kurzer Hinweis.

Das Portal ist für den üblichen Port 443 gedacht.

### Steht ein Reverse Proxy davor?

Läuft vor diesem Rechner ein Reverse Proxy (z. B. Nginx Proxy Manager, Traefik, Caddy), der das Zertifikat hält und hierher weiterleitet, trägst du seine Adresse ein:

```sh
PORTAL_PROXY_ADRESSE=10.0.0.5 sh /opt/kundenportal/scripts/webserver-einrichten.sh
```

Ohne diese Angabe glaubt nginx niemandem, der eine Besucheradresse mitschickt. Das ist Absicht: Sonst könnte sich jeder im eigenen Netz als beliebige Adresse ausgeben. Mit einem Proxy davor sähen dann aber alle Besucher gleich aus und teilten sich die Bremsen, und das Portal hielte die Verbindung für unverschlüsselt. steuy zeigt unter *Einstellungen → Kundenportal* einen Hinweis, wenn das Portal einen nicht eingetragenen Proxy bemerkt. Der Proxy muss `X-Forwarded-For` und `X-Forwarded-Proto` setzen (die genannten tun das von sich aus).

Die Angabe bleibt bei Updates erhalten. Zurücknehmen: `PORTAL_PROXY_ADRESSE=kein`.

## 3. Mit steuy verbinden

Den Kopplungsschlüssel zeigt auf dem Rechner des Portals:

```sh
cd /opt/kundenportal && docker compose exec portal cat /daten/kopplung
```

Er steht absichtlich in keinem Protokoll und in keiner Ausgabe der Installation. Behandle ihn wie ein Passwort.

In steuy unter *Einstellungen → Kundenportal*:

1. Adresse des Portals eintragen (`https://portal.meinefirma.de`).
2. Kopplungsschlüssel eintragen.
3. **Verbindung prüfen** und einschalten.

Ab dann zeigen die Links in deinen E-Mails auf das Portal.

### Nur steuy an die Schnittstelle lassen (empfohlen)

Kennst du die Adresse, unter der steuy ins Internet geht (deine feste Adresse zu Hause oder im Büro), lässt nginx auf der Schnittstelle nur sie zu. Mehrere Adressen oder Netze trennst du mit Komma (z. B. IPv4 und IPv6):

```sh
PORTAL_STEUY_ADRESSE=203.0.113.5,2001:db8:1::/64 sh /opt/kundenportal/scripts/webserver-einrichten.sh
```

Die Schnittstelle ist auch ohne das geschützt (jeder Aufruf ist mit dem Kopplungsschlüssel signiert). Die Einschränkung ist eine zweite Hürde. Sie bleibt bei Updates erhalten. Aufheben: `PORTAL_STEUY_ADRESSE=alle`.

## Update

```sh
cd /opt/kundenportal && git pull && sh scripts/installieren.sh
```

Die `.env`, die Daten, deine nginx-Seite und die Angaben zu Proxy und steuy-Adresse bleiben erhalten. Das Update holt auch das Grundabbild (Python, Debian) frisch.

## Neuer Kopplungsschlüssel

Wenn der Schlüssel in falsche Hände gekommen sein könnte:

```sh
cd /opt/kundenportal && docker compose exec portal rm /daten/kopplung && docker compose restart portal
```

Danach den neuen Schlüssel anzeigen (siehe oben) und in steuy eintragen. Der alte gilt sofort nicht mehr.

## Sicherung

Das Portal hält nur eine Kopie: Belege und Kunden schiebt steuy jederzeit neu hinein. Zu sichern lohnt sich nur die `.env`. Geht das Portal verloren, installierst du es neu, koppelst es neu, und steuy überträgt von selbst alles noch einmal, auch welche Kunden ein Konto haben. Kunden müssen sich danach nur neu anmelden.

## Wenn etwas nicht klappt

| Was du siehst | Was hilft |
|---|---|
| „Diese Seite ist nur über eine verschlüsselte Verbindung erreichbar“ | Das Portal über `https://` öffnen. Steht ein Reverse Proxy davor, seine Adresse eintragen (siehe oben). |
| steuy meldet „Signatur abgelehnt“ | Kopplungsschlüssel prüfen. Die Uhren von steuy und Portal dürfen höchstens fünf Minuten auseinander liegen. |
| steuy meldet „lässt diese Adresse nicht zu“ | `PORTAL_STEUY_ADRESSE` stimmt nicht mit der Adresse überein, unter der steuy ankommt. Mit einem Reverse Proxy davor zuerst dessen Adresse eintragen. |
| Kunden bekommen keinen Code | Die Mail verschickt steuy. Dort den Mailversand prüfen und ob steuy das Portal erreicht. |
| Das Portal startet nicht: „Pool overlaps“ oder „Address already in use“ | Das abgeschottete Netz 172.31.250.0/29 ist auf dem Rechner schon vergeben. In der `.env` `PORTAL_NETZ` und `PORTAL_ADRESSE` auf ein freies Netz setzen und die Installation wiederholen. |
| Der Rechner hat kein IPv6, nginx startet nicht | In `/etc/nginx/sites-available/kundenportal` die Zeile mit `listen [::]` entfernen. |
