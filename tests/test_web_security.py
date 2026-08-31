from __future__ import annotations

import unittest
from unittest.mock import patch

from friday.tools import web_search


class FakeResponse:
    def __init__(
        self,
        *,
        status_code: int = 200,
        headers: dict[str, str] | None = None,
        text: str = "A sufficiently long public response body for testing.",
    ) -> None:
        self.status_code = status_code
        self.headers = headers or {"Content-Type": "text/plain"}
        self.text = text

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 400

    @property
    def is_redirect(self) -> bool:
        return 300 <= self.status_code < 400

    @property
    def is_permanent_redirect(self) -> bool:
        return self.status_code in {301, 308}


class FetchUrlSecurityTests(unittest.TestCase):
    def test_private_address_is_rejected_before_request(self) -> None:
        with patch(
            "friday.tools.web_search.socket.getaddrinfo",
            return_value=[(0, 0, 0, "", ("127.0.0.1", 80))],
        ), patch("friday.tools.web_search.requests.get") as get:
            result = web_search.fetch_url("http://internal.example/admin")

        self.assertIn("non-public address", result)
        get.assert_not_called()

    def test_redirect_to_private_address_is_rejected(self) -> None:
        def resolve(hostname: str, *_args: object, **_kwargs: object):
            address = "93.184.216.34" if hostname == "public.example" else "10.0.0.2"
            return [(0, 0, 0, "", (address, 443))]

        with patch(
            "friday.tools.web_search.socket.getaddrinfo",
            side_effect=resolve,
        ), patch(
            "friday.tools.web_search.requests.get",
            return_value=FakeResponse(
                status_code=302,
                headers={"Location": "https://private.example/secret"},
            ),
        ):
            result = web_search.fetch_url("https://public.example/start")

        self.assertIn("redirect target is not allowed", result)

    def test_embedded_url_credentials_are_rejected(self) -> None:
        result = web_search.fetch_url("https://user:password@example.com/")
        self.assertIn("embedded URL credentials", result)


if __name__ == "__main__":
    unittest.main()
