"""Adjudication server: only a loopback host may bind without ALLOW_PUBLIC_BIND=1."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import scripts.adjudication_server as srv


class _NoServe:
    def __init__(self, address, handler):
        self.address = address

    def serve_forever(self):
        return None


@pytest.mark.parametrize("host", ["", "0", "0.0.0.0", "::", "[::]", "192.168.1.5", "10.0.0.7", "example.org"])
def test_a_non_loopback_host_is_refused_without_the_flag(host, monkeypatch):
    monkeypatch.setattr(srv, "SECURE_MODE", False)
    monkeypatch.setattr(srv, "HTTPServer", _NoServe)
    monkeypatch.setenv("ADJUDICATION_HOST", host)
    monkeypatch.setenv("ADJUDICATION_PORT", "8765")
    monkeypatch.delenv("ALLOW_PUBLIC_BIND", raising=False)
    with pytest.raises(SystemExit) as exc:
        srv.main()
    assert exc.value.code == 2


@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.2", "::1", "[::1]", "localhost"])
def test_a_loopback_host_starts_without_the_flag(host, monkeypatch):
    monkeypatch.setattr(srv, "SECURE_MODE", False)
    monkeypatch.setattr(srv, "HTTPServer", _NoServe)
    monkeypatch.setenv("ADJUDICATION_HOST", host)
    monkeypatch.setenv("ADJUDICATION_PORT", "8765")
    monkeypatch.delenv("ALLOW_PUBLIC_BIND", raising=False)
    srv.main()


def test_an_unauthenticated_public_bind_does_not_claim_loopback(monkeypatch, capsys):
    monkeypatch.setattr(srv, "SECURE_MODE", False)
    monkeypatch.setattr(srv, "HTTPServer", _NoServe)
    monkeypatch.setattr(srv, "ADJUDICATION_TOKEN", "")
    monkeypatch.setattr(srv, "OPERATOR_TOKENS", {})
    monkeypatch.setattr(srv, "SOURCE_TOKENS", {})
    monkeypatch.setenv("ADJUDICATION_HOST", "192.168.1.5")
    monkeypatch.setenv("ADJUDICATION_PORT", "8765")
    monkeypatch.setenv("ALLOW_PUBLIC_BIND", "1")
    srv.main()
    err = capsys.readouterr().err
    assert "unauthenticated" in err
    assert "loopback only" not in err
