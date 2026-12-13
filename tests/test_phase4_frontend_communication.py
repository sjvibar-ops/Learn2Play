import json
from pathlib import Path
import shutil
import subprocess
import re
import unittest
from unittest.mock import patch

from Backend import create_app
from Backend.extensions import db
from Backend.database.models import User


class Phase4FrontendCommunicationTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app(dict(
            TESTING=True,
            WTF_CSRF_ENABLED=True,
            SQLALCHEMY_DATABASE_URI="sqlite://",
            SECRET_KEY="test-secret-key-at-least-32-characters-long",
        ))
        self.context = self.app.app_context()
        self.context.push()
        db.create_all()
        self.client = self.app.test_client()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.context.pop()

    def test_vercel_config_exports_staging_proxy_rules(self):
        """Load the repository config locally without calling either provider."""
        node = shutil.which("node")
        if not node:
            self.skipTest("Node is required to import vercel.mjs")
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run(
            [node, "--input-type=module", "-e",
             "import {config} from './vercel.mjs'; console.log(JSON.stringify(config));"],
            cwd=root, capture_output=True, text=True, check=True, timeout=15,
        )
        data = json.loads(result.stdout)

        self.assertEqual(data.get("version"), 2)
        rewrites = data.get("rewrites", [])
        self.assertTrue(len(rewrites) >= 1)
        # Verify catch-all rewrite rule forwards to Render
        catch_all = next((r for r in rewrites if r.get("source") == "/:path*"), None)
        self.assertIsNotNone(catch_all, "vercel.mjs must export a /:path* rewrite rule")
        self.assertTrue(
            catch_all["destination"].endswith("/:path*"),
            "Destination must forward :path* query and subpaths",
        )
        self.assertEqual(catch_all["destination"], "https://learn2play-staging.onrender.com/:path*")

    def test_help_uses_existing_booking_actions_without_fake_contact_intake(self):
        user = User(display_name="Help learner", email="help@example.test", password_hash="fixture")
        db.session.add(user)
        db.session.commit()
        for signed_in in (False, True):
            if signed_in:
                from flask import g
                g.pop("_login_user", None)
                with self.client.session_transaction() as session:
                    session["_user_id"] = str(user.id)
                    session["_fresh"] = True
            response = self.client.get("/help")
            self.assertEqual(response.status_code, 200)
            html = response.get_data(as_text=True)
            self.assertIn("Online support contact is currently unavailable.", html)
            self.assertIn('href="/sessions"' if signed_in else 'href="/auth"', html)
            self.assertIn('id="faqAccordion"', html)
            self.assertNotIn("helpContactForm", html)
            self.assertNotIn("handleSupportSubmit", html)
            self.assertNotIn("Your message has been sent", html)

    def test_settings_archive_download_and_unavailable_controls(self):
        account = User(display_name="Archive learner", email="archive@example.test", password_hash="synthetic private hash")
        other = User(display_name="Other learner", email="other@example.test", password_hash="other synthetic hash")
        db.session.add_all([account, other])
        db.session.commit()
        self.assertIn(self.client.get("/api/account/export").status_code, (302, 401))
        from flask import g
        g.pop("_login_user", None)
        with self.client.session_transaction() as session:
            session["_user_id"] = str(account.id)
            session["_fresh"] = True
        page = self.client.get("/settings")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn('href="/api/account/export">Download account archive', html)
        self.assertIn("Two-factor authentication is currently unavailable.", html)
        self.assertIn("Account closure requests are currently unavailable.", html)
        self.assertIn("Email, SMS, and push delivery are currently unavailable.", html)
        self.assertNotIn('data-preference="twoFactor"', html)
        self.assertNotIn('id="deactivateBtn"', html)
        self.assertNotIn('id="deleteAccountBtn"', html)
        self.assertNotIn("available 24/7", html)

        response = self.client.get(f"/api/account/export?user_id={other.id}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "application/json")
        self.assertTrue(response.headers["Content-Disposition"].startswith("attachment;"))
        self.assertTrue(response.cache_control.private and response.cache_control.no_store)
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(set(response.json), {"account", "applications", "uploaded_credentials", "exported_at"})
        self.assertEqual(response.json["account"]["id"], account.id)
        self.assertNotIn(other.email.encode(), response.data)
        self.assertNotIn(b"synthetic private hash", response.data)

    def test_templates_contain_csrf_meta_tag(self):
        """Verify rendered templates include <meta name='csrf-token'>."""
        # Test unauthenticated public pages
        for path in ["/", "/auth", "/register", "/help"]:
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, f"Page {path} should load with 200")
            html = response.get_data(as_text=True)
            match = re.search(r'<meta\s+name=["\']csrf-token["\']\s+content=["\']([^"\']+)["\']', html)
            self.assertIsNotNone(match, f"Page {path} must contain a csrf-token meta tag")
            token = match.group(1)
            self.assertTrue(len(token) > 20, f"Page {path} CSRF token must be non-empty")

    def test_admin_verification_template_contains_csrf_meta_tag(self):
        """Verify admin verification template contains csrf-token meta tag."""
        admin_user = User(
            display_name="Admin Test",
            email="admin@example.test",
            is_admin=True,
            password_hash="test",
            roles_json='["student"]',
        )
        db.session.add(admin_user)
        db.session.commit()

        with self.client.session_transaction() as sess:
            sess["_user_id"] = str(admin_user.id)
            sess["_fresh"] = True

        response = self.client.get("/admin/verification")
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        match = re.search(r'<meta\s+name=["\']csrf-token["\']\s+content=["\']([^"\']+)["\']', html)
        self.assertIsNotNone(match, "admin/verification.html must contain a csrf-token meta tag")
        self.assertTrue(len(match.group(1)) > 20)

    def test_api_csrf_token_endpoint_preserved(self):
        """Verify GET /api/csrf-token endpoint returns a valid CSRF token."""
        response = self.client.get("/api/csrf-token")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertIsNotNone(data)
        self.assertIn("csrf_token", data)
        self.assertTrue(len(data["csrf_token"]) > 20)

    def test_post_without_csrf_token_is_rejected(self):
        """Verify CSRF validation is active: POST without CSRF token returns 400."""
        response = self.client.post(
            "/api/auth/login",
            json={"email": "nobody@example.test", "password": "wrong"},
        )
        self.assertEqual(response.status_code, 400)

    def test_expired_page_token_requires_manual_recovery(self):
        page = self.client.get("/register").get_data(as_text=True)
        token = re.search(r'<meta name="csrf-token" content="([^"]+)">', page).group(1)
        def register():
            self.fail("An expired CSRF token reached the registration handler.")

        with patch.dict(self.app.view_functions, {"main.register": register}), patch(
            "itsdangerous.TimestampSigner.get_timestamp", return_value=2**40
        ):
            response = self.client.post("/api/auth/register", headers={"X-CSRFToken": token})
        self.assertEqual(response.status_code, 400)
        self.assertIn("Reload the page", response.json["message"])

    def test_html_csrf_error_offers_recovery(self):
        self.app.add_url_rule("/protected-form", view_func=lambda: "submitted", methods=["POST"])
        response = self.client.post("/protected-form")
        self.assertEqual(response.status_code, 400)
        self.assertIn(b"Reload the page", response.data)

    def test_post_with_csrf_token_from_page_is_accepted(self):
        """Verify CSRF token extracted from meta tag allows POST request to proceed."""
        # 1. Fetch the login page to establish session and get the token from the meta tag
        page_res = self.client.get("/auth")
        self.assertEqual(page_res.status_code, 200)
        html = page_res.get_data(as_text=True)
        match = re.search(r'<meta\s+name=["\']csrf-token["\']\s+content=["\']([^"\']+)["\']', html)
        self.assertIsNotNone(match)
        token = match.group(1)

        # 2. Submit POST with X-CSRFToken header using the extracted token
        post_res = self.client.post(
            "/api/auth/login",
            json={"email": "nobody@example.test", "password": "wrong"},
            headers={"X-CSRFToken": token},
        )
        # Should not fail CSRF (400), but fail with credential error (401 or 400 with invalid email)
        self.assertNotEqual(post_res.status_code, 400)
        data = post_res.get_json()
        self.assertFalse(data.get("ok", True))
        self.assertEqual(post_res.status_code, 401)


if __name__ == "__main__":
    unittest.main()
