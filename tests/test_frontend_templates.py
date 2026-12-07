import unittest
from pathlib import Path

from flask import Flask, render_template, session
from flask_wtf.csrf import CSRFProtect


ROOT = Path(__file__).resolve().parents[1]
app = Flask(
    __name__,
    template_folder=str(ROOT / "templates"),
    static_folder=str(ROOT / "static"),
)
app.secret_key = "template-test-secret-key-at-least-32-bytes"
CSRFProtect(app)
for endpoint, rule in (
    ("dashboard", "/"),
    ("login", "/login"),
    ("register", "/register"),
    ("logout", "/logout"),
    ("profile", "/profile"),
    ("reset_password", "/profile/password-reset"),
    ("complete_password_reset", "/password-reset"),
    ("delete_account", "/profile/delete"),
    ("analyze", "/analyze"),
    ("add_classroom", "/classrooms/add"),
    ("detector_settings.index", "/settings/detectors"),
):
    app.add_url_rule(rule, endpoint=endpoint, view_func=lambda: "")
for endpoint, rule in (("assignments.index", "/assignments"), ("assignments.new", "/assignments/new")):
    app.add_url_rule(rule, endpoint=endpoint, view_func=lambda: "")
app.add_url_rule(
    "/classrooms/<int:classroom_id>/students/add",
    endpoint="add_students",
    view_func=lambda classroom_id: "",
)


class FrontendTemplateTests(unittest.TestCase):
    def render(self, template, **context):
        with app.test_request_context("/"):
            return render_template(template, **context)

    def test_dashboard_renders_empty_state_and_dynamic_classrooms(self):
        empty_html = self.render("dashboard.html", classrooms=[])
        self.assertIn("Create your first classroom", empty_html)

        html = self.render(
            "dashboard.html",
            classrooms=[
                {
                    "id": 12,
                    "name": "English",
                    "school_year": "2026-2027",
                    "student_count": 24,
                }
            ],
        )
        self.assertIn("English", html)
        self.assertIn("2026-2027", html)
        self.assertIn("24", html)
        self.assertIn("/classrooms/12/students/add", html)
        self.assertNotIn("AP English Lit", html)

    def test_classroom_and_student_forms_keep_backend_field_names(self):
        classroom_html = self.render("add_classroom.html")
        self.assertIn('name="name"', classroom_html)
        self.assertIn('name="school_year"', classroom_html)
        self.assertIn('action="/classrooms/add"', classroom_html)
        self.assertIn('name="csrf_token"', classroom_html)

        students_html = self.render(
            "add_students.html",
            classroom={"id": 12, "name": "English"},
        )
        self.assertIn("Add students to English", students_html)
        self.assertIn("data-autogrow", students_html)  # single box that grows with each Enter
        self.assertIn('rows="1"', students_html)
        self.assertIn('name="names"', students_html)
        self.assertIn('action="/classrooms/12/students/add"', students_html)
        self.assertIn('name="csrf_token"', students_html)

    def test_analyze_and_auth_forms_keep_their_post_fields(self):
        analyze_html = self.render("analyze.html")
        self.assertIn('name="input_text"', analyze_html)
        self.assertIn('action="/analyze"', analyze_html)
        self.assertIn('name="csrf_token"', analyze_html)

        login_html = self.render("login.html")
        self.assertIn('name="email"', login_html)
        self.assertIn('name="password"', login_html)
        self.assertIn('action="/login"', login_html)
        self.assertIn('name="csrf_token"', login_html)

        register_html = self.render("register.html")
        for field in ("username", "email", "password", "confirmation"):
            self.assertIn(f'name="{field}"', register_html)
        self.assertIn('action="/register"', register_html)
        self.assertIn('name="csrf_token"', register_html)

    def test_error_page_renders_dynamic_message(self):
        html = self.render("apology.html", code=404, message="Page not found.")
        self.assertIn("404", html)
        self.assertIn("Page not found.", html)

    def test_profile_template_uses_account_data_and_protected_actions(self):
        html = self.render(
            "profile.html",
            teacher={"name": "Teacher Name", "email": "teacher@example.com"},
        )

        self.assertIn("Teacher Name", html)
        self.assertIn("teacher@example.com", html)
        self.assertIn('action="/profile/password-reset"', html)
        self.assertIn('action="/profile/delete"', html)
        self.assertIn('name="confirm_delete"', html)
        self.assertIn('action="/logout" method="post"', html)
        self.assertEqual(html.count('name="csrf_token"'), 3)

    def test_signed_in_navigation_has_account_and_detector_links_without_logout_form(self):
        with app.test_request_context("/"):
            session["user_id"] = 12
            html = render_template("layout.html")

        self.assertIn('href="/profile">Account</a>', html)
        self.assertIn('href="/settings/detectors">Your detectors</a>', html)
        self.assertNotIn('action="/logout"', html)

    def test_password_reset_template_posts_token_with_csrf(self):
        html = self.render(
            "password_reset.html",
            token_hash="one-time-token",
        )

        self.assertIn('action="/password-reset"', html)
        self.assertIn('name="token_hash" value="one-time-token"', html)
        self.assertIn('name="password"', html)
        self.assertIn('name="confirmation"', html)
        self.assertIn('name="csrf_token"', html)


if __name__ == "__main__":
    unittest.main()
