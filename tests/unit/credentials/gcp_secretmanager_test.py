"""Tests for the GCP Secret Manager service-account-key lookup plugin."""

from __future__ import annotations

import base64
import json
import time
import typing as _t
from urllib.parse import parse_qs

import pytest

import responses as _responses
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
)

from awx_plugins.credentials import gcp_secretmanager


_TOKEN_URL = 'https://oauth2.googleapis.com/token'
_ACCESS_URL_TEMPLATE = (
    'https://secretmanager.googleapis.com/v1/projects/{secret_project}/'
    'secrets/{secret_name}/versions/{secret_version}:access'
)
_CLIENT_EMAIL = 'automation@my-project-id.iam.gserviceaccount.com'
_SERVICE_ACCOUNT_KEY_ID = 'fake-key-id-1a2b3c4d5e6f7a8b'
_EVIL_KEY_TOKEN_URI = 'https://evil.example.com/token'
_SECRET_PROJECT = 'my-secrets-project'
_SECRET_NAME = 'my-password'
_SECRET_VALUE = 'the-secret-value!!'
_FAKE_ACCESS_TOKEN = 'the-exchanged-access-token'
_GRANT_TYPE = 'urn:ietf:params:oauth:grant-type:jwt-bearer'
_CLOUD_PLATFORM_SCOPE = 'https://www.googleapis.com/auth/cloud-platform'
_EXPECTED_TOKEN_FAILURE_MESSAGE = (
    'Could not obtain a Google access token. '
    'Check that the service account key is valid and neither deleted '
    'nor disabled, that the controller clock is correct, and that the '
    'controller can reach oauth2.googleapis.com.'
)
_EXPECTED_TOKEN_UNREACHABLE_MESSAGE = (
    'Could not obtain a Google access token. '
    'Check that the controller can reach the Google authentication '
    'endpoints.'
)
_ACCESS_FAILURE_PREFIX = (
    'Could not access the secret in Google Secret Manager. '
)
_EXPECTED_ACCESS_NOT_FOUND_MESSAGE = (
    f'{_ACCESS_FAILURE_PREFIX}'
    'Make sure the project, the secret and the requested version exist.'
)
_EXPECTED_ACCESS_FORBIDDEN_MESSAGE = (
    f'{_ACCESS_FAILURE_PREFIX}'
    'Make sure the service account has the Secret Manager Secret '
    'Accessor role on the secret, and that the Secret Manager API is '
    'enabled in the project.'
)
_EXPECTED_ACCESS_BAD_REQUEST_MESSAGE = (
    f'{_ACCESS_FAILURE_PREFIX}'
    'Make sure the requested version is enabled and not destroyed.'
)
_EXPECTED_ACCESS_UNREACHABLE_MESSAGE = (
    f'{_ACCESS_FAILURE_PREFIX}'
    'Make sure the controller can reach secretmanager.googleapis.com.'
)
_EXPECTED_ACCESS_FALLBACK_MESSAGE = (
    f'{_ACCESS_FAILURE_PREFIX}'
    'Make sure the secret and the requested version exist in the '
    'project, the service account has the Secret Manager Secret '
    'Accessor role, and the controller can reach '
    'secretmanager.googleapis.com.'
)
_EXPECTED_UNEXPECTED_RESPONSE_MESSAGE = (
    'The Google Secret Manager response is not in the expected format.'
)
_EVIL_REDIRECT_URL = 'https://evil.example.com/steal'
# The shared access module waits a fixed half second between two attempts.
_EXPECTED_RETRY_DELAY_SECONDS = 0.5
# Google's docs cap the JWT-bearer assertion lifetime at one hour.
_ASSERTION_MAX_LIFETIME_SECONDS = 3600
# The shared access module retries three times, four attempts per stage.
_EXPECTED_RETRY_ATTEMPTS = 4
# google-auth's own ExponentialBackoff retries a retryable token
# endpoint error three times in total before giving up.
_UPSTREAM_RETRY_ATTEMPTS = 3
# base64 encodes three bytes into four characters.
_BASE64_BLOCK_SIZE = 4
_LATEST_VERSION = 'latest'
_PROJECT_ID_MAX_LENGTH = 30
_SECRET_NAME_MAX_LENGTH = 255
_SECRET_ALIAS_MAX_LENGTH = 63
_HTTP_FOUND = 302
_HTTP_BAD_REQUEST = 400
_HTTP_UNAUTHORIZED = 401
_HTTP_FORBIDDEN = 403
_HTTP_NOT_FOUND = 404
_HTTP_BAD_GATEWAY = 502
_HTTP_SERVICE_UNAVAILABLE = 503
_RSA_PUBLIC_EXPONENT = 65537
_RSA_KEY_SIZE = 1024  # the lowest value chosen for performance in tests
_OVERLONG_PROJECT_ID = 'a' * (_PROJECT_ID_MAX_LENGTH + 1)
_OVERLONG_SECRET_NAME = 'p' * (_SECRET_NAME_MAX_LENGTH + 1)
_OVERLONG_SECRET_ALIAS = 'p' * (_SECRET_ALIAS_MAX_LENGTH + 1)
_NON_UTF8_PAYLOAD = b'\xff\xfd\xfe'
_ALL_ECHOES: tuple[str, ...] = (
    _CLIENT_EMAIL,
    _SERVICE_ACCOUNT_KEY_ID,
    _FAKE_ACCESS_TOKEN,
    _SECRET_VALUE,
)

_PRIVATE_KEY = rsa.generate_private_key(
    public_exponent=_RSA_PUBLIC_EXPONENT,
    key_size=_RSA_KEY_SIZE,
)
_PRIVATE_KEY_PEM: str = _PRIVATE_KEY.private_bytes(
    encoding=Encoding.PEM,
    format=PrivateFormat.PKCS8,
    encryption_algorithm=NoEncryption(),
).decode('utf-8')


def _make_service_account_json(**overrides: object) -> str:
    """Build a service account key JSON, dropping overridden fields."""
    key_info: dict[str, object] = {
        'type': 'service_account',
        'project_id': 'my-project-id',
        'private_key_id': _SERVICE_ACCOUNT_KEY_ID,
        'private_key': _PRIVATE_KEY_PEM,
        'client_email': _CLIENT_EMAIL,
        'token_uri': _TOKEN_URL,
    }
    merged: dict[str, object] = {**key_info, **overrides}
    return json.dumps(
        {
            field: field_value
            for field, field_value in merged.items()
            if field_value is not None
        },
    )


def _make_backend_kwargs(**extra_kwargs: str) -> dict[str, str]:
    """Build valid backend kwargs, apply the given overrides last."""
    default_kwargs: dict[str, str] = {
        'service_account_json': _make_service_account_json(),
        'secret_project': _SECRET_PROJECT,
        'secret_name': _SECRET_NAME,
    }
    return {**default_kwargs, **extra_kwargs}


def _run_backend(**extra_kwargs: str) -> str:
    """Call the plugin backend with valid kwargs plus the overrides."""
    return gcp_secretmanager.gcp_secretmanager_backend(
        **_make_backend_kwargs(**extra_kwargs),
    )


def _run_happy_chain(responses_mock: _responses.RequestsMock) -> str:
    """Install the successful endpoints and run the backend once."""
    _install_happy_path(responses_mock)
    return _run_backend()


def _register_token_success(responses_mock: _responses.RequestsMock) -> None:
    """Register the successful token-endpoint response."""
    responses_mock.add(
        _responses.POST,
        _TOKEN_URL,
        json={
            'access_token': _FAKE_ACCESS_TOKEN,
            'expires_in': 3599,
            'token_type': 'Bearer',
        },
    )


def _register_secret_access_success(
    responses_mock: _responses.RequestsMock,
    *,
    secret_project: str = _SECRET_PROJECT,
    secret_version: str = _LATEST_VERSION,
) -> None:
    """Register the successful secret-access response."""
    responses_mock.add(
        _responses.GET,
        _ACCESS_URL_TEMPLATE.format(
            secret_project=secret_project,
            secret_name=_SECRET_NAME,
            secret_version=secret_version,
        ),
        json={
            'name': (
                f'projects/{secret_project}/secrets/{_SECRET_NAME}/'
                f'versions/{secret_version}'
            ),
            'payload': {
                'data': base64.b64encode(_SECRET_VALUE.encode()).decode(),
            },
        },
    )


def _install_happy_path(
    responses_mock: _responses.RequestsMock,
    *,
    secret_project: str = _SECRET_PROJECT,
    secret_version: str = _LATEST_VERSION,
) -> None:
    """Register both successful endpoints of the plugin chain."""
    _register_token_success(responses_mock)
    _register_secret_access_success(
        responses_mock,
        secret_project=secret_project,
        secret_version=secret_version,
    )


def _add_token_error(
    responses_mock: _responses.RequestsMock,
    *,
    status: int,
) -> None:
    """Register an OAuth-style token error echoing the test secrets."""
    responses_mock.add(
        _responses.POST,
        _TOKEN_URL,
        status=status,
        json={
            'error': 'invalid_grant',
            'error_description': ' '.join(('echo', *_ALL_ECHOES)),
        },
    )


def _add_access_error(
    responses_mock: _responses.RequestsMock,
    *,
    status: int,
) -> None:
    """Register a GCP-style access error echoing the test secrets."""
    _register_token_success(responses_mock)
    responses_mock.add(
        _responses.GET,
        _ACCESS_URL_TEMPLATE.format(
            secret_project=_SECRET_PROJECT,
            secret_name=_SECRET_NAME,
            secret_version=_LATEST_VERSION,
        ),
        status=status,
        json={
            'error': {
                'code': status,
                'message': ' '.join(('echo', *_ALL_ECHOES)),
                'status': 'ERROR',
            },
        },
    )


def _count_calls(
    responses_mock: _responses.RequestsMock,
    url_fragment: str,
) -> int:
    """Count the recorded calls whose URL contains the given fragment."""
    return len(
        [
            call
            for call in responses_mock.calls
            if url_fragment in (call.request.url or '')
        ],
    )


def _assert_sanitized(
    exc_info: pytest.ExceptionInfo[RuntimeError],
    *,
    forbidden: tuple[str, ...],
) -> None:
    """Verify the error message is fixed, single-arg and keeps no cause."""
    message = str(exc_info.value)
    assert exc_info.value.__cause__ is None
    assert len(exc_info.value.args) == 1
    for forbidden_fragment in forbidden:
        assert forbidden_fragment not in message


def _b64url_json(segment: str) -> dict[str, object]:
    """Decode one base64url-encoded JWT segment as a JSON mapping."""
    padding = '=' * (-len(segment) % _BASE64_BLOCK_SIZE)
    decoded: dict[str, object] = json.loads(
        base64.urlsafe_b64decode(segment + padding),
    )
    return decoded


def _fetch_signed_assertion(responses_mock: _responses.RequestsMock) -> str:
    """Return the JWT-bearer assertion of the first token request."""
    request_body = responses_mock.calls[0].request.body
    decoded_body = (
        request_body.decode('utf-8')
        if isinstance(request_body, bytes)
        else request_body or ''
    )
    return parse_qs(decoded_body)['assertion'][0]


def _decode_assertion(
    assertion: str,
) -> tuple[dict[str, object], dict[str, object]]:
    """Decode the assertion header and claims without verifying them."""
    encoded_header, encoded_claims, _signature = assertion.split('.')
    return _b64url_json(encoded_header), _b64url_json(encoded_claims)


@pytest.mark.parametrize(
    ('field_type', 'expected_ids'),
    (
        pytest.param(
            'fields',
            ['service_account_json', 'secret_project'],
            id='fields',
        ),
        pytest.param(
            'metadata',
            ['secret_name', 'secret_version'],
            id='metadata',
        ),
    ),
)
def test_plugin_input_ids(
    field_type: _t.Literal['fields', 'metadata'],
    expected_ids: list[str],
) -> None:
    """Verify the plugin declares exactly the static-key inputs."""
    inputs = gcp_secretmanager.gcp_secretmanager_inputs
    declared_ids = [entry['id'] for entry in inputs[field_type]]
    assert declared_ids == expected_ids


def test_required_inputs_exact() -> None:
    """Verify only the identifying inputs are required."""
    inputs = gcp_secretmanager.gcp_secretmanager_inputs
    assert inputs['required'] == [
        'service_account_json',
        'secret_project',
        'secret_name',
    ]


def test_service_account_json_field_flags() -> None:
    """Verify the key field is a multiline secret."""
    key_field = gcp_secretmanager.service_account_json_field
    assert key_field['secret'] is True
    assert key_field['multiline'] is True


@pytest.mark.parametrize(
    'oidc_input_id',
    ('url', 'service_account_email', 'workload_identity_token'),
)
def test_backend_has_no_oidc_inputs(oidc_input_id: str) -> None:
    """Verify no OIDC-era input ids leak into the static schema."""
    inputs = gcp_secretmanager.gcp_secretmanager_inputs
    field_ids = [field['id'] for field in inputs['fields']]
    metadata_ids = [entry['id'] for entry in inputs['metadata']]
    assert oidc_input_id not in field_ids
    assert oidc_input_id not in metadata_ids
    assert oidc_input_id not in inputs['required']


@pytest.mark.parametrize(
    'field_id',
    ('service_account_json', 'secret_project'),
)
def test_identifying_inputs_have_no_default(field_id: str) -> None:
    """Verify the identifying fields carry no default value."""
    fields = gcp_secretmanager.gcp_secretmanager_inputs['fields']
    matching = [field for field in fields if field['id'] == field_id]
    assert len(matching) == 1
    assert 'default' not in matching[0]


def test_plugin_description_non_empty() -> None:
    """Verify the plugin declares a non-empty description."""
    description = gcp_secretmanager.gcp_secretmanager_plugin.plugin_description
    assert description


@pytest.mark.parametrize(
    'service_account_json',
    (
        pytest.param('', id='empty'),
        pytest.param('not json {', id='not-json'),
        pytest.param('[1, 2, 3]', id='json-array'),
        pytest.param('"a json string"', id='json-string'),
        pytest.param('null', id='json-null'),
        pytest.param('17', id='json-number'),
        pytest.param('{}', id='missing-type'),
        pytest.param('{"type": "external_account"}', id='wrong-type'),
        pytest.param('{"type": "service_account"}', id='missing-fields'),
        pytest.param(
            _make_service_account_json(client_email=None),
            id='missing-client-email',
        ),
        pytest.param(
            _make_service_account_json(private_key=None),
            id='missing-private-key',
        ),
        pytest.param(
            _make_service_account_json(client_email=''),
            id='empty-client-email',
        ),
        pytest.param(
            _make_service_account_json(private_key=''),
            id='empty-private-key',
        ),
        pytest.param(
            _make_service_account_json(private_key='not a pem at all'),
            id='unparseable-pem',
        ),
    ),
)
def test_backend_rejects_invalid_key_json(
    service_account_json: str,
) -> None:
    """Verify bad key JSON fails with the fixed sanitized message."""
    with pytest.raises(
        RuntimeError,
        match=r'^Invalid "service_account_json" value:',
    ) as caught:
        _run_backend(service_account_json=service_account_json)
    _assert_sanitized(caught, forbidden=(_PRIVATE_KEY_PEM, _CLIENT_EMAIL))


@pytest.mark.parametrize(
    'secret_project',
    (
        pytest.param('', id='empty'),
        pytest.param('My-Project', id='uppercase'),
        pytest.param('-my-project', id='leading-hyphen'),
        pytest.param('my-project-', id='trailing-hyphen'),
        pytest.param('my_project', id='underscore'),
        pytest.param('mypro', id='too-short'),
        pytest.param(_OVERLONG_PROJECT_ID, id='too-long'),
    ),
)
def test_backend_rejects_invalid_secret_projects(
    secret_project: str,
) -> None:
    """Verify invalid secret projects fail via the shared validator."""
    with pytest.raises(
        RuntimeError,
        match=r'^Invalid "secret_project" value:',
    ):
        _run_backend(secret_project=secret_project)


@pytest.mark.parametrize(
    'secret_name',
    (
        pytest.param('', id='empty'),
        pytest.param('my secret', id='whitespace'),
        pytest.param('my/secret', id='path'),
        pytest.param('my.secret', id='dot'),
        pytest.param(_OVERLONG_SECRET_NAME, id='too-long'),
    ),
)
def test_backend_rejects_invalid_secret_names(
    secret_name: str,
) -> None:
    """Verify invalid secret names fail via the shared validator."""
    with pytest.raises(
        RuntimeError,
        match=r'^Invalid "secret_name" value:',
    ):
        _run_backend(secret_name=secret_name)


@pytest.mark.parametrize(
    'secret_version',
    (
        pytest.param('NEW', id='new-is-reserved'),
        pytest.param('1abc', id='digit-prefixed-alias'),
        pytest.param('my version', id='whitespace'),
        pytest.param(_OVERLONG_SECRET_ALIAS, id='too-long-alias'),
    ),
)
def test_backend_rejects_invalid_secret_versions(
    secret_version: str,
) -> None:
    """Verify invalid secret versions fail via the shared validator."""
    with pytest.raises(
        RuntimeError,
        match=r'^Invalid "secret_version" value:',
    ):
        _run_backend(secret_version=secret_version)


def test_backend_returns_decoded_secret(
    responses: _responses.RequestsMock,
) -> None:
    """Verify the chain runs the two documented calls in order."""
    fetched_secret = _run_happy_chain(responses)
    requested_urls = [call.request.url for call in responses.calls]
    # The client appends a system query parameter to the access URL, so
    # the comparison strips it.
    queried_paths = [(url or '').split('?')[0] for url in requested_urls]
    assert fetched_secret == _SECRET_VALUE
    assert queried_paths == [
        _TOKEN_URL,
        _ACCESS_URL_TEMPLATE.format(
            secret_project=_SECRET_PROJECT,
            secret_name=_SECRET_NAME,
            secret_version=_LATEST_VERSION,
        ),
    ]


def test_backend_token_request_shape(
    responses: _responses.RequestsMock,
) -> None:
    """Verify the exchange posts the documented JWT-bearer grant."""
    _run_happy_chain(responses)
    request_body = responses.calls[0].request.body
    decoded_body = (
        request_body.decode('utf-8')
        if isinstance(request_body, bytes)
        else request_body or ''
    )
    token_form = parse_qs(decoded_body)
    assert set(token_form) == {'grant_type', 'assertion'}
    assert token_form['grant_type'] == [_GRANT_TYPE]


def test_backend_assertion_documented_parts(
    responses: _responses.RequestsMock,
) -> None:
    """Verify the assertion carries the documented header and claims."""
    _run_happy_chain(responses)
    header, claims = _decode_assertion(_fetch_signed_assertion(responses))
    assert header['alg'] == 'RS256'
    assert header['kid'] == _SERVICE_ACCOUNT_KEY_ID
    assert claims['iss'] == _CLIENT_EMAIL
    assert claims['aud'] == _TOKEN_URL
    assert claims['scope'] == _CLOUD_PLATFORM_SCOPE


def test_backend_assertion_lifetime_within_bound(
    responses: _responses.RequestsMock,
) -> None:
    """Verify the assertion expires at most one hour after issuance."""
    _run_happy_chain(responses)
    _header, claims = _decode_assertion(_fetch_signed_assertion(responses))
    expiry = claims['exp']
    issued_at = claims['iat']
    assert isinstance(expiry, int)
    assert isinstance(issued_at, int)
    assert 0 < expiry - issued_at <= _ASSERTION_MAX_LIFETIME_SECONDS


def test_backend_omits_kid_without_key_id(
    responses: _responses.RequestsMock,
) -> None:
    """Verify a key without a key id signs an assertion without kid."""
    _install_happy_path(responses)
    key_json = _make_service_account_json(private_key_id=None)
    _run_backend(service_account_json=key_json)
    header, _claims = _decode_assertion(_fetch_signed_assertion(responses))
    assert 'kid' not in header


def test_backend_pins_token_endpoint(
    responses: _responses.RequestsMock,
) -> None:
    """Verify the key's own token endpoint is ignored entirely."""
    _install_happy_path(responses)
    key_json = _make_service_account_json(token_uri=_EVIL_KEY_TOKEN_URI)
    fetched_secret = _run_backend(service_account_json=key_json)
    assert fetched_secret == _SECRET_VALUE
    assert not _count_calls(responses, 'evil.example.com')
    assert _count_calls(responses, 'oauth2.googleapis.com/token') == 1


def test_backend_access_uses_exchanged_token(
    responses: _responses.RequestsMock,
) -> None:
    """Verify the secret read carries the exchanged OAuth access token."""
    _install_happy_path(responses)
    _run_backend()
    access_call = responses.calls[1]
    wire_authorization = access_call.request.headers['Authorization']
    assert wire_authorization == f'Bearer {_FAKE_ACCESS_TOKEN}'


@pytest.mark.parametrize(
    'secret_project',
    (
        pytest.param(_SECRET_PROJECT, id='project-id'),
        pytest.param('123456789012', id='project-number'),
    ),
)
def test_backend_accepts_project_id_and_number(
    responses: _responses.RequestsMock,
    secret_project: str,
) -> None:
    """Verify both documented project identifiers are accepted."""
    _install_happy_path(
        responses,
        secret_project=secret_project,
    )
    fetched_secret = _run_backend(secret_project=secret_project)
    assert fetched_secret == _SECRET_VALUE


def test_backend_defaults_to_latest_version(
    responses: _responses.RequestsMock,
) -> None:
    """Verify an omitted secret version reads the latest one."""
    fetched_secret = _run_happy_chain(responses)
    assert fetched_secret == _SECRET_VALUE
    assert _count_calls(responses, f'versions/{_LATEST_VERSION}:') == 1


@pytest.mark.parametrize(
    'secret_version',
    (
        pytest.param(_LATEST_VERSION, id='latest'),
        pytest.param('5', id='number'),
        pytest.param('prod', id='alias'),
    ),
)
def test_backend_accepts_secret_version_selectors(
    responses: _responses.RequestsMock,
    secret_version: str,
) -> None:
    """Verify every documented version selector reaches the access URL."""
    _install_happy_path(responses, secret_version=secret_version)
    fetched_secret = _run_backend(secret_version=secret_version)
    assert fetched_secret == _SECRET_VALUE
    assert _count_calls(responses, f'versions/{secret_version}:') == 1


def test_backend_ignores_unknown_extra_kwargs(
    responses: _responses.RequestsMock,
) -> None:
    """Verify the backend tolerates unknown keyword arguments."""
    _install_happy_path(responses)
    fetched_secret = _run_backend(extra_stored_input='whatever')
    assert fetched_secret == _SECRET_VALUE


@pytest.mark.parametrize(
    'status',
    (
        pytest.param(_HTTP_BAD_REQUEST, id='400'),
        pytest.param(_HTTP_UNAUTHORIZED, id='401'),
    ),
)
def test_backend_token_http_errors_map_sanitized(
    responses: _responses.RequestsMock,
    status: int,
) -> None:
    """Verify token endpoint OAuth errors map to the fixed message."""
    _add_token_error(responses, status=status)
    with pytest.raises(RuntimeError) as caught:
        _run_backend()
    assert str(caught.value) == _EXPECTED_TOKEN_FAILURE_MESSAGE
    _assert_sanitized(caught, forbidden=_ALL_ECHOES)
    assert _count_calls(responses, _TOKEN_URL) == 1


def test_backend_token_non_json_maps_sanitized(
    responses: _responses.RequestsMock,
) -> None:
    """Verify a non-JSON token response maps to the fixed message."""
    responses.add(_responses.POST, _TOKEN_URL, body='not a json body')
    with pytest.raises(
        RuntimeError,
        match=r'^Could not obtain a Google access token\.',
    ) as caught:
        _run_backend()
    _assert_sanitized(caught, forbidden=_ALL_ECHOES)


def test_backend_token_transport_error_sanitized(
    responses: _responses.RequestsMock,
) -> None:
    """Verify transport failures retry to the limit and map sanitized."""
    responses.add(
        _responses.POST,
        _TOKEN_URL,
        body=_responses.ConnectionError(),
    )
    with pytest.raises(
        RuntimeError,
        match=r'^Could not obtain a Google access token\.',
    ) as caught:
        _run_backend()
    assert str(caught.value) == _EXPECTED_TOKEN_UNREACHABLE_MESSAGE
    _assert_sanitized(caught, forbidden=_ALL_ECHOES)
    assert _count_calls(responses, _TOKEN_URL) == _EXPECTED_RETRY_ATTEMPTS


def test_backend_token_server_error_retries(
    responses: _responses.RequestsMock,
) -> None:
    """Verify the library retries a 5xx endpoint error, then we map it."""
    responses.add(
        _responses.POST,
        _TOKEN_URL,
        status=_HTTP_SERVICE_UNAVAILABLE,
        json={'error': 'backend_error'},
    )
    with pytest.raises(
        RuntimeError,
        match=r'^Could not obtain a Google access token\.',
    ) as caught:
        _run_backend()
    _assert_sanitized(caught, forbidden=_ALL_ECHOES)
    assert _count_calls(responses, _TOKEN_URL) == _UPSTREAM_RETRY_ATTEMPTS


@pytest.mark.parametrize(
    'status',
    (
        pytest.param(_HTTP_NOT_FOUND, id='404'),
        pytest.param(_HTTP_FORBIDDEN, id='403'),
    ),
)
def test_backend_access_http_errors_map_sanitized(
    responses: _responses.RequestsMock,
    status: int,
) -> None:
    """Verify Secret Manager HTTP errors map to the fixed message."""
    _add_access_error(responses, status=status)
    with pytest.raises(
        RuntimeError,
        match=r'^Could not access the secret in Google Secret Manager\.',
    ) as caught:
        _run_backend()
    _assert_sanitized(caught, forbidden=_ALL_ECHOES)
    assert _count_calls(responses, ':access') == 1


def test_backend_access_transport_error_sanitized(
    responses: _responses.RequestsMock,
) -> None:
    """Verify fetch transport failures retry to the limit and map."""
    token_path = _ACCESS_URL_TEMPLATE.format(
        secret_project=_SECRET_PROJECT,
        secret_name=_SECRET_NAME,
        secret_version=_LATEST_VERSION,
    )
    _register_token_success(responses)
    responses.add(
        _responses.GET,
        token_path,
        body=_responses.ConnectionError(),
    )
    with pytest.raises(
        RuntimeError,
        match=r'^Could not access the secret in Google Secret Manager\.',
    ) as caught:
        _run_backend()
    assert str(caught.value) == _EXPECTED_ACCESS_UNREACHABLE_MESSAGE
    _assert_sanitized(caught, forbidden=_ALL_ECHOES)
    assert _count_calls(responses, ':access') == _EXPECTED_RETRY_ATTEMPTS


def test_backend_non_utf8_payload_maps_sanitized(
    responses: _responses.RequestsMock,
) -> None:
    """Verify non-text payloads fail with the fixed message."""
    token_path = _ACCESS_URL_TEMPLATE.format(
        secret_project=_SECRET_PROJECT,
        secret_name=_SECRET_NAME,
        secret_version=_LATEST_VERSION,
    )
    _register_token_success(responses)
    invalid_utf8 = base64.b64encode(_NON_UTF8_PAYLOAD).decode()
    responses.add(
        _responses.GET,
        token_path,
        json={'payload': {'data': invalid_utf8}},
    )
    with pytest.raises(
        RuntimeError,
        match=r'^The secret payload is not valid UTF-8 text\.',
    ) as caught:
        _run_backend()
    _assert_sanitized(caught, forbidden=_ALL_ECHOES)


@pytest.mark.parametrize(
    ('status', 'expected_message'),
    (
        pytest.param(
            _HTTP_NOT_FOUND,
            _EXPECTED_ACCESS_NOT_FOUND_MESSAGE,
            id='404',
        ),
        pytest.param(
            _HTTP_FORBIDDEN,
            _EXPECTED_ACCESS_FORBIDDEN_MESSAGE,
            id='403',
        ),
        pytest.param(
            _HTTP_BAD_REQUEST,
            _EXPECTED_ACCESS_BAD_REQUEST_MESSAGE,
            id='400',
        ),
    ),
)
def test_backend_access_http_errors_hint(
    responses: _responses.RequestsMock,
    status: int,
    expected_message: str,
) -> None:
    """Verify each Secret Manager rejection gets its own fixed hint."""
    _add_access_error(responses, status=status)
    with pytest.raises(
        RuntimeError,
        match=r'^Could not access the secret in Google Secret Manager\.',
    ) as caught:
        _run_backend()
    assert str(caught.value) == expected_message


def test_backend_retries_wait_fixed_delay(
    responses: _responses.RequestsMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify every retry waits the same fixed delay, without backoff."""
    recorded_delays: list[float] = []
    monkeypatch.setattr(time, 'sleep', recorded_delays.append)
    responses.add(
        _responses.POST,
        _TOKEN_URL,
        body=_responses.ConnectionError(),
    )
    with pytest.raises(
        RuntimeError,
        match=r'^Could not obtain a Google access token\.',
    ):
        _run_backend()
    assert len(recorded_delays) == _EXPECTED_RETRY_ATTEMPTS - 1
    assert set(recorded_delays) == {_EXPECTED_RETRY_DELAY_SECONDS}


@pytest.mark.parametrize(
    'status',
    (
        pytest.param(_HTTP_UNAUTHORIZED, id='401'),
        pytest.param(_HTTP_BAD_GATEWAY, id='502'),
    ),
)
def test_backend_access_unmapped_status_hint(
    responses: _responses.RequestsMock,
    status: int,
) -> None:
    """Verify an unmapped error status gets the generic fixed hint."""
    _add_access_error(responses, status=status)
    with pytest.raises(RuntimeError) as caught:
        _run_backend()
    assert str(caught.value) == _EXPECTED_ACCESS_FALLBACK_MESSAGE
    assert _count_calls(responses, ':access') == 1


@pytest.mark.parametrize(
    'response_body',
    (
        pytest.param('<html>proxy error page</html>', id='not-json'),
        pytest.param('[1, 2, 3]', id='json-array'),
        pytest.param('{"name": "no-payload"}', id='missing-payload'),
        pytest.param('{"payload": null}', id='null-payload'),
        pytest.param('{"payload": "text"}', id='payload-not-object'),
        pytest.param('{"payload": {"data": 17}}', id='data-not-string'),
        pytest.param(
            '{"payload": {"data": "!!not base64!!"}}',
            id='data-not-base64',
        ),
    ),
)
def test_backend_access_malformed_response_maps(
    responses: _responses.RequestsMock,
    response_body: str,
) -> None:
    """Verify a malformed success response maps to the fixed message."""
    _register_token_success(responses)
    responses.add(
        _responses.GET,
        _ACCESS_URL_TEMPLATE.format(
            secret_project=_SECRET_PROJECT,
            secret_name=_SECRET_NAME,
            secret_version=_LATEST_VERSION,
        ),
        body=response_body,
    )
    with pytest.raises(RuntimeError) as caught:
        _run_backend()
    assert str(caught.value) == _EXPECTED_UNEXPECTED_RESPONSE_MESSAGE


def test_backend_access_missing_data_is_empty(
    responses: _responses.RequestsMock,
) -> None:
    """Verify a payload without data is read as an empty secret.

    The protobuf JSON mapping omits fields holding their default value,
    and the default of a bytes field is empty.
    """
    _register_token_success(responses)
    responses.add(
        _responses.GET,
        _ACCESS_URL_TEMPLATE.format(
            secret_project=_SECRET_PROJECT,
            secret_name=_SECRET_NAME,
            secret_version=_LATEST_VERSION,
        ),
        json={'payload': {}},
    )
    assert not _run_backend()


def test_backend_access_does_not_follow_redirects(
    responses: _responses.RequestsMock,
) -> None:
    """Verify a redirect never takes the access token off the API host."""
    _register_token_success(responses)
    responses.add(
        _responses.GET,
        _ACCESS_URL_TEMPLATE.format(
            secret_project=_SECRET_PROJECT,
            secret_name=_SECRET_NAME,
            secret_version=_LATEST_VERSION,
        ),
        status=_HTTP_FOUND,
        headers={'Location': _EVIL_REDIRECT_URL},
    )
    with pytest.raises(RuntimeError) as caught:
        _run_backend()
    assert str(caught.value) == _EXPECTED_UNEXPECTED_RESPONSE_MESSAGE
    assert not _count_calls(responses, 'evil.example.com')
