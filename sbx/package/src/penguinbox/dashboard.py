"""
`penguinbox dashboard`: the dashboard's built files, served from this package on 127.0.0.1, with /api/* forwarded to the host
the admin key is added here, on the way to the host, so it never reaches the browser;
the Host and Origin checks keep other machines and other web pages from using it
"""

## IMPORTS ##

from __future__ import annotations

import mimetypes
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path

import httpx


## CONFIG ##

LOOPBACK = "127.0.0.1"
FIRST_PORT = 5173
LAST_PORT = 5182
FORWARD_TIMEOUT = 30
# headers that belong to one connection, or that this server sets itself, so they are not passed along
NOT_FORWARDED = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer", "transfer-encoding",
    "upgrade", "host", "content-length", "authorization", "cookie", "origin", "referer", "accept-encoding",
}
NOT_RETURNED = {"connection", "keep-alive", "transfer-encoding", "content-length", "content-encoding", "server", "date"}


class DashboardError(Exception):
    """The dashboard can't be served; the message says why."""


## THE FILES ##

def built_files() -> Path | None:
    """The folder holding the dashboard's production build in this package, or None if this build has none."""
    folder = resources.files("penguinbox") / "dashboard_build"
    if not (folder / "index.html").is_file():
        return None
    return Path(str(folder))


def file_for(root: Path, path: str) -> Path | None:
    """The built file a request path names (index.html for /), or None if there is no such file inside the build."""
    relative = path.lstrip("/") or "index.html"
    candidate = (root / relative).resolve()
    if not candidate.is_relative_to(root.resolve()) or not candidate.is_file():
        return None
    return candidate


## THE SERVER ##

class DashboardServer(ThreadingHTTPServer):
    """The local server: where the built files are, and the host's address and admin key for /api."""

    daemon_threads = True

    def __init__(self, port: int, root: Path):
        super().__init__((LOOPBACK, port), DashboardRequest)
        self.root = root
        self.address = f"{LOOPBACK}:{port}"
        self.api = ""
        self.admin_key = ""


def bind(root: Path, first: int = FIRST_PORT, last: int = LAST_PORT) -> DashboardServer:
    """A server on the first free port from `first` to `last`; raises DashboardError naming the range when all are taken."""
    for port in range(first, last + 1):
        try:
            return DashboardServer(port, root)
        except OSError:
            continue
    raise DashboardError(f"Ports {first} to {last} on {LOOPBACK} are all in use; stop one of the programs using them and try again.")


def serve(server: DashboardServer, api: str, admin_key: str) -> bool:
    """Forwards /api to `api` with `admin_key`, opens the dashboard in the browser, and serves until Ctrl-C; closes the server either way."""
    server.api = api.rstrip("/")
    server.admin_key = admin_key
    url = f"http://{server.address}/"
    print(f"The dashboard is at {url}  (Ctrl-C stops it)", flush=True)
    webbrowser.open(url)
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return True


## ONE REQUEST ##

class DashboardRequest(BaseHTTPRequestHandler):
    """Serves a built file, or forwards an /api request to the host."""

    server: DashboardServer

    def do_GET(self) -> None:
        """A file, or /api."""
        self.answer()

    def do_HEAD(self) -> None:
        """Like GET, for /api only; files answer GET."""
        self.answer()

    def do_POST(self) -> None:
        """/api only."""
        self.answer()

    def do_PUT(self) -> None:
        """/api only."""
        self.answer()

    def do_PATCH(self) -> None:
        """/api only."""
        self.answer()

    def do_DELETE(self) -> None:
        """/api only."""
        self.answer()

    def answer(self) -> None:
        """Sends /api requests on to the host and GET requests for built files back; anything else is 404."""
        path = self.path.partition("?")[0]
        if path == "/api" or path.startswith("/api/"):
            self.forward()
        elif self.command == "GET":
            self.send_file(path)
        else:
            self.reply(404, b"not found\n")

    def send_file(self, path: str) -> None:
        """One built file with its content type, or 404."""
        found = file_for(self.server.root, path)
        if found is None:
            self.reply(404, b"not found\n")
            return
        kind = mimetypes.guess_type(found.name)[0] or "application/octet-stream"
        self.reply(200, found.read_bytes(), {"Content-Type": kind})

    def forward(self) -> None:
        """Checks Host and Origin, then sends the request to the host with the admin key and passes back its answer."""
        if not self.from_this_dashboard():
            self.reply(403, b"forbidden: only the dashboard on this computer may use /api\n")
            return

        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        headers = {name: value for name, value in self.headers.items() if name.lower() not in NOT_FORWARDED}
        headers["Authorization"] = f"Bearer {self.server.admin_key}"
        headers["Accept-Encoding"] = "identity"         # the body comes back as the host sent it
        target = self.server.api + self.path[len("/api"):]
        try:
            answer = httpx.request(self.command, target, headers=headers, content=body,
                                   timeout=FORWARD_TIMEOUT, trust_env=False)
        except httpx.HTTPError:
            self.reply(502, b"couldn't reach the host\n")
            return

        raw = [(name.decode("latin-1"), value.decode("latin-1")) for name, value in answer.headers.raw]   # as the host spelled them
        returned = [(name, value) for name, value in raw if name.lower() not in NOT_RETURNED]
        self.reply(answer.status_code, answer.content, returned)

    def from_this_dashboard(self) -> bool:
        """Whether the request names this server as its Host, and as its Origin when it has one."""
        origin = self.headers.get("Origin")
        return self.headers.get("Host") == self.server.address and origin in (None, f"http://{self.server.address}")

    def reply(self, status: int, body: bytes, headers=None) -> None:
        """Sends a status, headers and body."""
        self.send_response(status)
        for name, value in (headers.items() if isinstance(headers, dict) else headers or []):
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def log_message(self, format: str, *args) -> None:
        """Quiet: the terminal shows only the address and errors."""
