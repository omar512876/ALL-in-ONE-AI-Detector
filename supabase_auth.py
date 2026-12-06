import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


class SupabaseAuthError(Exception):
    def __init__(self, code, status=None):
        super().__init__(code)
        self.code = code
        self.status = status


def _error_code(error_body):
    code = (
        error_body.get("code")
        or error_body.get("error_code")
        or error_body.get("error")
    )
    if isinstance(code, str):
        return code

    message = error_body.get("msg") or error_body.get("message")
    if isinstance(message, str):
        normalized = message.strip().lower()
        if normalized == "email not confirmed":
            return "email_not_confirmed"
        if normalized == "invalid login credentials":
            return "invalid_credentials"

    return "request_rejected"


def auth_request(endpoint, payload):
    base_url = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
    anon_key = (
        os.environ.get("SUPABASE_ANON_KEY")
        or os.environ.get("SUPABASE_PUBLISHABLE_KEY")
        or ""
    ).strip()
    if not base_url or not anon_key:
        raise SupabaseAuthError("not_configured")

    try:
        parsed_url = urlsplit(base_url)
    except ValueError:
        raise SupabaseAuthError("invalid_configuration") from None

    if (
        parsed_url.scheme != "https"
        or not parsed_url.netloc
        or parsed_url.username
        or parsed_url.password
        or parsed_url.path not in ("", "/")
        or parsed_url.query
        or parsed_url.fragment
    ):
        raise SupabaseAuthError("invalid_configuration")

    if endpoint not in ("signup", "token?grant_type=password"):
        raise ValueError("Unsupported Supabase Auth endpoint")

    request = Request(
        f"{base_url}/auth/v1/{endpoint}",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "apikey": anon_key,
            "Authorization": f"Bearer {anon_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )

    try:
        with urlopen(request, timeout=15) as response:
            data = json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        try:
            error_body = json.loads(error.read().decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            error_body = {}
        if not isinstance(error_body, dict):
            error_body = {}
        code = _error_code(error_body)
        raise SupabaseAuthError(code, error.code) from None
    except (URLError, TimeoutError):
        raise SupabaseAuthError("connection_error") from None
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise SupabaseAuthError("invalid_response") from None

    if not isinstance(data, dict):
        raise SupabaseAuthError("invalid_response")
    return data
