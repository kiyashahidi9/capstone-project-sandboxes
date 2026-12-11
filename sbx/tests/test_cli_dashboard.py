"""
`penguinbox dashboard` (task 0011): the packaged dashboard on 127.0.0.1, with /api forwarded to the host with the admin key
the host is a local recording server; the dashboard's build is a stand-in folder
"""

import contextlib
import http.client
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from penguinbox import cli, config, dashboard
from penguinbox.connect import Connection

ADMIN_KEY = "the-admin-key"


## SETUP ##

def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def build(tmp_path):
    """A stand-in dashboard build."""
    root = tmp_path / "dashboard_build"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text("<!doctype html><title>penguinbox</title>")
    (root / "assets" / "app.js").write_text("console.log('hi')")
    (root / "assets" / "app.css").write_text("body {}")
    return root


@pytest.fixture
def host():
    """A stand-in host API that records each request and answers 409 with a header and a JSON body."""
    seen = []

    class Recording(BaseHTTPRequestHandler):
        def handle_any(self):
            length = int(self.headers.get("Content-Length") or 0)
            seen.append({"method": self.command, "path": self.path, "body": self.rfile.read(length).decode(),
                         "authorization": self.headers.get("Authorization")})
            body = json.dumps({"detail": "a turn is already running"}).encode()
            self.send_response(409)
            self.send_header("Content-Type", "application/json")
            self.send_header("X-Host-Header", "kept")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = do_DELETE = handle_any

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Recording)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield type("Host", (), {"api": f"http://127.0.0.1:{server.server_port}", "seen": seen})()
    server.shutdown()
    server.server_close()


@pytest.fixture
def local(build, host):
    """The dashboard's local server forwarding to the stand-in host, running in a thread."""
    port = free_port()
    server = dashboard.bind(build, port, port)
    server.api, server.admin_key = host.api, ADMIN_KEY
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def request(server, method: str, path: str, headers: dict | None = None, body: bytes | None = None, host_header: str | None = None):
    """One request to the local server; gives (status, headers, body)."""
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
    connection.putrequest(method, path, skip_host=True)
    connection.putheader("Host", host_header or server.address)
    for name, value in (headers or {}).items():
        connection.putheader(name, value)
    if body is not None:
        connection.putheader("Content-Length", str(len(body)))
    connection.endheaders(body)
    response = connection.getresponse()
    result = response.status, dict(response.getheaders()), response.read()
    connection.close()
    return result


## FILES ##

@pytest.mark.parametrize("path, kind, text", [
    ("/", "text/html", b"<!doctype html>"),
    ("/index.html", "text/html", b"<!doctype html>"),
    ("/assets/app.js", "javascript", b"console.log"),
    ("/assets/app.css", "text/css", b"body"),
])
def test_built_files_are_served_with_their_content_type(local, path, kind, text):
    status, headers, body = request(local, "GET", path)

    assert status == 200
    assert kind in headers["Content-Type"]
    assert body.startswith(text)


@pytest.mark.parametrize("path", ["/sandboxes", "/assets/missing.js", "/../../etc/passwd", "/assets/../../secret"])
def test_a_path_that_is_not_a_built_file_is_404(local, path):
    status, _, _ = request(local, "GET", path)

    assert status == 404


## /api ##

def test_api_requests_keep_method_query_and_body_and_carry_the_admin_key(local, host):
    status, headers, body = request(local, "POST", "/api/sandboxes/sbx1/messages?after=3",
                                    headers={"Content-Type": "application/json", "Origin": f"http://{local.address}"},
                                    body=b'{"text": "hi"}')

    assert host.seen == [{"method": "POST", "path": "/sandboxes/sbx1/messages?after=3", "body": '{"text": "hi"}',
                          "authorization": f"Bearer {ADMIN_KEY}"}]
    assert status == 409                                                 # error statuses pass back unchanged
    assert headers["X-Host-Header"] == "kept" and headers["Content-Type"] == "application/json"
    assert json.loads(body) == {"detail": "a turn is already running"}


def test_an_api_request_with_no_origin_and_the_right_host_is_forwarded(local, host):
    status, _, _ = request(local, "DELETE", "/api/sandboxes/sbx1")

    assert status == 409
    assert [seen["method"] for seen in host.seen] == ["DELETE"]


@pytest.mark.parametrize("headers, host_header", [
    ({}, "evil.example:5173"),
    ({}, "localhost:1"),
    ({"Origin": "http://evil.example"}, None),
    ({"Origin": "http://127.0.0.1:1"}, None),
])
def test_an_api_request_from_another_host_or_origin_is_refused_and_not_forwarded(local, host, headers, host_header):
    status, _, body = request(local, "GET", "/api/sandboxes", headers=headers, host_header=host_header)

    assert status == 403
    assert host.seen == []
    assert ADMIN_KEY.encode() not in body


def test_an_api_request_while_the_host_is_unreachable_is_502(build):
    port = free_port()
    server = dashboard.bind(build, port, port)
    server.api, server.admin_key = f"http://127.0.0.1:{free_port()}", ADMIN_KEY
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        status, _, body = request(server, "GET", "/api/sandboxes")
    finally:
        server.shutdown()
        server.server_close()

    assert status == 502
    assert b"couldn't reach the host" in body


def test_the_admin_key_is_in_no_response(local, build):
    answers = [request(local, "GET", path) for path in ("/", "/assets/app.js", "/nope")]
    answers.append(request(local, "GET", "/api/sandboxes"))
    answers.append(request(local, "GET", "/api/sandboxes", headers={"Origin": "http://evil.example"}))

    for status, headers, body in answers:
        assert ADMIN_KEY not in json.dumps(headers) and ADMIN_KEY.encode() not in body


## THE COMMAND ##

@pytest.fixture
def saved(monkeypatch, build, host):
    """A saved host, the stand-in build as the package's, a recorded connection, and no browser."""
    config.save({"api": host.api, "admin_key": ADMIN_KEY, "vm": "v", "zone": "z", "project": "p"})
    monkeypatch.setattr(dashboard, "built_files", lambda: build)
    state = type("State", (), {"closed": False, "opened": []})()

    @contextlib.contextmanager
    def connection(tunnel_env=None):
        try:
            yield Connection(host.api, started=True)
        finally:
            state.closed = True

    monkeypatch.setattr(cli, "host_connection", connection)
    monkeypatch.setattr(dashboard.webbrowser, "open", lambda url: state.opened.append(url))
    return state


def test_without_a_saved_host_it_says_to_install_first(capsys):
    assert cli.main(["dashboard"]) != 0
    assert "penguinbox install" in capsys.readouterr().err


def test_a_package_without_the_dashboard_build_says_so(saved, monkeypatch, capsys):
    monkeypatch.setattr(dashboard, "built_files", lambda: None)

    assert cli.main(["dashboard"]) != 0
    assert "This penguinbox build has no dashboard" in capsys.readouterr().err


def test_when_every_port_is_taken_it_names_the_range(saved, monkeypatch, capsys):
    ports = [free_port(), free_port()]
    first, last = min(ports), min(ports) + 1
    holders = []
    for port in (first, last):
        holder = socket.socket()
        holder.bind(("127.0.0.1", port))
        holder.listen()
        holders.append(holder)
    monkeypatch.setattr(dashboard, "FIRST_PORT", first)
    monkeypatch.setattr(dashboard, "LAST_PORT", last)
    try:
        code = cli.main(["dashboard"])
    finally:
        for holder in holders:
            holder.close()

    assert code != 0
    assert f"Ports {first} to {last}" in capsys.readouterr().err


def test_the_next_free_port_is_used_and_ctrl_c_stops_everything(saved, monkeypatch, capsys, build):
    taken = socket.socket()
    taken.bind(("127.0.0.1", 0))
    taken.listen()
    first = taken.getsockname()[1]
    monkeypatch.setattr(dashboard, "FIRST_PORT", first)
    monkeypatch.setattr(dashboard, "LAST_PORT", first + 5)
    served = []

    def serve_until_ctrl_c(self, poll_interval=0.5):
        served.append(self.server_port)
        raise KeyboardInterrupt

    monkeypatch.setattr(dashboard.DashboardServer, "serve_forever", serve_until_ctrl_c)
    try:
        code = cli.main(["dashboard"])
    finally:
        taken.close()

    assert code == 0
    [port] = served
    assert first < port <= first + 5
    assert saved.opened == [f"http://127.0.0.1:{port}/"] and f"http://127.0.0.1:{port}/" in capsys.readouterr().out
    assert saved.closed                                             # the tunnel it opened is closed
    with socket.socket() as probe:
        assert probe.connect_ex(("127.0.0.1", port)) != 0          # the local server is gone


def test_an_unreachable_host_gives_the_connection_error_and_frees_the_port(monkeypatch, build, tmp_path, capsys):
    config.save({"api": f"http://127.0.0.1:{free_port()}", "admin_key": ADMIN_KEY, "vm": "v", "zone": "z", "project": "p"})
    monkeypatch.setattr(dashboard, "built_files", lambda: build)
    monkeypatch.setenv("PATH", str(tmp_path))                       # no gcloud, so no tunnel can open
    port = free_port()
    monkeypatch.setattr(dashboard, "FIRST_PORT", port)
    monkeypatch.setattr(dashboard, "LAST_PORT", port)

    code = cli.main(["dashboard"])

    assert code != 0
    assert "gcloud isn't installed" in capsys.readouterr().err
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", port))                             # free again


## REVIEW FIXES ##

@pytest.mark.parametrize("address", ["0.0.0.0", "::"])
def test_a_port_held_on_every_address_counts_as_taken(build, address):
    import socket as sockets
    family = sockets.AF_INET6 if ":" in address else sockets.AF_INET
    holder = sockets.socket(family)
    holder.bind((address, 0))
    holder.listen()
    taken = holder.getsockname()[1]
    try:
        server = dashboard.bind(build, taken, taken + 3)
        server.server_close()
    finally:
        holder.close()

    assert server.server_port != taken


def test_forwards_wait_longer_than_a_pause_can_take():
    from penguinbox.sandbox import PAUSE_TIMEOUT

    assert dashboard.FORWARD_TIMEOUT.read > PAUSE_TIMEOUT
    assert dashboard.FORWARD_TIMEOUT.connect <= 10


@pytest.mark.parametrize("dropped", [BrokenPipeError(32, "Broken pipe"), ConnectionResetError(54, "reset")])
def test_a_tab_closed_mid_request_prints_no_traceback(local, capsys, dropped):
    try:
        raise dropped                       # what writing the answer raises when the browser has gone
    except ConnectionError:
        local.handle_error(None, ("127.0.0.1", 1))

    assert capsys.readouterr().err == ""


def test_the_localhost_name_for_this_server_is_accepted_too(local, host):
    port = local.server_port
    status, _, _ = request(local, "GET", "/api/sandboxes", headers={"Origin": f"http://localhost:{port}"},
                           host_header=f"localhost:{port}")

    assert status == 409
    assert len(host.seen) == 1


@pytest.mark.parametrize("site", ["cross-site", "same-site"])
def test_a_request_the_browser_marks_as_from_another_site_is_refused(local, host, site):
    status, _, _ = request(local, "GET", "/api/sandboxes", headers={"Sec-Fetch-Site": site})

    assert status == 403
    assert host.seen == []


@pytest.mark.parametrize("site", ["same-origin", "none"])
def test_a_request_from_the_dashboard_itself_or_typed_in_is_forwarded(local, host, site):
    status, _, _ = request(local, "GET", "/api/sandboxes", headers={"Sec-Fetch-Site": site})

    assert status == 409


@pytest.mark.parametrize("path", ["/", "/assets/app.js", "/api/sandboxes", "/missing"])
def test_no_response_can_be_framed_or_sniffed(local, path):
    _, headers, _ = request(local, "GET", path)

    assert headers["X-Frame-Options"] == "DENY"
    assert headers["Content-Security-Policy"] == "frame-ancestors 'none'"
    assert headers["X-Content-Type-Options"] == "nosniff"
