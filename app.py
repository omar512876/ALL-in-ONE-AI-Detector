import os
import re
from dotenv import load_dotenv

from flask import Flask, flash, render_template, redirect, abort, request, session
import psycopg2

from helpers import query, login_required, apology
from result_summary import calculate_overall_score, pie_chart_label_positions
from supabase_auth import SupabaseAuthError, auth_request
from detectors.perplexity import Perplexity
from detectors.bert_classifier import DistilBertDetector

# reads .env and loads it into your program's environment variables.
load_dotenv()

app = Flask(__name__)
app.secret_key = os.environ["SECRET_KEY"] # add secret key to env


app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

# Pragmatic email pattern: local part, "@", domain with at least one dot
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}$")
SUPABASE_AUTH_PASSWORD_MARKER = "!supabase-auth-managed!"

DETECTORS = [Perplexity(), DistilBertDetector()]
MAX_CHARS = 5000


def auth_error_response(error, operation):
    code = error.code.lower()
    app.logger.warning(
        "Supabase Auth %s failed (code=%s, status=%s)",
        operation,
        code,
        error.status,
    )
    if code in ("not_configured", "invalid_configuration"):
        return apology(
            "Supabase Auth is not configured. Set SUPABASE_URL and "
            "SUPABASE_ANON_KEY (or SUPABASE_PUBLISHABLE_KEY) in your local .env file.",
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
        return apology("Confirm your email address before logging in.", 403)
    if code in ("invalid_credentials", "invalid_grant"):
        return apology("Invalid email or password.", 403)
    if code in ("user_already_exists", "user_already_registered", "email_exists"):
        return apology(
            "An account may already exist for that email. Log in or reset its password.",
            400,
        )
    if code == "weak_password":
        return apology("Choose a stronger password.", 400)
    if error.status == 400:
        if operation == "login":
            return apology(
                "Supabase rejected the login request. Check your email and password, "
                "and confirm the email address for your account.",
                403,
            )
        return apology("Supabase rejected the request. Check the entered details and try again.", 400)
    if operation == "register":
        return apology("Supabase could not create the account. Check Auth settings and try again.", 502)
    return apology("Supabase could not complete login. Check Auth settings and try again.", 502)


def get_or_create_teacher_id(user):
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
        INSERT INTO teachers (email, name, password_hash)
        VALUES (%s, %s, %s)
        ON CONFLICT (email) DO UPDATE
        SET name = COALESCE(%s, teachers.name)
        RETURNING id
        """,
        (email, insert_name, SUPABASE_AUTH_PASSWORD_MARKER, name or None),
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

def get_owned_classroom(classroom_id):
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
    classroom = get_owned_classroom(classroom_id)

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

        for result in results:
            result["pie_labels"] = pie_chart_label_positions(result.get("score"))
        overall_score, scored_detector_count = calculate_overall_score(results)
        return render_template(
            "results.html",
            text=input_text,
            results=results,
            overall_score=overall_score,
            overall_pie_labels=pie_chart_label_positions(overall_score),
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

        if response.get("access_token"):
            flash("Account created. You can now log in.")
        else:
            flash("Check your email to confirm your account, then log in.")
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
            return apology("Invalid email or password.", 403)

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


@app.route("/logout")
def logout():
    """Log user out"""

    # Forget any user_id
    session.clear()

    # Redirect user to login form
    flash(f"Success !")
    return redirect("/")


