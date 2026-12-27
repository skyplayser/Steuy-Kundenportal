# Kundenportal installieren

Das Portal braucht wenig: 1 CPU, 512 MB RAM, 5 GB Platte. Es läuft in einem eigenen Container oder auf einem gemieteten Server, **nicht** im selben Container wie steuy.

## Wo es stehen soll

| Ort | Wann |
|---|---|
| **Gemieteter Server (empfohlen)** | Dein eigenes Netz bleibt nach außen ganz zu. steuy ruft von innen das Portal an, mehr braucht es nicht. |
| **Eigener Container im Heimnetz** | Du leitest nur Port 443 auf diesen Container weiter. Lege ihn in ein eigenes Netz (DMZ oder VLAN), aus dem keine Verbindung ins restliche Heimnetz erlaubt ist. |

In beiden Fällen gilt: Das Portal baut selbst keine Verbindungen auf. Du kannst ihm in der Firewall jeden ausgehenden Verkehr sperren, außer für Updates des Betriebssystems.

## 1. Installieren

Als root auf dem frischen Debian oder Ubuntu:

```sh
apt-get update && apt-get install -y git
```

```sh
git clone <Adresse dieses Repositorys> /opt/kundenportal
```

```sh
sh /opt/kundenportal/scripts/installieren.sh
```

Am Ende nennt das Skript den **Kopplungsschlüssel**. Notiere ihn im Passwortmanager.

## 2. Domain und HTTPS

Lege im DNS einen Namen an, der auf den Server zeigt (z. B. `portal.meinefirma.de`). Dann:

```sh
apt-get install -y certbot python3-certbot-nginx
```

```sh
certbot --nginx -d portal.meinefirma.de
```

certbot trägt Zertifikat und Namen in `/etc/nginx/sites-available/kundenportal` ein. Diese Datei gehört dir und bleibt bei Updates erhalten. Das Portal antwortet nur über https, über http kommt nur ein kurzer Hinweis.

## 3. Mit steuy verbinden

In steuy unter *Einstellungen → Kundenportal*:

1. Adresse des Portals eintragen (`https://portal.meinefirma.de`).
2. Kopplungsschlüssel eintragen.
3. **Verbindung prüfen** und einschalten.

Ab dann zeigen die Links in deinen E-Mails auf das Portal.

### Nur steuy an die Schnittstelle lassen (empfohlen)

Kennst du die Adresse, von der steuy das Portal erreicht (deine feste Adresse zu Hause oder im Büro), lässt nginx auf der Schnittstelle nur sie zu:

```sh
cd /opt/kundenportal && PORTAL_STEUY_ADRESSE=203.0.113.5 sh scripts/webserver-einrichten.sh
```

Die Schnittstelle ist auch ohne das geschützt (jeder Aufruf ist mit dem Kopplungsschlüssel signiert). Die Einschränkung ist eine zweite Hürde.

## Update

```sh
cd /opt/kundenportal && git pull && sh scripts/installieren.sh
```

Die `.env`, die Daten und deine nginx-Seite bleiben erhalten.

## Sicherung

Das Portal hält nur eine Kopie: Belege und Kunden schiebt steuy jederzeit neu hinein. Zu sichern lohnt sich nur die `.env`. Geht das Portal verloren, installierst du es neu, koppelst es neu und überträgst in steuy alles noch einmal. Kundenkonten legen die Kunden dann neu an.

## Wenn etwas nicht klappt

| Was du siehst | Was hilft |
|---|---|
| „Diese Seite ist nur über eine verschlüsselte Verbindung erreichbar“ | Das Portal über `https://` öffnen. Steht ein weiterer Proxy davor, muss er `X-Forwarded-Proto` weitergeben. |
| steuy meldet „Signatur abgelehnt“ | Kopplungsschlüssel prüfen. Die Uhren von steuy und Portal dürfen höchstens fünf Minuten auseinander liegen. |
| Kunden bekommen keinen Code | Die Mail verschickt steuy. Dort den Mailversand prüfen und ob steuy das Portal erreicht. |
| Kopplungsschlüssel vergessen | `cd /opt/kundenportal && docker compose exec portal cat /daten/kopplung` |
