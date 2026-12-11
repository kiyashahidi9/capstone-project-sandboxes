"""
"Connect to the host" and `penguinbox tunnel` (task 0006)
a fake gcloud stands in for the SSH tunnel: it serves the API's unauthenticated 401 on the forwarded port
"""

import os
import signal
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from penguinbox import config, connect

PENGUINBOX = str(Path(sys.executable).parent / "penguinbox")

FAKE_GCLOUD = r'''
# a fake `gcloud compute ssh ... -- -N -L <port>:localhost:8000`: FAKE_TUNNEL picks what it does
import os, re, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer

with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(" ".join(sys.argv[1:]) + "\n")
mode = os.environ.get("FAKE_TUNNEL", "ok")
if mode == "exit":
    print("ERROR: (gcloud.compute.ssh) could not reach the VM", file=sys.stderr, flush=True)
    sys.exit(1)
with open(os.environ["FAKE_PIDS"], "a") as pids:
    pids.write(f"{os.getpid()}\n")
if mode == "silent":
    print("still connecting...", file=sys.stderr, flush=True)
    time.sleep(3600)

port = int(re.search(r"(\d+):localhost:8000", " ".join(sys.argv)).group(1))

class Unauthenticated(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(401)
        self.end_headers()

    def log_message(self, *args):
        pass

server = HTTPServer(("127.0.0.1", port), Unauthenticated)
if mode == "brief":                     # answers for a moment, then the connection drops
    import threading
    threading.Thread(target=server.serve_forever, daemon=True).start()
    time.sleep(1.5)
    print("Connection to sbx-node-1 closed by remote host.", file=sys.stderr, flush=True)
    os._exit(255)
server.serve_forever()
'''


## SETUP ##

def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def host(tmp_path, monkeypatch):
    """A saved config for a free local port, and a fake gcloud first on PATH; yields the env for subprocesses."""
    port = free_port()
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(config, "config_file", lambda: home / ".config" / "penguinbox" / "config.toml")
    config.save({"api": f"http://127.0.0.1:{port}", "admin_key": "k", "vm": "sbx-node-1", "zone": "us-east1-b", "project": "proj"})

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "fake_gcloud.py").write_text(FAKE_GCLOUD)
    gcloud = bin_dir / "gcloud"
    # a shell wrapper: a #! line can't hold this venv's path, which has a space in it
    gcloud.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{bin_dir / "fake_gcloud.py"}" "$@"\n')
    gcloud.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "gcloud.log"))
    monkeypatch.setenv("FAKE_PIDS", str(tmp_path / "gcloud.pids"))
    monkeypatch.setattr(connect, "CONNECT_TIMEOUT", 3)

    host = type("Host", (), {})()
    host.port, host.tmp = port, tmp_path
    host.api = f"http://127.0.0.1:{port}"
    yield host
    for pid in started_tunnels(host):
        if alive(pid):           # no tunnel outlives a test, even a failed one
            os.kill(pid, signal.SIGKILL)


def started_tunnels(host) -> list[int]:
    path = host.tmp / "gcloud.pids"
    return [int(line) for line in path.read_text().split()] if path.exists() else []


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:                          # a zombie child still answers kill(0)
        return os.waitpid(pid, os.WNOHANG) == (0, 0)
    except ChildProcessError:
        return True


def port_is_free(port: int) -> bool:
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) != 0


def serve(port: int, status: int) -> HTTPServer:
    """A local server answering every GET with `status`, in a thread."""
    class Answer(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(status)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", port), Answer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


## CONNECT TO THE HOST: THE TABLE ##

def test_no_config_file_says_to_run_install(host):
    config.config_file().unlink()

    with pytest.raises(connect.HostConnectionError, match="penguinbox install"):
        with connect.host_connection():
            pass
    assert started_tunnels(host) == []


def test_an_api_that_already_answers_is_used_and_nothing_is_started(host):
    server = serve(host.port, 401)
    try:
        with connect.host_connection() as connection:
            assert (connection.api, connection.started) == (host.api, False)
        assert started_tunnels(host) == []
        assert not port_is_free(host.port)          # the tunnel it didn't start is still there
    finally:
        server.shutdown()
        server.server_close()


def test_a_free_port_gets_a_tunnel_to_the_saved_vm(host):
    with connect.host_connection() as connection:
        assert (connection.api, connection.started) == (host.api, True)
        assert not port_is_free(host.port)

    [command] = (host.tmp / "gcloud.log").read_text().splitlines()
    assert command.startswith("compute ssh sbx@sbx-node-1 --zone=us-east1-b --project=proj")
    assert command.endswith(f"-- -o ExitOnForwardFailure=yes -N -L 127.0.0.1:{host.port}:localhost:8000")


def test_a_tunnel_that_never_answers_is_stopped_with_its_output_and_a_hint(host, monkeypatch):
    monkeypatch.setenv("FAKE_TUNNEL", "silent")

    with pytest.raises(connect.HostConnectionError) as failure:
        with connect.host_connection():
            pass

    assert "didn't start answering within 3 seconds" in str(failure.value)
    assert "still connecting..." in str(failure.value)
    assert "gcloud compute ssh sbx@sbx-node-1" in str(failure.value)
    [pid] = started_tunnels(host)
    assert not alive(pid)


@pytest.mark.parametrize("tunnel", ["silent", "exit"])
def test_a_tunnel_that_fails_leaves_nothing_running(host, monkeypatch, tunnel):
    monkeypatch.setenv("FAKE_TUNNEL", tunnel)

    with pytest.raises(connect.HostConnectionError):
        with connect.host_connection():
            pass

    assert not any(alive(pid) for pid in started_tunnels(host))


@pytest.mark.parametrize("status", [200, 404])
def test_a_port_taken_by_another_program_is_refused(host, status):
    server = serve(host.port, status)
    try:
        with pytest.raises(connect.HostConnectionError, match=f"port {host.port} is in use by another program"):
            with connect.host_connection():
                pass
        assert started_tunnels(host) == []
    finally:
        server.shutdown()
        server.server_close()


def test_a_port_taken_by_something_that_is_not_http_is_refused(host):
    listener = socket.socket()
    listener.bind(("127.0.0.1", host.port))
    listener.listen()
    threading.Thread(target=lambda: listener.accept()[0].sendall(b"SSH-2.0-not-http\r\n"), daemon=True).start()
    try:
        with pytest.raises(connect.HostConnectionError, match="in use by another program"):
            with connect.host_connection():
                pass
    finally:
        listener.close()


def test_gcloud_that_exits_at_once_is_reported_as_exiting_not_as_a_timeout(host, monkeypatch):
    monkeypatch.setenv("FAKE_TUNNEL", "exit")

    with pytest.raises(connect.HostConnectionError) as failure:
        with connect.host_connection():
            pass

    assert "gcloud exited (code 1)" in str(failure.value) and "within" not in str(failure.value)
    assert "could not reach the VM" in str(failure.value)


def test_a_port_that_accepts_but_never_answers_is_reported_as_possibly_an_old_tunnel(host):
    listener = socket.socket()
    listener.bind(("127.0.0.1", host.port))
    listener.listen()
    threading.Thread(target=lambda: listener.accept()[0].close(), daemon=True).start()
    try:
        with pytest.raises(connect.HostConnectionError, match="old penguinbox tunnel"):
            with connect.host_connection():
                pass
    finally:
        listener.close()


def test_proxy_settings_do_not_affect_the_check_of_the_local_port(host, monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:9")

    with connect.host_connection() as connection:
        assert connection.started


def test_an_old_config_saying_localhost_still_uses_the_ipv4_loopback(host):
    saved = config.load()
    config.save({**saved, "api": f"http://localhost:{host.port}"})

    with connect.host_connection() as connection:
        assert connection.api == host.api

    [command] = (host.tmp / "gcloud.log").read_text().splitlines()
    assert f"-L 127.0.0.1:{host.port}:localhost:8000" in command


## ONLY THIS USER'S LISTENER GETS THE KEY ##

def test_an_api_answering_on_the_port_from_another_user_is_refused(host, monkeypatch):
    monkeypatch.setattr(connect, "owned_by_me", lambda port: False)
    server = serve(host.port, 401)
    try:
        with pytest.raises(connect.HostConnectionError, match="isn't running as you"):
            with connect.host_connection():
                pass
    finally:
        server.shutdown()
        server.server_close()


def test_an_impostor_answering_before_the_tunnel_is_refused_and_the_tunnel_stopped(host, monkeypatch):
    monkeypatch.setattr(connect, "owned_by_me", lambda port: False)

    with pytest.raises(connect.HostConnectionError, match="isn't running as you"):
        with connect.host_connection():
            pass

    [pid] = started_tunnels(host)
    assert not alive(pid)


def test_lsof_finds_this_users_listener_and_not_a_free_port(host):
    assert connect.owned_by_me(host.port) is False
    server = serve(host.port, 401)
    try:
        assert connect.owned_by_me(host.port) is True
    finally:
        server.shutdown()
        server.server_close()


def test_without_lsof_an_existing_listener_is_not_trusted(host, monkeypatch):
    server = serve(host.port, 401)
    monkeypatch.setenv("PATH", str(host.tmp / "bin"))      # the fake gcloud only: no lsof
    try:
        with pytest.raises(connect.HostConnectionError, match="lsof"):
            with connect.host_connection():
                pass
    finally:
        server.shutdown()
        server.server_close()


## A STARTED TUNNEL IS ALWAYS STOPPED ##

@pytest.mark.parametrize("ending", [None, RuntimeError, KeyboardInterrupt])
def test_a_started_tunnel_is_stopped_however_the_command_ends(host, ending):
    with pytest.raises(ending) if ending else _nothing():
        with connect.host_connection():
            if ending:
                raise ending()

    [pid] = started_tunnels(host)
    assert not alive(pid)
    assert port_is_free(host.port)


def test_a_tunnel_that_closes_by_itself_is_reported_with_gclouds_output(host, monkeypatch):
    monkeypatch.setenv("FAKE_TUNNEL", "brief")

    with pytest.raises(connect.HostConnectionError) as failure:
        with connect.host_connection() as connection:
            connection.wait()

    assert "closed by itself" in str(failure.value)
    assert "closed by remote host" in str(failure.value)


class _nothing:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


## PENGUINBOX TUNNEL ##

def tunnel_command(env=None) -> subprocess.Popen:
    return subprocess.Popen([PENGUINBOX, "tunnel"], env=env or os.environ.copy(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def test_penguinbox_tunnel_keeps_the_tunnel_open_until_ctrl_c(host):
    process = tunnel_command()
    try:
        first_line = process.stdout.readline()
        assert host.api in first_line
        time.sleep(0.3)
        assert process.poll() is None and not port_is_free(host.port)
    finally:
        process.send_signal(signal.SIGINT)
        rest = process.stdout.read()           # not communicate(): readline() may already hold the next lines
        process.wait(timeout=15)

    assert process.returncode == 0, process.stderr.read()
    assert "Sandbox.create()" in rest and "Tunnel closed." in rest
    [pid] = started_tunnels(host)
    assert not alive(pid)
    assert port_is_free(host.port)


@pytest.mark.parametrize("ending", [signal.SIGTERM, signal.SIGHUP])
def test_penguinbox_tunnel_stops_the_tunnel_when_it_is_terminated_or_its_terminal_closes(host, ending):
    process = tunnel_command()
    try:
        assert host.api in process.stdout.readline()
    finally:
        process.send_signal(ending)
        process.wait(timeout=15)

    assert process.returncode == 128 + ending
    [pid] = started_tunnels(host)
    assert not alive(pid)
    assert port_is_free(host.port)


def test_penguinbox_tunnel_with_an_api_already_answering_starts_nothing(host):
    server = serve(host.port, 401)
    try:
        process = tunnel_command()
        out, err = process.communicate(timeout=15)
    finally:
        server.shutdown()
        server.server_close()

    assert process.returncode == 0, err
    assert "already" in out
    assert started_tunnels(host) == []


def test_penguinbox_tunnel_without_install_fails_with_the_next_step(host):
    config.config_file().unlink()

    process = tunnel_command()
    out, err = process.communicate(timeout=15)

    assert process.returncode != 0
    assert "penguinbox install" in err
