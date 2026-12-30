#!/usr/bin/env python3
"""Phase 11D HTTP adjudication demo. M3: loopback default + optional token."""
from __future__ import annotations

import hmac
import ipaddress
import json
import math
import os
import socket
import ssl
import stat
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import TCPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from integrations.deadline_events import DeadlineIntake, OutOfStep, StateError
from src.governance.governor import Governor
from src.governance.operators import OperatorRegistry
from src.governance.proposal import AdaptationDirection

# Without ADJUDICATION_OPERATOR_TOKENS the server has no way to authenticate a person, so operator
# decisions are bare claims (identity_verified=false in the audit log). The governor refuses such
# claims by default; the server opts in explicitly so the demo still works (docs/RED_TEAM.md S2).
from src.governance.anchor import FileAnchorStore


def secure_mode_problems(environ=os.environ) -> list:
    """What stops a secure-mode start (ADJUDICATION_SECURE_MODE=1); empty when the settings are complete.

    Secure mode is the opposite of the demo defaults: it refuses to start unless every decision is tied to one
    person's own credential and the audit log is anchored somewhere the server's own writes cannot rewrite.
    """
    def get(name):
        return (environ.get(name) or "").strip()

    problems = []
    if not get("ADJUDICATION_OPERATOR_TOKENS"):
        problems.append("ADJUDICATION_OPERATOR_TOKENS is not set (per-operator tokens: alice=tok,bob=tok)")
    else:
        short = [name for token, name in _parse_operator_tokens(get("ADJUDICATION_OPERATOR_TOKENS")).items()
                 if len(token) < OperatorRegistry().min_length]
        if short:
            problems.append("operator token too short for " + ", ".join(sorted(short))
                            + " (the registry refuses credentials under %d characters)" % OperatorRegistry().min_length)
    if not get("ADJUDICATION_AUDIT_LOG"):
        problems.append("ADJUDICATION_AUDIT_LOG is not set (the hash-chained audit log file)")
    if not get("ADJUDICATION_ANCHOR_FILE"):
        problems.append("ADJUDICATION_ANCHOR_FILE is not set (the anchor store: a file the server cannot rewrite the log through)")
    elif get("ADJUDICATION_ANCHOR_FILE") == get("ADJUDICATION_AUDIT_LOG"):
        problems.append("ADJUDICATION_ANCHOR_FILE is the same file as the audit log; an anchor beside the log protects nothing")
    return problems


SECURE_MODE = (os.environ.get("ADJUDICATION_SECURE_MODE") or "").strip() == "1"
GOV = Governor(store_path="/tmp/phase11_http_gov", use_semantic=True,  # nosec B108 - demo server, event store only; durable state is ADJUDICATION_AUDIT_LOG
               audit_path=os.environ.get("ADJUDICATION_AUDIT_LOG") or None,
               anchor_store=(FileAnchorStore(os.environ["ADJUDICATION_ANCHOR_FILE"])
                             if (os.environ.get("ADJUDICATION_ANCHOR_FILE") or "").strip()
                             and (os.environ.get("ADJUDICATION_AUDIT_LOG") or "").strip() else None),
               unverified_operators=not os.environ.get("ADJUDICATION_OPERATOR_TOKENS", "").strip(),
               # ADJUDICATION_ADVISORY=1: tightenings are recommended to an operator, never applied automatically
               advisory=(os.environ.get("ADJUDICATION_ADVISORY") or "").strip() == "1",
               advisory_mute_s=float((os.environ.get("ADJUDICATION_ADVISORY_MUTE_S") or "86400").strip()))
ADJUDICATION_TOKEN = os.environ.get("ADJUDICATION_TOKEN", "").strip()
MAX_BODY_BYTES = 1_000_000
DECISIONS = ("approve", "approve_loosen", "approve_disable", "reject", "rejected")


def _deadline_intake():
    """The deadline event intake, if ADJUDICATION_DEADLINE_STATE names a file for it. It needs advisory mode, so events
    can only lead to recommendations, and the audit log, which holds the other half of what it saves."""
    path = (os.environ.get("ADJUDICATION_DEADLINE_STATE") or "").strip()
    if not path:
        return None
    if not (os.environ.get("ADJUDICATION_AUDIT_LOG") or "").strip():
        raise SystemExit("ADJUDICATION_DEADLINE_STATE needs ADJUDICATION_AUDIT_LOG")
    if not GOV.advisory:
        raise SystemExit("ADJUDICATION_DEADLINE_STATE needs ADJUDICATION_ADVISORY=1: events must not tighten on their own")
    return DeadlineIntake(GOV, path, max_age_s=float((os.environ.get("ADJUDICATION_DEADLINE_MAX_AGE_S") or "60").strip()))


EVENTS = _deadline_intake()


def _parse_operator_tokens(spec: str) -> dict:
    """ADJUDICATION_OPERATOR_TOKENS="alice=tokenA,bob=tokenB" -> {token: operator}."""
    out = {}
    for part in filter(None, (s.strip() for s in spec.split(","))):
        name, _, token = part.partition("=")
        if name.strip() and token.strip():
            out[token.strip()] = name.strip()
    return out


OPERATOR_TOKENS = _parse_operator_tokens(os.environ.get("ADJUDICATION_OPERATOR_TOKENS", ""))
# ADJUDICATION_SOURCE_TOKENS="monitor=tok1,agent-supervisor=tok2": machine sources that may only send
# tightening signals and loosening REQUESTS. They can never decide a proposal or create boundaries.
SOURCE_TOKENS = _parse_operator_tokens(os.environ.get("ADJUDICATION_SOURCE_TOKENS", ""))


_REGISTRY_CACHE: dict = {"key": None, "registry": None}


def _sync_operators():
    """Keep the governor's operator registry in step with the configured operator tokens, so a
    decision is authenticated in the core as well as at the HTTP layer. Read per request because
    the tokens are module settings."""
    key = tuple(sorted(OPERATOR_TOKENS.items()))
    if key != _REGISTRY_CACHE["key"]:
        registry = None
        if OPERATOR_TOKENS:
            registry = OperatorRegistry(min_length=6)
            for token, name in OPERATOR_TOKENS.items():
                registry.register(name, token)
        _REGISTRY_CACHE.update(key=key, registry=registry)
    GOV.authority.operators = _REGISTRY_CACHE["registry"]


_SOURCE_CACHE: dict = {"key": None, "registry": None}


def _sync_sources():
    key = tuple(sorted(SOURCE_TOKENS.items()))
    if key != _SOURCE_CACHE["key"]:
        registry = None
        if SOURCE_TOKENS:
            registry = OperatorRegistry(min_length=6)
            for token, name in SOURCE_TOKENS.items():
                registry.register(name, token)
        _SOURCE_CACHE.update(key=key, registry=registry)
    GOV.signals.sources = _SOURCE_CACHE["registry"]


class BadRequest(Exception):
    def __init__(self, message: str, code: int = 400):
        super().__init__(message)
        self.code = code


def _finite_positive(data: dict, field: str) -> float:
    if field not in data:
        raise BadRequest(f"missing required field: {field}")
    v = data[field]
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        raise BadRequest(f"{field} must be a number")
    try:
        f = float(v)
    except ValueError:
        raise BadRequest(f"{field} must be a number")
    if not math.isfinite(f) or f <= 0:
        raise BadRequest(f"{field} must be a finite number greater than 0")
    return f


def _required_str(data: dict, field: str) -> str:
    v = data.get(field)
    if not isinstance(v, str) or not v.strip():
        raise BadRequest(f"missing required field: {field}")
    return v.strip()


def _eq(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


# One request at a time, whichever listener it came in on: the governor is not thread safe.
_ONE_AT_A_TIME = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    # A client that connects and then says nothing (or never finishes a TLS handshake) is dropped after this long
    # instead of blocking everyone else.
    timeout = 15

    def handle(self):
        try:
            super().handle()
        except (ssl.SSLError, ConnectionError, socket.timeout) as e:
            self.close_connection = True
            sys.stderr.write("%s - connection dropped: %s\n" % (self.address_string(), type(e).__name__))

    def address_string(self):
        return self.client_address[0] if self.client_address else "unix-socket"

    def _json(self, code: int, obj):
        body = json.dumps(obj, default=str).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length", 0))
        except ValueError:
            raise BadRequest("invalid Content-Length")
        if n > MAX_BODY_BYTES:
            # Read (and discard) the body before answering. Closing a socket that still has
            # unread data makes the OS reset the connection, and the client would see a
            # reset instead of the 413. Bounded, so a huge claimed length cannot tie us up.
            remaining = min(n, 8 * MAX_BODY_BYTES)
            while remaining > 0:
                chunk = self.rfile.read(min(65536, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
            raise BadRequest("request body too large", 413)
        if n <= 0:
            return {}
        try:
            data = json.loads(self.rfile.read(n).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise BadRequest("request body is not valid JSON")
        if not isinstance(data, dict):
            raise BadRequest("request body must be a JSON object")
        return data

    def _presented_token(self) -> str:
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            return auth[len("Bearer "):].strip()
        return self.headers.get("X-Adjudication-Token", "").strip()

    def _auth(self):
        """Returns (authenticated, operator_id). operator_id is set only when the token
        belongs to one named operator (ADJUDICATION_OPERATOR_TOKENS)."""
        if not ADJUDICATION_TOKEN and not OPERATOR_TOKENS and not SOURCE_TOKENS:
            return True, None
        presented = self._presented_token()
        if not presented:
            return False, None
        for token, name in SOURCE_TOKENS.items():
            if _eq(presented, token):
                return True, None  # authenticated, but only as a source: see _source_name()
        for token, name in OPERATOR_TOKENS.items():
            if _eq(presented, token):
                return True, name
        if ADJUDICATION_TOKEN and _eq(presented, ADJUDICATION_TOKEN):
            return True, None
        return False, None

    def _source_name(self):
        """The machine source this request's token belongs to, or None."""
        presented = self._presented_token()
        if presented:
            for token, name in SOURCE_TOKENS.items():
                if _eq(presented, token):
                    return name
        return None

    def _check_source_scope(self, method, path):
        """A source token reaches only the signal and deadline event endpoints, boundary status and health."""
        if self._source_name() is None:
            return
        ok = path in ("/health", "/deadline-events", "/deadline-status") \
            or (method == "POST" and path in ("/signals/tighten", "/signals/loosen-request")) \
            or (method == "GET" and path.startswith("/boundaries/") and path.count("/") == 2)
        if not ok:
            raise BadRequest("a source credential may only send signals and deadline events and read boundary status", 403)

    def _signal_identity(self, data, token_operator):
        """(source, credential) for a signal request."""
        claimed = data.get("source")
        bound = self._source_name()
        if bound:
            if claimed and str(claimed).strip() != bound:
                raise BadRequest("source does not match the credential used", 403)
            return bound, self._presented_token()
        if token_operator and not claimed:
            return token_operator, None
        return _required_str(data, "source"), None

    def _unauthorized(self):
        return self._json(401, {
            "error": "unauthorized",
            "hint": "Authorization: Bearer <token> or X-Adjudication-Token",
        })

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _dispatch(self, fn):
        try:
            with _ONE_AT_A_TIME:
                return fn()
        except BadRequest as e:
            return self._json(e.code, {"error": str(e)})
        except PermissionError as e:
            return self._json(403, {"error": str(e)})
        except Exception:
            traceback.print_exc(file=sys.stderr)
            return self._json(500, {"error": "internal error"})

    def do_GET(self):
        return self._dispatch(self._get)

    def do_POST(self):
        return self._dispatch(self._post)

    def _get(self):
        path = urlparse(self.path).path
        authed, _ = self._auth()
        auth_required = bool(ADJUDICATION_TOKEN or OPERATOR_TOKENS or SOURCE_TOKENS)
        if path == "/health":
            body = {"status": "ok", "auth_required": auth_required, "demo": True}
            if authed:
                body.update(GOV.get_status())
            return self._json(200, body)
        if not authed:
            return self._unauthorized()
        self._check_source_scope("GET", path)
        if path.startswith("/boundaries/") and path.count("/") == 2:
            bid = path[len("/boundaries/"):]
            try:
                return self._json(200, GOV.boundary_status(bid))
            except KeyError:
                return self._json(404, {"error": f"boundary {bid} not found"})
        if path in ("/deadline-events", "/deadline-status"):
            if EVENTS is None:
                raise BadRequest("this server takes no deadline events (ADJUDICATION_DEADLINE_STATE is not set)", 404)
            if path == "/deadline-status":
                return self._json(200, EVENTS.status())
            q = parse_qs(urlparse(self.path).query)
            try:
                return self._json(200, EVENTS.position(q.get("kernel_id", [""])[0], q.get("origin", ["supervisor"])[0]))
            except ValueError as e:
                raise BadRequest(str(e))
        if path == "/audit":
            ok, problem = GOV.audit.verify()
            return self._json(200, {"length": len(GOV.audit.entries), "head": GOV.audit.head,
                                    "chain_intact": ok, "problem": problem})
        if path == "/proposals/pending":
            pending = GOV.list_pending_review()
            return self._json(200, {
                "proposals": [{
                    "proposal_id": p.proposal_id,
                    "boundary_id": p.boundary_id,
                    "direction": p.direction.value,
                    "current_value": p.current_value,
                    "proposed_value": p.proposed_value,
                    "reason": p.reason,
                    "status": p.status.value,
                    "created_at": p.created_at,
                    "source": p.notes.get("source"),
                    "evidence": p.notes.get("evidence"),
                } for p in pending],
                "holds": GOV.list_holds(),
            })
        if path.startswith("/proposals/") and path.endswith("/evidence"):
            pid = path[len("/proposals/"):-len("/evidence")].strip("/")
            try:
                return self._json(200, GOV.get_evidence_pack(pid))
            except KeyError:
                return self._json(404, {"error": f"proposal {pid} not found"})
        return self._json(404, {"error": "not found"})

    def _signal(self, path, data, token_operator):
        bid = _required_str(data, "boundary_id")
        source, credential = self._signal_identity(data, token_operator)
        common = {"reason": str(data.get("reason", "")), "evidence": data.get("evidence"),
                  "credential": credential, "idempotency_key": data.get("idempotency_key")}
        try:
            if path == "/signals/tighten":
                result = GOV.propose_tightening(bid, source=source, new_limit=data.get("new_limit"),
                                                factor=data.get("factor"), **common)
            else:
                result = GOV.request_loosening(bid, requested_by=source, new_limit=data.get("new_limit"), **common)
        except KeyError:
            raise BadRequest(f"boundary {bid} not found", 404)
        except ValueError as e:
            raise BadRequest(str(e))
        return self._json(200, result)

    def _deadline_events(self, batch, token_operator):
        """One batch from a kernel's reporter. 200 means it is saved; anything else means send again."""
        if EVENTS is None:
            raise BadRequest("this server takes no deadline events (ADJUDICATION_DEADLINE_STATE is not set)", 404)
        bound = self._source_name()
        if SOURCE_TOKENS and not bound:
            raise BadRequest("source tokens are configured: send events with the reporter's own", 403)
        try:
            return self._json(200, EVENTS.accept(batch, bound or token_operator or "kernel-deadline-events",
                                                 self._presented_token() if bound else None))
        except OutOfStep as e:
            return self._json(409, {"error": str(e), "expected": e.expected})
        except StateError as e:
            return self._json(503, {"error": str(e)})
        except ValueError as e:
            raise BadRequest(str(e))

    def _post(self):
        _sync_operators()
        _sync_sources()
        authed, token_operator = self._auth()
        if not authed:
            return self._unauthorized()
        path = urlparse(self.path).path
        self._check_source_scope("POST", path)
        data = self._read_json()
        if path in ("/signals/tighten", "/signals/loosen-request"):
            return self._signal(path, data, token_operator)
        if path == "/deadline-events":
            return self._deadline_events(data, token_operator)
        if path == "/boundaries":
            bid = _required_str(data, "boundary_id") if "boundary_id" in data else "demo"
            limit = _finite_positive(data, "initial_limit") if "initial_limit" in data else 100.0
            try:
                GOV.boundaries.create_boundary(bid, data.get("resource", bid), limit)
            except ValueError:
                return self._json(409, {"error": f"boundary {bid} already exists"})
            return self._json(200, {"boundary_id": bid, "limit": limit})
        if path == "/proposals/loosen":
            bid = _required_str(data, "boundary_id")
            proposed = _finite_positive(data, "proposed_value")
            try:
                current = GOV.boundaries.get_boundary(bid).current_limit
            except KeyError:
                raise BadRequest("boundary not found", 404)
            prop = GOV.proposals.create_proposal(
                boundary_id=bid, source_evidence=[], current_value=current,
                proposed_value=proposed,
                reason=str(data.get("reason", "operator-requested loosen"))[:500],
                direction=AdaptationDirection.LOOSEN,
            )
            updated = GOV.submit_for_review(prop)
            return self._json(200, {"proposal_id": updated.proposal_id, "status": updated.status.value})
        if path.startswith("/proposals/") and path.endswith("/decide"):
            pid = path[len("/proposals/"):-len("/decide")].strip("/")
            decision = _required_str(data, "decision").lower()
            if decision not in DECISIONS:
                raise BadRequest(f"decision must be one of {', '.join(DECISIONS)}")
            claimed = data.get("operator_id")
            if OPERATOR_TOKENS and not token_operator:
                raise BadRequest("named operators are configured: decide with an operator's own credential", 403)
            if token_operator:
                if claimed and str(claimed).strip() != token_operator:
                    raise BadRequest("operator_id does not match the credential used", 403)
                operator = token_operator
            else:
                operator = _required_str(data, "operator_id")
                if operator.lower() == "anonymous":
                    raise BadRequest("operator_id must identify the operator")
            try:
                GOV.proposals.get_proposal(pid)
            except KeyError:
                raise BadRequest(f"proposal {pid} not found", 404)
            try:
                result = GOV.apply_operator_decision(
                    pid, decision, operator, str(data.get("rationale", ""))[:1000],
                    credential=self._presented_token() if token_operator else None)
            except PermissionError as e:
                raise BadRequest(str(e), 403)
            except ValueError as e:
                raise BadRequest(str(e))
            final = GOV.proposals.get_proposal(pid)
            return self._json(200, {
                "proposal_id": final.proposal_id,
                "status": final.status.value,
                "decided_by": operator,
                "identity_verified": bool(token_operator),
                "detail": str(result[1]),
            })
        return self._json(404, {"error": "not found"})


def _is_loopback_host(host: str) -> bool:
    """True only for a host that binds to this machine alone.

    Anything else needs ALLOW_PUBLIC_BIND=1: an empty string and "0" bind every interface, and a LAN address or a
    hostname reaches other machines.
    """
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


class TransportError(ValueError):
    """A TLS or socket setting that must stop the server from starting."""


def tls_context(environ=os.environ):
    """An ssl.SSLContext from ADJUDICATION_TLS_CERT / _KEY / _CLIENT_CA, or None when TLS is not configured.

    TLS 1.2 or newer. With ADJUDICATION_TLS_CLIENT_CA set, a client must present a certificate signed by that CA before
    any request is read (mutual TLS). Half a configuration is an error, never a quiet fall back to plain HTTP."""
    cert, key, ca = ((environ.get("ADJUDICATION_TLS_" + n) or "").strip() for n in ("CERT", "KEY", "CLIENT_CA"))
    if not (cert or key or ca):
        return None
    if not (cert and key):
        raise TransportError("TLS needs both ADJUDICATION_TLS_CERT and ADJUDICATION_TLS_KEY")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        ctx.load_cert_chain(cert, key)
        if ca:
            ctx.load_verify_locations(ca)
            ctx.verify_mode = ssl.CERT_REQUIRED
    except (OSError, ssl.SSLError) as e:
        raise TransportError(f"cannot load the TLS files: {e}") from e
    return ctx


class TLSServer(HTTPServer):
    def __init__(self, address, handler, context):
        self.context = context
        super().__init__(address, handler)

    def get_request(self):
        conn, addr = super().get_request()
        # The handshake happens on the first read, inside the handler and under its timeout, not here in accept().
        return self.context.wrap_socket(conn, server_side=True, do_handshake_on_connect=False), addr


class UnixServer(HTTPServer):
    """HTTP over a Unix socket: nothing leaves the machine, and the file's permissions decide who may connect."""
    address_family = socket.AF_UNIX

    def __init__(self, path, handler, mode=0o600):
        self.mode, self._made = mode, None
        super().__init__(path, handler)

    def server_bind(self):
        self._remove_stale(self.server_address)
        old = os.umask(0o177)                    # never, even for a moment, more open than owner-only
        try:
            TCPServer.server_bind(self)          # HTTPServer's own version expects a (host, port) pair
        finally:
            os.umask(old)
        st = os.lstat(self.server_address)
        self._made = (st.st_dev, st.st_ino)
        os.chmod(self.server_address, self.mode)
        self.server_name, self.server_port = "localhost", 0

    @staticmethod
    def _remove_stale(path):
        """Remove a socket left by a dead server. Anything else at that path, or a live server, stops the start."""
        try:
            if not stat.S_ISSOCK(os.lstat(path).st_mode):
                raise TransportError(f"{path} exists and is not a socket")
        except FileNotFoundError:
            return
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.settimeout(1)
            try:
                probe.connect(path)
            except ConnectionRefusedError:
                os.unlink(path)
                return
            except OSError as e:
                raise TransportError(f"cannot tell whether {path} is in use: {e}") from e
        raise TransportError(f"another server is already listening on {path}")

    def server_close(self):
        """Remove the socket file, but only the one this server made: a refused start also ends here."""
        super().server_close()
        try:
            st = os.lstat(self.server_address)
            if self._made == (st.st_dev, st.st_ino):
                os.unlink(self.server_address)
        except OSError:
            pass


def unix_socket_mode(spec: str) -> int:
    """ADJUDICATION_UNIX_SOCKET_MODE: owner and group bits only ("600", "660"). Default 600."""
    try:
        mode = int((spec or "600").strip(), 8)
    except ValueError:
        raise TransportError("ADJUDICATION_UNIX_SOCKET_MODE must be octal, such as 600 or 660") from None
    if mode & ~0o660 or not mode & 0o600 == 0o600:
        raise TransportError("ADJUDICATION_UNIX_SOCKET_MODE may be 600, 640, 620 or 660: never open to every user")
    return mode


def main():
    if SECURE_MODE:
        problems = secure_mode_problems()
        if problems:
            print("REFUSING to start in secure mode (ADJUDICATION_SECURE_MODE=1):", file=sys.stderr)
            for problem in problems:
                print("  - " + problem, file=sys.stderr)
            sys.exit(2)
        print("Secure mode: per-operator tokens, audit log and anchor store are configured.", file=sys.stderr)
    else:
        print("DEMO MODE: ADJUDICATION_SECURE_MODE=1 turns on the checks a deployment needs "
              "(per-operator tokens, audit log, anchor store).", file=sys.stderr)
    unix_path = (os.environ.get("ADJUDICATION_UNIX_SOCKET") or "").strip()
    # With a Unix socket configured, TCP is opened only if it is asked for as well.
    tcp = not unix_path or bool(os.environ.get("ADJUDICATION_PORT") or len(sys.argv) > 1)
    try:
        context = tls_context()
        socket_mode = unix_socket_mode(os.environ.get("ADJUDICATION_UNIX_SOCKET_MODE", ""))
    except TransportError as e:
        print("REFUSING to start: %s" % e, file=sys.stderr)
        sys.exit(2)
    host = os.environ.get("ADJUDICATION_HOST", "127.0.0.1")
    port = int(os.environ.get("ADJUDICATION_PORT", sys.argv[1] if len(sys.argv) > 1 else "8765"))
    public = tcp and not _is_loopback_host(host)
    if public and os.environ.get("ALLOW_PUBLIC_BIND", "") != "1":
        print("REFUSING public bind to %s. Use 127.0.0.1 or ALLOW_PUBLIC_BIND=1." % host, file=sys.stderr)
        sys.exit(2)
    if public and SECURE_MODE and context is None:
        print("REFUSING a public bind without TLS in secure mode: tokens would travel in the clear. "
              "Set ADJUDICATION_TLS_CERT and ADJUDICATION_TLS_KEY.", file=sys.stderr)
        sys.exit(2)
    if public:
        print("WARNING: public bind %s — set ADJUDICATION_TOKEN%s." % (
            host, "" if context else " and ADJUDICATION_TLS_CERT/_KEY (tokens travel in the clear without TLS)"), file=sys.stderr)
    if not ADJUDICATION_TOKEN and not OPERATOR_TOKENS and not SOURCE_TOKENS:
        print("WARNING: no token configured: every endpoint is unauthenticated%s." % ("" if public else " (loopback only)"),
              file=sys.stderr)
    elif ADJUDICATION_TOKEN and not OPERATOR_TOKENS:
        print("NOTE: one shared token: operator_id in the request body is self-asserted. "
              "Set ADJUDICATION_OPERATOR_TOKENS=alice=tok,bob=tok to bind identity to credentials.", file=sys.stderr)
    auth = bool(ADJUDICATION_TOKEN or OPERATOR_TOKENS or SOURCE_TOKENS)
    servers = []
    try:
        if unix_path:
            servers.append(UnixServer(unix_path, Handler, socket_mode))
            print("Phase 11D on unix:%s mode %o (auth_required=%s)" % (unix_path, socket_mode, auth), flush=True)
        if tcp:
            servers.append(TLSServer((host, port), Handler, context) if context else HTTPServer((host, port), Handler))
            print("Phase 11D on %s://%s:%s (auth_required=%s%s)" % (
                "https" if context else "http", host, port, auth,
                ", client certificate required" if context and context.verify_mode == ssl.CERT_REQUIRED else ""), flush=True)
    except TransportError as e:
        print("REFUSING to start: %s" % e, file=sys.stderr)
        sys.exit(2)
    for extra in servers[1:]:
        threading.Thread(target=extra.serve_forever, daemon=True).start()
    try:
        servers[0].serve_forever()
    finally:
        for s in servers:
            if isinstance(s, UnixServer):
                s.server_close()             # removes the socket file


if __name__ == "__main__":
    main()
