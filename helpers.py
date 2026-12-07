import os
import psycopg2
import psycopg2.extras
from flask import current_app, redirect, render_template, session
from functools import wraps

def get_connection():
    return psycopg2.connect(os.environ["DATABASE_URL"])

def login_required(f):
    """
    Decorate routes to require login.

    https://flask.palletsprojects.com/en/latest/patterns/viewdecorators/
    """

    @wraps(f)
    def decorated_function(*args, **kwargs):
        if session.get("user_id") is None:
            return redirect("/login")
        return f(*args, **kwargs)

    return decorated_function


def query(sql, params=None, fetch=True):
    conn = get_connection()
    try:
        with conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql, params)
                if fetch and cur.description is not None:
                    return cur.fetchall()
    finally:
        conn.close()

def execute_many(statements):
    """Run several (sql, params) statements in ONE transaction: all succeed or none do."""
    conn = get_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                for sql, params in statements:
                    cur.execute(sql, params)
    finally:
        conn.close()


def apology(message, code=400):
    """Render an apology message to the  user."""

    return render_template("apology.html", message=message, code=code), code


def _login_auth_failure():
    return apology(
        "Supabase could not verify this login. Use your email address, not your username. "
        "If the account was created before Supabase Auth was enabled, register again with "
        "the same email and choose a new password. Otherwise, check the password and "
        "confirm the email address.",
        403,
    )


def auth_error_response(error, operation):
    code = error.code.lower()
    current_app.logger.warning(
        "Supabase Auth %s failed (code=%s, status=%s)",
        operation,
        code,
        error.status,
    )
    if code in (
        "not_configured",
        "invalid_configuration",
        "service_key_not_configured",
        "reset_redirect_not_configured",
    ):
        if operation == "password_reset" and code == "reset_redirect_not_configured":
            return apology(
                "Password reset is not configured. Set APP_BASE_URL to "
                "http://127.0.0.1:5000 for local development or your app's public "
                "HTTPS origin when deployed.",
                503,
            )
        if operation == "delete_account":
            return apology(
                "Account deletion is unavailable. Check the Supabase URL and the "
                "server-side SUPABASE_SERVICE_ROLE_KEY configuration.",
                503,
            )
        return apology(
            "Supabase Auth is not configured. Set SUPABASE_URL and "
            "SUPABASE_ANON_KEY (or SUPABASE_PUBLISHABLE_KEY) in your local .env file.",
            503,
        )
    if code == "redirect_not_configured":
        return apology(
            "Email confirmation redirect is not configured. Set "
            "SUPABASE_AUTH_REDIRECT_URL in your .env file.",
            503,
        )
    if code == "connection_error":
        return apology("Could not reach Supabase Auth. Check your connection and try again.", 503)
    if error.status == 429 or code in (
        "over_request_rate_limit",
        "over_email_send_rate_limit",
    ):
        return apology("Supabase rate limited this request. Wait a little and try again.", 429)
    if code == "email_not_confirmed":
        return (
            render_template(
                "login.html",
                notice="Please confirm your email address using the link we sent, then log in.",
                password_reset=False,
                account_deleted=False,
            ),
            200,
        )
    if code in ("invalid_credentials", "invalid_grant"):
        if operation == "login":
            return _login_auth_failure()
        return apology("Supabase rejected the request. Check the account and try again.", 400)
    if code in ("user_already_exists", "user_already_registered", "email_exists"):
        return apology(
            "An account may already exist for that email. Log in or reset its password.",
            400,
        )
    if code == "weak_password":
        return apology("Choose a stronger password.", 400)
    if error.status == 400:
        if operation == "login":
            return _login_auth_failure()
        if operation == "password_reset":
            return apology(
                "Supabase could not process the reset request. The link may be invalid "
                "or expired; request a new one.",
                400,
            )
        return apology("Supabase rejected the request. Check the entered details and try again.", 400)
    if operation == "register":
        return apology("Supabase could not create the account. Check Auth settings and try again.", 502)
    if operation == "password_reset":
        return apology("Supabase could not send a password reset email. Try again later.", 502)
    if operation == "delete_account":
        return apology("Supabase could not delete the account. Try again later.", 502)
    return apology("Supabase could not complete login. Check Auth settings and try again.", 502)

