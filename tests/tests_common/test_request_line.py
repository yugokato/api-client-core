"""Unit tests for `api_client_core._common.request_line`"""

from __future__ import annotations

from typing import Any

import httpx2
import pytest
from common_libs.clients.rest_client.utils import SENSITIVE_NAMES_EXTENSION

from api_client_core._common.request_line import format_request_line


class TestFormatRequestLine:
    """Tests for `format_request_line()`"""

    @pytest.mark.parametrize(
        ("url", "extensions", "expected"),
        [
            pytest.param(
                "https://example.com/widgets?page=2",
                {},
                "GET https://example.com/widgets?page=2",
                id="nothing-secret",
            ),
            pytest.param(
                "https://user:s3cret@example.com/widgets?token=s3cret",
                {},
                "GET https://user:******@example.com/widgets?token=******",
                id="password-and-known-name",
            ),
            pytest.param(
                "https://example.com/widgets?x_custom=s3cret",
                {SENSITIVE_NAMES_EXTENSION: frozenset({"x_custom"})},
                "GET https://example.com/widgets?x_custom=******",
                id="name-declared-by-the-auth",
            ),
        ],
    )
    def test_formats_the_method_and_masked_url(self, url: str, extensions: dict[str, Any], expected: str) -> None:
        """Test that the line holds the method and the URL, with any secret in the URL masked"""
        request = httpx2.Request("get", url, extensions=extensions)
        assert format_request_line(request) == expected
