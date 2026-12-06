import os
import re
import math
import uuid
from dotenv import load_dotenv

from flask import Flask, flash, render_template, redirect, abort, request, session
from flask_wtf.csrf import CSRFProtect
import psycopg2

from helpers import query, login_required, apology, auth_error_response
from supabase_auth import SupabaseAuthError, auth_request
from detectors.perplexity import Perplexity
from detectors.bert_classifier import DistilBertDetector

# reads .env and loads it into your program's environment variables.
load_dotenv()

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
CSRFProtect(app)

# Pragmatic email pattern: local part, "@", domain with at least one dot
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}$")
SUPABASE_AUTH_PASSWORD_MARKER = "!supabase-auth-managed!"

DETECTORS = [Perplexity(), DistilBertDetector()]
MAX_CHARS = 5000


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
        raw = request.form.get("names", "")
        names = [n.strip() for n in raw.splitlines() if n.strip()]

        if not names:
            flash("Enter at least one student name.")
            return render_template("add_students.html", classroom=classroom), 400

        placeholders = ", ".join(["(%s, %s)"] * len(names))
        params = [value for n in names for value in (classroom_id, n)]
        query(
            f"INSERT INTO students (classroom_id, name) VALUES {placeholders}",
            params,
            fetch=False,
        )
        flash(f"Added {len(names)} student(s).")
        return redirect("/")

    return render_template("add_students.html", classroom=classroom)


@app.route("/analyze", methods=["GET", "POST"])
@login_required
def analyze():
    if request.method == "POST":
        # get and check user input
        input_text = (request.form.get("input_text") or "").strip()
        if not input_text:
            return apology("please provide a text first")
        if len(input_text) > MAX_CHARS:
            return apology(f"Maximum characters allowed is {MAX_CHARS}")

        # analyzing process
        results = []
        for detector in DETECTORS:
            results.append(detector.safe_analyze(input_text))

        def score_is_usable(score):
            return (
                not isinstance(score, bool)
                and isinstance(score, (int, float))
                and 0 <= score <= 100
                and math.isfinite(score)
            )

        def pie_labels(score):
            def position(angle_degrees):
                angle = math.radians(angle_degrees)
                return {
                    "left": round(50 + 30 * math.sin(angle), 1),
                    "top": round(50 - 30 * math.cos(angle), 1),
                }

            return {
                "ai": position(float(score) * 1.8),
                "human": position(180 + float(score) * 1.8),
            }

        scores = []
        for result in results:
            score = result.get("score")
            if result.get("error") or not score_is_usable(score):
                result["pie_labels"] = None
                continue
            result["pie_labels"] = pie_labels(score)
            scores.append(float(score))

        scored_detector_count = len(scores)
        overall_score = round(sum(scores) / scored_detector_count, 1) if scores else None
        overall_pie_labels = pie_labels(overall_score) if overall_score is not None else None
        return render_template(
            "results.html",
            text=input_text,
            results=results,
            overall_score=overall_score,
            overall_pie_labels=overall_pie_labels,
            scored_detector_count=scored_detector_count,
        )

    return render_template("analyze.html")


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


