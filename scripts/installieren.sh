#!/bin/sh
# Installiert das steuy-Kundenportal auf einem frischen Debian oder Ubuntu (eigener Container
# oder gemieteter Server). Als root ausführen, im Ordner des Portals:
#   sh scripts/installieren.sh
# Anleitung: docs/installation.md
#
# Was passiert: Docker und nginx installieren, Zugangsdaten erzeugen, bauen, starten, prüfen
# und am Ende den Kopplungsschlüssel für steuy nennen. Wiederholbar (auch für Updates): Die
# .env, die Daten und die eigene nginx-Seite bleiben erhalten.
set -eu

ZIEL="${ZIEL:-$(cd "$(dirname "$0")/.." && pwd)}"
export DEBIAN_FRONTEND=noninteractive

fehler() {
    echo >&2
    echo "FEHLER: $1" >&2
    exit 1
}

[ "$(id -u)" -eq 0 ] || fehler "Bitte als root ausführen."
[ -f "$ZIEL/docker-compose.yml" ] || fehler "$ZIEL ist kein Ordner des Kundenportals."
. /etc/os-release
case "${ID:-}" in
    debian | ubuntu) ;;
    *) fehler "Dieses Skript kennt nur Debian und Ubuntu, gefunden: ${ID:-unbekannt}." ;;
esac

echo "==> 1/4 Grundpakete und Webserver"
apt-get update -q
apt-get install -y -q ca-certificates curl openssl nginx
# Sicherheitsupdates des Betriebssystems von selbst einspielen
if apt-get install -y -q unattended-upgrades > /dev/null 2>&1 &&
    [ ! -f /etc/apt/apt.conf.d/20auto-upgrades ]; then
    printf '%s\n' 'APT::Periodic::Update-Package-Lists "1";' \
        'APT::Periodic::Unattended-Upgrade "1";' > /etc/apt/apt.conf.d/20auto-upgrades
fi

docker_archiv_einrichten() {
    install -m 0755 -d /etc/apt/keyrings
    curl -fsSL "https://download.docker.com/linux/${ID}/gpg" -o /etc/apt/keyrings/docker.asc
    chmod a+r /etc/apt/keyrings/docker.asc
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/${ID} ${VERSION_CODENAME} stable" \
        > /etc/apt/sources.list.d/docker.list
    apt-get update -q
}

if ! command -v docker > /dev/null 2>&1; then
    echo "==> 2/4 Docker aus dem offiziellen Docker-Paketarchiv"
    docker_archiv_einrichten
    apt-get install -y -q docker-ce docker-ce-cli containerd.io docker-compose-plugin
else
    echo "==> 2/4 Docker ist schon installiert"
fi
if ! docker info > /dev/null 2>&1; then
    systemctl start docker > /dev/null 2>&1 || true
    sleep 3
fi
docker info > /dev/null 2>&1 || fehler "Docker startet nicht. In einem Proxmox-Container müssen
       unter Optionen → Features \"Nesting\" und \"keyctl\" aktiviert sein."
if ! docker compose version > /dev/null 2>&1; then
    apt-get install -y -q docker-compose-v2 > /dev/null 2>&1 ||
        { docker_archiv_einrichten && apt-get install -y -q docker-compose-plugin; } ||
        fehler "Das Compose-Plugin konnte nicht installiert werden."
fi

echo "==> 3/4 Kundenportal bauen und starten"
cd "$ZIEL"
if [ ! -f .env ]; then
    (umask 077 && printf 'SECRET_KEY=%s\nPROXY_ANZAHL=1\n' "$(openssl rand -hex 32)" > .env)
    echo "    Zugangsdaten erzeugt (.env, nur für root lesbar)."
fi
COMPOSE_BAKE=false docker compose up -d --build --wait ||
    fehler "Das Portal startet nicht. Die Meldungen zeigt: cd $ZIEL && docker compose logs"

echo "==> 4/4 Webserver einrichten"
ergebnis=0
sh "$ZIEL/scripts/webserver-einrichten.sh" || ergebnis=$?
[ "$ergebnis" -eq 0 ] || [ "$ergebnis" -eq 3 ] ||
    fehler "Die nginx-Einstellung ist fehlerhaft. Prüfen mit: nginx -t"
systemctl enable nginx > /dev/null 2>&1 || true
systemctl restart nginx

ok=""
for versuch in 1 2 3 4 5 6 7 8 9 10; do
    if curl -fsS http://127.0.0.1/gesund > /dev/null 2>&1; then
        ok=ja
        break
    fi
    sleep 2
done
[ -n "$ok" ] || fehler "Das Portal antwortet nicht über nginx. Prüfen mit: cd $ZIEL && docker compose ps"

SCHLUESSEL="$(docker compose exec -T portal cat /daten/kopplung 2> /dev/null || true)"
echo
echo "Fertig. Das Kundenportal läuft."
echo
echo "Nächste Schritte:"
echo "  1. Domain auf diesen Server zeigen lassen und HTTPS einrichten (docs/installation.md):"
echo "       apt-get install -y certbot python3-certbot-nginx && certbot --nginx -d portal.example.de"
echo "  2. In steuy unter Einstellungen → Kundenportal die Adresse (https://…) und diesen"
echo "     Kopplungsschlüssel eintragen:"
echo
echo "       ${SCHLUESSEL:-steht in: docker compose exec portal cat /daten/kopplung}"
echo
echo "     Den Schlüssel wie ein Passwort behandeln."
