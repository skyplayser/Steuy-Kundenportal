#!/bin/sh
# Richtet nginx vor dem Kundenportal ein. Als root ausführen:  sh scripts/webserver-einrichten.sh
# Die Installation (scripts/installieren.sh) ruft es selbst auf, wiederholen schadet nicht.
#
# Was es einstellt:
#   - Bremse je Adresse: wenige abgeschickte Formulare je Minute (Postleitzahl, Code, Anmeldung).
#   - Kunden dürfen nur kleine Anfragen schicken. Groß darf nur steuy über /sync/ schicken.
#   - Der Schlüssel aus Kundenlinks (/b/…) steht in keinem Protokoll.
#
# Zwei Angaben merkt sich das Skript in eigenen Dateien. Sie bleiben bei jedem Wiederholen und
# bei jedem Update erhalten, bis du sie ausdrücklich änderst:
#
#   PORTAL_STEUY_ADRESSE=<Adresse oder Netz, mehrere mit Komma>
#       Nur von dort lässt nginx Aufrufe an /sync/ zu. „alle“ hebt das wieder auf.
#   PORTAL_PROXY_ADRESSE=<Adresse deines Reverse Proxys, mehrere mit Komma>
#       Steht vor diesem Rechner ein Reverse Proxy (z. B. Nginx Proxy Manager), gilt die
#       Besucheradresse, die er meldet. Ohne diese Angabe glaubt nginx niemandem: Sonst könnte
#       sich jeder im eigenen Netz als beliebige Adresse ausgeben. „kein“ hebt das wieder auf.
#
# Die eigene Seite (sites-available/kundenportal) mit server_name und Zertifikat bleibt.
set -eu

ZIEL="${ZIEL:-$(cd "$(dirname "$0")/.." && pwd)}"
NGINX="${NGINX_ORDNER:-/etc/nginx}"
NGINX_BIN="${NGINX_BIN:-nginx}"
PORT="${PORTAL_PORT:-80}"
PROTOKOLL="${NGINX_PROTOKOLL:-/var/log/nginx/kundenportal.log}"
FEHLERPROTOKOLL="${NGINX_FEHLERPROTOKOLL:-/var/log/nginx/kundenportal-fehler.log}"
SEITE="$NGINX/sites-available/kundenportal"
ALLGEMEIN="$NGINX/conf.d/kundenportal.conf"
WEITER="$NGINX/snippets/kundenportal-weiterleitung.conf"
ORTE="$NGINX/snippets/kundenportal.conf"
NUR_STEUY="$NGINX/snippets/kundenportal-steuy.conf"
PROXY="$NGINX/snippets/kundenportal-proxy.conf"

fehler() {
    echo "FEHLER: $1" >&2
    exit 1
}

# Ein Wert aus der .env des Portals (ohne sie auszuführen)
# Verträgt, was auch docker compose verträgt: „export“, Leerzeichen, Anführungszeichen, Kommentar.
aus_env() {
    [ -f "$ZIEL/.env" ] || return 0
    sed -n "s/^[[:space:]]*\(export[[:space:]]\{1,\}\)\{0,1\}$1[[:space:]]*=[[:space:]]*[\"']\{0,1\}\([0-9a-fA-F.:\/]*\)[\"']\{0,1\}[[:space:]]*\(#.*\)\{0,1\}\$/\2/p" \
        "$ZIEL/.env" | tail -1
}

# Prüft eine Liste von Adressen (Komma oder Leerzeichen getrennt) und gibt je Zeile eine aus
adressen() {
    for eintrag in $(echo "$1" | tr ',' ' '); do
        case "$eintrag" in
            *[!0-9a-fA-F.:/]*) return 1 ;;
        esac
        echo "$eintrag"
    done
}

neu_laden() {
    [ "${NGINX_NEU_LADEN:-1}" = "1" ] || return 0
    systemctl enable nginx > /dev/null 2>&1 || true
    systemctl reload nginx 2> /dev/null || systemctl restart nginx
}

command -v "$NGINX_BIN" > /dev/null 2>&1 || fehler "nginx ist nicht installiert."
ADRESSE="${PORTAL_ADRESSE:-$(aus_env PORTAL_ADRESSE)}"
APP="${PORTAL_APP:-${ADRESSE:-172.31.250.2}:8000}"
STEUY="${PORTAL_STEUY_ADRESSE:-}"
VORGESCHALTET="${PORTAL_PROXY_ADRESSE:-}"
case "$STEUY" in
    "" | alle) ;;
    *) adressen "$STEUY" > /dev/null || fehler "PORTAL_STEUY_ADRESSE ist keine Adresse." ;;
esac
case "$VORGESCHALTET" in
    "" | kein) ;;
    *) adressen "$VORGESCHALTET" > /dev/null || fehler "PORTAL_PROXY_ADRESSE ist keine Adresse." ;;
esac
mkdir -p "$NGINX/conf.d" "$NGINX/snippets" "$NGINX/sites-available" "$NGINX/sites-enabled"

ALLE="$SEITE $ALLGEMEIN $WEITER $ORTE $NUR_STEUY $PROXY"
SICHER="$(mktemp -d)"
FERTIG=""
trap 'rm -rf "$SICHER"' EXIT
for datei in $ALLE; do
    [ -f "$datei" ] && cp -p "$datei" "$SICHER/$(echo "$datei" | tr '/' '_')"
done
STANDARD_ENTFERNT=""
LINK_ANGELEGT=""
zurueck() {
    for datei in $ALLE; do
        alt="$SICHER/$(echo "$datei" | tr '/' '_')"
        if [ -f "$alt" ]; then cp -p "$alt" "$datei"; else rm -f "$datei"; fi
    done
    [ -n "$LINK_ANGELEGT" ] && rm -f "$NGINX/sites-enabled/kundenportal"
    [ -n "$STANDARD_ENTFERNT" ] &&
        ln -sf "$NGINX/sites-available/default" "$NGINX/sites-enabled/default"
    return 0
}
# Bricht das Skript mittendrin ab, kommt der alte Stand zurück: nie halb geschriebene Regeln
aufraeumen() {
    [ -n "$FERTIG" ] || zurueck
    rm -rf "$SICHER"
}
trap aufraeumen EXIT
# Abbruch von außen (Strg+C, kill) läuft über denselben Weg
trap 'exit 130' INT TERM HUP

# ---------- Wer darf /sync/ aufrufen (bleibt erhalten) ----------
offen_fuer_alle() {
    printf '%s\n' \
        "# Kundenportal: Aufrufe an /sync/ sind von überall möglich (die Signatur prüft das Portal)." \
        "# Einschränken: PORTAL_STEUY_ADRESSE=<Adresse von steuy> sh scripts/webserver-einrichten.sh" \
        > "$NUR_STEUY"
}
case "$STEUY" in
    "") [ -f "$NUR_STEUY" ] || offen_fuer_alle ;;
    alle) offen_fuer_alle ;;
    *)
        {
            echo "# Kundenportal: Nur von hier sind Aufrufe an /sync/ möglich (PORTAL_STEUY_ADRESSE)."
            adressen "$STEUY" | sed 's/.*/allow &;/'
            echo "deny all;"
        } > "$NUR_STEUY"
        ;;
esac

# ---------- Wessen Angaben zur Besucheradresse gelten (bleibt erhalten) ----------
ohne_proxy() {
    printf '%s\n' \
        "# Kundenportal: kein Reverse Proxy davor, es gilt die Adresse der Verbindung." \
        "# Ändern: PORTAL_PROXY_ADRESSE=<Adresse des Proxys> sh scripts/webserver-einrichten.sh" \
        > "$PROXY"
}
case "$VORGESCHALTET" in
    "") [ -f "$PROXY" ] || ohne_proxy ;;
    kein) ohne_proxy ;;
    *)
        {
            echo "# Kundenportal: Diesem Reverse Proxy glaubt nginx die Besucheradresse (PORTAL_PROXY_ADRESSE)."
            adressen "$VORGESCHALTET" | sed 's/.*/set_real_ip_from &;/'
        } > "$PROXY"
        ;;
esac
VERTRAUT="$(sed -n 's/^set_real_ip_from \(.*\);$/    \1 1;/p' "$PROXY")"

# ---------- Allgemeines (http-Ebene) ----------
cat > "$ALLGEMEIN" << EOF
# Kundenportal: von scripts/webserver-einrichten.sh geschrieben, wird beim Wiederholen ersetzt.

# Nur der eingetragene Reverse Proxy darf sagen, dass die Verbindung über https kam.
geo \$realip_remote_addr \$portal_proxy {
    default 0;
$VERTRAUT
}
map "\$portal_proxy:\$http_x_forwarded_proto" \$portal_schema {
    default \$scheme;
    "1:https" https;
}

# Bremsen je Absender. Bei IPv6 zählt das Netz eines Anschlusses (die ersten vier Gruppen;
# schreibt nginx die Adresse verkürzt, etwa 2001:db8:1::5, sind es entsprechend weniger).
map \$remote_addr \$portal_absender {
    default \$remote_addr;
    "~^(?<portal_netz>(?:[0-9a-f]{1,4}:){1,4})" \$portal_netz;
}
map \$request_method \$portal_absender_post {
    default "";
    POST \$portal_absender;
}
limit_req_zone \$portal_absender_post zone=portal_formulare:10m rate=20r/m;
limit_req_zone \$portal_absender zone=portal_allgemein:10m rate=20r/s;
limit_req_zone \$portal_absender zone=portal_abgleich:1m rate=30r/s;
limit_conn_zone \$portal_absender zone=portal_verbindungen:10m;

# Der Schlüssel eines Kundenlinks gehört nicht ins Protokoll. Verglichen wird der Pfad, wie
# nginx ihn versteht (\$uri): So hilft es nicht, ihn anders zu schreiben (/%62/…, //b/…).
map \$uri \$portal_adresse {
    default \$uri;
    "~(?s)^/b/[^/]+(?<portal_rest>.*)\$" "/b/***\$portal_rest";
}
log_format kundenportal '\$remote_addr - [\$time_local] "\$request_method \$portal_adresse" '
                        '\$status \$body_bytes_sent "\$http_user_agent"';
EOF

cat > "$WEITER" << EOF
# Kundenportal: von scripts/webserver-einrichten.sh geschrieben.
proxy_pass http://$APP;
proxy_http_version 1.1;
proxy_set_header Host \$host;
# Nur die geprüfte Adresse weitergeben, nie eine vom Besucher mitgeschickte Liste
proxy_set_header X-Forwarded-For \$remote_addr;
proxy_set_header X-Forwarded-Proto \$portal_schema;
# Damit das Portal merkt, wenn ein Reverse Proxy davor steht, der hier nicht eingetragen ist
proxy_set_header X-Portal-Gegenstelle \$realip_remote_addr;
proxy_set_header X-Portal-Vorher \$http_x_forwarded_for;
proxy_read_timeout 60s;
EOF

if [ "$PROTOKOLL" = "off" ] || grep -q '^access_log off;' "$ORTE" 2> /dev/null; then
    PROTOKOLLZEILE="access_log off;"
else
    PROTOKOLLZEILE="access_log $PROTOKOLL kundenportal;"
fi
cat > "$ORTE" << EOF
# Kundenportal: von scripts/webserver-einrichten.sh geschrieben, wird beim Wiederholen ersetzt.
# Eingebunden in den server-Block der Seite (sites-available/kundenportal).

include snippets/kundenportal-proxy.conf;
real_ip_header X-Forwarded-For;
real_ip_recursive on;
server_tokens off;

$PROTOKOLLZEILE
# Fehlermeldungen von nginx nennen die ganze Adresse, also auch den Schlüssel eines
# Kundenlinks. Deshalb hier nur das wirklich Schwere; abgewiesene Anfragen (zu viele, zu groß)
# gehören nicht dazu.
error_log $FEHLERPROTOKOLL crit;
limit_req_log_level info;
limit_conn_log_level info;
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
    limit_req zone=portal_allgemein burst=120 nodelay;
    include snippets/kundenportal-weiterleitung.conf;
}

# Nur steuy: Belege hineinschieben, Ereignisse abholen. Die Signatur prüft das Portal, bevor es
# irgendetwas liest. Wer zu schnell ruft, wird hier gebremst (verzögert, nicht abgewiesen).
location /sync/ {
    include snippets/kundenportal-steuy.conf;
    limit_req zone=portal_abgleich burst=300;
    client_max_body_size 26m;
    include snippets/kundenportal-weiterleitung.conf;
}
EOF

if [ ! -f "$SEITE" ]; then
    # Auch über IPv6 lauschen, wenn der Rechner es kann
    IPV6=""
    [ -f /proc/net/if_inet6 ] && IPV6="
    listen [::]:$PORT default_server;"
    cat > "$SEITE" << EOF
# Kundenportal: nginx leitet an den Container weiter (nur von diesem Rechner erreichbar).
# HTTPS richtest du mit certbot ein, siehe docs/installation.md.
# Diese Datei gehört dir: server_name und Zertifikat bleiben erhalten.
server {
    listen $PORT default_server;$IPV6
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
    # certbot legt für die Umleitung von http auf https einen eigenen server-Block an. Der
    # schriebe Kundenlinks ins allgemeine Zugriffsprotokoll: dort das Protokoll abschalten.
    awk '
        function ausgeben(   i, hat) {
            hat = 0
            hat = 1
            # Nur Blöcke, die bloß umleiten (so legt certbot sie an), und nur ohne eigene
            # Einstellung zum Protokoll
            for (i = 1; i <= n; i++)
                if (zeile[i] ~ /^[^#]*return[ \t]+30[1278][ \t]/) hat = 0
            for (i = 1; i <= n; i++)
                if (zeile[i] ~ /include snippets\/kundenportal\.conf;|access_log/) hat = 1
            for (i = 1; i <= n; i++) {
                print zeile[i]
                if (i == 1 && !hat)
                    print "    access_log off;  # Kundenlinks nicht ins Protokoll (webserver-einrichten.sh)"
            }
            n = 0
        }
        {
            if (!im_block && tiefe == 0 && $0 ~ /^[ \t]*server[ \t]*\{[ \t]*$/) im_block = 1
            if (im_block) zeile[++n] = $0; else print
            kopie = $0
            sub(/#.*/, "", kopie)  # Klammern in Kommentaren zählen nicht
            tiefe += gsub(/\{/, "{", kopie) - gsub(/\}/, "}", kopie)
            if (im_block && tiefe == 0) { ausgeben(); im_block = 0 }
        }
        END { for (i = 1; i <= n; i++) print zeile[i] }
    ' "$SEITE" > "$SICHER/seite.neu"
    if ! cmp -s "$SICHER/seite.neu" "$SEITE"; then
        cat "$SICHER/seite.neu" > "$SEITE"
        echo "    Umleitung von http: Zugriffsprotokoll abgeschaltet."
    fi
    echo "    Webserver ist auf dem aktuellen Stand."
else
    # Die eigene Seite bleibt, wie sie ist. Die Bausteine dieses Skripts bleiben liegen (auch
    # die Angaben zu Proxy und steuy-Adresse), damit ein „include“ sie nutzen kann.
    if ! "$NGINX_BIN" -t > "$SICHER/pruefung.log" 2>&1; then
        cat "$SICHER/pruefung.log" >&2
        fehler "Die nginx-Einstellung ist fehlerhaft, der alte Stand ist wiederhergestellt."
    fi
    FERTIG=ja
    neu_laden || echo "HINWEIS: nginx ließ sich nicht neu laden. Bitte prüfen: nginx -t" >&2
    echo "HINWEIS: $SEITE ist eine eigene Einrichtung und bleibt unverändert." >&2
    echo "         Für den Schutz in den server-Block setzen: include snippets/kundenportal.conf;" >&2
    echo "         und dieses Skript danach noch einmal ausführen." >&2
    exit 3
fi

if ! "$NGINX_BIN" -t > "$SICHER/pruefung.log" 2>&1; then
    cat "$SICHER/pruefung.log" >&2
    fehler "Die neue nginx-Einstellung ist fehlerhaft, der alte Stand ist wiederhergestellt."
fi
FERTIG=ja

neu_laden
