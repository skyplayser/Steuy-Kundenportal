"""Der Webserver vor dem Portal (scripts/webserver-einrichten.sh), geprüft mit echtem nginx.
Ohne installiertes nginx werden die Tests übersprungen."""

import http.client
import shutil
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

SKRIPT = Path(__file__).parent.parent / "scripts" / "webserver-einrichten.sh"
NGINX = next(
    (
        p
        for p in (shutil.which("nginx"), "/usr/sbin/nginx", "/opt/homebrew/opt/nginx/bin/nginx")
        if p and Path(p).exists()
    ),
    None,
)
pytestmark = pytest.mark.skipif(NGINX is None, reason="nginx ist nicht installiert")


def freier_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Echo(BaseHTTPRequestHandler):
    def _antwort(self):
        laenge = int(self.headers.get("Content-Length") or 0)
        if laenge:
            self.rfile.read(laenge)
        text = (self.headers.get("X-Forwarded-For") or "-").encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(text)))
        self.end_headers()
        self.wfile.write(text)

    do_GET = do_POST = do_PUT = _antwort

    def log_message(self, *args):
        pass


class Umgebung:
    def __init__(self, ordner: Path):
        self.ordner, self.port, self.app = ordner, freier_port(), freier_port()
        for name in ("conf.d", "snippets", "sites-available", "sites-enabled", "logs", "tmp"):
            (ordner / name).mkdir()
        tmp = ordner / "tmp"
        (ordner / "nginx.conf").write_text(
            f"worker_processes 1; pid {ordner}/nginx.pid; error_log {ordner}/logs/error.log;\n"
            "events {}\n"
            f"http {{ access_log off; client_body_temp_path {tmp}; proxy_temp_path {tmp}; "
            f"fastcgi_temp_path {tmp}; uwsgi_temp_path {tmp}; scgi_temp_path {tmp};\n"
            f"  include {ordner}/conf.d/*.conf; include {ordner}/sites-enabled/*; }}\n"
        )
        self.nginx = ordner / "nginx-test"
        self.nginx.write_text(f'#!/bin/sh\nexec {NGINX} -c {ordner}/nginx.conf -p {ordner} "$@"\n')
        self.nginx.chmod(0o755)

    def einrichten(self, **mehr) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["sh", str(SKRIPT)],
            env={
                "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
                "NGINX_ORDNER": str(self.ordner),
                "NGINX_BIN": str(self.nginx),
                "NGINX_NEU_LADEN": "0",
                "NGINX_PROTOKOLL": str(self.ordner / "logs" / "zugriff.log"),
                "NGINX_FEHLERPROTOKOLL": str(self.ordner / "logs" / "fehler.log"),
                "ZIEL": str(self.ordner),
                "PORTAL_APP": f"127.0.0.1:{self.app}",
                "PORTAL_PORT": str(self.port),
                **mehr,
            },
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )

    def starte(self):
        self.echo = ThreadingHTTPServer(("127.0.0.1", self.app), Echo)
        threading.Thread(target=self.echo.serve_forever, daemon=True).start()
        subprocess.run([str(self.nginx)], check=True, timeout=10)
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=0.2).close()
                return
            except OSError:
                time.sleep(0.1)

    def stoppe(self):
        subprocess.run([str(self.nginx), "-s", "stop"], check=False, timeout=10)
        self.echo.shutdown()

    def frage(self, pfad="/", methode="GET", kopf=None, inhalt=None) -> tuple[int, str]:
        verbindung = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            verbindung.request(methode, pfad, body=inhalt, headers=kopf or {})
            antwort = verbindung.getresponse()
            return antwort.status, antwort.read().decode()
        except (BrokenPipeError, ConnectionResetError):
            return 413, ""
        finally:
            verbindung.close()


@pytest.fixture
def umgebung(tmp_path):
    return Umgebung(tmp_path)


@pytest.fixture
def laufend(umgebung):
    assert umgebung.einrichten().returncode == 0
    umgebung.starte()
    yield umgebung
    umgebung.stoppe()


def test_einrichten_und_wiederholen(umgebung):
    lauf = umgebung.einrichten()
    assert lauf.returncode == 0, lauf.stderr
    seite = (umgebung.ordner / "sites-available" / "kundenportal").read_text()
    assert "include snippets/kundenportal.conf;" in seite
    assert umgebung.einrichten().returncode == 0
    assert (umgebung.ordner / "sites-available" / "kundenportal").read_text() == seite


def test_eigene_seite_bleibt(umgebung):
    """Die eigene Seite fasst das Skript nicht an. Seine Bausteine legt es trotzdem hin, samt
    der Angabe zur Adresse von steuy: Ein „include“ in der eigenen Seite kann sie dann nutzen."""
    seite = umgebung.ordner / "sites-available" / "kundenportal"
    eigen = f"server {{ listen {umgebung.port}; return 204; }}\n"
    seite.write_text(eigen)
    lauf = umgebung.einrichten(PORTAL_STEUY_ADRESSE="203.0.113.5")
    assert lauf.returncode == 3 and "noch einmal ausführen" in lauf.stderr
    assert seite.read_text() == eigen
    assert (
        "allow 203.0.113.5;"
        in (umgebung.ordner / "snippets" / "kundenportal-steuy.conf").read_text()
    )
    seite.write_text(
        f"server {{\n    listen {umgebung.port};\n    include snippets/kundenportal.conf;\n}}\n"
    )
    assert umgebung.einrichten().returncode == 0


def test_abbruch_mittendrin_stellt_den_alten_stand_wieder_her(umgebung):
    assert umgebung.einrichten(PORTAL_STEUY_ADRESSE="203.0.113.5").returncode == 0
    regel = umgebung.ordner / "snippets" / "kundenportal-steuy.conf"
    vorher = regel.read_text()
    # nginx meldet einen Fehler: Die neue Angabe darf nicht stehen bleiben
    kaputt = umgebung.ordner / "nginx-kaputt"
    kaputt.write_text("#!/bin/sh\nexit 1\n")
    kaputt.chmod(0o755)
    lauf = umgebung.einrichten(PORTAL_STEUY_ADRESSE="198.51.100.1", NGINX_BIN=str(kaputt))
    assert lauf.returncode == 1
    assert regel.read_text() == vorher


def test_verkuerzte_ipv6_adressen_teilen_sich_die_bremse(umgebung):
    """nginx schreibt 2001:db8:1:0:0:0:0:5 als 2001:db8:1::5. Auch dann zählt das Netz."""
    import re

    assert umgebung.einrichten().returncode == 0
    regel = (umgebung.ordner / "conf.d" / "kundenportal.conf").read_text()
    muster = re.search(r'"~(\^\(\?<portal_netz>[^"]+)"', regel).group(1)
    muster = muster.replace("(?<portal_netz>", "(?P<portal_netz>")

    def netz(adresse):
        return re.match(muster, adresse).group("portal_netz")

    assert netz("2001:db8:1::5") == netz("2001:db8:1::ffff:1") == "2001:db8:1:"
    assert netz("2001:db8:1:2:3:4:5:6") == netz("2001:db8:1:2::9") == "2001:db8:1:2:"
    assert netz("2001:db8:1::5") != netz("2001:db8:2::5")


def test_anders_geschriebene_kundenlinks_stehen_auch_nicht_im_protokoll(laufend):
    for pfad in (
        "/%62/GeheimerSchluessel42",
        "//b/GeheimerSchluessel42",
        "/b/GeheimerSchluessel42?x=1",
    ):
        laufend.frage(pfad)
    time.sleep(0.3)
    protokoll = (laufend.ordner / "logs" / "zugriff.log").read_text()
    assert "GeheimerSchluessel42" not in protokoll and protokoll.count("/b/***") == 3


def test_kunden_duerfen_nur_kleine_anfragen_schicken(laufend):
    gross = b"x" * 400_000
    assert laufend.frage("/anmelden", "POST", inhalt=gross)[0] == 413
    assert laufend.frage("/b/abc/entscheiden", "POST", inhalt=b"x" * 200_000)[0] == 200
    # steuy darf über /sync/ auch Dateien schicken
    assert laufend.frage("/sync/v1/belege/1/dateien/pdf", "PUT", inhalt=b"x" * 3_000_000)[0] == 200


def test_formulare_werden_gebremst(laufend):
    codes = [laufend.frage("/code", "POST", inhalt="code=1")[0] for _ in range(20)]
    assert codes[:10] == [200] * 10 and 429 in codes
    assert laufend.frage("/code")[0] == 200  # Seitenaufrufe zählen nicht


def test_schluessel_steht_nicht_im_protokoll(laufend):
    laufend.frage("/b/GeheimerSchluessel42/datei/pdf?herunterladen=1")
    time.sleep(0.3)
    protokoll = (laufend.ordner / "logs" / "zugriff.log").read_text()
    assert "GeheimerSchluessel42" not in protokoll and "/b/***/datei/pdf" in protokoll


def test_ohne_eingetragenen_proxy_glaubt_nginx_keiner_mitgeschickten_adresse(laufend):
    """Sonst könnte sich jeder im eigenen Netz als beliebige Adresse ausgeben: an den Bremsen
    vorbei und an der Beschränkung auf die Adresse von steuy."""
    kopf = {"X-Forwarded-For": "198.51.100.7", "X-Forwarded-Proto": "https"}
    assert laufend.frage("/", kopf=kopf) == (200, "127.0.0.1")


def test_eingetragener_proxy_meldet_die_besucheradresse(umgebung):
    assert umgebung.einrichten(PORTAL_PROXY_ADRESSE="127.0.0.1").returncode == 0
    # Ein Update (ohne die Angabe) behält den Proxy
    assert umgebung.einrichten().returncode == 0
    umgebung.starte()
    try:
        kopf = {"X-Forwarded-For": "203.0.113.9, 198.51.100.7"}
        assert umgebung.frage("/", kopf=kopf) == (200, "198.51.100.7")
    finally:
        umgebung.stoppe()
    assert umgebung.einrichten(PORTAL_PROXY_ADRESSE="kein").returncode == 0
    assert (
        "set_real_ip_from"
        not in (umgebung.ordner / "snippets" / "kundenportal-proxy.conf").read_text()
    )
    assert umgebung.einrichten(PORTAL_PROXY_ADRESSE="10.0.0.1; evil").returncode == 1


def test_sync_nur_von_der_adresse_von_steuy(umgebung):
    assert umgebung.einrichten(PORTAL_STEUY_ADRESSE="203.0.113.5, 2001:db8::/64").returncode == 0
    # Ein Update ruft das Skript ohne die Angabe auf: Die Beschränkung muss bleiben
    assert umgebung.einrichten().returncode == 0
    regel = (umgebung.ordner / "snippets" / "kundenportal-steuy.conf").read_text()
    assert (
        "allow 203.0.113.5;" in regel and "allow 2001:db8::/64;" in regel and "deny all;" in regel
    )
    umgebung.starte()
    try:
        # Hier fragt 127.0.0.1, nicht steuy: abgelehnt. Kundenseiten gehen weiter.
        assert umgebung.frage("/sync/v1/zustand")[0] == 403
        # Eine mitgeschickte Adresse hilft nicht daran vorbei
        assert umgebung.frage("/sync/v1/zustand", kopf={"X-Forwarded-For": "203.0.113.5"})[0] == 403
        assert umgebung.frage("/")[0] == 200
    finally:
        umgebung.stoppe()
    assert umgebung.einrichten(PORTAL_STEUY_ADRESSE="keine; adresse").returncode == 1
    assert "deny all;" in (umgebung.ordner / "snippets" / "kundenportal-steuy.conf").read_text()
    assert umgebung.einrichten(PORTAL_STEUY_ADRESSE="alle").returncode == 0
    assert "deny" not in (umgebung.ordner / "snippets" / "kundenportal-steuy.conf").read_text()


def test_abgewiesene_anfragen_schreiben_den_schluessel_in_kein_fehlerprotokoll(laufend):
    for _ in range(25):
        laufend.frage("/b/GeheimerSchluessel42", "POST", inhalt="plz=1")
    laufend.frage("/b/GeheimerSchluessel42", "POST", inhalt=b"x" * 400_000)
    time.sleep(0.3)
    for datei in (laufend.ordner / "logs").iterdir():
        assert "GeheimerSchluessel42" not in datei.read_text(), datei.name


def test_umleitung_von_certbot_protokolliert_keine_kundenlinks(umgebung):
    """certbot legt für http einen eigenen server-Block an. Beim nächsten Lauf des Skripts
    bekommt er „access_log off“, die eigene Seite bleibt sonst, wie sie ist."""
    assert umgebung.einrichten().returncode == 0
    seite = umgebung.ordner / "sites-available" / "kundenportal"
    zweiter = freier_port()
    umleitung = (
        "server {\n"
        "    if ($host = portal.example) {\n"
        "        return 301 https://$host$request_uri;\n"
        "    }\n"
        f"    listen {zweiter};\n"
        "    server_name portal.example;\n"
        "    return 404;\n"
        "}\n"
    )
    seite.write_text(seite.read_text() + umleitung)
    lauf = umgebung.einrichten()
    assert lauf.returncode == 0, lauf.stderr
    text = seite.read_text()
    assert text.count("access_log off;") == 1 and "return 301 https://$host$request_uri;" in text
    assert text.index("access_log off;") > text.index("include snippets/kundenportal.conf;")
    # Ein weiterer Lauf ändert nichts mehr
    assert umgebung.einrichten().returncode == 0 and seite.read_text() == text


def test_adresse_des_portals_kommt_aus_der_env(umgebung):
    weiter = umgebung.ordner / "snippets" / "kundenportal-weiterleitung.conf"
    # Alle Schreibweisen, die auch docker compose versteht
    for zeile in (
        "PORTAL_ADRESSE=172.30.9.2",
        'PORTAL_ADRESSE="172.30.9.2"',
        "PORTAL_ADRESSE='172.30.9.2'  # eigenes Netz",
        "export PORTAL_ADRESSE = 172.30.9.2",
    ):
        (umgebung.ordner / ".env").write_text(f"SECRET_KEY=x\n{zeile}\n")
        weiter.unlink(missing_ok=True)
        lauf = umgebung.einrichten(PORTAL_APP="")
        assert lauf.returncode == 0, lauf.stderr
        assert "proxy_pass http://172.30.9.2:8000;" in weiter.read_text(), zeile
