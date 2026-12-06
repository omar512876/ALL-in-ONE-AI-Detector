"""Assignments: scan a class's work, analyze it, and read a per-student report.

Flow: new assignment -> capture photos per student -> analyze -> report.
Every route re-checks that the logged-in teacher owns the assignment.
"""
import os
from itertools import groupby

from flask import (
    Blueprint, abort, current_app, flash, redirect, render_template, request,
    send_from_directory, session, url_for,
)

import ocr
import scoring
from helpers import apology, execute_many, login_required, query
from images import ImageRejected, MAX_PAGES_PER_STUDENT, save_page_image

bp = Blueprint("assignments", __name__)

MAX_TITLE = 200
MAX_TRANSCRIPT_CHARS = 20000

_SUBMISSION_SQL = """
    SELECT sub.*, st.name AS student_name, c.id AS classroom_id, c.name AS classroom_name,
           a.title AS assignment_title
    FROM submissions sub
    JOIN assignments a ON a.id = sub.assignment_id
    JOIN students st ON st.id = sub.student_id
    JOIN classrooms c ON c.id = st.classroom_id
    JOIN assignment_classrooms ac ON ac.assignment_id = a.id AND ac.classroom_id = c.id
    WHERE sub.assignment_id = %s AND sub.student_id = %s
      AND a.teacher_id = %s AND c.teacher_id = %s
"""


class ProcessingError(Exception):
    """A submission could not be analyzed; the message is shown to the teacher."""


# ---------- ownership helpers ----------

def get_owned_assignment_or_404(assignment_id):
    rows = query(
        "SELECT * FROM assignments WHERE id = %s AND teacher_id = %s",
        (assignment_id, session["user_id"]),
    )
    if not rows:
        abort(404)
    return rows[0]


def get_owned_submission_or_404(assignment_id, student_id):
    rows = query(_SUBMISSION_SQL, (assignment_id, student_id, session["user_id"], session["user_id"]))
    if not rows:
        abort(404)
    return rows[0]


def upload_dir(assignment_id, submission_id):
    return os.path.join(
        current_app.instance_path, "uploads",
        str(session["user_id"]), str(assignment_id), str(submission_id),
    )


def sync_submissions(assignment_id):
    """Make sure every current student in the chosen classrooms has a row (idempotent)."""
    query(
        """
        INSERT INTO submissions (assignment_id, student_id)
        SELECT ac.assignment_id, s.id
        FROM assignment_classrooms ac JOIN students s ON s.classroom_id = ac.classroom_id
        WHERE ac.assignment_id = %s
        ON CONFLICT (assignment_id, student_id) DO NOTHING
        """,
        (assignment_id,),
        fetch=False,
    )


def roster(assignment_id):
    return query(
        """
        SELECT sub.id AS submission_id, sub.student_id, sub.status, sub.band, sub.confidence,
               sub.overall_score, sub.word_count, st.name AS student_name,
               c.id AS classroom_id, c.name AS classroom_name,
               (SELECT COUNT(*) FROM submission_pages p WHERE p.submission_id = sub.id) AS page_count
        FROM submissions sub
        JOIN students st ON st.id = sub.student_id
        JOIN classrooms c ON c.id = st.classroom_id
        WHERE sub.assignment_id = %s AND c.teacher_id = %s
        ORDER BY c.name, c.id, st.name, st.id
        """,
        (assignment_id, session["user_id"]),
    )


def by_classroom(rows):
    return [
        {"id": cid, "name": members[0]["classroom_name"], "students": members}
        for cid, members in ((k, list(g)) for k, g in groupby(rows, key=lambda r: r["classroom_id"]))
    ]


# ---------- processing ----------

def process_submission(sub, detectors):
    """OCR (if needed) -> detectors -> store. Returns (ok, message)."""
    sub_id = sub["id"]
    try:
        text, confidence = sub.get("ocr_text") or "", sub.get("ocr_confidence")
        from_ocr = sub["text_source"] == "ocr"
        if from_ocr:
            pages = query(
                "SELECT file_name FROM submission_pages WHERE submission_id = %s ORDER BY page_no",
                (sub_id,),
            )
            if not pages:
                raise ProcessingError("No photos to read.")
            folder = upload_dir(sub["assignment_id"], sub_id)
            parts, confidences = [], []
            for page in pages:
                page_text, page_conf = ocr.extract_text(os.path.join(folder, page["file_name"]))
                parts.append(page_text)
                if page_conf is not None:
                    confidences.append(page_conf)
            text = "\n\n".join(p for p in parts if p)
            confidence = round(sum(confidences) / len(confidences), 1) if confidences else None

        if not scoring.clean_text(text):
            raise ProcessingError("No readable text was found. Retake the photos or type the text in.")

        results, truncated = scoring.run_detectors(detectors, text)
        summary = scoring.summarize(
            results, text, from_ocr=from_ocr, ocr_confidence=confidence, truncated=truncated
        )
        if summary["band"] is None:
            raise ProcessingError("No detector returned a usable score.")
    except (ProcessingError, ocr.OCRUnavailable) as error:
        query(
            "UPDATE submissions SET status = 'failed', error = %s WHERE id = %s",
            (str(error), sub_id),
            fetch=False,
        )
        return False, str(error)

    statements = [
        (
            """
            UPDATE submissions
            SET status = 'analyzed', ocr_text = %s, ocr_confidence = %s, word_count = %s,
                overall_score = %s, band = %s, confidence = %s, notes = %s,
                error = NULL, analyzed_at = now()
            WHERE id = %s
            """,
            (text, confidence, summary["words"], summary["average"], summary["band"],
             summary["confidence"], "\n".join(summary["reasons"]), sub_id),
        ),
        ("DELETE FROM submission_results WHERE submission_id = %s", (sub_id,)),
    ]
    for r in results:
        statements.append((
            "INSERT INTO submission_results (submission_id, detector, description, score, error) "
            "VALUES (%s, %s, %s, %s, %s)",
            (sub_id, r["name"], r.get("description"), r.get("score"), r.get("error")),
        ))
    execute_many(statements)
    return True, ""


def summary_from_row(sub, results):
    """Rebuild the verdict shown on a report from what was stored."""
    scores = [float(r["score"]) for r in results if r["score"] is not None and not r["error"]]
    spread = round(max(scores) - min(scores), 1) if len(scores) > 1 else 0.0
    level = sub["band"]
    return {
        "average": float(sub["overall_score"]) if sub["overall_score"] is not None else None,
        "band": level,
        "headline": scoring.BAND_LABELS.get(level),
        "action": scoring.BAND_ACTIONS.get(level),
        "confidence": sub["confidence"],
        "reasons": [line for line in (sub["notes"] or "").splitlines() if line],
        "detector_count": len(scores),
        "spread": spread,
        "agree": spread <= scoring.DISAGREE_SPREAD,
        "words": sub["word_count"] or 0,
    }


# ---------- routes ----------

@bp.route("/assignments")
@login_required
def index():
    rows = query(
        """
        SELECT a.id, a.title, a.created_at,
               COUNT(sub.id) FILTER (WHERE sub.status <> 'excluded') AS in_scope,
               COUNT(sub.id) FILTER (WHERE sub.status = 'analyzed') AS analyzed,
               COUNT(sub.id) FILTER (WHERE sub.status = 'analyzed' AND sub.band = 'high') AS flagged
        FROM assignments a LEFT JOIN submissions sub ON sub.assignment_id = a.id
        WHERE a.teacher_id = %s
        GROUP BY a.id ORDER BY a.created_at DESC
        """,
        (session["user_id"],),
    )
    return render_template("assignments.html", assignments=rows)


@bp.route("/assignments/new", methods=["GET", "POST"])
@login_required
def new():
    classrooms = query(
        """
        SELECT c.id, c.name, c.school_year, COUNT(s.id) AS student_count
        FROM classrooms c LEFT JOIN students s ON s.classroom_id = c.id
        WHERE c.teacher_id = %s GROUP BY c.id ORDER BY c.name
        """,
        (session["user_id"],),
    )
    if request.method == "POST":
        title = " ".join((request.form.get("title") or "").split())
        picked = {int(v) for v in request.form.getlist("classroom_ids") if v.isdecimal() and len(v) < 19}
        error = None
        if not title:
            error = "Give the assignment a title."
        elif len(title) > MAX_TITLE:
            error = f"The title can be at most {MAX_TITLE} characters."
        else:
            owned = [c["id"] for c in classrooms if c["id"] in picked]  # ignores ids that aren't yours
            if not owned:
                error = "Choose at least one classroom."
        if error:
            flash(error)
            return render_template(
                "assignment_new.html", classrooms=classrooms, title=title, picked=picked
            ), 400

        rows = query(
            """
            WITH a AS (
                INSERT INTO assignments (teacher_id, title) VALUES (%s, %s) RETURNING id
            ), links AS (
                INSERT INTO assignment_classrooms (assignment_id, classroom_id)
                SELECT a.id, c.id FROM a, classrooms c WHERE c.id = ANY(%s) AND c.teacher_id = %s
                RETURNING assignment_id, classroom_id
            ), subs AS (
                INSERT INTO submissions (assignment_id, student_id)
                SELECT l.assignment_id, s.id FROM links l JOIN students s ON s.classroom_id = l.classroom_id
                RETURNING 1
            )
            SELECT id FROM a
            """,
            (session["user_id"], title, owned, session["user_id"]),
        )
        return redirect(url_for("assignments.detail", assignment_id=rows[0]["id"]))

    return render_template("assignment_new.html", classrooms=classrooms, title="", picked=set())


@bp.route("/assignments/<int:assignment_id>")
@login_required
def detail(assignment_id):
    assignment = get_owned_assignment_or_404(assignment_id)
    sync_submissions(assignment_id)
    rows = roster(assignment_id)

    counts = {s: 0 for s in ("pending", "excluded", "captured", "analyzed", "failed")}
    for r in rows:
        counts[r["status"]] += 1
    in_scope = len(rows) - counts["excluded"]
    next_pending = next((r for r in rows if r["status"] == "pending"), None)
    return render_template(
        "assignment_detail.html",
        assignment=assignment,
        classrooms=by_classroom(rows),
        counts=counts,
        in_scope=in_scope,
        ready=counts["captured"] + counts["failed"],
        next_pending=next_pending,
    )


@bp.route("/assignments/<int:assignment_id>/students/<int:student_id>/capture", methods=["GET", "POST"])
@login_required
def capture(assignment_id, student_id):
    sub = get_owned_submission_or_404(assignment_id, student_id)
    folder = upload_dir(assignment_id, sub["id"])

    if request.method == "POST":
        if sub["status"] == "excluded":
            flash("This student is excluded from the assignment. Include them again first.")
            return redirect(url_for("assignments.capture", assignment_id=assignment_id, student_id=student_id))

        action = request.form.get("action")
        if action == "text":
            text = (request.form.get("manual_text") or "").strip()
            if not text:
                flash("Type or paste the student's text first.")
                return redirect(url_for("assignments.capture", assignment_id=assignment_id, student_id=student_id))
            if len(text) > MAX_TRANSCRIPT_CHARS:
                return apology(f"Text is limited to {MAX_TRANSCRIPT_CHARS:,} characters.", 400)
            query(
                "UPDATE submissions SET status = 'captured', text_source = 'manual', ocr_text = %s WHERE id = %s",
                (text, sub["id"]),
                fetch=False,
            )
            flash("Text saved.")
        else:
            files = [f for f in request.files.getlist("photos") if f and f.filename]
            existing = query(
                "SELECT COALESCE(MAX(page_no), 0) AS last, COUNT(*) AS n FROM submission_pages WHERE submission_id = %s",
                (sub["id"],),
            )[0]
            if not files:
                flash("Choose or take at least one photo.")
                return redirect(url_for("assignments.capture", assignment_id=assignment_id, student_id=student_id))
            if existing["n"] + len(files) > MAX_PAGES_PER_STUDENT:
                flash(f"A student can have at most {MAX_PAGES_PER_STUDENT} pages.")
                return redirect(url_for("assignments.capture", assignment_id=assignment_id, student_id=student_id))

            saved = []
            try:
                for f in files:
                    saved.append(save_page_image(f, folder))
            except ImageRejected as error:
                for name in saved:  # nothing is kept if any photo is rejected
                    os.remove(os.path.join(folder, name))
                flash(str(error))
                return redirect(url_for("assignments.capture", assignment_id=assignment_id, student_id=student_id))

            statements = [
                (
                    "INSERT INTO submission_pages (submission_id, page_no, file_name) VALUES (%s, %s, %s)",
                    (sub["id"], existing["last"] + i, name),
                )
                for i, name in enumerate(saved, start=1)
            ]
            statements.append((
                "UPDATE submissions SET status = 'captured', text_source = 'ocr', ocr_text = NULL WHERE id = %s",
                (sub["id"],),
            ))
            execute_many(statements)
            flash(f"Saved {len(saved)} photo(s).")

        if request.form.get("then") == "next":
            nxt = next(
                (r for r in roster(assignment_id) if r["status"] == "pending" and r["student_id"] != student_id),
                None,
            )
            if nxt:
                return redirect(url_for("assignments.capture", assignment_id=assignment_id, student_id=nxt["student_id"]))
            flash("That was the last student still waiting. Ready to analyze.")
            return redirect(url_for("assignments.detail", assignment_id=assignment_id))
        return redirect(url_for("assignments.capture", assignment_id=assignment_id, student_id=student_id))

    pages = query(
        "SELECT id, page_no FROM submission_pages WHERE submission_id = %s ORDER BY page_no", (sub["id"],)
    )
    return render_template(
        "capture.html", sub=sub, pages=pages, max_pages=MAX_PAGES_PER_STUDENT,
        manual_text=sub["ocr_text"] if sub["text_source"] == "manual" else "",
    )


@bp.route("/assignments/<int:assignment_id>/students/<int:student_id>/pages/<int:page_id>/image")
@login_required
def page_image(assignment_id, student_id, page_id):
    sub = get_owned_submission_or_404(assignment_id, student_id)
    rows = query(
        "SELECT file_name FROM submission_pages WHERE id = %s AND submission_id = %s",
        (page_id, sub["id"]),
    )
    if not rows:
        abort(404)
    response = send_from_directory(upload_dir(assignment_id, sub["id"]), rows[0]["file_name"], mimetype="image/jpeg")
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@bp.post("/assignments/<int:assignment_id>/students/<int:student_id>/pages/<int:page_id>/delete")
@login_required
def delete_page(assignment_id, student_id, page_id):
    sub = get_owned_submission_or_404(assignment_id, student_id)
    rows = query(
        "DELETE FROM submission_pages WHERE id = %s AND submission_id = %s RETURNING file_name",
        (page_id, sub["id"]),
    )
    if rows:
        try:
            os.remove(os.path.join(upload_dir(assignment_id, sub["id"]), rows[0]["file_name"]))
        except OSError:
            pass
        left = query("SELECT COUNT(*) AS n FROM submission_pages WHERE submission_id = %s", (sub["id"],))[0]["n"]
        if left == 0 and sub["text_source"] == "ocr" and sub["status"] != "excluded":
            query(
                "UPDATE submissions SET status = 'pending', ocr_text = NULL WHERE id = %s",
                (sub["id"],),
                fetch=False,
            )
        elif sub["status"] == "analyzed":
            query("UPDATE submissions SET status = 'captured' WHERE id = %s", (sub["id"],), fetch=False)
        flash("Page removed.")
    return redirect(url_for("assignments.capture", assignment_id=assignment_id, student_id=student_id))


@bp.post("/assignments/<int:assignment_id>/students/<int:student_id>/status")
@login_required
def set_status(assignment_id, student_id):
    sub = get_owned_submission_or_404(assignment_id, student_id)
    action = request.form.get("action")
    if action == "exclude":
        query("UPDATE submissions SET status = 'excluded' WHERE id = %s", (sub["id"],), fetch=False)
        flash(f"{sub['student_name']} is excluded from this assignment.")
    elif action == "include":
        query(
            """
            UPDATE submissions SET status = CASE
                WHEN overall_score IS NOT NULL THEN 'analyzed'
                WHEN ocr_text IS NOT NULL OR EXISTS (SELECT 1 FROM submission_pages p WHERE p.submission_id = submissions.id)
                    THEN 'captured'
                ELSE 'pending' END
            WHERE id = %s AND status = 'excluded'
            """,
            (sub["id"],),
            fetch=False,
        )
        flash(f"{sub['student_name']} is included again.")
    else:
        abort(400)
    return redirect(url_for("assignments.detail", assignment_id=assignment_id))


@bp.post("/assignments/<int:assignment_id>/analyze")
@login_required
def analyze_all(assignment_id):
    get_owned_assignment_or_404(assignment_id)
    todo = query(
        """
        SELECT sub.* FROM submissions sub
        WHERE sub.assignment_id = %s AND sub.status IN ('captured', 'failed')
        ORDER BY sub.id
        """,
        (assignment_id,),
    )
    if not todo:
        flash("Nothing to analyze yet. Capture some work first.")
        return redirect(url_for("assignments.detail", assignment_id=assignment_id))

    detectors = current_app.config["DETECTORS"]
    done, failed = 0, 0
    for sub in todo:
        ok, _ = process_submission(sub, detectors)
        done += ok
        failed += not ok
    flash(f"Analyzed {done} submission(s)." + (f" {failed} could not be read; open them to fix." if failed else ""))
    return redirect(url_for("assignments.report", assignment_id=assignment_id))


@bp.route("/assignments/<int:assignment_id>/report")
@login_required
def report(assignment_id):
    assignment = get_owned_assignment_or_404(assignment_id)
    rows = roster(assignment_id)
    active = [r for r in rows if r["status"] != "excluded"]
    analyzed = [r for r in active if r["status"] == "analyzed"]
    stats = {
        "in_scope": len(active),
        "excluded": len(rows) - len(active),
        "analyzed": len(analyzed),
        "not_done": len(active) - len(analyzed),
        "high": sum(r["band"] == "high" for r in analyzed),
        "mid": sum(r["band"] == "mid" for r in analyzed),
        "low": sum(r["band"] == "low" for r in analyzed),
        "average": round(sum(float(r["overall_score"]) for r in analyzed) / len(analyzed), 1) if analyzed else None,
    }
    classrooms = by_classroom(rows)
    for c in classrooms:
        done = [s for s in c["students"] if s["status"] == "analyzed"]
        c["analyzed"] = len(done)
        c["high"] = sum(s["band"] == "high" for s in done)
        c["total"] = sum(s["status"] != "excluded" for s in c["students"])
    return render_template(
        "assignment_report.html", assignment=assignment, stats=stats, classrooms=classrooms,
        flagged=[r for r in analyzed if r["band"] == "high"],
    )


@bp.route("/assignments/<int:assignment_id>/students/<int:student_id>/report")
@login_required
def student_report(assignment_id, student_id):
    sub = get_owned_submission_or_404(assignment_id, student_id)
    if sub["status"] != "analyzed":
        flash("This student's work has not been analyzed yet.")
        return redirect(url_for("assignments.capture", assignment_id=assignment_id, student_id=student_id))
    results = query(
        "SELECT detector AS name, description, score, error FROM submission_results "
        "WHERE submission_id = %s ORDER BY detector",
        (sub["id"],),
    )
    pages = query("SELECT id, page_no FROM submission_pages WHERE submission_id = %s ORDER BY page_no", (sub["id"],))
    history = query(
        """
        SELECT a.title, sub.overall_score, sub.band
        FROM submissions sub JOIN assignments a ON a.id = sub.assignment_id
        WHERE sub.student_id = %s AND sub.status = 'analyzed'
          AND a.teacher_id = %s AND sub.assignment_id <> %s
        ORDER BY sub.analyzed_at DESC LIMIT 5
        """,
        (student_id, session["user_id"], assignment_id),
    )
    return render_template(
        "student_report.html", sub=sub, results=results, pages=pages, history=history,
        summary=summary_from_row(sub, results), max_chars=MAX_TRANSCRIPT_CHARS,
    )


@bp.post("/assignments/<int:assignment_id>/students/<int:student_id>/transcript")
@login_required
def save_transcript(assignment_id, student_id):
    sub = get_owned_submission_or_404(assignment_id, student_id)
    if sub["status"] == "excluded":
        abort(400)
    text = (request.form.get("text") or "").strip()
    if not text:
        flash("The transcript cannot be empty.")
    elif len(text) > MAX_TRANSCRIPT_CHARS:
        return apology(f"Text is limited to {MAX_TRANSCRIPT_CHARS:,} characters.", 400)
    else:
        sub = dict(sub, text_source="manual", ocr_text=text)
        query(
            "UPDATE submissions SET text_source = 'manual', ocr_text = %s, status = 'captured' WHERE id = %s",
            (text, sub["id"]),
            fetch=False,
        )
        ok, message = process_submission(sub, current_app.config["DETECTORS"])
        flash("Transcript saved and re-analyzed." if ok else message)
    return redirect(url_for("assignments.student_report", assignment_id=assignment_id, student_id=student_id))
