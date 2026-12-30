"""Adjudication server transport (threat T10): Unix socket, TLS, mutual TLS, and the settings that must stop a start.

Certificates are made with the `openssl` command at test time; nothing secret is committed.
"""
import http.client
import json
import os
import socket
import ssl
import stat
import subprocess
import sys
import threading
import time
from http.server import HTTPServer
from pathlib import Path

import pytest

import scripts.adjudication_server as srv

ROOT = Path(__file__).resolve().parents[1]


def serve(server):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost", timeout=5)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(5)
        self.sock.connect(self.path)


def ask(conn, path="/health", method="GET", body=None, token=None):
    conn.request(method, path, None if body is None else json.dumps(body),
                 {"Authorization": f"Bearer {token}"} if token else {})
    r = conn.getresponse()
    out = r.status, json.loads(r.read())
    conn.close()
    return out


@pytest.fixture(scope="module")
def pki(tmp_path_factory):
    d = tmp_path_factory.mktemp("pki")

    def ossl(*a):
        subprocess.run(["openssl", *a], cwd=d, check=True, capture_output=True)
    for ca in ("ca", "other-ca"):
        ossl("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "2",
             "-keyout", f"{ca}.key", "-out", f"{ca}.crt", "-subj", f"/CN={ca}", "-addext", "keyUsage=critical,keyCertSign")
    for name, ca in (("server", "ca"), ("client", "ca"), ("stranger", "other-ca")):
        ossl("req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-keyout", f"{name}.key",
             "-out", f"{name}.csr", "-subj", f"/CN={name}")
        (d / "ext").write_text("subjectAltName=IP:127.0.0.1\nauthorityKeyIdentifier=keyid\n")
        ossl("x509", "-req", "-in", f"{name}.csr", "-CA", f"{ca}.crt", "-CAkey", f"{ca}.key", "-CAcreateserial",
             "-days", "2", "-out", f"{name}.crt", "-extfile", "ext")
    return d


def tls_env(pki, **kw):
    return {"ADJUDICATION_TLS_CERT": str(pki / "server.crt"), "ADJUDICATION_TLS_KEY": str(pki / "server.key"), **kw}


def tls_server(env):
    return serve(srv.TLSServer(("127.0.0.1", 0), srv.Handler, srv.tls_context(env)))


def client(server, pki, cert=None, ca="ca"):
    ctx = ssl.create_default_context(cafile=str(pki / f"{ca}.crt"))
    if cert:
        ctx.load_cert_chain(pki / f"{cert}.crt", pki / f"{cert}.key")
    return http.client.HTTPSConnection("127.0.0.1", server.server_address[1], context=ctx, timeout=5)


class TestTLS:
    def test_a_client_that_trusts_the_ca_is_served(self, pki):
        s = tls_server(tls_env(pki))
        try:
            assert ask(client(s, pki))[0] == 200
        finally:
            s.shutdown()

    def test_a_client_that_does_not_trust_the_ca_refuses_the_server(self, pki):
        s = tls_server(tls_env(pki))
        try:
            with pytest.raises(ssl.SSLCertVerificationError):
                ask(client(s, pki, ca="other-ca"))
        finally:
            s.shutdown()

    def test_plain_http_to_a_tls_port_gets_nothing_and_the_server_survives(self, pki):
        s = tls_server(tls_env(pki))
        try:
            with pytest.raises((http.client.HTTPException, ConnectionError)):
                ask(http.client.HTTPConnection("127.0.0.1", s.server_address[1], timeout=5))
            assert ask(client(s, pki))[0] == 200
        finally:
            s.shutdown()

    def test_the_token_and_the_answer_are_not_on_the_wire(self, pki, monkeypatch):
        monkeypatch.setattr(srv, "ADJUDICATION_TOKEN", "super-secret-token")
        s, seen = tls_server(tls_env(pki)), bytearray()
        tap = socket.create_server(("127.0.0.1", 0))

        def relay():
            a, _ = tap.accept()
            b = socket.create_connection(s.server_address)

            def pump(x, y):
                try:
                    while data := x.recv(65536):
                        seen.extend(data)
                        y.sendall(data)
                    y.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
            threading.Thread(target=pump, args=(b, a), daemon=True).start()
            pump(a, b)
        threading.Thread(target=relay, daemon=True).start()
        try:
            ctx = ssl.create_default_context(cafile=str(pki / "ca.crt"))
            conn = http.client.HTTPSConnection("127.0.0.1", tap.getsockname()[1], context=ctx, timeout=5)
            code, body = ask(conn, "/audit", token="super-secret-token")
            assert code == 200 and "chain_intact" in body
            assert len(seen) > 500 and b"super-secret-token" not in seen and b"chain_intact" not in seen
        finally:
            s.shutdown()
            tap.close()

    def test_a_client_stuck_in_the_handshake_does_not_block_others_for_ever(self, pki, monkeypatch):
        monkeypatch.setattr(srv.Handler, "timeout", 0.3)
        s = tls_server(tls_env(pki))
        try:
            with socket.create_connection(s.server_address):       # connects and says nothing
                time.sleep(0.05)
                t = time.monotonic()
                assert ask(client(s, pki))[0] == 200
                assert time.monotonic() - t < 3
        finally:
            s.shutdown()

    def test_tls_1_1_is_refused(self, pki):
        assert srv.tls_context(tls_env(pki)).minimum_version == ssl.TLSVersion.TLSv1_2


class TestMutualTLS:
    @pytest.fixture
    def server(self, pki):
        s = tls_server(tls_env(pki, ADJUDICATION_TLS_CLIENT_CA=str(pki / "ca.crt")))
        yield s
        s.shutdown()

    def test_a_client_with_a_certificate_from_the_ca_is_served(self, server, pki):
        assert ask(client(server, pki, cert="client"))[0] == 200

    @pytest.mark.parametrize("cert", [None, "stranger"])
    def test_no_certificate_or_a_strangers_is_refused(self, server, pki, cert):
        with pytest.raises((ssl.SSLError, ConnectionError, http.client.HTTPException)):
            ask(client(server, pki, cert=cert))
        assert ask(client(server, pki, cert="client"))[0] == 200      # and the server is still up


class TestBadTLSSettings:
    @pytest.mark.parametrize("drop", ["ADJUDICATION_TLS_CERT", "ADJUDICATION_TLS_KEY"])
    def test_half_a_configuration_is_an_error_not_plain_http(self, pki, drop):
        env = tls_env(pki)
        del env[drop]
        with pytest.raises(srv.TransportError):
            srv.tls_context(env)

    def test_a_client_ca_alone_is_an_error(self, pki):
        with pytest.raises(srv.TransportError):
            srv.tls_context({"ADJUDICATION_TLS_CLIENT_CA": str(pki / "ca.crt")})

    def test_a_key_that_does_not_match_and_a_missing_file_are_errors(self, pki):
        for bad in (str(pki / "client.key"), str(pki / "none.key")):
            with pytest.raises(srv.TransportError):
                srv.tls_context(tls_env(pki, ADJUDICATION_TLS_KEY=bad))

    def test_nothing_set_means_no_tls(self):
        assert srv.tls_context({}) is None


class TestUnixSocket:
    def test_it_serves_and_only_the_owner_can_open_it(self, tmp_path):
        path = str(tmp_path / "gov.sock")
        s = serve(srv.UnixServer(path, srv.Handler))
        try:
            assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
            assert ask(UnixConnection(path))[0] == 200
        finally:
            s.shutdown()
            s.server_close()
        assert not os.path.exists(path)

    def test_tokens_still_apply(self, tmp_path, monkeypatch):
        monkeypatch.setattr(srv, "ADJUDICATION_TOKEN", "tok-123")
        path = str(tmp_path / "gov.sock")
        s = serve(srv.UnixServer(path, srv.Handler, 0o660))
        try:
            assert stat.S_IMODE(os.stat(path).st_mode) == 0o660
            assert ask(UnixConnection(path), "/audit")[0] == 401
            assert ask(UnixConnection(path), "/audit", token="tok-123")[0] == 200
        finally:
            s.shutdown()
            s.server_close()

    def test_a_dead_servers_socket_is_replaced_and_a_live_one_is_not(self, tmp_path):
        path = str(tmp_path / "gov.sock")
        dead = socket.socket(socket.AF_UNIX)
        dead.bind(path)
        dead.close()
        s = serve(srv.UnixServer(path, srv.Handler))
        try:
            with pytest.raises(srv.TransportError, match="already listening"):
                srv.UnixServer(path, srv.Handler)
            assert ask(UnixConnection(path))[0] == 200
        finally:
            s.shutdown()
            s.server_close()

    def test_an_ordinary_file_at_the_path_is_never_deleted(self, tmp_path):
        path = tmp_path / "notes.txt"
        path.write_text("keep me")
        with pytest.raises(srv.TransportError, match="not a socket"):
            srv.UnixServer(str(path), srv.Handler)
        assert path.read_text() == "keep me"

    @pytest.mark.parametrize("bad", ["666", "777", "606", "060", "4600", "rw", "0"])
    def test_a_mode_open_to_everyone_or_nonsense_is_refused(self, bad):
        with pytest.raises(srv.TransportError):
            srv.unix_socket_mode(bad)

    @pytest.mark.parametrize("ok,mode", [("", 0o600), ("600", 0o600), ("0660", 0o660)])
    def test_good_modes(self, ok, mode):
        assert srv.unix_socket_mode(ok) == mode


class TestRequestsAreSerialised:
    def test_two_listeners_never_run_the_governor_at_once(self, tmp_path, monkeypatch):
        running, most = [0], [0]

        def slow(self):
            running[0] += 1
            most[0] = max(most[0], running[0])
            time.sleep(0.05)
            running[0] -= 1
            return self._json(200, {})
        monkeypatch.setattr(srv.Handler, "_get", slow)
        path = str(tmp_path / "gov.sock")
        u, t = serve(srv.UnixServer(path, srv.Handler)), serve(HTTPServer(("127.0.0.1", 0), srv.Handler))
        try:
            jobs = [threading.Thread(target=ask, args=(c,)) for _ in range(4) for c in
                    (UnixConnection(path), http.client.HTTPConnection("127.0.0.1", t.server_address[1], timeout=5))]
            [j.start() for j in jobs]; [j.join() for j in jobs]
            assert most[0] == 1
        finally:
            u.shutdown(); t.shutdown(); u.server_close()


class TestStartingTheScript:
    def start(self, tmp_path, *args, **env):
        base = {k: v for k, v in os.environ.items() if not k.startswith("ADJUDICATION_") and k != "ALLOW_PUBLIC_BIND"}
        return subprocess.Popen([sys.executable, str(ROOT / "scripts/adjudication_server.py"), *args], text=True,
                                env={**base, **env}, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=tmp_path)

    def test_a_unix_socket_alone_opens_no_tcp_port(self, tmp_path):
        path = str(tmp_path / "gov.sock")
        p = self.start(tmp_path, ADJUDICATION_UNIX_SOCKET=path)
        try:
            assert "unix:" in p.stdout.readline()
            assert ask(UnixConnection(path))[0] == 200
            links = [os.readlink(f"/proc/{p.pid}/fd/{f}") for f in os.listdir(f"/proc/{p.pid}/fd")]
            inodes = {x[8:-1] for x in links if x.startswith("socket:")}
            tcp = [line.split() for f in ("tcp", "tcp6") if os.path.exists(f"/proc/{p.pid}/net/{f}")
                   for line in open(f"/proc/{p.pid}/net/{f}").readlines()[1:]]
            assert not [r for r in tcp if r[9] in inodes and r[3] == "0A"]
        finally:
            p.kill(); p.communicate()

    def test_secure_mode_refuses_a_public_bind_without_tls(self, tmp_path):
        p = self.start(tmp_path, "0", ADJUDICATION_SECURE_MODE="1", ADJUDICATION_OPERATOR_TOKENS="alice=long-enough-token-1",
                       ADJUDICATION_AUDIT_LOG=str(tmp_path / "a.jsonl"), ADJUDICATION_ANCHOR_FILE=str(tmp_path / "anchor"),
                       ADJUDICATION_HOST="0.0.0.0", ALLOW_PUBLIC_BIND="1")
        _, err = p.communicate(timeout=20)
        assert p.returncode == 2 and "without TLS" in err

    def test_half_a_tls_configuration_does_not_start(self, tmp_path):
        p = self.start(tmp_path, "0", ADJUDICATION_TLS_CERT="/nonexistent.crt")
        _, err = p.communicate(timeout=20)
        assert p.returncode == 2 and "REFUSING" in err
