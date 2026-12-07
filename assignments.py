"""Assignments: scan a class's work, analyze it, and read a per-student report.

Flow: new assignment -> capture photos per student -> analyze -> report.
Every route re-checks that the logged-in teacher owns the assignment.
"""
from itertools import groupby

from flask import (
    Blueprint, abort, current_app, flash, redirect, render_template, request,
    session, url_for,
)

import ocr
import scoring
from api_detectors import ApiDetector, DetectorConfigurationError, allow_teacher_call, parse_detector_url
from helpers import apology, execute_many, login_required, query
from images import ImageRejected, MAX_PAGES_PER_STUDENT, decode_uploaded_image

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


def recognize_uploads(files):
    """OCR each upload and close every request stream, including on failure."""
    pages = []
    try:
        for file_storage in files:
            image = decode_uploaded_image(file_storage)
            try:
                pages.append(ocr.extract_text(image))
            finally:
                image.close()
        return pages
    finally:
        close_uploads(files)


def close_uploads(files):
    """Attempt to close every request stream before surfacing a cleanup failure."""
    close_error = None
    for file_storage in files:
        try:
            file_storage.close()
        except Exception as error:
            close_error = close_error or error
    if close_error:
        raise RuntimeError("Could not clean up an uploaded image stream.") from close_error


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


def available_custom_detectors():
    rows = query(
        """
        SELECT id, name, url
        FROM custom_detectors
        WHERE teacher_id = %s AND enabled = TRUE
        ORDER BY name, id
        """,
        (session["user_id"],),
    )
    for row in rows:
        try:
            _parsed, host, _port, _local = parse_detector_url(row["url"])
        except DetectorConfigurationError:
            host = "invalid host"
        row["host"] = host
    return rows


def selected_custom_detectors(assignment_id):
    return query(
        """
        SELECT cd.*
        FROM assignment_detectors ad
        JOIN assignments a ON a.id = ad.assignment_id
        JOIN custom_detectors cd ON cd.id = ad.custom_detector_id
        WHERE ad.assignment_id = %s
          AND a.teacher_id = %s
          AND cd.teacher_id = %s
          AND cd.enabled = TRUE
        ORDER BY cd.name, cd.id
        """,
        (assignment_id, session["user_id"], session["user_id"]),
    )


def parse_detector_ids(raw_ids):
    if len(raw_ids) > 5 or any(
        not value.isascii() or not value.isdecimal() or len(value) > 19
        for value in raw_ids
    ):
        return None
    ids = [int(value) for value in raw_ids]
    if (
        any(value < 1 or value > 9223372036854775807 for value in ids)
        or len(set(ids)) != len(ids)
    ):
        return None
    return ids


# ---------- processing ----------

def process_submission(sub, detectors, custom_detectors=None):
    """Analyze only the confirmed transcript. Returns (ok, message)."""
    sub_id = sub["id"]
    failure_message = None
    results, custom_results = [], []
    try:
        text, confidence = sub.get("ocr_text") or "", sub.get("ocr_confidence")
        from_ocr = sub["text_source"] == "ocr"
        if not scoring.clean_text(text):
            raise ProcessingError("No confirmed readable text was found. Review the transcript or type it in.")

        results, truncated = scoring.run_detectors(detectors, text)
        if custom_detectors is None:
            custom_detectors = selected_custom_detectors(sub["assignment_id"])
        for row in custom_detectors:
            detector = ApiDetector(row)
            if allow_teacher_call(session["user_id"]):
                custom_results.append(detector.safe_analyze(text))
            else:
                limited = detector.result(error="rate limited")
                limited["truncated"] = len(text) > detector.max_chars
                custom_results.append(limited)
        built_in_has_score = any(
            not result.get("error") and scoring.usable(result.get("score"))
            for result in results
        )
        summary_results = results if built_in_has_score else custom_results
        summary = scoring.summarize(
            summary_results,
            text,
            from_ocr=from_ocr,
            ocr_confidence=confidence,
            truncated=truncated or (
                not built_in_has_score
                and any(result.get("truncated") for result in custom_results)
            ),
        )
        if summary["band"] is None:
            raise ProcessingError("No detector returned a usable score.")
    except ProcessingError as error:
        failure_message = str(error)

    if failure_message:
        statements = [
            (
                "UPDATE submissions SET status = 'failed', error = %s WHERE id = %s",
                (failure_message, sub_id),
            )
        ]
    else:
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
            )
        ]
    statements.append(("DELETE FROM submission_results WHERE submission_id = %s", (sub_id,)))
    for r in results + custom_results:
        statements.append((
            "INSERT INTO submission_results (submission_id, detector, description, score, error, source) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (sub_id, r["name"], r.get("description"), r.get("score"), r.get("error"),
             r.get("source") or "Built-in"),
        ))
    execute_many(statements)
    return not failure_message, failure_message or ""


def summary_from_row(sub, results):
    """Rebuild the verdict shown on a report from what was stored."""
    built_in_results = [r for r in results if not (r.get("source") or "").startswith("Your API:")]
    custom_results = [r for r in results if (r.get("source") or "").startswith("Your API:")]
    built_in_scores = [
        float(r["score"]) for r in built_in_results
        if r["score"] is not None and not r["error"]
    ]
    scores = built_in_scores or [
        float(r["score"]) for r in custom_results
        if r["score"] is not None and not r["error"]
    ]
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
    custom_detectors = available_custom_detectors()
    if request.method == "POST":
        title = " ".join((request.form.get("title") or "").split())
        picked = {int(v) for v in request.form.getlist("classroom_ids") if v.isdecimal() and len(v) < 19}
        raw_detector_ids = request.form.getlist("custom_detector_ids")
        requested_detector_ids = parse_detector_ids(raw_detector_ids)
        error = None
        if not title:
            error = "Give the assignment a title."
        elif len(title) > MAX_TITLE:
            error = f"The title can be at most {MAX_TITLE} characters."
        else:
            owned = [c["id"] for c in classrooms if c["id"] in picked]  # ignores ids that aren't yours
            if not owned:
                error = "Choose at least one classroom."
        picked_detectors = set()
        if not error and requested_detector_ids is None:
            error = "Choose only your enabled detectors."
        elif not error and requested_detector_ids:
            selected = query(
                """
                SELECT id
                FROM custom_detectors
                WHERE teacher_id = %s AND enabled = TRUE AND id = ANY(%s)
                """,
                (session["user_id"], requested_detector_ids),
            )
            if len(selected) != len(requested_detector_ids):
                error = "Choose only your enabled detectors."
            else:
                picked_detectors = {row["id"] for row in selected}
        if error:
            flash(error)
            return render_template(
                "assignment_new.html",
                classrooms=classrooms,
                custom_detectors=custom_detectors,
                title=title,
                picked=picked,
                picked_detectors=picked_detectors,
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
            ), detector_links AS (
                INSERT INTO assignment_detectors (assignment_id, custom_detector_id)
                SELECT a.id, cd.id
                FROM a JOIN custom_detectors cd
                  ON cd.id = ANY(%s) AND cd.teacher_id = %s AND cd.enabled = TRUE
                RETURNING 1
            )
            SELECT id FROM a
            """,
            (
                session["user_id"], title, owned, session["user_id"],
                list(picked_detectors), session["user_id"],
            ),
        )
        return redirect(url_for("assignments.detail", assignment_id=rows[0]["id"]))

    return render_template(
        "assignment_new.html",
        classrooms=classrooms,
        custom_detectors=custom_detectors,
        title="",
        picked=set(),
        picked_detectors=set(),
    )


@bp.route("/assignments/<int:assignment_id>")
@login_required
def detail(assignment_id):
    assignment = get_owned_assignment_or_404(assignment_id)
    sync_submissions(assignment_id)
    rows = roster(assignment_id)

    counts = {s: 0 for s in ("pending", "review", "excluded", "captured", "analyzed", "failed")}
    for r in rows:
        counts[r["status"]] += 1
    in_scope = len(rows) - counts["excluded"]
    next_pending = next((r for r in rows if r["status"] in ("pending", "review")), None)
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
            execute_many([
                ("DELETE FROM submission_pages WHERE submission_id = %s", (sub["id"],)),
                (
                    """
                    UPDATE submissions
                    SET status = 'captured', text_source = 'manual', ocr_text = %s,
                        ocr_confidence = NULL, word_count = NULL, overall_score = NULL,
                        band = NULL, confidence = NULL, notes = NULL, error = NULL,
                        analyzed_at = NULL
                    WHERE id = %s
                    """,
                    (text, sub["id"]),
                ),
                ("DELETE FROM submission_results WHERE submission_id = %s", (sub["id"],)),
            ])
            flash("Text saved. It will be analyzed with the assignment's detectors.")
            return redirect(url_for("assignments.capture", assignment_id=assignment_id, student_id=student_id))

        if action == "confirm":
            pages = query(
                "SELECT ocr_confidence FROM submission_pages WHERE submission_id = %s ORDER BY page_no",
                (sub["id"],),
            )
            if sub["status"] != "review" or not pages:
                flash("Upload and review at least one page before confirming the transcript.")
                return redirect(url_for("assignments.capture", assignment_id=assignment_id, student_id=student_id))
            text = (request.form.get("review_text") or "").strip()
            if not text:
                flash("The transcript is empty. Correct it or add readable text before confirming.")
                return redirect(url_for("assignments.capture", assignment_id=assignment_id, student_id=student_id))
            if len(text) > MAX_TRANSCRIPT_CHARS:
                return apology(f"Text is limited to {MAX_TRANSCRIPT_CHARS:,} characters.", 400)
            confidence_values = [float(p["ocr_confidence"]) for p in pages if p["ocr_confidence"] is not None]
            confidence = round(sum(confidence_values) / len(confidence_values), 1) if confidence_values else None
            execute_many([
                (
                    """
                    UPDATE submissions
                    SET status = 'captured', text_source = 'ocr', ocr_text = %s,
                        ocr_confidence = %s, word_count = NULL, overall_score = NULL,
                        band = NULL, confidence = NULL, notes = NULL, error = NULL,
                        analyzed_at = NULL
                    WHERE id = %s
                    """,
                    (text, confidence, sub["id"]),
                ),
                ("DELETE FROM submission_pages WHERE submission_id = %s", (sub["id"],)),
                ("DELETE FROM submission_results WHERE submission_id = %s", (sub["id"],)),
            ])
            flash("Transcript confirmed. It is ready for analysis.")
            return redirect(url_for("assignments.capture", assignment_id=assignment_id, student_id=student_id))

        files = [f for f in request.files.getlist("photos") if f and f.filename]
        existing = query(
            "SELECT COALESCE(MAX(page_no), 0) AS last, COUNT(*) AS n FROM submission_pages WHERE submission_id = %s",
            (sub["id"],),
        )[0]
        if not files:
            flash("Choose or take at least one photo.")
            return redirect(url_for("assignments.capture", assignment_id=assignment_id, student_id=student_id))
        existing_count = existing["n"] if sub["status"] == "review" else 0
        if existing_count + len(files) > MAX_PAGES_PER_STUDENT:
            try:
                close_uploads(files)
            except RuntimeError:
                current_app.logger.warning("Could not close an over-limit upload stream.")
                return apology("The upload could not be cleaned up. Try again.", 500)
            flash(f"A student can have at most {MAX_PAGES_PER_STUDENT} pages.")
            return redirect(url_for("assignments.capture", assignment_id=assignment_id, student_id=student_id))

        try:
            recognized = recognize_uploads(files)
        except ImageRejected as error:
            flash(str(error))
            return redirect(url_for("assignments.capture", assignment_id=assignment_id, student_id=student_id))
        except ocr.OCRUnavailable as error:
            flash(str(error))
            return redirect(url_for("assignments.capture", assignment_id=assignment_id, student_id=student_id))
        except Exception as error:
            current_app.logger.warning("Unexpected OCR upload failure (type=%s)", type(error).__name__)
            flash("The images could not be processed. Try again or enter the text manually.")
            return redirect(url_for("assignments.capture", assignment_id=assignment_id, student_id=student_id))

        extracted_length = sum(len(page_text) for page_text, _ in recognized) + 2 * max(0, len(recognized) - 1)
        if extracted_length > MAX_TRANSCRIPT_CHARS:
            flash(f"The extracted text is over the {MAX_TRANSCRIPT_CHARS:,}-character limit. Upload fewer pages.")
            return redirect(url_for("assignments.capture", assignment_id=assignment_id, student_id=student_id))

        page_start = existing["last"] if sub["status"] == "review" else 0
        statements = []
        if sub["status"] != "review":
            statements.append(("DELETE FROM submission_pages WHERE submission_id = %s", (sub["id"],)))
        statements.extend(
            (
                "INSERT INTO submission_pages (submission_id, page_no, page_text, ocr_confidence) VALUES (%s, %s, %s, %s)",
                (sub["id"], page_start + i, page_text, page_confidence),
            )
            for i, (page_text, page_confidence) in enumerate(recognized, start=1)
        )
        statements.extend([
            (
                """
                UPDATE submissions
                SET status = 'review', text_source = 'ocr', ocr_text = NULL,
                    ocr_confidence = NULL, word_count = NULL, overall_score = NULL,
                    band = NULL, confidence = NULL, notes = NULL, error = NULL,
                    analyzed_at = NULL
                WHERE id = %s
                """,
                (sub["id"],),
            ),
            ("DELETE FROM submission_results WHERE submission_id = %s", (sub["id"],)),
        ])
        execute_many(statements)
        flash(f"Read {len(recognized)} image(s). Review and confirm the transcript below.")

        if request.form.get("then") == "next":
            nxt = next(
                (r for r in roster(assignment_id) if r["status"] in ("pending", "review") and r["student_id"] != student_id),
                None,
            )
            if nxt:
                return redirect(url_for("assignments.capture", assignment_id=assignment_id, student_id=nxt["student_id"]))
            flash("That was the last student still waiting. Review transcripts before analysis.")
            return redirect(url_for("assignments.detail", assignment_id=assignment_id))
        return redirect(url_for("assignments.capture", assignment_id=assignment_id, student_id=student_id))

    pages = query(
        "SELECT id, page_no, page_text, ocr_confidence FROM submission_pages WHERE submission_id = %s ORDER BY page_no",
        (sub["id"],),
    )
    review_text = "\n\n".join(page["page_text"] for page in pages if page["page_text"])
    return render_template(
        "capture.html", sub=sub, pages=pages, max_pages=MAX_PAGES_PER_STUDENT,
        max_file_mb=5, max_chars=MAX_TRANSCRIPT_CHARS, review_text=review_text,
        manual_text=sub["ocr_text"] if sub["text_source"] == "manual" else "",
    )


@bp.post("/assignments/<int:assignment_id>/students/<int:student_id>/pages/<int:page_id>/replace")
@login_required
def replace_page(assignment_id, student_id, page_id):
    sub = get_owned_submission_or_404(assignment_id, student_id)
    if sub["status"] != "review":
        abort(400)
    rows = query(
        "SELECT id FROM submission_pages WHERE id = %s AND submission_id = %s",
        (page_id, sub["id"]),
    )
    if not rows:
        abort(404)
    upload = request.files.get("photo")
    if not upload or not upload.filename:
        flash("Choose a replacement image.")
        return redirect(url_for("assignments.capture", assignment_id=assignment_id, student_id=student_id))
    try:
        page_text, page_confidence = recognize_uploads([upload])[0]
    except ImageRejected as error:
        flash(str(error))
        return redirect(url_for("assignments.capture", assignment_id=assignment_id, student_id=student_id))
    except ocr.OCRUnavailable as error:
        flash(str(error))
        return redirect(url_for("assignments.capture", assignment_id=assignment_id, student_id=student_id))
    except Exception as error:
        current_app.logger.warning("Unexpected OCR replacement failure (type=%s)", type(error).__name__)
        flash("The replacement image could not be processed. Try again or edit the transcript.")
        return redirect(url_for("assignments.capture", assignment_id=assignment_id, student_id=student_id))
    other_pages = query(
        "SELECT page_text FROM submission_pages WHERE submission_id = %s AND id <> %s",
        (sub["id"], page_id),
    )
    combined_length = sum(len(page["page_text"]) for page in other_pages) + len(page_text)
    if combined_length + 2 * len(other_pages) > MAX_TRANSCRIPT_CHARS:
        flash(f"The replacement would exceed the {MAX_TRANSCRIPT_CHARS:,}-character transcript limit.")
        return redirect(url_for("assignments.capture", assignment_id=assignment_id, student_id=student_id))
    query(
        "UPDATE submission_pages SET page_text = %s, ocr_confidence = %s WHERE id = %s AND submission_id = %s",
        (page_text, page_confidence, page_id, sub["id"]),
        fetch=False,
    )
    flash("Page replaced. Review the updated transcript.")
    return redirect(url_for("assignments.capture", assignment_id=assignment_id, student_id=student_id))


@bp.post("/assignments/<int:assignment_id>/students/<int:student_id>/pages/<int:page_id>/delete")
@login_required
def delete_page(assignment_id, student_id, page_id):
    sub = get_owned_submission_or_404(assignment_id, student_id)
    if sub["status"] != "review":
        abort(400)
    rows = query(
        "DELETE FROM submission_pages WHERE id = %s AND submission_id = %s RETURNING id",
        (page_id, sub["id"]),
    )
    if rows:
        left = query("SELECT COUNT(*) AS n FROM submission_pages WHERE submission_id = %s", (sub["id"],))[0]["n"]
        if left == 0:
            query(
                """
                UPDATE submissions SET status = 'pending', ocr_text = NULL, ocr_confidence = NULL
                WHERE id = %s
                """,
                (sub["id"],),
                fetch=False,
            )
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
                WHEN EXISTS (SELECT 1 FROM submission_pages p WHERE p.submission_id = submissions.id)
                    THEN 'review'
                WHEN ocr_text IS NOT NULL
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
    custom_detectors = selected_custom_detectors(assignment_id)
    done, failed = 0, 0
    for sub in todo:
        ok, _ = process_submission(sub, detectors, custom_detectors)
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
        "SELECT detector AS name, description, score, error, source FROM submission_results "
        "WHERE submission_id = %s ORDER BY detector",
        (sub["id"],),
    )
    built_in_results = [r for r in results if not (r.get("source") or "").startswith("Your API:")]
    custom_results = [r for r in results if (r.get("source") or "").startswith("Your API:")]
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
        "student_report.html", sub=sub, results=built_in_results,
        custom_results=custom_results, history=history,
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
        ok, message = process_submission(
            sub,
            current_app.config["DETECTORS"],
            selected_custom_detectors(assignment_id),
        )
        flash("Transcript saved and re-analyzed." if ok else message)
    return redirect(url_for("assignments.student_report", assignment_id=assignment_id, student_id=student_id))
