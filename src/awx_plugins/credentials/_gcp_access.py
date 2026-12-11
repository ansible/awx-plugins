"""GCP Secret Manager access shared by the credential plugins.

Kept beside the two Secret Manager plugin modules instead of inside
either of them: as one file, a plugin and its secret access would exceed
this repo's ``wemake-python-styleguide`` caps for a module (7
functions and classes, 12 imports), and the
``gettext_noop`` alias ``_`` would clash with the ``_`` loop dummy of
the retry loop below (``pyflakes`` ``F402``, ``wemake`` ``WPS122``). Hence
only credential-agnostic code lives here (the Secret Manager fetch),
while the translated schema entries stay in each plugin module and the
input ``validators`` live in ``_gcp_validators``, which keeps this
module under the same caps. A sibling rather than ``_private_api``, so
that only the Google plugins depend on it: that package is for
utilities the core developers bless for every plugin, and this
access code is deliberately specific to the Google plugins.
"""

from __future__ import annotations

import base64
import contextlib as _ctx
import functools as _functools
import http
import time
import typing as _t

import requests as _requests
from google.auth import (
    credentials as _gauth_credentials,
    exceptions as _auth_exc,
)
from google.auth.transport import requests as _gauth_requests

from . import _gcp_validators


_SECRET_URL_TEMPLATE = (
    'https://secretmanager.googleapis.com/v1/projects/{project}/'
    'secrets/{secret_name}/versions/{secret_version}:access'
)
_REQUEST_TIMEOUT_SECONDS = 5
_MAX_ATTEMPTS = 4
_RETRY_DELAY_SECONDS = 0.5

_RT = _t.TypeVar('_RT')

_REFRESH_TRANSIENT_ERRORS: tuple[type[Exception], ...] = (
    _auth_exc.TransportError,
)
_FETCH_TRANSIENT_ERRORS: tuple[type[Exception], ...] = (
    _requests.exceptions.HTTPError,
    _requests.exceptions.ConnectionError,
    _requests.exceptions.Timeout,
)
_FETCH_TRANSIENT_STATUSES = (
    http.HTTPStatus.TOO_MANY_REQUESTS,
    http.HTTPStatus.INTERNAL_SERVER_ERROR,
    http.HTTPStatus.SERVICE_UNAVAILABLE,
    http.HTTPStatus.GATEWAY_TIMEOUT,
)

_ExceptionTypes = tuple[type[Exception], ...]
_FailureHints = tuple[tuple[_ExceptionTypes, str], ...]

_REFRESH_FAILURE_PREFIX = 'Could not obtain a Google access token.'
_REFRESH_FAILURE_HINTS: _FailureHints = (
    (
        _REFRESH_TRANSIENT_ERRORS,
        (
            'Check that the controller can reach the Google '
            'authentication endpoints.'
        ),
    ),
)
_FETCH_FAILURE_PREFIX = 'Could not access the secret in Google Secret Manager.'
_FETCH_FAILURE_HINTS: _FailureHints = (
    (
        _FETCH_TRANSIENT_ERRORS,
        'Make sure the controller can reach secretmanager.googleapis.com.',
    ),
)
_FETCH_STATUS_HINTS: tuple[tuple[int, str], ...] = (
    (
        http.HTTPStatus.NOT_FOUND,
        'Make sure the project, the secret and the requested version exist.',
    ),
    (
        http.HTTPStatus.FORBIDDEN,
        (
            'Make sure the service account has the Secret Manager Secret '
            'Accessor role on the secret, and that the Secret Manager API '
            'is enabled in the project.'
        ),
    ),
    (
        http.HTTPStatus.BAD_REQUEST,
        'Make sure the requested version is enabled and not destroyed.',
    ),
)
_UNEXPECTED_RESPONSE_MESSAGE = (
    'The Google Secret Manager response is not in the expected format.'
)
_FETCH_FAILURE_FALLBACK_HINT = (
    'Make sure the secret and the requested version exist in the '
    'project, the service account has the Secret Manager Secret '
    'Accessor role, and the controller can reach '
    'secretmanager.googleapis.com.'
)


def _call_with_retries(
    call: _t.Callable[[], _RT],
    transient: tuple[type[Exception], ...],
) -> _RT:
    """Call ``call``, retrying transient failures a limited number of times.

    Up to ``_MAX_ATTEMPTS`` attempts are made, waiting a fixed
    ``_RETRY_DELAY_SECONDS`` between them. A non-transient failure
    propagates to the caller on the first attempt, and so does the
    failure of the last one.

    :param call: The zero-argument operation to invoke.
    :param transient: Exception classes whose failure triggers a retry.
    :returns: The first successful return value of ``call``.
    """
    for _ in range(_MAX_ATTEMPTS - 1):
        with _ctx.suppress(*transient):
            return call()
        time.sleep(_RETRY_DELAY_SECONDS)
    return call()


def _describe_failure(
    failure: Exception,
    *,
    prefix: str,
    hints: _FailureHints,
    fallback: str,
) -> str:
    """Build the fixed message for a failure, picked by its type.

    :param failure: The caught exception, only inspected for its type.
    :param prefix: The fixed opening sentence of the message.
    :param hints: Pairs of exception classes and the fixed hint that
        explains them, checked in order.
    :param fallback: The fixed hint used when no class matches.
    :returns: The prefix, followed by the first hint whose classes the
        failure is an instance of, or by the fallback.
    """
    hint = next(
        (
            failure_hint
            for failure_types, failure_hint in hints
            if isinstance(failure, failure_types)
        ),
        fallback,
    )
    return f'{prefix} {hint}'


def _get_secret_response(
    secret_url: str,
    access_token: str | None,
) -> _requests.Response:
    """Send the secret read request and return its response.

    Redirects are not followed, so the token never leaves the constant
    Secret Manager host.

    :param secret_url: The ``:access`` URL of the secret version.
    :param access_token: The OAuth access token of the refreshed
        credentials, which ``google-auth`` types as optional.
    :returns: The response, unless its status is transient.
    :raises requests.exceptions.HTTPError: If the status is transient,
        so that the caller may retry.
    """
    response = _requests.get(
        secret_url,
        headers={'Authorization': f'Bearer {access_token}'},
        timeout=_REQUEST_TIMEOUT_SECONDS,
        allow_redirects=False,
    )
    if response.status_code in _FETCH_TRANSIENT_STATUSES:
        response.raise_for_status()
    return response


def _check_status(response: _requests.Response) -> None:
    """Reject an error status with its fixed sanitized message.

    :param response: The response of the secret read request.
    :raises RuntimeError: If the status is an error. The message is
        fixed, and never echoes the response.
    """
    if response.ok:
        return
    hint = dict(_FETCH_STATUS_HINTS).get(
        response.status_code,
        _FETCH_FAILURE_FALLBACK_HINT,
    )
    raise RuntimeError(f'{_FETCH_FAILURE_PREFIX} {hint}')


def _parse_payload(response: _requests.Response) -> bytes:
    """Extract the secret bytes from a successful response.

    A missing ``data`` entry stands for an empty secret, because the
    API leaves out empty values.

    :param response: The successful response of the secret read request.
    :returns: The decoded payload bytes.
    :raises RuntimeError: If the response is not in the documented
        form. The message is fixed, and never echoes the response.
    """
    try:
        payload = response.json()['payload']
    except (KeyError, TypeError, ValueError):
        raise RuntimeError(_UNEXPECTED_RESPONSE_MESSAGE) from None
    try:
        return base64.b64decode(payload.get('data', ''), validate=True)
    except (AttributeError, TypeError, ValueError):
        raise RuntimeError(_UNEXPECTED_RESPONSE_MESSAGE) from None


def access_secret(
    *,
    credentials: _gauth_credentials.Credentials,
    project: str,
    secret_name: str,
    secret_version: str,
    refresh_failure_hint: str,
) -> str:
    """Fetch one secret version over the Secret Manager REST API.

    Refreshes the passed credentials explicitly with a per-request
    timeout, then reads the secret version with a plain request that
    carries the refreshed access token, retrying only the transient
    failures of each stage, and decodes the payload as UTF-8 text.

    :param credentials: Ready-made ``google-auth`` credentials to refresh
        and then use for the Secret Manager call.
    :param project: The validated project ID or number.
    :param secret_name: The validated secret ID.
    :param secret_version: The validated version number, ``latest`` or
        a version alias.
    :param refresh_failure_hint: A short fixed hint, appended to the
        message used when the credentials refresh fails.
    :returns: The payload of the accessed secret version, decoded as
        UTF-8 text.
    :raises RuntimeError: When a stage fails or the payload is not
        valid UTF-8, always with a fixed sanitized message picked by
        the failure type.
    """
    request = _functools.partial(
        _gauth_requests.Request(),
        timeout=_REQUEST_TIMEOUT_SECONDS,
    )
    # NOTE: `credentials.refresh()` is unannotated upstream in google-auth
    # NOTE: 2.63.4; drop the ignore once it is annotated there.
    # NOTE: `TypeError` in the tuple below covers a 200 response with a
    # NOTE: non-JSON body from the OAuth token endpoint: google-auth
    # NOTE: 2.63.4 `jwt_grant` catches only `KeyError` there; drop it
    # NOTE: once google-auth maps that case itself.
    try:
        _call_with_retries(
            lambda: credentials.refresh(request),  # type: ignore[no-untyped-call]
            _REFRESH_TRANSIENT_ERRORS,
        )
    except (_auth_exc.GoogleAuthError, ValueError, TypeError) as refresh_exc:
        raise RuntimeError(
            _describe_failure(
                refresh_exc,
                prefix=_REFRESH_FAILURE_PREFIX,
                hints=_REFRESH_FAILURE_HINTS,
                fallback=refresh_failure_hint,
            ),
        ) from None

    secret_url = _SECRET_URL_TEMPLATE.format(
        project=project,
        secret_name=secret_name,
        secret_version=secret_version,
    )
    try:
        response = _call_with_retries(
            lambda: _get_secret_response(secret_url, credentials.token),
            _FETCH_TRANSIENT_ERRORS,
        )
    except _requests.exceptions.RequestException as fetch_exc:
        raise RuntimeError(
            _describe_failure(
                fetch_exc,
                prefix=_FETCH_FAILURE_PREFIX,
                hints=_FETCH_FAILURE_HINTS,
                fallback=_FETCH_FAILURE_FALLBACK_HINT,
            ),
        ) from None
    _check_status(response)
    try:
        return _parse_payload(response).decode('utf-8')
    except UnicodeDecodeError:
        raise RuntimeError(
            'The secret payload is not valid UTF-8 text. Only text '
            'payloads are supported; keep binary data outside this '
            'credential type.',
        ) from None


def fetch_secret(
    *,
    credentials: _gauth_credentials.Credentials,
    inputs: dict[str, str],
    refresh_failure_hint: str,
) -> str:
    """Validate the secret inputs and fetch the secret they select.

    :param credentials: Ready-made ``google-auth`` credentials, passed
        on to :func:`access_secret`.
    :param inputs: The stored input and metadata values the controller
        passed to the plugin backend.
    :param refresh_failure_hint: A short fixed hint, passed on to
        :func:`access_secret`.
    :returns: The payload of the accessed secret version, decoded as
        UTF-8 text.
    """
    return access_secret(
        credentials=credentials,
        project=_gcp_validators.validate_secret_project(
            inputs.get('secret_project'),
        ),
        secret_name=_gcp_validators.validate_secret_name(
            inputs.get('secret_name'),
        ),
        secret_version=_gcp_validators.validate_secret_version(
            inputs.get('secret_version') or 'latest',
        ),
        refresh_failure_hint=refresh_failure_hint,
    )
