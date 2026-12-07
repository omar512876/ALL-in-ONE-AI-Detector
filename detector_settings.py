"""Teacher-owned settings and safe connection tests for custom detector APIs."""

import json
import re

import psycopg2
from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for

from api_detectors import (
    ApiDetector,
    DetectorConfigurationError,
    allow_teacher_call,
    decrypt_secret,
    encrypt_secret,
    parse_detector_url,
    valid_score_path,
)
from helpers import login_required, query

bp = Blueprint("detector_settings", __name__)
_TEXT_FIELD = re.compile(r"[A-Za-z0-9_.-]{1,100}\Z")
_HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]{1,100}\Z")
_RESERVED_HEADERS = {
    "connection", "content-length", "host", "transfer-encoding", "upgrade",
}
TEST_SAMPLE = "This sample checks detector connection. " * 40

_FORM_FIELDS = (
    "name", "description", "url", "auth_type", "auth_header_name",
    "request_format", "text_field", "extra_body", "score_path",
    "score_scale", "max_chars", "timeout_s",
)


def _owned_detector_or_404(detector_id):
    rows = query(
        "SELECT * FROM custom_detectors WHERE id = %s AND teacher_id = %s",
        (detector_id, session["user_id"]),
    )
    if not rows:
        abort(404)
    return rows[0]


def _public_form_values(row=None):
    source = row or {}
    values = {field: source.get(field, "") for field in _FORM_FIELDS}
    extra_body = values.get("extra_body")
    if isinstance(extra_body, dict):
        values["extra_body"] = json.dumps(extra_body, indent=2, ensure_ascii=False)
    values["invert"] = bool(source.get("invert", False))
    values["enabled"] = bool(source.get("enabled", True))
    values["max_chars"] = values["max_chars"] or 5000
    values["timeout_s"] = values["timeout_s"] or 20
    values["auth_type"] = values["auth_type"] or "none"
    values["request_format"] = values["request_format"] or "json"
    values["score_scale"] = values["score_scale"] or "0-1"
    values["extra_body"] = values["extra_body"] or "{}"
    return values


def _privacy_host(url):
    try:
        _parsed, host, _port, _local = parse_detector_url(url)
        return host
    except DetectorConfigurationError:
        return "the configured API host"


def _reject_json_constant(_value):
    raise ValueError


def _secret_status(row):
    if not row or not row.get("secret_encrypted"):
        return "not saved"
    try:
        decrypt_secret(row["secret_encrypted"])
        return "saved - leave blank to keep"
    except DetectorConfigurationError:
        return "re-enter the key"


def _validate_form(existing=None):
    values = {field: (request.form.get(field) or "").strip() for field in _FORM_FIELDS}
    values["invert"] = request.form.get("invert") == "on"
    values["enabled"] = request.form.get("enabled") == "on"
    secret = request.form.get("secret", "")

    error = None
    if not 1 <= len(values["name"]) <= 60:
        error = "Name must be between 1 and 60 characters."
    elif len(values["description"]) > 200:
        error = "Description must be at most 200 characters."
    elif len(values["url"]) > 2048:
        error = "URL must be at most 2,048 characters."
    else:
        try:
            parse_detector_url(values["url"])
        except DetectorConfigurationError as exc:
            error = str(exc)
    if not error and values["auth_type"] not in {"none", "bearer", "header"}:
        error = "Choose a valid authentication type."
    if not error and values["request_format"] not in {"json", "form"}:
        error = "Choose JSON or form request data."
    if not error and not _TEXT_FIELD.fullmatch(values["text_field"]):
        error = "Text field must be 1-100 letters, numbers, dots, underscores or hyphens."
    if not error and values["auth_type"] == "header":
        header_name = values["auth_header_name"]
        if (
            not _HEADER_NAME.fullmatch(header_name)
            or header_name.lower() in _RESERVED_HEADERS
        ):
            error = "Enter a valid authentication header name."
    if not error and values["auth_type"] != "header":
        values["auth_header_name"] = ""
    if not error and len(secret) > 4096:
        error = "Authentication value must be at most 4,096 characters."
    if not error and any(ord(char) < 32 or ord(char) == 127 for char in secret):
        error = "Authentication value cannot contain control characters."
    if not error and values["score_scale"] not in {"0-1", "0-100"}:
        error = "Choose a valid score scale."
    if not error and (len(values["score_path"]) > 250 or not valid_score_path(values["score_path"])):
        error = "Score path must use dotted keys and numeric [n] indexes."
    if not error:
        try:
            values["max_chars"] = int(values["max_chars"])
            values["timeout_s"] = int(values["timeout_s"])
        except (TypeError, ValueError):
            error = "Character limit and timeout must be whole numbers."
    if not error and not 1 <= values["max_chars"] <= 20000:
        error = "Character limit must be between 1 and 20,000."
    if not error and not 1 <= values["timeout_s"] <= 30:
        error = "Timeout must be between 1 and 30 seconds."

    extra_body_text = values["extra_body"]
    if not error and len(extra_body_text) > 10000:
        error = "Extra fields must be at most 10,000 characters."
    if not error:
        try:
            values["extra_body"] = json.loads(
                extra_body_text or "{}",
                parse_constant=_reject_json_constant,
            )
        except (TypeError, ValueError, RecursionError):
            error = "Extra fields must contain valid JSON."
    if not error and not isinstance(values["extra_body"], dict):
        error = "Extra fields must be a JSON object."
    if (
        not error
        and values["request_format"] == "form"
        and any(not isinstance(value, (str, int, float, bool)) for value in values["extra_body"].values())
    ):
        error = "Form requests support only simple text and number extra fields."

    values["secret_encrypted"] = None
    if not error and values["auth_type"] != "none":
        if secret:
            try:
                values["secret_encrypted"] = encrypt_secret(secret)
            except DetectorConfigurationError as exc:
                error = str(exc)
        elif existing and existing.get("secret_encrypted"):
            try:
                decrypt_secret(existing["secret_encrypted"])
                values["secret_encrypted"] = existing["secret_encrypted"]
            except DetectorConfigurationError:
                error = "The saved key cannot be decrypted; re-enter the key."
        else:
            error = "Enter an authentication value."
    return values, error


def _edit_page(values, detector_id=None, existing=None, error=None, status_code=400):
    return render_template(
        "detector_edit.html",
        detector=_public_form_values(values),
        detector_id=detector_id,
        secret_status=_secret_status(existing),
        privacy_host=_privacy_host(values.get("url", "")),
        error=error,
    ), status_code


@bp.get("/settings/detectors")
@login_required
def index():
    rows = query(
        """
        SELECT id, name, description, url, auth_type, request_format, enabled,
               max_chars, timeout_s, created_at
        FROM custom_detectors
        WHERE teacher_id = %s
        ORDER BY created_at DESC, id DESC
        """,
        (session["user_id"],),
    )
    detectors = []
    for row in rows:
        try:
            _parsed, host, _port, _local = parse_detector_url(row["url"])
        except DetectorConfigurationError:
            host = "invalid host"
        detectors.append({**row, "host": host})
    return render_template(
        "detector_settings.html",
        detectors=detectors,
        max_detectors=5,
    )


@bp.route("/settings/detectors/new", methods=["GET", "POST"])
@login_required
def create():
    if request.method == "GET":
        return render_template(
            "detector_edit.html",
            detector=_public_form_values(),
            detector_id=None,
            secret_status="not saved",
            privacy_host=None,
            error=None,
        )

    count_rows = query(
        "SELECT count(*) AS detector_count FROM custom_detectors WHERE teacher_id = %s",
        (session["user_id"],),
    )
    if count_rows and count_rows[0]["detector_count"] >= 5:
        return _edit_page(_public_form_values(request.form), error="You can save up to five detectors.")
    values, error = _validate_form()
    if error:
        return _edit_page(values, error=error)
    try:
        rows = query(
            """
            INSERT INTO custom_detectors
                (teacher_id, name, description, url, auth_type, auth_header_name,
                 secret_encrypted, request_format, text_field, extra_body, score_path,
                 score_scale, invert, max_chars, timeout_s, enabled)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                session["user_id"], values["name"], values["description"], values["url"],
                values["auth_type"], values["auth_header_name"] or None,
                values["secret_encrypted"], values["request_format"], values["text_field"],
                json.dumps(values["extra_body"]), values["score_path"], values["score_scale"],
                values["invert"], values["max_chars"], values["timeout_s"], values["enabled"],
            ),
        )
    except (psycopg2.errors.UniqueViolation, psycopg2.errors.CheckViolation):
        return _edit_page(values, error="A detector with that name already exists, or the five-detector limit was reached.")
    flash("Detector saved.")
    return redirect(url_for("detector_settings.edit", detector_id=rows[0]["id"]))


@bp.route("/settings/detectors/<int:detector_id>/edit", methods=["GET", "POST"])
@login_required
def edit(detector_id):
    existing = _owned_detector_or_404(detector_id)
    if request.method == "GET":
        return render_template(
            "detector_edit.html",
            detector=_public_form_values(existing),
            detector_id=detector_id,
            secret_status=_secret_status(existing),
            privacy_host=_privacy_host(existing["url"]),
            error=None,
        )
    values, error = _validate_form(existing)
    if error:
        return _edit_page(values, detector_id, existing, error)
    try:
        query(
            """
            UPDATE custom_detectors
            SET name = %s, description = %s, url = %s, auth_type = %s,
                auth_header_name = %s, secret_encrypted = %s, request_format = %s,
                text_field = %s, extra_body = %s::jsonb, score_path = %s,
                score_scale = %s, invert = %s, max_chars = %s, timeout_s = %s,
                enabled = %s
            WHERE id = %s AND teacher_id = %s
            """,
            (
                values["name"], values["description"], values["url"], values["auth_type"],
                values["auth_header_name"] or None, values["secret_encrypted"],
                values["request_format"], values["text_field"], json.dumps(values["extra_body"]),
                values["score_path"], values["score_scale"], values["invert"],
                values["max_chars"], values["timeout_s"], values["enabled"],
                detector_id, session["user_id"],
            ),
            fetch=False,
        )
    except psycopg2.errors.UniqueViolation:
        return _edit_page(values, detector_id, existing, "A detector with that name already exists.")
    flash("Detector updated.")
    return redirect(url_for("detector_settings.index"))


@bp.post("/settings/detectors/<int:detector_id>/delete")
@login_required
def delete(detector_id):
    _owned_detector_or_404(detector_id)
    query(
        "DELETE FROM custom_detectors WHERE id = %s AND teacher_id = %s",
        (detector_id, session["user_id"]),
        fetch=False,
    )
    flash("Detector deleted.")
    return redirect(url_for("detector_settings.index"))


@bp.post("/settings/detectors/<int:detector_id>/toggle")
@login_required
def toggle(detector_id):
    _owned_detector_or_404(detector_id)
    query(
        "UPDATE custom_detectors SET enabled = NOT enabled WHERE id = %s AND teacher_id = %s",
        (detector_id, session["user_id"]),
        fetch=False,
    )
    flash("Detector updated.")
    return redirect(url_for("detector_settings.index"))


@bp.post("/settings/detectors/<int:detector_id>/test")
@login_required
def test(detector_id):
    row = _owned_detector_or_404(detector_id)
    if not allow_teacher_call(session["user_id"]):
        flash("Rate limit reached. Wait a minute before testing another detector.")
        return redirect(url_for("detector_settings.edit", detector_id=detector_id)), 429
    result = ApiDetector(row).safe_analyze(TEST_SAMPLE)
    if result.get("error"):
        flash(f"Test failed: {result['error']}")
    else:
        flash(f"Connection successful. Score: {result['score']}/100.")
    return redirect(url_for("detector_settings.edit", detector_id=detector_id))
