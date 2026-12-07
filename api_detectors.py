"""Safe HTTP integration for teacher-configured detector APIs."""

import http.client
import ipaddress
import json
import math
import os
import re
import socket
import ssl
import threading
import time
import unicodedata
from collections import defaultdict, deque
from urllib.parse import urlencode, urlsplit, urlunsplit

from cryptography.fernet import Fernet, InvalidToken

from detectors.base import Detector

MAX_RESPONSE_BYTES = 1024 * 1024
MAX_DETECTORS_PER_TEACHER = 5
RATE_LIMIT_CALLS = 10
RATE_LIMIT_WINDOW = 60
_rate_lock = threading.Lock()
_rate_calls = defaultdict(deque)
_SAFE_PATH = re.compile(
    r"[A-Za-z_][A-Za-z0-9_-]*(?:(?:\[(?:0|[1-9][0-9]*)\])|(?:\.[A-Za-z_][A-Za-z0-9_-]*))*\Z"
)
_PATH_PART = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*|\[(?:0|[1-9][0-9]*)\]")
_HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+\Z")
_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
_FORBIDDEN_AUTH_HEADERS = {
    "connection", "content-length", "host", "transfer-encoding", "upgrade",
}


class DetectorConfigurationError(ValueError):
    """A detector configuration is invalid or cannot be decrypted."""


class DetectorRequestError(ValueError):
    """A safe, user-facing detector request failure."""


class RateLimitExceeded(DetectorRequestError):
    pass


def _fernet():
    key = os.environ.get("DETECTOR_SECRET_KEY", "")
    if not key:
        raise DetectorConfigurationError(
            "Set DETECTOR_SECRET_KEY to a valid Fernet key before starting the app."
        )
    try:
        return Fernet(key.encode("ascii"))
    except (UnicodeEncodeError, TypeError, ValueError):
        raise DetectorConfigurationError(
            "DETECTOR_SECRET_KEY must be a valid Fernet key; generate one with Fernet.generate_key()."
        ) from None


def validate_secret_key():
    """Fail during app startup rather than when a teacher first saves a secret."""
    _fernet()


def encrypt_secret(secret):
    if not secret:
        return None
    return _fernet().encrypt(secret.encode("utf-8")).decode("ascii")


def decrypt_secret(token):
    if not token:
        return ""
    try:
        return _fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeEncodeError, ValueError):
        raise DetectorConfigurationError("re-enter the key") from None


def allow_teacher_call(teacher_id, now=None):
    """In-process sliding-window limit; counters reset on restart and are per worker."""
    now = time.monotonic() if now is None else now
    with _rate_lock:
        calls = _rate_calls[teacher_id]
        while calls and calls[0] <= now - RATE_LIMIT_WINDOW:
            calls.popleft()
        if len(calls) >= RATE_LIMIT_CALLS:
            return False
        calls.append(now)
        return True


def _is_dev_local_url(scheme, hostname):
    return (
        os.environ.get("ALLOW_INSECURE_DETECTOR_URLS") == "1"
        and scheme == "http"
        and hostname.rstrip(".").lower() == "localhost"
    )


def _blocked_hosts():
    hosts = set()
    for variable in ("SUPABASE_URL", "DATABASE_URL"):
        value = os.environ.get(variable, "")
        try:
            host = urlsplit(value).hostname
        except ValueError:
            host = None
        if host:
            try:
                hosts.add(host.rstrip(".").encode("idna").decode("ascii").lower())
            except UnicodeError:
                hosts.add(host.rstrip(".").lower())
    return hosts


def parse_detector_url(url):
    if (
        not isinstance(url, str)
        or not url
        or len(url) > 2048
        or any(ord(char) < 32 or ord(char) == 127 for char in url)
    ):
        raise DetectorConfigurationError("Enter a valid HTTPS URL.")
    try:
        parsed = urlsplit(url)
        raw_host = parsed.hostname
        port = parsed.port
    except ValueError:
        raise DetectorConfigurationError("Enter a valid HTTPS URL.") from None
    if not raw_host or parsed.username is not None or parsed.password is not None:
        raise DetectorConfigurationError("The URL must include a host and no credentials.")
    hostname = raw_host.rstrip(".")
    if not hostname or (
        not hostname.isascii()
        and any(
            char != "." and unicodedata.category(char)[0] not in "LMN"
            for char in hostname
        )
    ):
        raise DetectorConfigurationError("The URL host is not valid IDNA.")
    try:
        ascii_host = hostname.encode("idna").decode("ascii").lower()
    except UnicodeError:
        raise DetectorConfigurationError("The URL host is not valid IDNA.") from None
    try:
        ipaddress.ip_address(ascii_host)
        ip_literal = True
    except ValueError:
        ip_literal = False
    if not ascii_host or (
        not ip_literal
        and (
            len(ascii_host) > 253
            or any(
                not _HOST_LABEL.fullmatch(label)
                or (label.startswith("xn--") and not _valid_idna_label(label))
                for label in ascii_host.split(".")
            )
        )
    ):
        raise DetectorConfigurationError("The URL host is not valid IDNA.")
    if ip_literal and _forbidden_ip(ascii_host):
        raise DetectorConfigurationError("This host resolves to a disallowed address.")
    if ascii_host in _blocked_hosts():
        raise DetectorConfigurationError("This host is not allowed.")

    scheme = parsed.scheme.lower()
    dev_local = _is_dev_local_url(scheme, ascii_host)
    if scheme != "https" and not dev_local:
        raise DetectorConfigurationError("Use an HTTPS URL.")
    if parsed.fragment:
        raise DetectorConfigurationError("The URL must not include a fragment.")
    if port is None:
        port = 80 if scheme == "http" else 443
    if port != 443 and not (
        os.environ.get("ALLOW_INSECURE_DETECTOR_URLS") == "1"
        and ascii_host == "localhost"
    ):
        raise DetectorConfigurationError("Only port 443 is allowed.")
    return parsed, ascii_host, port, dev_local


def _valid_idna_label(label):
    try:
        return label.encode("ascii").decode("idna").encode("idna").decode("ascii").lower() == label
    except UnicodeError:
        return False


def _forbidden_ip(address):
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return True
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return (
        ip == ipaddress.ip_address("169.254.169.254")
        or ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    )


def _resolve_address(hostname, port, allow_localhost):
    try:
        records = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except (OSError, socket.gaierror):
        raise DetectorRequestError("could not connect") from None
    addresses = []
    for record in records:
        address = record[4][0]
        if allow_localhost and ipaddress.ip_address(address.split("%", 1)[0]).is_loopback:
            addresses.append(address)
        elif _forbidden_ip(address):
            raise DetectorConfigurationError("This host resolves to a disallowed address.")
        else:
            addresses.append(address)
    if not addresses:
        raise DetectorRequestError("could not connect")
    return addresses[0]


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, port, address, timeout):
        super().__init__(host=host, port=port, timeout=timeout, context=ssl.create_default_context())
        self.address = address

    def connect(self):
        raw = socket.create_connection((self.address, self.port), self.timeout, self.source_address)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host, port, address, timeout):
        super().__init__(host=host, port=port, timeout=timeout)
        self.address = address

    def connect(self):
        self.sock = socket.create_connection((self.address, self.port), self.timeout, self.source_address)


def score_from_response(payload, score_path, score_scale="0-1", invert=False):
    if not valid_score_path(score_path):
        raise DetectorRequestError("score not found")
    current = payload
    for part in _PATH_PART.findall(score_path):
        token = part
        if token.startswith("["):
            index = int(token[1:-1])
            if not isinstance(current, list) or index >= len(current):
                raise DetectorRequestError("score not found")
            current = current[index]
        else:
            if not isinstance(current, dict) or token not in current:
                raise DetectorRequestError("score not found")
            current = current[token]
    if isinstance(current, bool) or not isinstance(current, (int, float)):
        raise DetectorRequestError("unexpected response format")
    try:
        score = float(current)
    except (OverflowError, ValueError):
        raise DetectorRequestError("unexpected response format") from None
    if not math.isfinite(score):
        raise DetectorRequestError("unexpected response format")
    if score_scale == "0-1":
        score *= 100
    elif score_scale != "0-100":
        raise DetectorRequestError("unexpected response format")
    if invert:
        score = 100 - score
    if not math.isfinite(score) or not 0 <= score <= 100:
        raise DetectorRequestError("unexpected response format")
    return round(score, 1)


def valid_score_path(score_path):
    return isinstance(score_path, str) and bool(_SAFE_PATH.fullmatch(score_path))


class ApiDetector(Detector):
    """A single-request custom detector with a DNS-pinned, proxy-free HTTP client."""

    def __init__(self, row):
        name = row["name"]
        try:
            _parsed, host, _port, _local = parse_detector_url(row["url"])
        except DetectorConfigurationError:
            host = "invalid host"
        super().__init__(
            name=name,
            source=f"Your API: {host}",
            description=row.get("description") or f"Custom detector: {name}.",
        )
        self.url = row["url"]
        self.auth_type = row["auth_type"]
        self.auth_header_name = row.get("auth_header_name") or ""
        self.secret_error = None
        try:
            self.secret = decrypt_secret(row.get("secret_encrypted"))
        except DetectorConfigurationError:
            self.secret = ""
            self.secret_error = "re-enter the key"
        self.request_format = row["request_format"]
        self.text_field = row["text_field"]
        self.extra_body = row.get("extra_body") or {}
        self.score_path = row["score_path"]
        self.score_scale = row["score_scale"]
        self.invert = row["invert"]
        self.max_chars = row["max_chars"]
        self.timeout_s = row["timeout_s"]

    def _build_body(self, text):
        extra_body = self.extra_body
        if isinstance(extra_body, str):
            try:
                extra_body = json.loads(extra_body)
            except (TypeError, ValueError):
                raise DetectorRequestError("unexpected response format") from None
        if not isinstance(extra_body, dict):
            raise DetectorRequestError("unexpected response format")
        body = dict(extra_body)
        body[self.text_field] = text
        if self.request_format == "json":
            return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), "application/json"
        if self.request_format == "form" and all(
            isinstance(value, (str, int, float, bool)) for value in body.values()
        ):
            return urlencode(body).encode("ascii"), "application/x-www-form-urlencoded"
        raise DetectorRequestError("unexpected response format")

    def _request(self, text):
        parsed, host, port, dev_local = parse_detector_url(self.url)
        address = _resolve_address(host, port, dev_local)
        body, content_type = self._build_body(text)
        headers = {"Content-Type": content_type, "Connection": "close"}
        if self.auth_type == "bearer":
            headers["Authorization"] = f"Bearer {self.secret}"
        elif self.auth_type == "header":
            headers[self.auth_header_name] = self.secret
        connection_class = _PinnedHTTPConnection if parsed.scheme == "http" else _PinnedHTTPSConnection
        connection = connection_class(host, port, address, self.timeout_s)
        target = urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
        host_header = f"[{host}]" if ":" in host else host
        if port != (80 if parsed.scheme == "http" else 443):
            host_header = f"{host_header}:{port}"
        try:
            connection.putrequest("POST", target, skip_host=True, skip_accept_encoding=True)
            connection.putheader("Host", host_header)
            for name, value in headers.items():
                connection.putheader(name, value)
            connection.putheader("Content-Length", str(len(body)))
            connection.endheaders(body)
            response = connection.getresponse()
            if not 200 <= response.status < 300:
                raise DetectorRequestError(f"HTTP {response.status}")
            chunks, length = [], 0
            while True:
                chunk = response.read(64 * 1024)
                if not chunk:
                    break
                length += len(chunk)
                if length > MAX_RESPONSE_BYTES:
                    raise DetectorRequestError("unexpected response format")
                chunks.append(chunk)
            try:
                return json.loads(b"".join(chunks))
            except (UnicodeDecodeError, ValueError):
                raise DetectorRequestError("unexpected response format") from None
        except (socket.timeout, TimeoutError):
            raise DetectorRequestError("timed out") from None
        except DetectorRequestError:
            raise
        except (OSError, http.client.HTTPException, ssl.SSLError):
            raise DetectorRequestError("could not connect") from None
        finally:
            connection.close()

    def analyze(self, text):
        if self.secret_error:
            raise DetectorRequestError(self.secret_error)
        truncated = len(text) > self.max_chars
        try:
            payload = self._request(text[:self.max_chars])
            score = score_from_response(payload, self.score_path, self.score_scale, self.invert)
        except DetectorRequestError:
            raise
        except DetectorConfigurationError as error:
            raise DetectorRequestError(str(error)) from None
        except Exception:
            raise DetectorRequestError("unexpected response format") from None
        result = self.result(score=score)
        result["truncated"] = truncated
        return result

    def safe_analyze(self, text):
        try:
            return self.analyze(text)
        except DetectorRequestError as error:
            result = self.result(error=str(error))
        except Exception:
            result = self.result(error="unexpected response format")
        result["truncated"] = len(text) > self.max_chars
        return result
