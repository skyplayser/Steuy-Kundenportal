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
    eigen = f"server {{ listen {umgebung.port}; return 204; }}\n"
    (umgebung.ordner / "sites-available" / "kundenportal").write_text(eigen)
    lauf = umgebung.einrichten()
    assert lauf.returncode == 3
    assert (umgebung.ordner / "sites-available" / "kundenportal").read_text() == eigen
    assert list((umgebung.ordner / "conf.d").iterdir()) == []


def test_kunden_duerfen_nur_kleine_anfragen_schicken(laufend):
    gross = b"x" * 400_000
    assert laufend.frage("/anmelden", "POST", inhalt=gross)[0] == 413
    assert laufend.frage("/b/abc/entscheiden", "POST", inhalt=b"x" * 200_000)[0] == 200
    # steuy darf über /sync/ auch Dateien schicken
    assert laufend.frage("/sync/v1/belege/1/dateien/pdf", "PUT", inhalt=b"x" * 3_000_000)[0] == 200


def test_formulare_werden_gebremst_und_adresse_stimmt(laufend):
    kopf = {"X-Forwarded-For": "10.0.0.1, 198.51.100.7"}
    assert laufend.frage("/", kopf=kopf) == (200, "198.51.100.7")
    codes = [laufend.frage("/code", "POST", inhalt="code=1")[0] for _ in range(20)]
    assert codes[:10] == [200] * 10 and 429 in codes
    assert laufend.frage("/code")[0] == 200  # Seitenaufrufe zählen nicht


def test_schluessel_steht_nicht_im_protokoll(laufend):
    laufend.frage("/b/GeheimerSchluessel42/datei/pdf?herunterladen=1")
    time.sleep(0.3)
    protokoll = (laufend.ordner / "logs" / "zugriff.log").read_text()
    assert "GeheimerSchluessel42" not in protokoll and "/b/***/datei/pdf" in protokoll


def test_sync_nur_von_der_adresse_von_steuy(umgebung):
    assert umgebung.einrichten(PORTAL_STEUY_ADRESSE="203.0.113.5").returncode == 0
    umgebung.starte()
    try:
        # Hier fragt 127.0.0.1, nicht steuy: abgelehnt. Kundenseiten gehen weiter.
        assert umgebung.frage("/sync/v1/zustand")[0] == 403
        assert umgebung.frage("/")[0] == 200
    finally:
        umgebung.stoppe()
    assert umgebung.einrichten(PORTAL_STEUY_ADRESSE="keine; adresse").returncode == 1
