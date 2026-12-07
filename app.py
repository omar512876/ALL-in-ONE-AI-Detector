import os
import re
import uuid
from dotenv import load_dotenv

from flask import Flask, flash, render_template, redirect, abort, request, session
from flask_wtf.csrf import CSRFProtect
import psycopg2

from helpers import query, login_required, apology, auth_error_response
import scoring
from assignments import bp as assignments_bp
from api_detectors import ApiDetector, allow_teacher_call, parse_detector_url, validate_secret_key
from detector_settings import bp as detector_settings_bp
from images import MAX_FILE_BYTES, MAX_PAGES_PER_STUDENT, cleanup_legacy_uploads
from supabase_auth import SupabaseAuthError, auth_request
from detectors.perplexity import Perplexity
from detectors.bert_classifier import DistilBertDetector

# reads .env and loads it into your program's environment variables.
load_dotenv()
validate_secret_key()

app = Flask(__name__)
secret_key = os.environ.get("SECRET_KEY", "")
if len(secret_key.encode("utf-8")) < 32:
    raise RuntimeError(
        "Set SECRET_KEY to at least 32 bytes of cryptographically random data."
    )
app.secret_key = secret_key

app.config["DEBUG"] = False
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
# Allow the maximum page batch plus multipart overhead; each image has its own 5 MB limit.
app.config["MAX_CONTENT_LENGTH"] = MAX_PAGES_PER_STUDENT * MAX_FILE_BYTES + 1024 * 1024
cleanup_legacy_uploads(os.path.join(app.instance_path, "uploads"))
CSRFProtect(app)

# Pragmatic email pattern: local part, "@", domain with at least one dot
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}$")
SUPABASE_AUTH_PASSWORD_MARKER = "!supabase-auth-managed!"

DETECTORS = [Perplexity(), DistilBertDetector()]
app.config["DETECTORS"] = DETECTORS  # used by the assignments blueprint
app.register_blueprint(assignments_bp)
app.register_blueprint(detector_settings_bp)
MAX_CHARS = 5000
MAX_STUDENTS_PER_BATCH = 200
MAX_NAME_LENGTH = 100


@app.errorhandler(413)
def too_large(_error):
    return apology("That upload is too large. Send fewer or smaller photos at a time.", 413)


def parse_names(raw):
    """One name per line -> cleaned, de-duplicated (case-insensitive) list."""
    seen, names = set(), []
    for line in (raw or "").splitlines():
        name = " ".join(line.split())
        key = name.casefold()
        if name and key not in seen:
            seen.add(key)
            names.append(name)
    return names


def get_or_create_teacher_id(user):
    user_id = user.get("id")
    try:
        supabase_user_id = str(uuid.UUID(user_id))
    except (AttributeError, TypeError, ValueError):
        return None

    email = user.get("email")
    if not isinstance(email, str) or not email.strip():
        return None
    email = email.strip().lower()

    metadata = user.get("user_metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    name = metadata.get("name")
    name = name.strip() if isinstance(name, str) else ""
    insert_name = name or email.split("@", 1)[0]

    # password_hash is a legacy NOT NULL column; it is no longer used for authentication.
    rows = query(
        """
        INSERT INTO teachers (supabase_user_id, email, name, password_hash)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (supabase_user_id) DO UPDATE
        SET name = COALESCE(%s, teachers.name)
        RETURNING id
        """,
        (supabase_user_id, email, insert_name, SUPABASE_AUTH_PASSWORD_MARKER, name or None),
    )
    return rows[0]["id"] if rows else None



@app.route("/")
@login_required
def dashboard():
    classrooms = query("""
        SELECT c.id, c.name, c.school_year, COUNT(s.id) AS student_count
        FROM classrooms c
        LEFT JOIN students s ON s.classroom_id = c.id
        WHERE c.teacher_id = %s
        GROUP BY c.id
        ORDER BY c.created_at DESC
    """, (session["user_id"],))
    return render_template("dashboard.html", classrooms=classrooms)

@app.route("/classrooms/add", methods=["GET", "POST"])
@login_required
def add_classroom():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        school_year = request.form.get("school_year", "").strip()

        if not name:
            flash("Classroom name is required.")
            return render_template("add_classroom.html"), 400

        query(
            "INSERT INTO classrooms (teacher_id, name, school_year) VALUES (%s, %s, %s)",
            (session["user_id"], name, school_year or None),
            fetch=False,
        )
        return redirect("/")

    return render_template("add_classroom.html")

def get_owned_classroom_or_404(classroom_id):
    rows = query(
        "SELECT * FROM classrooms WHERE id = %s AND teacher_id = %s",
        (classroom_id, session["user_id"]),
    )
    if not rows:
        abort(404)
    return rows[0]


@app.route("/classrooms/<int:classroom_id>/students/add", methods=["GET", "POST"])
@login_required
def add_students(classroom_id):
    classroom = get_owned_classroom_or_404(classroom_id)

    if request.method == "POST":
        names = parse_names(request.form.get("names", ""))

        error = None
        if not names:
            error = "Enter at least one student name."
        elif len(names) > MAX_STUDENTS_PER_BATCH:
            error = f"Add at most {MAX_STUDENTS_PER_BATCH} students at a time."
        elif any(len(n) > MAX_NAME_LENGTH for n in names):
            error = f"Each name can be at most {MAX_NAME_LENGTH} characters."
        if error:
            flash(error)
            return render_template("add_students.html", classroom=classroom), 400

        existing = {
            row["name"].casefold()
            for row in query("SELECT name FROM students WHERE classroom_id = %s", (classroom_id,))
        }
        new_names = [n for n in names if n.casefold() not in existing]
        skipped = len(names) - len(new_names)
        if not new_names:
            flash("Everyone on that list is already in this classroom.")
            return render_template("add_students.html", classroom=classroom), 400

        placeholders = ", ".join(["(%s, %s)"] * len(new_names))
        params = [value for n in new_names for value in (classroom_id, n)]
        query(
            f"INSERT INTO students (classroom_id, name) VALUES {placeholders}",
            params,
            fetch=False,
        )
        message = f"Added {len(new_names)} student{'s' if len(new_names) != 1 else ''} to {classroom['name']}."
        if skipped:
            message += f" Skipped {skipped} already in the class."
        flash(message)
        return redirect("/")

    return render_template("add_students.html", classroom=classroom)


@app.route("/analyze", methods=["GET", "POST"])
@login_required
def analyze():
    """Quick check. Standalone: nothing is saved and nothing is tied to a classroom or student."""
    custom_detectors = query(
        """
        SELECT id, name, url, enabled, description, auth_type, auth_header_name,
               secret_encrypted, request_format, text_field, extra_body, score_path,
               score_scale, invert, max_chars, timeout_s
        FROM custom_detectors
        WHERE teacher_id = %s AND enabled = TRUE
        ORDER BY created_at DESC, id DESC
        """,
        (session["user_id"],),
    )
    for detector in custom_detectors:
        try:
            _parsed, host, _port, _local = parse_detector_url(detector["url"])
        except ValueError:
            host = "invalid host"
        detector["host"] = host

    if request.method == "POST":
        input_text = (request.form.get("input_text") or "").strip()
        if not input_text:
            return apology("please provide a text first")
        if len(input_text) > MAX_CHARS:
            return apology(f"Maximum characters allowed is {MAX_CHARS}")

        results, truncated = scoring.run_detectors(DETECTORS, input_text)
        selected_ids = request.form.getlist("custom_detector_ids")
        if any(
            not identifier.isascii()
            or not identifier.isdecimal()
            or len(identifier) > 19
            for identifier in selected_ids
        ):
            return apology("Choose only your enabled detectors.")
        requested_ids = [int(identifier) for identifier in selected_ids]
        if any(identifier < 1 or identifier > 9223372036854775807 for identifier in requested_ids):
            return apology("Choose only your enabled detectors.")
        if len(set(requested_ids)) != len(requested_ids):
            return apology("Choose only your enabled detectors.")
        custom_results = []
        if requested_ids:
            selected = query(
                """
                SELECT id, name, description, url, auth_type, auth_header_name,
                       secret_encrypted, request_format, text_field, extra_body,
                       score_path, score_scale, invert, max_chars, timeout_s
                FROM custom_detectors
                WHERE teacher_id = %s AND enabled = TRUE AND id = ANY(%s)
                """,
                (session["user_id"], requested_ids),
            )
            if len(selected) != len(requested_ids):
                return apology("Choose only your enabled detectors.")
            by_id = {int(detector["id"]): detector for detector in selected}
            for identifier in requested_ids:
                detector = ApiDetector(by_id[identifier])
                if allow_teacher_call(session["user_id"]):
                    custom_results.append(detector.safe_analyze(input_text))
                else:
                    custom_results.append(detector.result(error="rate limited"))
                    custom_results[-1]["truncated"] = len(input_text) > detector.max_chars

        built_in_has_score = any(
            not result.get("error") and scoring.usable(result.get("score"))
            for result in results
        )
        summary_results = results if built_in_has_score else custom_results
        summary = scoring.summarize(summary_results, input_text, truncated=truncated)
        return render_template(
            "results.html",
            text=input_text,
            results=results,
            custom_results=custom_results,
            summary=summary,
        )

    return render_template("analyze.html", custom_detectors=custom_detectors)


@app.route("/register", methods=["GET", "POST"])
def register():
    """Register user"""
    if request.method == "POST":
        # variables
        name = (request.form.get("username") or "").strip()
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password")
        pass_conf = request.form.get("confirmation")

        # verify input (blanck and paswoord match)
        if not name or not email or not password or not pass_conf:
            return apology("please fill all the boxes")
        if not password == pass_conf:
            return apology("password dosent match")

        # verify email with RE
        if len(email) > 254 or not EMAIL_RE.fullmatch(email):
            return apology("please enter a valid email address")

        try:
            response = auth_request(
                "signup",
                {"email": email, "password": password, "data": {"name": name.strip()}},
            )
        except SupabaseAuthError as error:
            return auth_error_response(error, "register")

        flash("Check your email to confirm your account before logging in.")
        return redirect("/login")

    return render_template("register.html")

@app.route("/login", methods=["GET", "POST"])
def login():
    """Log user in"""

    session.clear()

    # User reached route via POST (as by submitting a form via POST)
    if request.method == "POST":
                
        email = (request.form.get("email") or "").strip().lower()
        password = request.form.get("password") or ""

        if not email:
            return apology("must provide email", 403)
        if not password:
            return apology("must provide password", 403)

        try:
            response = auth_request(
                "token?grant_type=password",
                {"email": email, "password": password},
            )
        except SupabaseAuthError as error:
            return auth_error_response(error, "login")

        user = response.get("user")
        if not response.get("access_token") or not isinstance(user, dict):
            return auth_error_response(
                SupabaseAuthError("invalid_credentials"),
                "login",
            )
        if not (user.get("email_confirmed_at") or user.get("confirmed_at")):
            return apology("Confirm your email address before logging in.", 403)

        try:
            teacher_id = get_or_create_teacher_id(user)
        except psycopg2.Error:
            return apology(
                "You are authenticated, but your teacher profile is unavailable. Try again later.",
                503,
            )
        if teacher_id is None:
            return apology("Supabase did not return a usable teacher profile.", 502)

        session.clear()
        session["user_id"] = teacher_id

        # Redirect user to home page
        flash("Successfully logged in.")
        return redirect("/")

    return render_template("login.html")


@app.route("/logout", methods=["POST"])
def logout():
    """Log user out"""

    # Forget any user_id
    session.clear()

    # Redirect user to login form
    flash(f"Success !")
    return redirect("/")


