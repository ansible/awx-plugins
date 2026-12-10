"""GCP Secret Manager plumbing shared by the credential plugins.

Kept beside the two Secret Manager plugin modules instead of inside
either of them: as one file, a plugin and its plumbing would exceed
this repo's ``wemake-python-styleguide`` caps for a module (7
functions and classes, 12 imports), and the
``gettext_noop`` alias ``_`` would clash with the ``_`` loop dummy of
the retry loop below (``pyflakes`` ``F402``, ``wemake`` ``WPS122``). Hence
only credential-agnostic code lives here (the input ``validators``
and the Secret Manager fetch), while the translated schema entries
stay in each plugin module. A sibling rather than ``_private_api``, so
that only the Google plugins depend on it: that package is for
utilities the core developers bless for every plugin, and this
plumbing is deliberately specific to the Google plugins.
"""

from __future__ import annotations

import contextlib as _ctx
import functools as _functools
import re
import typing as _t

from google.api_core import exceptions as _api_exc
from google.auth import (
    credentials as _gauth_credentials,
    exceptions as _auth_exc,
)
from google.auth.transport import requests as _gauth_requests
from google.cloud import secretmanager as _secretmanager
from requests import exceptions as _req_exc


_SECRET_PROJECT_PATTERN = re.compile(
    r'[a-z][-a-z0-9]{4,28}[a-z0-9]|[0-9]+',
)
_SECRET_NAME_PATTERN = re.compile(
    r'[A-Za-z0-9_-]{1,255}',
)
_SECRET_VERSION_PATTERN = re.compile(
    r'latest|[0-9]+|(?!NEW$)[A-Za-z][A-Za-z0-9_-]{0,62}',
)
_REQUEST_TIMEOUT_SECONDS = 5
_MAX_ATTEMPTS = 4

_RT = _t.TypeVar('_RT')

_REFRESH_TRANSIENT_ERRORS: tuple[type[Exception], ...] = (
    _auth_exc.TransportError,
)
_FETCH_TRANSIENT_ERRORS: tuple[type[Exception], ...] = (
    _api_exc.ServiceUnavailable,
    _api_exc.TooManyRequests,
    _api_exc.InternalServerError,
    _api_exc.GatewayTimeout,
    _req_exc.ConnectionError,
    _req_exc.Timeout,
)


def validate_secret_project(project: str | None) -> str:
    """Validate the project holding the secrets.

    :param project: The ``secret_project`` input value: a GCP project ID
        or a project number.
    :returns: The validated project, unchanged.
    :raises RuntimeError: If the value is not a project ID or number.
        The message is fixed and never echoes the value.
    """
    if not project or not _SECRET_PROJECT_PATTERN.fullmatch(project):
        raise RuntimeError(
            'Invalid "secret_project" value: expected a project ID (6 '
            'to 30 characters of lowercase letters, digits and hyphens, '
            'starting with a letter and not ending with a hyphen) or a '
            'project number (digits only).',
        )
    return project


def validate_secret_name(secret_name: str | None) -> str:
    """Validate the Secret Manager secret ID.

    :param secret_name: The ``secret_name`` metadata value.
    :returns: The validated secret ID, unchanged.
    :raises RuntimeError: If the value is not a valid secret ID.
        The message is fixed and never echoes the value.
    """
    if not secret_name or not _SECRET_NAME_PATTERN.fullmatch(secret_name):
        raise RuntimeError(
            'Invalid "secret_name" value: expected the secret ID (1 to '
            '255 characters of letters, digits, underscores and '
            'hyphens).',
        )
    return secret_name


def validate_secret_version(secret_version: str | None) -> str:
    """Validate the Secret Manager version selector.

    :param secret_version: The ``secret_version`` metadata value.
    :returns: The validated version, unchanged.
    :raises RuntimeError: If the value is not ``latest``, a version
        number or a version alias. The message is fixed and never
        echoes the value.
    """
    if not secret_version or not _SECRET_VERSION_PATTERN.fullmatch(
        secret_version,
    ):
        raise RuntimeError(
            'Invalid "secret_version" value: expected "latest", a '
            'version number, or a version alias (up to 63 characters '
            'of letters, digits, underscores and hyphens, starting '
            'with a letter and not equal to "NEW").',
        )
    return secret_version


def _call_with_retries(
    call: _t.Callable[[], _RT],
    transient: tuple[type[Exception], ...],
) -> _RT:
    """Call ``call``, retrying transient failures a limited number of times.

    Up to ``_MAX_ATTEMPTS`` attempts are made, without waiting between
    them. A non-transient failure propagates to the caller on the first
    attempt, and so does the failure of the last one.

    :param call: The zero-argument operation to invoke.
    :param transient: Exception classes whose failure triggers a retry.
    :returns: The first successful return value of ``call``.
    """
    for _ in range(_MAX_ATTEMPTS - 1):
        with _ctx.suppress(*transient):
            return call()
    return call()


def access_secret(
    *,
    credentials: _gauth_credentials.Credentials,
    project: str,
    secret_name: str,
    secret_version: str,
    refresh_failure_hint: str,
) -> str:
    """Fetch one secret version over the REST transport.

    Refreshes the passed credentials explicitly with a per-request
    timeout, then reads the secret version with the client library's
    own retry disabled, retrying only the transient failures of each
    stage, and decodes the payload as UTF-8 text.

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
        valid UTF-8, always with a fixed sanitized message.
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
    except (_auth_exc.GoogleAuthError, ValueError, TypeError):
        raise RuntimeError(
            f'Could not obtain a Google access token. {refresh_failure_hint}',
        ) from None

    client = _secretmanager.SecretManagerServiceClient(
        credentials=credentials,
        transport='rest',
    )
    secret_resource_name = client.secret_version_path(
        project,
        secret_name,
        secret_version,
    )
    try:
        response = _call_with_retries(
            lambda: client.access_secret_version(
                name=secret_resource_name,
                retry=None,
                timeout=_REQUEST_TIMEOUT_SECONDS,
            ),
            _FETCH_TRANSIENT_ERRORS,
        )
    except (
        _api_exc.GoogleAPIError,
        _auth_exc.GoogleAuthError,
        _req_exc.RequestException,
    ):
        raise RuntimeError(
            'Could not access the secret in Google Secret Manager. Make '
            'sure the secret and the requested version exist in the '
            'project, the service account has the Secret Manager '
            'Secret Accessor role, and the controller can reach '
            'secretmanager.googleapis.com.',
        ) from None
    try:
        return response.payload.data.decode('utf-8')
    except UnicodeDecodeError:
        raise RuntimeError(
            'The secret payload is not valid UTF-8 text. Only text '
            'payloads are supported; keep binary data outside this '
            'credential type.',
        ) from None
