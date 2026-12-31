"""The `<METHOD> <url>` line that names a failed request in an error message, with any secret in the URL masked.

Imports the REST client library, so it must stay off the shell-completion path.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from common_libs.clients.rest_client.utils import get_sensitive_names, mask_sensitive_url

if TYPE_CHECKING:
    from httpx2 import Request


def format_request_line(request: Request) -> str:
    """Return `<METHOD> <url>` for a request, with any secret in the URL masked.

    :param request: The request to describe
    """
    url = mask_sensitive_url(str(request.url), extra_names=get_sensitive_names(request))
    return f"{request.method.upper()} {url}"
