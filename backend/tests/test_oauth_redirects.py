from __future__ import annotations

import unittest

from src.api.oauth_redirects import frontend_redirect_url, oauth_error_redirect_url


class OAuthRedirectUrlTests(unittest.TestCase):
    def test_success_redirect_uses_configured_frontend_base_url(self) -> None:
        self.assertEqual(
            frontend_redirect_url("http://127.0.0.1:5173/dashboard/", "oauth=connected"),
            "http://127.0.0.1:5173/dashboard/?oauth=connected",
        )

    def test_error_redirect_is_encoded_and_bounded(self) -> None:
        self.assertEqual(
            oauth_error_redirect_url("http://127.0.0.1:5173", "authorization denied"),
            "http://127.0.0.1:5173/?oauth_error=authorization%20denied",
        )


if __name__ == "__main__":
    unittest.main()
