import json
import os
import uuid
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen


class SupabaseAuthError(Exception):
    def __init__(self, code, status=None):
        super().__init__(code)
        self.code = code
        self.status = status


def _auth_base_url():
    base_url = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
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
    return base_url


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


def _auth_api_request(path, payload, api_key, method="POST", bearer_token=None):
    request = Request(
        f"{_auth_base_url()}/auth/v1/{path}",
        data=json.dumps(payload).encode("utf-8") if payload is not None else None,
        headers={
            "apikey": api_key,
            "Authorization": f"Bearer {bearer_token or api_key}",
            "Content-Type": "application/json",
        },
        method=method,
    )

    try:
        with urlopen(request, timeout=15) as response:
            response_body = response.read()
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

    if not response_body:
        return {}
    try:
        data = json.loads(response_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise SupabaseAuthError("invalid_response") from None
    if not isinstance(data, dict):
        raise SupabaseAuthError("invalid_response")
    return data


def auth_request(endpoint, payload, redirect_to=None):
    if endpoint not in (
        "signup",
        "token?grant_type=password",
        "recover",
        "verify",
    ):
        raise ValueError("Unsupported Supabase Auth endpoint")
    if redirect_to is not None:
        if endpoint not in ("signup", "recover"):
            raise ValueError("Redirect URLs are only supported for signup and recovery")
        if not isinstance(redirect_to, str):
            raise SupabaseAuthError("invalid_configuration")
        try:
            redirect = urlsplit(redirect_to)
        except ValueError:
            raise SupabaseAuthError("invalid_configuration") from None
        is_local_http = (
            redirect.scheme == "http"
            and redirect.hostname in ("localhost", "127.0.0.1", "::1")
        )
        if (
            (redirect.scheme != "https" and not is_local_http)
            or not redirect.netloc
            or redirect.username
            or redirect.password
            or redirect.query
            or redirect.fragment
        ):
            raise SupabaseAuthError("invalid_configuration")
        endpoint = f"{endpoint}?{urlencode({'redirect_to': redirect_to})}"

    anon_key = (
        os.environ.get("SUPABASE_ANON_KEY")
        or os.environ.get("SUPABASE_PUBLISHABLE_KEY")
        or ""
    ).strip()
    if not os.environ.get("SUPABASE_URL", "").strip() or not anon_key:
        raise SupabaseAuthError("not_configured")
    return _auth_api_request(endpoint, payload, anon_key)


def update_auth_user(access_token, payload):
    if (
        not isinstance(access_token, str)
        or not access_token
        or len(access_token) > 8192
        or "\r" in access_token
        or "\n" in access_token
    ):
        raise SupabaseAuthError("invalid_response")

    anon_key = (
        os.environ.get("SUPABASE_ANON_KEY")
        or os.environ.get("SUPABASE_PUBLISHABLE_KEY")
        or ""
    ).strip()
    if not os.environ.get("SUPABASE_URL", "").strip() or not anon_key:
        raise SupabaseAuthError("not_configured")
    return _auth_api_request(
        "user",
        payload,
        anon_key,
        method="PUT",
        bearer_token=access_token,
    )


def delete_auth_user(user_id):
    try:
        user_id = str(uuid.UUID(str(user_id)))
    except (AttributeError, TypeError, ValueError):
        raise ValueError("Invalid Supabase user ID") from None

    service_key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not os.environ.get("SUPABASE_URL", "").strip() or not service_key:
        raise SupabaseAuthError("service_key_not_configured")

    return _auth_api_request(f"admin/users/{user_id}", None, service_key, method="DELETE")
