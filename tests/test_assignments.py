import io
import os
import re
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from detectors.bert_classifier import DistilBertDetector
from detectors.perplexity import Perplexity

with (
    patch.object(Perplexity, "__init__", lambda self: None),
    patch.object(DistilBertDetector, "__init__", lambda self: None),
    patch.dict(os.environ, {"SECRET_KEY": "assignments-test-secret-key-at-least-32-bytes"}, clear=False),
):
    import app as project_app
    import assignments


class FakeDB:
    """Stands in for helpers.query: answers by matching a fragment of the SQL."""

    def __init__(self, *routes):
        self.routes = list(routes)  # (sql_fragment, rows or callable(params))
        self.calls = []

    def __call__(self, sql, params=None, fetch=True):
        self.calls.append((" ".join(sql.split()), params))
        for fragment, rows in self.routes:
            if fragment in sql:
                return rows(params) if callable(rows) else rows
        return []

    def ran(self, fragment):
        return [c for c in self.calls if fragment in c[0]]


def png_bytes(color="white"):
    buf = io.BytesIO()
    Image.new("RGB", (200, 100), color).save(buf, "PNG")
    buf.seek(0)
    return buf


SUB = {
    "id": 7, "assignment_id": 5, "student_id": 9, "status": "pending", "text_source": "ocr",
    "ocr_text": None, "ocr_confidence": None, "student_name": "Sara", "classroom_id": 2,
    "classroom_name": "English", "assignment_title": "Essay", "error": None,
}


class Base(unittest.TestCase):
    def setUp(self):
        self.client = project_app.app.test_client()
        with self.client.session_transaction() as session:
            session["user_id"] = 1
        page = self.client.get("/analyze").get_data(as_text=True)
        self.csrf = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)

    def post(self, url, data=None, **kwargs):
        data = dict(data or {})
        data["csrf_token"] = self.csrf
        return self.client.post(url, data=data, **kwargs)


class LoginAndOwnershipTests(Base):
    def test_assignment_pages_require_login(self):
        anonymous = project_app.app.test_client()
        for url in ("/assignments", "/assignments/new", "/assignments/5", "/assignments/5/report"):
            response = anonymous.get(url)
            self.assertEqual(response.status_code, 302, url)
            self.assertTrue(response.headers["Location"].endswith("/login"), url)

    def test_other_teachers_assignment_is_a_404(self):
        db = FakeDB()  # every ownership query finds nothing
        with patch.object(assignments, "query", db):
            for url in ("/assignments/5", "/assignments/5/report",
                        "/assignments/5/students/9/capture", "/assignments/5/students/9/report",
                        "/assignments/5/students/9/pages/1/image"):
                self.assertEqual(self.client.get(url).status_code, 404, url)
        for _, params in db.calls[:1]:
            self.assertIn(1, params)  # scoped to the logged-in teacher

    def test_writes_on_someone_elses_assignment_are_a_404(self):
        with patch.object(assignments, "query", FakeDB()):
            for path in ("/assignments/5/analyze", "/assignments/5/students/9/status",
                         "/assignments/5/students/9/capture", "/assignments/5/students/9/transcript",
                         "/assignments/5/students/9/pages/1/delete"):
                response = self.post(path, {"action": "exclude"})
                self.assertEqual(response.status_code, 404, path)

    def test_posts_without_csrf_token_are_rejected(self):
        response = self.client.post("/assignments/5/analyze")
        self.assertEqual(response.status_code, 400)


class NewAssignmentTests(Base):
    CLASSROOMS = [{"id": 1, "name": "English", "school_year": "2026", "student_count": 20},
                  {"id": 2, "name": "French", "school_year": None, "student_count": 18}]

    def test_requires_title_and_at_least_one_of_your_classrooms(self):
        db = FakeDB(("FROM classrooms c", self.CLASSROOMS))
        with patch.object(assignments, "query", db):
            blank = self.post("/assignments/new", {"title": "  ", "classroom_ids": ["1"]})
            self.assertEqual(blank.status_code, 400)
            self.assertIn("Give the assignment a title", blank.get_data(as_text=True))

            foreign = self.post("/assignments/new", {"title": "Essay", "classroom_ids": ["99"]})
            self.assertEqual(foreign.status_code, 400)
            self.assertIn("Choose at least one classroom", foreign.get_data(as_text=True))
        self.assertEqual(db.ran("INSERT INTO assignments"), [])

    def test_only_owned_classrooms_are_linked_and_user_is_sent_to_the_assignment(self):
        db = FakeDB(("FROM classrooms c", self.CLASSROOMS), ("INSERT INTO assignments", [{"id": 42}]))
        with patch.object(assignments, "query", db):
            response = self.post("/assignments/new", {"title": " Essay:   climate ", "classroom_ids": ["1", "99", "x"]})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("/assignments/42"))
        _, params = db.ran("INSERT INTO assignments")[0]
        self.assertEqual(params, (1, "Essay: climate", [1], 1))  # title tidied, classroom 99 dropped


    def test_odd_unicode_digits_in_classroom_ids_do_not_crash(self):
        db = FakeDB(("FROM classrooms c", self.CLASSROOMS))
        with patch.object(assignments, "query", db):
            response = self.post("/assignments/new", {"title": "Essay", "classroom_ids": ["\u00b2", "9" * 40, "-1"]})
        self.assertEqual(response.status_code, 400)  # ignored, then "choose at least one classroom"


class AddStudentsTests(Base):
    def run_add(self, names, existing=()):
        db = FakeDB(
            ("FROM classrooms WHERE id", [{"id": 3, "name": "English"}]),
            ("SELECT name FROM students", [{"name": n} for n in existing]),
        )
        with patch.object(project_app, "query", db):
            response = self.post("/classrooms/3/students/add", {"names": names})
        return response, db

    def test_parse_names_trims_collapses_and_dedupes(self):
        self.assertEqual(
            project_app.parse_names("  Sara  Ben \n\nsara ben\r\nLina\n"),
            ["Sara Ben", "Lina"],
        )

    def test_adds_new_names_and_skips_existing_ones(self):
        response, db = self.run_add("Sara\nBen\nLina", existing=["ben"])
        self.assertEqual(response.status_code, 302)
        _, params = db.ran("INSERT INTO students")[0]
        self.assertEqual(params, [3, "Sara", 3, "Lina"])

    def test_nothing_new_is_reported_not_inserted(self):
        response, db = self.run_add("Sara", existing=["Sara"])
        self.assertEqual(response.status_code, 400)
        self.assertIn("already in this classroom", response.get_data(as_text=True))
        self.assertEqual(db.ran("INSERT INTO students"), [])

    def test_limits(self):
        too_many, db = self.run_add("\n".join(f"Student {i}" for i in range(201)))
        self.assertEqual(too_many.status_code, 400)
        too_long, _ = self.run_add("x" * 101)
        self.assertEqual(too_long.status_code, 400)
        empty, _ = self.run_add("  \n ")
        self.assertEqual(empty.status_code, 400)

    def test_other_teachers_classroom_is_a_404(self):
        with patch.object(project_app, "query", FakeDB()):
            self.assertEqual(self.post("/classrooms/3/students/add", {"names": "Sara"}).status_code, 404)


class CaptureTests(Base):
    def test_valid_photo_is_stored_resized_and_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = FakeDB(("FROM submissions sub", [dict(SUB)]), ("MAX(page_no)", [{"last": 0, "n": 0}]))
            with (patch.object(assignments, "query", db),
                  patch.object(assignments, "upload_dir", return_value=tmp),
                  patch.object(assignments, "execute_many") as many):
                response = self.post(
                    "/assignments/5/students/9/capture",
                    {"action": "upload", "then": "stay", "photos": (png_bytes(), "page.png")},
                    content_type="multipart/form-data",
                )
            self.assertEqual(response.status_code, 302)
            saved = os.listdir(tmp)
            self.assertEqual(len(saved), 1)
            self.assertTrue(saved[0].endswith(".jpg"))  # re-encoded, original name never used
            statements = many.call_args.args[0]
            self.assertIn("INSERT INTO submission_pages", statements[0][0])
            self.assertEqual(statements[0][1], (7, 1, saved[0]))
            self.assertIn("status = 'captured'", statements[-1][0])

    def test_non_image_upload_is_rejected_and_nothing_is_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = FakeDB(("FROM submissions sub", [dict(SUB)]), ("MAX(page_no)", [{"last": 0, "n": 0}]))
            with (patch.object(assignments, "query", db),
                  patch.object(assignments, "upload_dir", return_value=tmp),
                  patch.object(assignments, "execute_many") as many):
                response = self.post(
                    "/assignments/5/students/9/capture",
                    {"action": "upload", "photos": (io.BytesIO(b"<script>alert(1)</script>"), "x.jpg")},
                    content_type="multipart/form-data",
                    follow_redirects=True,
                )
            self.assertIn("could not be read as a photo", response.get_data(as_text=True))
            many.assert_not_called()
            self.assertEqual(os.listdir(tmp), [])

    def test_absurdly_large_image_is_refused_before_decoding(self):
        import images
        big = io.BytesIO()
        Image.new("1", (9000, 9000)).save(big, "PNG")  # 81 MP but only a few KB on disk
        big.seek(0)
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(images.ImageRejected):
                from werkzeug.datastructures import FileStorage
                images.save_page_image(FileStorage(big, filename="big.png"), tmp)
            self.assertEqual(os.listdir(tmp), [])

    def test_page_limit_is_enforced(self):
        db = FakeDB(("FROM submissions sub", [dict(SUB)]), ("MAX(page_no)", [{"last": 15, "n": 15}]))
        with patch.object(assignments, "query", db), patch.object(assignments, "execute_many") as many:
            response = self.post(
                "/assignments/5/students/9/capture",
                {"action": "upload", "photos": (png_bytes(), "p.png")},
                content_type="multipart/form-data", follow_redirects=True,
            )
        self.assertIn("at most 15 pages", response.get_data(as_text=True))
        many.assert_not_called()

    def test_excluded_student_cannot_receive_photos(self):
        db = FakeDB(("FROM submissions sub", [dict(SUB, status="excluded")]))
        with patch.object(assignments, "query", db), patch.object(assignments, "execute_many") as many:
            response = self.post("/assignments/5/students/9/capture",
                                 {"action": "upload", "photos": (png_bytes(), "p.png")},
                                 content_type="multipart/form-data", follow_redirects=True)
        self.assertIn("excluded", response.get_data(as_text=True))
        many.assert_not_called()

    def test_typed_text_is_saved_as_manual_source(self):
        db = FakeDB(("FROM submissions sub", [dict(SUB)]))
        with patch.object(assignments, "query", db):
            self.post("/assignments/5/students/9/capture", {"action": "text", "manual_text": "Hello there."})
        sql, params = db.ran("UPDATE submissions SET status = 'captured', text_source = 'manual'")[0]
        self.assertEqual(params, ("Hello there.", 7))

    def test_invalid_exclude_action_is_rejected(self):
        with patch.object(assignments, "query", FakeDB(("FROM submissions sub", [dict(SUB)]))):
            self.assertEqual(self.post("/assignments/5/students/9/status", {"action": "delete"}).status_code, 400)


class ProcessingTests(Base):
    ENGLISH = ("The weather was cold and the students were waiting for the bus that was late again, "
               "and they were not happy about it because they had a test. ") * 8

    class Det:
        name = "Det"
        description = "d"

        def __init__(self, score):
            self.score = score

        def safe_analyze(self, text):
            return {"name": self.name, "source": "t", "score": self.score, "error": None}

    def run_process(self, sub, detectors):
        with project_app.app.test_request_context("/"):
            from flask import session
            session["user_id"] = 1
            db = FakeDB(("SELECT file_name FROM submission_pages", [{"file_name": "a.jpg"}]))
            with (patch.object(assignments, "query", db),
                  patch.object(assignments, "execute_many") as many):
                outcome = assignments.process_submission(sub, detectors)
        return outcome, db, many

    def test_manual_text_is_analyzed_and_results_stored_in_one_transaction(self):
        sub = dict(SUB, text_source="manual", ocr_text=self.ENGLISH)
        (ok, _), _, many = self.run_process(sub, [self.Det(80), self.Det(70)])
        self.assertTrue(ok)
        statements = many.call_args.args[0]
        self.assertIn("status = 'analyzed'", statements[0][0])
        self.assertEqual(statements[0][1][3:6], (75.0, "high", "moderate"))
        self.assertIn("DELETE FROM submission_results", statements[1][0])
        self.assertEqual(len([s for s in statements if "INSERT INTO submission_results" in s[0]]), 2)

    def test_ocr_runs_for_photo_submissions_and_low_quality_is_noted(self):
        with patch.object(assignments.ocr, "extract_text", return_value=(self.ENGLISH, 35.0)):
            (ok, _), _, many = self.run_process(dict(SUB), [self.Det(80), self.Det(70)])
        self.assertTrue(ok)
        notes = many.call_args.args[0][0][1][6]
        self.assertIn("hard to read", notes)

    def test_missing_ocr_marks_the_submission_failed_with_a_reason(self):
        with patch.object(assignments.ocr, "extract_text", side_effect=assignments.ocr.OCRUnavailable("no tesseract")):
            (ok, message), db, many = self.run_process(dict(SUB), [self.Det(80)])
        self.assertFalse(ok)
        self.assertEqual(message, "no tesseract")
        self.assertEqual(db.ran("SET status = 'failed'")[0][1], ("no tesseract", 7))
        many.assert_not_called()

    def test_empty_text_fails_instead_of_scoring_nothing(self):
        (ok, message), _, _ = self.run_process(dict(SUB, text_source="manual", ocr_text="   "), [self.Det(80)])
        self.assertFalse(ok)
        self.assertIn("No readable text", message)

    def test_analyze_all_only_touches_captured_or_failed_work(self):
        db = FakeDB(("FROM assignments WHERE id", [{"id": 5}]),
                    ("sub.status IN ('captured', 'failed')", [dict(SUB, status="captured")]))
        with (patch.object(assignments, "query", db),
              patch.object(assignments, "process_submission", return_value=(True, "")) as proc):
            response = self.post("/assignments/5/analyze")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("/assignments/5/report"))
        proc.assert_called_once()


class ReportTests(Base):
    def roster(self):
        base = {"classroom_id": 2, "classroom_name": "English", "page_count": 2, "word_count": 210}
        return [
            dict(base, student_id=1, student_name="Ana", status="analyzed", band="high", overall_score=82, confidence="moderate"),
            dict(base, student_id=2, student_name="Ben", status="analyzed", band="low", overall_score=12, confidence="moderate"),
            dict(base, student_id=3, student_name="Cy", status="pending", band=None, overall_score=None, confidence=None),
            dict(base, student_id=4, student_name="Di", status="excluded", band=None, overall_score=None, confidence=None),
        ]

    def test_class_report_summarises_and_lists_who_to_look_at(self):
        with (patch.object(assignments, "get_owned_assignment_or_404", return_value={"id": 5, "title": "Essay"}),
              patch.object(assignments, "roster", return_value=self.roster())):
            html = self.client.get("/assignments/5/report").get_data(as_text=True)
        self.assertIn("2</strong> of 3 students analyzed", html)
        self.assertIn("1</strong> worth a closer look", html)
        self.assertIn("Worth a closer look", html)
        self.assertIn("Ana", html)
        self.assertIn("1 student still not analyzed", html)  # Cy; Di is excluded, not counted
        self.assertIn("Class average AI-likeness: 47/100", html)
        self.assertNotIn("Human", html)

    def test_student_report_shows_verdict_transcript_and_history(self):
        sub = dict(SUB, status="analyzed", band="high", overall_score=82, confidence="low", word_count=40,
                   notes="Short text (40 words). 150+ words give a steadier reading.", ocr_text="Some text.",
                   ocr_confidence=88.0)
        db = FakeDB(  # most specific fragments first: FakeDB answers with the first match
            ("a.title, sub.overall_score", [{"title": "Quiz 1", "overall_score": 20, "band": "low"}]),
            ("FROM submission_results", [{"name": "A", "description": "d", "score": 90, "error": None},
                                          {"name": "B", "description": "d", "score": 74, "error": None}]),
            ("FROM submission_pages", [{"id": 1, "page_no": 1}]),
            ("FROM submissions sub", [sub]),
        )
        with patch.object(assignments, "query", db):
            html = self.client.get("/assignments/5/students/9/report").get_data(as_text=True)
        self.assertIn("Strong AI-like signals", html)
        self.assertIn("Low confidence", html)
        self.assertIn("Short text (40 words)", html)
        self.assertIn("Suggested next steps", html)
        self.assertIn("Quiz 1", html)
        self.assertIn("Some text.", html)
        self.assertIn("/pages/1/image", html)

    def test_student_report_redirects_to_capture_until_analyzed(self):
        with patch.object(assignments, "query", FakeDB(("FROM submissions sub", [dict(SUB, status="captured")]))):
            response = self.client.get("/assignments/5/students/9/report")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/capture", response.headers["Location"])


if __name__ == "__main__":
    unittest.main()
