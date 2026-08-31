from __future__ import annotations

import unittest

from friday.core.privacy import redact, redact_text, sensitivity


class PrivacyTests(unittest.TestCase):
    def test_recursive_secret_redaction(self) -> None:
        value = redact(
            {
                "authorization": "Bearer abc",
                "nested": [{"api_key": "sk-secretvalue123456"}, "hello"],
            }
        )
        self.assertEqual(value["authorization"], "[redacted]")
        self.assertEqual(value["nested"][0]["api_key"], "[redacted]")

    def test_embedded_values_and_url_query_are_redacted(self) -> None:
        text = redact_text(
            "Bearer abc.def email me at person@example.com "
            "https://example.com/path?token=secret"
        )
        self.assertNotIn("abc.def", text)
        self.assertNotIn("person@example.com", text)
        self.assertNotIn("token=secret", text)
        self.assertIn("https://example.com/path", text)

    def test_sensitivity(self) -> None:
        self.assertEqual(sensitivity("token=abc"), "secret")
        self.assertEqual(sensitivity("person@example.com"), "personal")
        self.assertEqual(sensitivity("prefers Spotify"), "normal")


if __name__ == "__main__":
    unittest.main()
