#!/bin/sh
# Richtet nginx vor dem Kundenportal ein. Als root ausführen:  sh scripts/webserver-einrichten.sh
# Die Installation (scripts/installieren.sh) ruft es selbst auf, wiederholen schadet nicht.
#
# Was es einstellt:
#   - Bremse je Adresse: wenige abgeschickte Formulare je Minute (Postleitzahl, Code, Anmeldung).
#   - Kunden dürfen nur kleine Anfragen schicken. Groß darf nur steuy über /sync/ schicken,
#     und mit PORTAL_STEUY_ADRESSE=<Adresse von steuy> lässt nginx dort nur diese Adresse zu.
#   - Der Schlüssel aus Kundenlinks (/b/…) steht nicht im Zugriffsprotokoll.
#   - Steht ein Reverse Proxy aus dem eigenen Netz davor, gilt die Adresse, die er meldet.
# Die eigene Seite (sites-available/kundenportal) mit server_name und Zertifikat bleibt.
set -eu

NGINX="${NGINX_ORDNER:-/etc/nginx}"
NGINX_BIN="${NGINX_BIN:-nginx}"
APP="${PORTAL_APP:-127.0.0.1:8010}"
PORT="${PORTAL_PORT:-80}"
PROTOKOLL="${NGINX_PROTOKOLL:-/var/log/nginx/kundenportal.log}"
STEUY="${PORTAL_STEUY_ADRESSE:-}"
SEITE="$NGINX/sites-available/kundenportal"
ALLGEMEIN="$NGINX/conf.d/kundenportal.conf"
WEITER="$NGINX/snippets/kundenportal-weiterleitung.conf"
ORTE="$NGINX/snippets/kundenportal.conf"

fehler() {
    echo "FEHLER: $1" >&2
    exit 1
}

command -v "$NGINX_BIN" > /dev/null 2>&1 || fehler "nginx ist nicht installiert."
case "$STEUY" in
    "" | *[!0-9a-fA-F.:/]*) [ -z "$STEUY" ] || fehler "PORTAL_STEUY_ADRESSE ist keine Adresse." ;;
esac
mkdir -p "$NGINX/conf.d" "$NGINX/snippets" "$NGINX/sites-available" "$NGINX/sites-enabled"

SICHER="$(mktemp -d)"
trap 'rm -rf "$SICHER"' EXIT
for datei in "$SEITE" "$ALLGEMEIN" "$WEITER" "$ORTE"; do
    [ -f "$datei" ] && cp -p "$datei" "$SICHER/$(echo "$datei" | tr '/' '_')"
done
STANDARD_ENTFERNT=""
LINK_ANGELEGT=""
zurueck() {
    for datei in "$SEITE" "$ALLGEMEIN" "$WEITER" "$ORTE"; do
        alt="$SICHER/$(echo "$datei" | tr '/' '_')"
        if [ -f "$alt" ]; then cp -p "$alt" "$datei"; else rm -f "$datei"; fi
    done
    [ -n "$LINK_ANGELEGT" ] && rm -f "$NGINX/sites-enabled/kundenportal"
    [ -n "$STANDARD_ENTFERNT" ] &&
        ln -sf "$NGINX/sites-available/default" "$NGINX/sites-enabled/default"
    return 0
}

cat > "$ALLGEMEIN" << 'EOF'
# Kundenportal: von scripts/webserver-einrichten.sh geschrieben, wird beim Wiederholen ersetzt.

# Eigenes Netz: Nur von hier darf ein vorgeschalteter Reverse Proxy Angaben machen.
geo $realip_remote_addr $portal_netz_intern {
    default 0;
    10.0.0.0/8 1;
    172.16.0.0/12 1;
    192.168.0.0/16 1;
    127.0.0.0/8 1;
    100.64.0.0/10 1;
    ::1/128 1;
    fc00::/7 1;
}
map "$portal_netz_intern:$http_x_forwarded_proto" $portal_schema {
    default $scheme;
    "1:https" https;
}

# Bremsen je Absender. Bei IPv6 zählt das Netz eines Anschlusses.
map $remote_addr $portal_absender {
    default $remote_addr;
    "~^(?<portal_netz>(?:[0-9a-f]{1,4}:){4})" $portal_netz;
}
map $request_method $portal_absender_post {
    default "";
    POST $portal_absender;
}
limit_req_zone $portal_absender_post zone=portal_formulare:10m rate=20r/m;
limit_req_zone $portal_absender zone=portal_allgemein:10m rate=20r/s;
limit_conn_zone $portal_absender zone=portal_verbindungen:10m;

# Der Schlüssel eines Kundenlinks gehört nicht ins Protokoll.
map $request_uri $portal_adresse {
    default $request_uri;
    "~^/b/[^/?]+(?<portal_rest>.*)$" "/b/***$portal_rest";
}
log_format kundenportal '$remote_addr - [$time_local] "$request_method $portal_adresse" '
                        '$status $body_bytes_sent "$http_user_agent"';
EOF

cat > "$WEITER" << EOF
# Kundenportal: von scripts/webserver-einrichten.sh geschrieben.
proxy_pass http://$APP;
proxy_http_version 1.1;
proxy_set_header Host \$host;
# Nur die geprüfte Adresse weitergeben, nie eine vom Besucher mitgeschickte Liste
proxy_set_header X-Forwarded-For \$remote_addr;
proxy_set_header X-Forwarded-Proto \$portal_schema;
proxy_read_timeout 60s;
EOF

if [ -n "$STEUY" ]; then
    ZUGANG="    allow $STEUY;
    deny all;"
else
    ZUGANG="    # Mit PORTAL_STEUY_ADRESSE=<Adresse von steuy> nur diese Adresse zulassen"
fi
if [ "$PROTOKOLL" = "off" ] || grep -q '^access_log off;' "$ORTE" 2> /dev/null; then
    PROTOKOLLZEILE="access_log off;"
else
    PROTOKOLLZEILE="access_log $PROTOKOLL kundenportal;"
fi
cat > "$ORTE" << EOF
# Kundenportal: von scripts/webserver-einrichten.sh geschrieben, wird beim Wiederholen ersetzt.
# Eingebunden in den server-Block der Seite (sites-available/kundenportal).

set_real_ip_from 10.0.0.0/8;
set_real_ip_from 172.16.0.0/12;
set_real_ip_from 192.168.0.0/16;
set_real_ip_from 127.0.0.0/8;
set_real_ip_from 100.64.0.0/10;
set_real_ip_from ::1/128;
set_real_ip_from fc00::/7;
real_ip_header X-Forwarded-For;
real_ip_recursive on;
server_tokens off;

$PROTOKOLLZEILE
client_max_body_size 300k;
limit_req_status 429;
limit_conn_status 429;
limit_conn portal_verbindungen 30;

location / {
    limit_req zone=portal_formulare burst=10 nodelay;
    limit_req zone=portal_allgemein burst=60 nodelay;
    include snippets/kundenportal-weiterleitung.conf;
}

location /static/ {
    include snippets/kundenportal-weiterleitung.conf;
}

# Nur steuy: Belege hineinschieben, Ereignisse abholen. Die Signatur prüft das Portal.
location /sync/ {
$ZUGANG
    client_max_body_size 26m;
    include snippets/kundenportal-weiterleitung.conf;
}
EOF

if [ ! -f "$SEITE" ]; then
    cat > "$SEITE" << EOF
# Kundenportal: nginx leitet an den Container weiter (nur lokal erreichbar).
# HTTPS richtest du mit certbot ein, siehe docs/installation.md.
# Diese Datei gehört dir: server_name und Zertifikat bleiben erhalten.
server {
    listen $PORT default_server;
    server_name _;

    include snippets/kundenportal.conf;
}
EOF
    if [ -e "$NGINX/sites-enabled/default" ] || [ -L "$NGINX/sites-enabled/default" ]; then
        rm -f "$NGINX/sites-enabled/default"
        STANDARD_ENTFERNT=ja
    fi
    [ -e "$NGINX/sites-enabled/kundenportal" ] || LINK_ANGELEGT=ja
    ln -sf "$SEITE" "$NGINX/sites-enabled/kundenportal"
    echo "    Webserver eingerichtet."
elif grep -q 'include snippets/kundenportal.conf;' "$SEITE"; then
    echo "    Webserver ist auf dem aktuellen Stand."
else
    zurueck
    echo "HINWEIS: $SEITE ist eine eigene Einrichtung und bleibt unverändert." >&2
    echo "         Für den Schutz in den server-Block setzen: include snippets/kundenportal.conf;" >&2
    exit 3
fi

if ! "$NGINX_BIN" -t > "$SICHER/pruefung.log" 2>&1; then
    cat "$SICHER/pruefung.log" >&2
    zurueck
    fehler "Die neue nginx-Einstellung ist fehlerhaft, der alte Stand ist wiederhergestellt."
fi

if [ "${NGINX_NEU_LADEN:-1}" = "1" ]; then
    systemctl enable nginx > /dev/null 2>&1 || true
    systemctl reload nginx 2> /dev/null || systemctl restart nginx
fi
