"""HTTP response processing."""

from __future__ import annotations

import http as _http

import requests as _req


def assert_immediate_success(http_resp: _req.Response, /) -> None:
    """Error out on HTTP errors and redirects."""
    http_resp.raise_for_status()
    if http_resp.status_code >= _http.HTTPStatus.MULTIPLE_CHOICES:  # HTTP 300
        http_err = _req.exceptions.HTTPError(response=http_resp)
        raise http_err
