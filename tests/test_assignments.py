import io
import os
import re
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from detectors.bert_classifier import DistilBertDetector
from detectors.perplexity import Perplexity

with (
    patch.object(Perplexity, "__init__", lambda self: None),
    patch.object(DistilBertDetector, "__init__", lambda self: None),
    patch.dict(os.environ, {"SECRET_KEY": "assignments-test-secret-key-at-least-32-bytes"}, clear=False),
    patch.dict(os.environ, {"DETECTOR_SECRET_KEY": "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA="}, clear=False),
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
        with patch.object(project_app, "query", return_value=[]):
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
        self.assertEqual(params, (1, "Essay: climate", [1], 1, [], 1))  # foreign classroom ignored

    def test_assignment_custom_detector_is_explicit_and_shows_destination_notice(self):
        detectors = [{
            "id": 3, "name": "School API", "url": "https://detector.example/score",
        }]
        db = FakeDB(("FROM classrooms c", self.CLASSROOMS), ("FROM custom_detectors", detectors))
        with patch.object(assignments, "query", db):
            html = self.client.get("/assignments/new").get_data(as_text=True)
        self.assertIn('name="custom_detector_ids" value="3"', html)
        self.assertNotIn('name="custom_detector_ids" value="3" checked', html)
        self.assertIn("Text checked for this assignment is sent to detector.example", html)
        self.assertIn("Do not use it for student work unless your school allows it.", html)

    def test_selected_owned_detector_is_linked_and_foreign_detector_is_rejected(self):
        detector = {"id": 3, "name": "School API", "url": "https://detector.example/score"}
        db = FakeDB(
            ("SELECT id FROM custom_detectors", [{"id": 3}]),
            ("FROM classrooms c", self.CLASSROOMS),
            ("FROM custom_detectors", [detector]),
            ("INSERT INTO assignments", [{"id": 42}]),
        )
        with patch.object(assignments, "query", db):
            response = self.post("/assignments/new", {
                "title": "Essay", "classroom_ids": ["1"], "custom_detector_ids": ["3"],
            })
        self.assertEqual(response.status_code, 302)
        sql, params = db.ran("INSERT INTO assignments")[0]
        self.assertIn("INSERT INTO assignment_detectors", sql)
        self.assertIn([3], params)
        self.assertEqual(params[-1], 1)

        foreign = FakeDB(
            ("id = ANY(%s)", []),
            ("FROM classrooms c", self.CLASSROOMS),
            ("FROM custom_detectors", [detector]),
        )
        with patch.object(assignments, "query", foreign):
            rejected = self.post("/assignments/new", {
                "title": "Essay", "classroom_ids": ["1"], "custom_detector_ids": ["3"],
            })
        self.assertEqual(rejected.status_code, 400)
        self.assertIn("Choose only your enabled detectors.", rejected.get_data(as_text=True))
        self.assertEqual(foreign.ran("INSERT INTO assignments"), [])

        too_many = FakeDB(
            ("FROM classrooms c", self.CLASSROOMS),
            ("FROM custom_detectors", [detector]),
        )
        with patch.object(assignments, "query", too_many):
            rejected = self.post("/assignments/new", {
                "title": "Essay", "classroom_ids": ["1"],
                "custom_detector_ids": ["1", "2", "3", "4", "5", "6"],
            })
        self.assertEqual(rejected.status_code, 400)
        self.assertEqual(too_many.ran("INSERT INTO assignments"), [])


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
    def test_single_photo_is_ocrd_in_memory_and_only_page_text_is_recorded(self):
        db = FakeDB(("FROM submissions sub", [dict(SUB)]), ("MAX(page_no)", [{"last": 0, "n": 0}]))
        streams = []
        decode = assignments.decode_uploaded_image

        def capture_stream(file_storage):
            streams.append(file_storage)
            return decode(file_storage)

        with (patch.object(assignments, "query", db),
              patch.object(assignments, "execute_many") as many,
              patch.object(assignments, "decode_uploaded_image", side_effect=capture_stream),
              patch.object(assignments.ocr, "extract_text", return_value=("First page text", 91.0))):
            response = self.post(
                "/assignments/5/students/9/capture",
                {"action": "upload", "photos": (png_bytes(), "page.png")},
                content_type="multipart/form-data",
            )

        self.assertEqual(response.status_code, 302)
        self.assertTrue(streams[0].stream.closed)
        statements = many.call_args.args[0]
        page_insert = next(s for s in statements if "INSERT INTO submission_pages" in s[0])
        self.assertEqual(page_insert[1], (7, 1, "First page text", 91.0))
        self.assertNotIn("file_name", page_insert[0])
        self.assertIn("status = 'review'", next(s[0] for s in statements if "SET status = 'review'" in s[0]))
        self.assertNotIn("uploads", str(statements))

    def test_multiple_photos_keep_upload_order_and_preserve_per_page_confidence(self):
        db = FakeDB(("FROM submissions sub", [dict(SUB)]), ("MAX(page_no)", [{"last": 0, "n": 0}]))
        with (patch.object(assignments, "query", db),
              patch.object(assignments, "execute_many") as many,
              patch.object(assignments.ocr, "extract_text", side_effect=[("Page one", 88.0), ("Page two", None)])):
            response = self.post(
                "/assignments/5/students/9/capture",
                {"action": "upload", "photos": [(png_bytes(), "one.png"), (png_bytes("black"), "two.png")]},
                content_type="multipart/form-data",
            )
        self.assertEqual(response.status_code, 302)
        inserts = [statement for statement in many.call_args.args[0] if "INSERT INTO submission_pages" in statement[0]]
        self.assertEqual([statement[1] for statement in inserts], [
            (7, 1, "Page one", 88.0),
            (7, 2, "Page two", None),
        ])

    def test_non_image_upload_is_rejected_without_database_writes(self):
        db = FakeDB(("FROM submissions sub", [dict(SUB)]), ("MAX(page_no)", [{"last": 0, "n": 0}]))
        with (patch.object(assignments, "query", db),
              patch.object(assignments, "execute_many") as many):
            response = self.post(
                "/assignments/5/students/9/capture",
                {"action": "upload", "photos": (io.BytesIO(b"<script>alert(1)</script>"), "x.jpg")},
                content_type="multipart/form-data",
                follow_redirects=True,
            )
        self.assertIn("could not be read as a supported image", response.get_data(as_text=True))
        many.assert_not_called()

    def test_corrupted_image_is_rejected_and_image_size_is_limited(self):
        import images
        from werkzeug.datastructures import FileStorage

        with self.assertRaises(images.ImageRejected):
            images.decode_uploaded_image(FileStorage(io.BytesIO(b"not an image"), filename="bad.png"))
        with self.assertRaisesRegex(images.ImageRejected, "5 MB"):
            images.decode_uploaded_image(
                FileStorage(io.BytesIO(b"x" * (images.MAX_FILE_BYTES + 1)), filename="large.png")
            )

    def test_actual_image_format_is_checked_not_just_filename(self):
        import images
        from werkzeug.datastructures import FileStorage

        gif = io.BytesIO()
        Image.new("RGB", (10, 10)).save(gif, "GIF")
        gif.seek(0)
        with self.assertRaisesRegex(images.ImageRejected, "Only JPEG, PNG, or WebP"):
            images.decode_uploaded_image(FileStorage(gif, filename="looks-like-png.png"))

    def test_image_pixel_limit_is_checked_before_decode(self):
        import images
        from werkzeug.datastructures import FileStorage

        big = io.BytesIO()
        Image.new("1", (5100, 5000)).save(big, "PNG")
        big.seek(0)
        with self.assertRaisesRegex(images.ImageRejected, "too many pixels"):
            images.decode_uploaded_image(FileStorage(big, filename="large.png"))

    def test_ocr_empty_result_is_reviewable_and_explained(self):
        db = FakeDB(
            ("FROM submissions sub", [dict(SUB)]),
            ("MAX(page_no)", [{"last": 0, "n": 0}]),
            ("SELECT id, page_no, page_text", [{
                "id": 11, "page_no": 1, "page_text": "", "ocr_confidence": None,
            }]),
        )
        with (patch.object(assignments, "query", db),
              patch.object(assignments, "execute_many"),
              patch.object(assignments.ocr, "extract_text", return_value=("", None))):
            response = self.post(
                "/assignments/5/students/9/capture",
                {"action": "upload", "photos": (png_bytes(), "blank.png")},
                content_type="multipart/form-data",
                follow_redirects=True,
            )
        self.assertIn("No readable text was found on this page", response.get_data(as_text=True))
        self.assertIn("Confirm transcript", response.get_data(as_text=True))

    def test_review_get_shows_ordered_text_and_no_image_preview(self):
        db = FakeDB(
            ("FROM submissions sub", [dict(SUB, status="review")]),
            ("SELECT id, page_no, page_text", [
                {"id": 11, "page_no": 1, "page_text": "First page", "ocr_confidence": 80.0},
                {"id": 12, "page_no": 2, "page_text": "Second page", "ocr_confidence": None},
            ]),
        )
        with patch.object(assignments, "query", db):
            html = self.client.get("/assignments/5/students/9/capture").get_data(as_text=True)
        self.assertIn("First page", html)
        self.assertIn("Second page", html)
        self.assertIn("Review and correct the complete transcript", html)
        self.assertIn("First page\n\nSecond page", html)
        self.assertNotIn("<img", html)

    def test_page_can_be_replaced_without_storing_the_uploaded_image(self):
        db = FakeDB(
            ("FROM submissions sub", [dict(SUB, status="review")]),
            ("SELECT id FROM submission_pages", [{"id": 11}]),
        )
        with (patch.object(assignments, "query", db),
              patch.object(assignments.ocr, "extract_text", return_value=("Replacement text", 74.0))):
            response = self.post(
                "/assignments/5/students/9/pages/11/replace",
                {"photo": (png_bytes(), "replacement.png")},
                content_type="multipart/form-data",
            )
        self.assertEqual(response.status_code, 302)
        update = db.ran("UPDATE submission_pages SET page_text")[0]
        self.assertEqual(update[1], ("Replacement text", 74.0, 11, 7))
        self.assertNotIn("file_name", update[0])

    def test_page_can_be_removed_from_the_review(self):
        db = FakeDB(
            ("FROM submissions sub", [dict(SUB, status="review")]),
            ("DELETE FROM submission_pages", [{"id": 11}]),
            ("SELECT COUNT(*) AS n FROM submission_pages", [{"n": 1}]),
        )
        with patch.object(assignments, "query", db):
            response = self.post("/assignments/5/students/9/pages/11/delete")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(db.ran("DELETE FROM submission_pages")[0][1], (11, 7))

    def test_legacy_random_jpegs_are_removed_at_startup(self):
        from images import cleanup_legacy_uploads

        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "uploads")
            student_dir = os.path.join(root, "1", "5", "7")
            os.makedirs(student_dir)
            image_path = os.path.join(student_dir, "a" * 32 + ".jpg")
            other_path = os.path.join(student_dir, "keep.txt")
            with open(image_path, "wb") as image_file:
                image_file.write(b"legacy photo")
            with open(other_path, "w", encoding="utf-8") as other_file:
                other_file.write("unrelated")

            cleanup_legacy_uploads(root)
            self.assertFalse(os.path.exists(image_path))
            self.assertTrue(os.path.exists(other_path))

    def test_ocr_failure_closes_upload_and_does_not_save_page_rows(self):
        db = FakeDB(("FROM submissions sub", [dict(SUB)]), ("MAX(page_no)", [{"last": 0, "n": 0}]))
        streams = []
        decode = assignments.decode_uploaded_image

        def capture_stream(file_storage):
            streams.append(file_storage)
            return decode(file_storage)

        with (patch.object(assignments, "query", db),
              patch.object(assignments, "execute_many") as many,
              patch.object(assignments, "decode_uploaded_image", side_effect=capture_stream),
              patch.object(assignments.ocr, "extract_text", side_effect=assignments.ocr.OCRUnavailable(
                  "OCR is unavailable because Tesseract is not installed."
              ))):
            response = self.post(
                "/assignments/5/students/9/capture",
                {"action": "upload", "photos": (png_bytes(), "page.png")},
                content_type="multipart/form-data",
                follow_redirects=True,
            )
        self.assertIn("Tesseract is not installed", response.get_data(as_text=True))
        self.assertTrue(streams[0].stream.closed)
        many.assert_not_called()

    def test_unexpected_ocr_failure_is_safe_and_does_not_leak_exception(self):
        db = FakeDB(("FROM submissions sub", [dict(SUB)]), ("MAX(page_no)", [{"last": 0, "n": 0}]))
        streams = []
        decode = assignments.decode_uploaded_image

        def capture_stream(file_storage):
            streams.append(file_storage)
            return decode(file_storage)

        with (patch.object(assignments, "query", db),
              patch.object(assignments, "execute_many") as many,
              patch.object(assignments, "decode_uploaded_image", side_effect=capture_stream),
              patch.object(assignments.ocr, "extract_text", side_effect=RuntimeError("private path and contents"))):
            response = self.post(
                "/assignments/5/students/9/capture",
                {"action": "upload", "photos": (png_bytes(), "page.png")},
                content_type="multipart/form-data",
                follow_redirects=True,
            )
        html = response.get_data(as_text=True)
        self.assertIn("The images could not be processed", html)
        self.assertNotIn("private path and contents", html)
        self.assertTrue(streams[0].stream.closed)
        many.assert_not_called()

    def test_review_transcript_is_confirmed_and_page_text_is_removed(self):
        db = FakeDB(
            ("FROM submissions sub", [dict(SUB, status="review")]),
            ("SELECT ocr_confidence", [{"ocr_confidence": 80.0}, {"ocr_confidence": 100.0}]),
        )
        with (patch.object(assignments, "query", db), patch.object(assignments, "execute_many") as many):
            response = self.post(
                "/assignments/5/students/9/capture",
                {"action": "confirm", "review_text": "  Edited and confirmed text.  "},
            )
        self.assertEqual(response.status_code, 302)
        statements = many.call_args.args[0]
        update = next(s for s in statements if "SET status = 'captured', text_source = 'ocr'" in s[0])
        self.assertEqual(update[1], ("Edited and confirmed text.", 90.0, 7))
        self.assertIn("DELETE FROM submission_pages", statements[1][0])

    def test_manual_text_is_saved_as_manual_source_and_clears_review_pages(self):
        db = FakeDB(("FROM submissions sub", [dict(SUB, status="review")]))
        with (patch.object(assignments, "query", db), patch.object(assignments, "execute_many") as many):
            response = self.post(
                "/assignments/5/students/9/capture",
                {"action": "text", "manual_text": "Hello there."},
            )
        self.assertEqual(response.status_code, 302)
        statements = many.call_args.args[0]
        self.assertIn("DELETE FROM submission_pages", statements[0][0])
        sql, params = next(s for s in statements if "text_source = 'manual'" in s[0])
        self.assertEqual(params, ("Hello there.", 7))
        self.assertIn("SET status = 'captured'", sql)

    def test_page_limit_is_enforced_and_streams_are_closed(self):
        db = FakeDB(("FROM submissions sub", [dict(SUB, status="review")]), ("MAX(page_no)", [{"last": 15, "n": 15}]))
        with patch.object(assignments, "query", db), patch.object(assignments, "execute_many") as many:
            response = self.post(
                "/assignments/5/students/9/capture",
                {"action": "upload", "photos": (png_bytes(), "page.png")},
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
            self.received = []

        def safe_analyze(self, text):
            self.received.append(text)
            return {"name": self.name, "source": "t", "score": self.score, "error": None}

    def run_process(self, sub, detectors):
        with project_app.app.test_request_context("/"):
            from flask import session
            session["user_id"] = 1
            db = FakeDB()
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

    def test_selected_custom_detector_runs_once_and_snapshots_name_and_host(self):
        custom_row = {
            "id": 3, "name": "School API", "description": "Custom score",
            "url": "https://old.example/score", "auth_type": "none",
            "auth_header_name": None, "secret_encrypted": None, "request_format": "json",
            "text_field": "text", "extra_body": {}, "score_path": "score",
            "score_scale": "0-1", "invert": False, "max_chars": 20000, "timeout_s": 20,
        }
        custom = self.Det(99)
        custom.name = "School API"
        custom.description = "Custom score"
        custom.safe_analyze = Mock(return_value={
            "name": "School API", "description": "Custom score",
            "source": "Your API: old.example", "score": 99, "error": None,
        })
        sub = dict(SUB, text_source="manual", ocr_text=self.ENGLISH, assignment_id=5)
        with project_app.app.test_request_context("/"):
            from flask import session
            session["user_id"] = 1
            with (
                patch.object(assignments, "query", FakeDB()),
                patch.object(assignments, "execute_many") as many,
                patch.object(assignments, "selected_custom_detectors", return_value=[custom_row]),
                patch.object(assignments, "ApiDetector", return_value=custom) as create_detector,
                patch.object(assignments, "allow_teacher_call", return_value=True),
            ):
                ok, _ = assignments.process_submission(sub, [self.Det(80), self.Det(70)])
        self.assertTrue(ok)
        create_detector.assert_called_once_with(custom_row)
        statements = many.call_args.args[0]
        inserts = [statement for statement in statements if "INSERT INTO submission_results" in statement[0]]
        self.assertEqual(len(inserts), 3)
        custom_insert = inserts[-1]
        self.assertEqual(custom_insert[1][1:], (
            "School API", "Custom score", 99, None, "Your API: old.example",
        ))
        self.assertEqual(statements[0][1][3], 75.0)  # custom 99 does not change the built-in verdict
        custom.safe_analyze.assert_called_once_with(self.ENGLISH)

    def test_custom_detector_is_fallback_only_when_builtins_have_no_scores(self):
        custom_row = {
            "id": 3, "name": "School API", "description": "",
            "url": "https://detector.example/score", "auth_type": "none",
            "auth_header_name": None, "secret_encrypted": None, "request_format": "json",
            "text_field": "text", "extra_body": {}, "score_path": "score",
            "score_scale": "0-1", "invert": False, "max_chars": 20000, "timeout_s": 20,
        }
        custom = self.Det(82)
        custom.safe_analyze = lambda text: {
            "name": "School API", "description": "",
            "source": "Your API: detector.example", "score": 82, "error": None,
        }
        sub = dict(SUB, text_source="manual", ocr_text=self.ENGLISH, assignment_id=5)
        with project_app.app.test_request_context("/"):
            from flask import session
            session["user_id"] = 1
            with (
                patch.object(assignments, "query", FakeDB()),
                patch.object(assignments, "execute_many") as many,
                patch.object(assignments, "selected_custom_detectors", return_value=[custom_row]),
                patch.object(assignments, "ApiDetector", return_value=custom),
                patch.object(assignments, "allow_teacher_call", return_value=True),
            ):
                ok, _ = assignments.process_submission(sub, [self.Det(None)])
        self.assertTrue(ok)
        self.assertEqual(many.call_args.args[0][0][1][3], 82.0)

    def test_custom_detector_failure_is_saved_when_no_detector_scores(self):
        custom_row = {
            "id": 3, "name": "School API", "description": "",
            "url": "https://detector.example/score", "auth_type": "none",
            "auth_header_name": None, "secret_encrypted": None, "request_format": "json",
            "text_field": "text", "extra_body": {}, "score_path": "score",
            "score_scale": "0-1", "invert": False, "max_chars": 20000, "timeout_s": 20,
        }
        custom = self.Det(None)
        custom.safe_analyze = Mock(return_value={
            "name": "School API", "description": "",
            "source": "Your API: detector.example", "score": None, "error": "HTTP 503",
        })
        sub = dict(SUB, text_source="manual", ocr_text=self.ENGLISH, assignment_id=5)
        with project_app.app.test_request_context("/"):
            from flask import session
            session["user_id"] = 1
            with (
                patch.object(assignments, "query", FakeDB()),
                patch.object(assignments, "execute_many") as many,
                patch.object(assignments, "selected_custom_detectors", return_value=[custom_row]),
                patch.object(assignments, "ApiDetector", return_value=custom),
                patch.object(assignments, "allow_teacher_call", return_value=True),
            ):
                ok, message = assignments.process_submission(sub, [self.Det(None)])
        self.assertFalse(ok)
        self.assertEqual(message, "No detector returned a usable score.")
        statements = many.call_args.args[0]
        self.assertIn("status = 'failed'", statements[0][0])
        custom_insert = next(s for s in statements if "INSERT INTO submission_results" in s[0] and s[1][1] == "School API")
        self.assertEqual(custom_insert[1][1:], (
            "School API", "", None, "HTTP 503", "Your API: detector.example",
        ))

    def test_confirmed_ocr_text_is_analyzed_without_running_ocr_again(self):
        detector = self.Det(80)
        sub = dict(SUB, text_source="ocr", ocr_text=self.ENGLISH, ocr_confidence=35.0)
        with patch.object(assignments.ocr, "extract_text") as extract_text:
            (ok, _), _, many = self.run_process(sub, [detector, self.Det(70)])
        self.assertTrue(ok)
        extract_text.assert_not_called()
        self.assertEqual(detector.received, [self.ENGLISH.strip()])
        notes = many.call_args.args[0][0][1][6]
        self.assertIn("hard to read", notes)

    def test_unconfirmed_ocr_text_cannot_reach_detectors(self):
        detector = self.Det(80)
        with patch.object(assignments.ocr, "extract_text") as extract_text:
            (ok, message), db, many = self.run_process(dict(SUB), [detector])
        self.assertFalse(ok)
        self.assertIn("No confirmed readable text", message)
        statements = many.call_args.args[0]
        self.assertEqual(statements[0][1], (message, 7))
        self.assertIn("status = 'failed'", statements[0][0])
        self.assertFalse(any("INSERT INTO submission_results" in sql for sql, _ in statements))
        self.assertEqual(detector.received, [])
        extract_text.assert_not_called()

    def test_empty_text_fails_instead_of_scoring_nothing(self):
        (ok, message), _, _ = self.run_process(dict(SUB, text_source="manual", ocr_text="   "), [self.Det(80)])
        self.assertFalse(ok)
        self.assertIn("No confirmed readable text", message)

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
            ("FROM submission_results", [{"name": "A", "description": "d", "score": 90, "error": None, "source": "Built-in"},
                                          {"name": "B", "description": "d", "score": 74, "error": None, "source": "Built-in"}]),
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
        self.assertNotIn("/pages/1/image", html)
        self.assertNotIn("<img", html)

    def test_student_report_separates_custom_results_and_keeps_saved_host(self):
        sub = dict(SUB, status="analyzed", band="high", overall_score=80, confidence="moderate",
                   word_count=200, notes="", ocr_text="Saved transcript.", ocr_confidence=90)
        db = FakeDB(
            ("FROM submission_results", [
                {"name": "School API", "description": "Saved description", "score": 70, "error": None,
                 "source": "Your API: saved.example"},
                {"name": "Builtin", "description": "", "score": 80, "error": None, "source": "Built-in"},
            ]),
            ("FROM submissions sub", [sub]),
        )
        with patch.object(assignments, "query", db):
            html = self.client.get("/assignments/5/students/9/report").get_data(as_text=True)
        self.assertIn("Your detectors", html)
        self.assertIn("School API", html)
        self.assertIn("Your API: saved.example", html)
        self.assertIn("What each detector found", html)

    def test_student_report_redirects_to_capture_until_analyzed(self):
        with patch.object(assignments, "query", FakeDB(("FROM submissions sub", [dict(SUB, status="captured")]))):
            response = self.client.get("/assignments/5/students/9/report")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/capture", response.headers["Location"])


if __name__ == "__main__":
    unittest.main()
