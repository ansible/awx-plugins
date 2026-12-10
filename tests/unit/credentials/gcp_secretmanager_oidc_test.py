"""Tests for the GCP Secret Manager OIDC lookup plugin."""

from __future__ import annotations

import base64
import json
import typing as _t
from urllib.parse import parse_qs

import pytest

import responses as _responses

from awx_plugins.credentials import gcp_secretmanager_oidc


_STS_TOKEN_URL = 'https://sts.googleapis.com/v1/token'
_IMPERSONATION_URL_TEMPLATE = (
    'https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/'
    '{service_account_email}:generateAccessToken'
)
_ACCESS_URL_TEMPLATE = (
    'https://secretmanager.googleapis.com/v1/projects/{secret_project}/'
    'secrets/{secret_name}/versions/{secret_version}:access'
)
_PROVIDER_AUDIENCE = (
    'https://iam.googleapis.com/projects/123456789012/locations/global/'
    'workloadIdentityPools/aap-jobs/providers/aap-gateway'
)
_STS_AUDIENCE = (
    '//iam.googleapis.com/projects/123456789012/locations/global/'
    'workloadIdentityPools/aap-jobs/providers/aap-gateway'
)
_WORKLOAD_IDENTITY_TOKEN = 'the-aap-workload-identity-token'
_SERVICE_ACCOUNT_EMAIL = 'automation@my-project-id.iam.gserviceaccount.com'
_SECRET_PROJECT = 'my-secrets-project'
_SECRET_NAME = 'my-password'
_SECRET_VALUE = 'the-secret-value!!'
_STS_FAKE_TOKEN = 'the-sts-access-token'
_IMPERSONATED_FAKE_TOKEN = 'the-impersonated-access-token'
_SUBJECT_TOKEN_TYPE = 'urn:ietf:params:oauth:token-type:jwt'
_REQUESTED_TOKEN_TYPE = 'urn:ietf:params:oauth:token-type:access_token'
_GRANT_TYPE = 'urn:ietf:params:oauth:grant-type:token-exchange'
_CLOUD_PLATFORM_SCOPE = 'https://www.googleapis.com/auth/cloud-platform'
_LATEST_VERSION = 'latest'
_PROJECT_ID_MAX_LENGTH = 30
_SA_ID_MAX_LENGTH = 30
_SECRET_NAME_MAX_LENGTH = 255
_SECRET_ALIAS_MAX_LENGTH = 63
_HTTP_FORBIDDEN = 403
_HTTP_SERVICE_UNAVAILABLE = 503
_OVERLONG_SA_ID = 'a' * (_SA_ID_MAX_LENGTH + 1)
_OVERLONG_SA_EMAIL = f'{_OVERLONG_SA_ID}@my-project-id.iam.gserviceaccount.com'
_OVERLONG_PROJECT_ID = 'a' * (_PROJECT_ID_MAX_LENGTH + 1)
_OVERLONG_SECRET_NAME = 'p' * (_SECRET_NAME_MAX_LENGTH + 1)
_OVERLONG_SECRET_ALIAS = 'p' * (_SECRET_ALIAS_MAX_LENGTH + 1)
_ALL_ECHOES: tuple[str, ...] = (
    _WORKLOAD_IDENTITY_TOKEN,
    _STS_FAKE_TOKEN,
    _IMPERSONATED_FAKE_TOKEN,
    _SECRET_VALUE,
)


def _make_backend_kwargs(**extra_kwargs: str) -> dict[str, str]:
    """Build valid backend kwargs, apply the given overrides last."""
    default_kwargs: dict[str, str] = {
        'url': _PROVIDER_AUDIENCE,
        'service_account_email': _SERVICE_ACCOUNT_EMAIL,
        'secret_project': _SECRET_PROJECT,
        'secret_name': _SECRET_NAME,
        'workload_identity_token': _WORKLOAD_IDENTITY_TOKEN,
    }
    return {**default_kwargs, **extra_kwargs}


def _run_backend(**extra_kwargs: str) -> str:
    """Call the plugin backend with valid kwargs plus the overrides."""
    return gcp_secretmanager_oidc.gcp_secretmanager_oidc_backend(
        **_make_backend_kwargs(**extra_kwargs),
    )


def _register_sts_success(responses_mock: _responses.RequestsMock) -> None:
    """Register the successful STS token-exchange response."""
    responses_mock.add(
        _responses.POST,
        _STS_TOKEN_URL,
        json={
            'access_token': _STS_FAKE_TOKEN,
            'expires_in': 3599,
            'token_type': 'Bearer',
        },
    )


def _register_impersonation_success(
    responses_mock: _responses.RequestsMock,
    *,
    service_account_email: str = _SERVICE_ACCOUNT_EMAIL,
) -> None:
    """Register the successful impersonation response."""
    responses_mock.add(
        _responses.POST,
        _IMPERSONATION_URL_TEMPLATE.format(
            service_account_email=service_account_email,
        ),
        json={
            'accessToken': _IMPERSONATED_FAKE_TOKEN,
            # A far-future expiry: a past one makes google-auth lazily
            # re-impersonate during the first client request, adding a
            # second generateAccessToken call to the chain.
            'expireTime': '2099-01-01T00:00:00Z',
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
    service_account_email: str = _SERVICE_ACCOUNT_EMAIL,
    secret_project: str = _SECRET_PROJECT,
    secret_version: str = _LATEST_VERSION,
) -> None:
    """Register the three successful GCP endpoints of the plugin chain."""
    _register_sts_success(responses_mock)
    _register_impersonation_success(
        responses_mock,
        service_account_email=service_account_email,
    )
    _register_secret_access_success(
        responses_mock,
        secret_project=secret_project,
        secret_version=secret_version,
    )


def _register_exchange_success(
    responses_mock: _responses.RequestsMock,
) -> None:
    """Register the successful STS and impersonation responses only."""
    _register_sts_success(responses_mock)
    _register_impersonation_success(responses_mock)


def _add_json_error(
    responses_mock: _responses.RequestsMock,
    method: str,
    url: str,
    *,
    status: int,
) -> None:
    """Register a GCP-style error response that echoes the test secrets."""
    responses_mock.add(
        method,
        url,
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


@pytest.mark.parametrize(
    ('field_type', 'expected_ids'),
    (
        pytest.param(
            'fields',
            [
                'url',
                'service_account_email',
                'secret_project',
                'workload_identity_token',
            ],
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
    """Verify the plugin inputs expose the expected field or metadata IDs."""
    plugin_inputs = gcp_secretmanager_oidc.gcp_secretmanager_oidc_inputs
    actual_ids = [entry['id'] for entry in plugin_inputs[field_type]]
    assert actual_ids == expected_ids


def test_required_inputs_exact() -> None:
    """Verify exactly the documented inputs are marked required."""
    inputs = gcp_secretmanager_oidc.gcp_secretmanager_oidc_inputs
    assert inputs['required'] == [
        'url',
        'service_account_email',
        'secret_project',
        'secret_name',
    ]


def test_workload_identity_token_field_flags() -> None:
    """Verify the token field is internal and secret."""
    field = gcp_secretmanager_oidc.workload_identity_token_field
    assert field['id'] == 'workload_identity_token'
    assert field['internal'] is True
    assert field['secret'] is True


@pytest.mark.parametrize(
    'optional_id',
    ('workload_identity_token', 'secret_version'),
)
def test_optional_inputs_not_required(optional_id: str) -> None:
    """Verify controller-filled and defaulted inputs are not required."""
    assert (
        optional_id
        not in gcp_secretmanager_oidc.gcp_secretmanager_oidc_inputs['required']
    )


@pytest.mark.parametrize('field_id', ('url', 'secret_project'))
def test_identifying_inputs_have_no_default(field_id: str) -> None:
    """Verify the url and secret_project fields carry no default value."""
    fields = gcp_secretmanager_oidc.gcp_secretmanager_oidc_inputs['fields']
    matching = [field for field in fields if field['id'] == field_id]
    assert len(matching) == 1
    assert 'default' not in matching[0]


def test_plugin_description_non_empty() -> None:
    """Verify the OIDC plugin carries a description for the UI."""
    plugin = gcp_secretmanager_oidc.gcp_secretmanager_oidc_plugin
    assert plugin.plugin_description != ''


@pytest.mark.parametrize(
    'token',
    (None, ''),
    ids=('missing', 'empty'),
)
def test_backend_requires_workload_identity_token(
    token: str | None,
) -> None:
    """Verify the backend refuses to run without an issued JWT."""
    with pytest.raises(
        RuntimeError,
        match=r'^The workload identity token is missing or empty\.',
    ):
        _run_backend(workload_identity_token=token or '')


@pytest.mark.parametrize(
    'url',
    (
        pytest.param(
            'http://iam.googleapis.com/projects/123456789012/locations/'
            'global/workloadIdentityPools/aap-jobs/providers/aap-gateway',
            id='wrong-scheme',
        ),
        pytest.param(
            '//iam.googleapis.com/projects/123456789012/locations/global/'
            'workloadIdentityPools/aap-jobs/providers/aap-gateway',
            id='scheme-less-form',
        ),
        pytest.param(
            'iam.googleapis.com/projects/123456789012/locations/global/'
            'workloadIdentityPools/aap-jobs/providers/aap-gateway',
            id='no-scheme',
        ),
        pytest.param(
            'https://iam.googleapis.com.evil.example.com/projects/'
            '123456789012/locations/global/workloadIdentityPools/aap-jobs/'
            'providers/aap-gateway',
            id='host-suffix',
        ),
        pytest.param(
            'https://iam.googleapis.com@evil.example.com/projects/'
            '123456789012/locations/global/workloadIdentityPools/aap-jobs/'
            'providers/aap-gateway',
            id='host-userinfo',
        ),
        pytest.param(
            'https://iam.googleapis.com:8443/projects/123456789012/'
            'locations/global/workloadIdentityPools/aap-jobs/providers/'
            'aap-gateway',
            id='port',
        ),
        pytest.param(
            'https://iam.googleapis.com/projects/abcdef/locations/global/'
            'workloadIdentityPools/aap-jobs/providers/aap-gateway',
            id='non-numeric-project',
        ),
        pytest.param(
            'https://iam.googleapis.com/projects/123456789012/locations/'
            'us-central1/workloadIdentityPools/aap-jobs/providers/'
            'aap-gateway',
            id='non-global-location',
        ),
        pytest.param(
            'https://iam.googleapis.com/projects/123456789012/locations/'
            'global/workloadIdentityPools/AAP-Jobs/providers/aap-gateway',
            id='uppercase-pool-id',
        ),
        pytest.param(
            'https://iam.googleapis.com/projects/123456789012/locations/'
            'global/workloadIdentityPools//providers/aap-gateway',
            id='empty-pool-id',
        ),
        pytest.param(
            'https://iam.googleapis.com/projects/123456789012/locations/'
            'global/workloadIdentityPools/aap-jobs/providers/',
            id='empty-provider-id',
        ),
        pytest.param(
            'https://iam.googleapis.com/projects/123456789012/locations/'
            'global/workloadIdentityPools/aap-jobs/providers',
            id='missing-provider-segment',
        ),
        pytest.param(
            'https://iam.googleapis.com/projects/123456789012/locations/'
            'global/workloadIdentityPools/../providers/aap-gateway',
            id='dot-dot-segment',
        ),
        pytest.param(f'{_PROVIDER_AUDIENCE}/extra', id='extra-path-segment'),
        pytest.param(f'{_PROVIDER_AUDIENCE}/', id='trailing-slash'),
        pytest.param(f'{_PROVIDER_AUDIENCE}?x=1', id='query'),
        pytest.param(f'{_PROVIDER_AUDIENCE}#fragment', id='fragment'),
        pytest.param(f' {_PROVIDER_AUDIENCE}', id='leading-whitespace'),
        pytest.param(f'{_PROVIDER_AUDIENCE}\n', id='trailing-newline'),
    ),
)
def test_backend_rejects_invalid_urls(url: str) -> None:
    """Verify only the exact provider-audience URL form is accepted."""
    with pytest.raises(RuntimeError, match=r'^Invalid "url" value:'):
        _run_backend(url=url)


@pytest.mark.parametrize(
    'service_account_email',
    (
        pytest.param('', id='empty'),
        pytest.param('automation', id='no-domain'),
        pytest.param(
            'automation user@my-project-id.iam.gserviceaccount.com',
            id='whitespace',
        ),
        pytest.param(
            'automation@my-project-id.iam.gserviceaccount.com/extra',
            id='path-after-domain',
        ),
        pytest.param(
            'automation@my-project-id.iam.gserviceaccount.com:443',
            id='port-after-domain',
        ),
        pytest.param(
            'automation@my-project-id.iam.gserviceaccount.com.evil',
            id='host-suffix',
        ),
        pytest.param(_OVERLONG_SA_EMAIL, id='overlong-sa-id'),
        pytest.param(
            'automation@My-Project-Id.iam.gserviceaccount.com',
            id='uppercase-project-id',
        ),
        pytest.param(
            'automation..user@my-project-id.iam.gserviceaccount.com',
            id='dot-in-sa-id',
        ),
        pytest.param(
            'automation@my_project_id.iam.gserviceaccount.com',
            id='underscore-in-project-id',
        ),
        pytest.param(
            '-automation@my-project-id.iam.gserviceaccount.com',
            id='hyphen-prefix-sa-id',
        ),
    ),
)
def test_backend_rejects_invalid_sa_emails(
    service_account_email: str,
) -> None:
    """Verify only the documented service account email forms pass."""
    with pytest.raises(
        RuntimeError,
        match=r'^Invalid "service_account_email" value:',
    ):
        _run_backend(service_account_email=service_account_email)


@pytest.mark.parametrize(
    'secret_project',
    (
        pytest.param('', id='empty'),
        pytest.param('abcde', id='too-short'),
        pytest.param(_OVERLONG_PROJECT_ID, id='too-long'),
        pytest.param('-abcdef', id='hyphen-prefix'),
        pytest.param('abcdef-', id='hyphen-suffix'),
        pytest.param('ABCDEF', id='uppercase'),
        pytest.param('abc_def', id='underscore'),
        pytest.param('ab/def', id='slash'),
        pytest.param('..', id='dot-dot'),
        pytest.param('abc:def', id='colon'),
    ),
)
def test_backend_rejects_invalid_secret_projects(
    secret_project: str,
) -> None:
    """Verify only project IDs and project numbers pass validation."""
    with pytest.raises(
        RuntimeError,
        match=r'^Invalid "secret_project" value:',
    ):
        _run_backend(secret_project=secret_project)


@pytest.mark.parametrize(
    'secret_name',
    (
        pytest.param('', id='empty'),
        pytest.param('my/password', id='slash'),
        pytest.param('..', id='dot-dot'),
        pytest.param('my:password', id='colon'),
        pytest.param('my?password', id='question-mark'),
        pytest.param('my#password', id='hash'),
        pytest.param('my password', id='whitespace'),
        pytest.param(_OVERLONG_SECRET_NAME, id='too-long'),
    ),
)
def test_backend_rejects_invalid_secret_names(secret_name: str) -> None:
    """Verify only valid Secret Manager IDs pass validation."""
    with pytest.raises(
        RuntimeError,
        match=r'^Invalid "secret_name" value:',
    ):
        _run_backend(secret_name=secret_name)


@pytest.mark.parametrize(
    'secret_version',
    (
        pytest.param('NEW', id='reserved-NEW'),
        pytest.param('-staging', id='hyphen-prefix'),
        pytest.param('1st', id='digit-prefix'),
        pytest.param(_OVERLONG_SECRET_ALIAS, id='too-long'),
        pytest.param('stage ing', id='whitespace'),
    ),
)
def test_backend_rejects_invalid_secret_versions(
    secret_version: str,
) -> None:
    """Verify only numbers, latest and valid aliases pass validation."""
    with pytest.raises(
        RuntimeError,
        match=r'^Invalid "secret_version" value:',
    ):
        _run_backend(secret_version=secret_version)


def test_backend_returns_decoded_secret(
    responses: _responses.RequestsMock,
) -> None:
    """Verify the chain runs the three documented calls in order."""
    _install_happy_path(responses)
    fetched_secret = _run_backend()
    requested_urls = [call.request.url for call in responses.calls]
    # The client appends a system query parameter to the access URL, so
    # the comparison strips it.
    queried_paths = [(url or '').split('?')[0] for url in requested_urls]
    assert fetched_secret == _SECRET_VALUE
    assert queried_paths == [
        _STS_TOKEN_URL,
        _IMPERSONATION_URL_TEMPLATE.format(
            service_account_email=_SERVICE_ACCOUNT_EMAIL,
        ),
        _ACCESS_URL_TEMPLATE.format(
            secret_project=_SECRET_PROJECT,
            secret_name=_SECRET_NAME,
            secret_version=_LATEST_VERSION,
        ),
    ]


def test_backend_sts_request_shape(
    responses: _responses.RequestsMock,
) -> None:
    """Verify the token exchange posts the documented form fields."""
    _install_happy_path(responses)
    _run_backend()
    sts_body = responses.calls[0].request.body
    decoded_sts_body = (
        sts_body.decode('utf-8')
        if isinstance(sts_body, bytes)
        else sts_body or ''
    )
    sts_form = parse_qs(decoded_sts_body)
    assert sts_form['grant_type'] == [_GRANT_TYPE]
    assert sts_form['audience'] == [_STS_AUDIENCE]
    assert sts_form['subject_token'] == [_WORKLOAD_IDENTITY_TOKEN]
    assert sts_form['subject_token_type'] == [_SUBJECT_TOKEN_TYPE]
    assert sts_form['requested_token_type'] == [_REQUESTED_TOKEN_TYPE]


def test_backend_impersonation_request_shape(
    responses: _responses.RequestsMock,
) -> None:
    """Verify the impersonation call carries the STS token and lifetime."""
    _install_happy_path(responses)
    _run_backend()
    impersonation_call = responses.calls[1]
    impersonation_body: dict[str, object] = json.loads(
        responses.calls[1].request.body or '',
    )
    assert (
        impersonation_call.request.headers['Authorization']
        == f'Bearer {_STS_FAKE_TOKEN}'
    )
    assert impersonation_body['lifetime'] == '3600s'
    assert impersonation_body['scope'] == [_CLOUD_PLATFORM_SCOPE]


def test_backend_access_uses_impersonated_token(
    responses: _responses.RequestsMock,
) -> None:
    """Verify the secret access call carries the impersonated token."""
    _install_happy_path(responses)
    _run_backend()
    access_call = responses.calls[2]
    assert (
        access_call.request.headers['Authorization']
        == f'Bearer {_IMPERSONATED_FAKE_TOKEN}'
    )


@pytest.mark.parametrize(
    'service_account_email',
    (
        pytest.param(
            _SERVICE_ACCOUNT_EMAIL,
            id='sa-under-project',
        ),
        pytest.param(
            'my-project-id@appspot.gserviceaccount.com',
            id='app-engine-default',
        ),
        pytest.param(
            '123456789012-compute@developer.gserviceaccount.com',
            id='compute-engine-default',
        ),
    ),
)
def test_backend_accepts_sa_email_forms(
    responses: _responses.RequestsMock,
    service_account_email: str,
) -> None:
    """Verify all three documented service account email forms succeed."""
    _install_happy_path(
        responses,
        service_account_email=service_account_email,
    )
    fetched_secret = _run_backend(
        service_account_email=service_account_email,
    )
    assert fetched_secret == _SECRET_VALUE


@pytest.mark.parametrize(
    'secret_project',
    (
        pytest.param(_SECRET_PROJECT, id='project-id'),
        pytest.param('123456789', id='project-number'),
    ),
)
def test_backend_accepts_project_id_and_number(
    responses: _responses.RequestsMock,
    secret_project: str,
) -> None:
    """Verify both documented project forms reach the secret access URL."""
    _install_happy_path(
        responses,
        secret_project=secret_project,
    )
    _run_backend(secret_project=secret_project)
    project_fragment = f'projects/{secret_project}/'
    assert project_fragment in (responses.calls[2].request.url or '')


@pytest.mark.parametrize(
    ('secret_version', 'expected_version_in_url'),
    (
        pytest.param('', _LATEST_VERSION, id='empty-becomes-latest'),
        pytest.param('latest', 'latest', id='latest'),
        pytest.param('42', '42', id='version-number'),
        pytest.param('staging', 'staging', id='version-alias'),
    ),
)
def test_backend_accepts_secret_version_selectors(
    responses: _responses.RequestsMock,
    secret_version: str,
    expected_version_in_url: str,
) -> None:
    """Verify the documented version selectors reach the access URL."""
    _install_happy_path(
        responses,
        secret_version=expected_version_in_url,
    )
    _run_backend(secret_version=secret_version)
    version_fragment = f'versions/{expected_version_in_url}'
    assert version_fragment in (responses.calls[2].request.url or '')


def test_backend_ignores_unknown_extra_kwargs(
    responses: _responses.RequestsMock,
) -> None:
    """Verify extra controller kwargs are tolerated and ignored."""
    _install_happy_path(responses)
    fetched_secret = _run_backend(
        job_template_id='5',
        utter='nonsense',
    )
    assert fetched_secret == _SECRET_VALUE


@pytest.mark.parametrize('status', (400, 401, 503))
def test_backend_sts_http_error_maps_sanitized(
    responses: _responses.RequestsMock,
    status: int,
) -> None:
    """Verify STS rejections map to the sanitized refresh error once."""
    _add_json_error(
        responses,
        _responses.POST,
        _STS_TOKEN_URL,
        status=status,
    )
    with pytest.raises(
        RuntimeError,
        match=r'^Could not obtain a Google access token\.',
    ) as exc_info:
        _run_backend()
    _assert_sanitized(exc_info, forbidden=_ALL_ECHOES)
    assert _count_calls(responses, 'sts.googleapis.com') == 1


def test_backend_sts_non_json_body_maps_sanitized(
    responses: _responses.RequestsMock,
) -> None:
    """Verify a non-JSON STS body maps to the sanitized refresh error."""
    responses.add(
        _responses.POST,
        _STS_TOKEN_URL,
        body='<definitely-not-json>',
    )
    with pytest.raises(
        RuntimeError,
        match=r'^Could not obtain a Google access token\.',
    ) as exc_info:
        _run_backend()
    _assert_sanitized(exc_info, forbidden=(_WORKLOAD_IDENTITY_TOKEN,))
    assert _count_calls(responses, 'sts.googleapis.com') == 1


def test_backend_sts_exhausts_retries(
    responses: _responses.RequestsMock,
) -> None:
    """Verify STS transport failures are retried exactly three times."""
    responses.add(
        _responses.POST,
        _STS_TOKEN_URL,
        body=_responses.ConnectionError(),
    )
    with pytest.raises(
        RuntimeError,
        match=r'^Could not obtain a Google access token\.',
    ) as exc_info:
        _run_backend()
    _assert_sanitized(exc_info, forbidden=(_WORKLOAD_IDENTITY_TOKEN,))
    assert _count_calls(responses, 'sts.googleapis.com') == 4


def test_backend_sts_connection_error_recovers(
    responses: _responses.RequestsMock,
) -> None:
    """Verify a transient STS transport failure is retried and recovers."""
    responses.add(
        _responses.POST,
        _STS_TOKEN_URL,
        body=_responses.ConnectionError(),
    )
    responses.add(
        _responses.POST,
        _STS_TOKEN_URL,
        body=_responses.ConnectionError(),
    )
    _install_happy_path(responses)
    fetched_secret = _run_backend()
    assert fetched_secret == _SECRET_VALUE
    assert _count_calls(responses, 'sts.googleapis.com') == 3


@pytest.mark.parametrize('status', (403, 404, 503))
def test_backend_impersonation_error_sanitized(
    responses: _responses.RequestsMock,
    status: int,
) -> None:
    """Verify impersonation rejections map to the refresh error once."""
    _register_sts_success(responses)
    _add_json_error(
        responses,
        _responses.POST,
        _IMPERSONATION_URL_TEMPLATE.format(
            service_account_email=_SERVICE_ACCOUNT_EMAIL,
        ),
        status=status,
    )
    with pytest.raises(
        RuntimeError,
        match=r'^Could not obtain a Google access token\.',
    ) as exc_info:
        _run_backend()
    _assert_sanitized(exc_info, forbidden=_ALL_ECHOES)
    assert _count_calls(responses, 'iamcredentials.googleapis.com') == 1


def test_backend_impersonation_invalid_body(
    responses: _responses.RequestsMock,
) -> None:
    """Verify an unexpected impersonation body maps to a clear error."""
    _register_sts_success(responses)
    responses.add(
        _responses.POST,
        _IMPERSONATION_URL_TEMPLATE.format(
            service_account_email=_SERVICE_ACCOUNT_EMAIL,
        ),
        json={'unexpected': 'no-access-token-here'},
    )
    with pytest.raises(
        RuntimeError,
        match=r'^Could not obtain a Google access token\.',
    ) as exc_info:
        _run_backend()
    _assert_sanitized(exc_info, forbidden=(_STS_FAKE_TOKEN,))


def test_backend_impersonation_transport_retries(
    responses: _responses.RequestsMock,
) -> None:
    """Verify impersonation transport failures are retried and sanitized.

    The failure is retried to the attempt limit. Google-auth caches the
    exchanged STS token inside the credentials object, so the retried
    attempts re-POST only ``generateAccessToken``.
    """
    _register_sts_success(responses)
    responses.add(
        _responses.POST,
        _IMPERSONATION_URL_TEMPLATE.format(
            service_account_email=_SERVICE_ACCOUNT_EMAIL,
        ),
        body=_responses.ConnectionError(),
    )
    with pytest.raises(
        RuntimeError,
        match=r'^Could not obtain a Google access token\.',
    ) as exc_info:
        _run_backend()
    _assert_sanitized(exc_info, forbidden=(_WORKLOAD_IDENTITY_TOKEN,))
    assert _count_calls(responses, 'sts.googleapis.com') == 1
    assert _count_calls(responses, 'iamcredentials.googleapis.com') == 4


def test_backend_lazy_reimpersonation_sanitized(
    responses: _responses.RequestsMock,
) -> None:
    """Verify a failed lazy re-impersonation cannot leak raw errors.

    If the impersonated token is already expired on arrival, google-auth
    re-impersonates while authorizing the first client request, inside
    the Secret Manager fetch stage; its failures must stay sanitized.
    """
    _register_sts_success(responses)
    responses.add(
        _responses.POST,
        _IMPERSONATION_URL_TEMPLATE.format(
            service_account_email=_SERVICE_ACCOUNT_EMAIL,
        ),
        json={
            'accessToken': _IMPERSONATED_FAKE_TOKEN,
            'expireTime': '2000-01-01T00:00:00Z',
        },
    )
    _add_json_error(
        responses,
        _responses.POST,
        _IMPERSONATION_URL_TEMPLATE.format(
            service_account_email=_SERVICE_ACCOUNT_EMAIL,
        ),
        status=_HTTP_FORBIDDEN,
    )
    with pytest.raises(
        RuntimeError,
        match=r'^Could not access the secret in Google Secret Manager\.',
    ) as exc_info:
        _run_backend()
    _assert_sanitized(exc_info, forbidden=_ALL_ECHOES)
    assert _count_calls(responses, 'iamcredentials.googleapis.com') == 2


@pytest.mark.parametrize('status', (403, 400, 404))
def test_backend_access_http_error_sanitized(
    responses: _responses.RequestsMock,
    status: int,
) -> None:
    """Verify Secret Manager rejections map to the sanitized fetch error."""
    _register_exchange_success(responses)
    _add_json_error(
        responses,
        _responses.GET,
        _ACCESS_URL_TEMPLATE.format(
            secret_project=_SECRET_PROJECT,
            secret_name=_SECRET_NAME,
            secret_version=_LATEST_VERSION,
        ),
        status=status,
    )
    with pytest.raises(
        RuntimeError,
        match=r'^Could not access the secret in Google Secret Manager\.',
    ) as exc_info:
        _run_backend()
    _assert_sanitized(exc_info, forbidden=_ALL_ECHOES)
    assert _count_calls(responses, 'secretmanager.googleapis.com') == 1


@pytest.mark.parametrize('status', (503, 429, 500, 504))
def test_backend_access_transient_recover(
    responses: _responses.RequestsMock,
    status: int,
) -> None:
    """Verify transient Secret Manager statuses are retried and recover."""
    _register_exchange_success(responses)
    _add_json_error(
        responses,
        _responses.GET,
        _ACCESS_URL_TEMPLATE.format(
            secret_project=_SECRET_PROJECT,
            secret_name=_SECRET_NAME,
            secret_version=_LATEST_VERSION,
        ),
        status=status,
    )
    _register_secret_access_success(responses)
    fetched_secret = _run_backend()
    assert fetched_secret == _SECRET_VALUE
    assert _count_calls(responses, 'secretmanager.googleapis.com') == 2


def test_backend_access_exhausts_retries(
    responses: _responses.RequestsMock,
) -> None:
    """Verify a persistent transient failure is retried exactly thrice."""
    _register_exchange_success(responses)
    _add_json_error(
        responses,
        _responses.GET,
        _ACCESS_URL_TEMPLATE.format(
            secret_project=_SECRET_PROJECT,
            secret_name=_SECRET_NAME,
            secret_version=_LATEST_VERSION,
        ),
        status=_HTTP_SERVICE_UNAVAILABLE,
    )
    with pytest.raises(
        RuntimeError,
        match=r'^Could not access the secret in Google Secret Manager\.',
    ) as exc_info:
        _run_backend()
    _assert_sanitized(exc_info, forbidden=_ALL_ECHOES)
    assert _count_calls(responses, 'secretmanager.googleapis.com') == 4


def test_backend_access_transport_sanitized(
    responses: _responses.RequestsMock,
) -> None:
    """Verify fetch transport failures are retried and then sanitized."""
    _register_exchange_success(responses)
    responses.add(
        _responses.GET,
        _ACCESS_URL_TEMPLATE.format(
            secret_project=_SECRET_PROJECT,
            secret_name=_SECRET_NAME,
            secret_version=_LATEST_VERSION,
        ),
        body=_responses.ConnectionError(),
    )
    with pytest.raises(
        RuntimeError,
        match=r'^Could not access the secret in Google Secret Manager\.',
    ) as exc_info:
        _run_backend()
    _assert_sanitized(exc_info, forbidden=(_WORKLOAD_IDENTITY_TOKEN,))
    assert _count_calls(responses, 'secretmanager.googleapis.com') == 4


def test_backend_non_utf8_payload_maps_sanitized(
    responses: _responses.RequestsMock,
) -> None:
    """Verify non-text payloads are rejected without leaking contents."""
    _register_exchange_success(responses)
    binary_payload = b'\xff\xfe\x00binary\xff'
    responses.add(
        _responses.GET,
        _ACCESS_URL_TEMPLATE.format(
            secret_project=_SECRET_PROJECT,
            secret_name=_SECRET_NAME,
            secret_version=_LATEST_VERSION,
        ),
        json={
            'name': (
                f'projects/{_SECRET_PROJECT}/secrets/{_SECRET_NAME}/'
                f'versions/{_LATEST_VERSION}'
            ),
            'payload': {
                'data': base64.b64encode(binary_payload).decode(),
            },
        },
    )
    with pytest.raises(
        RuntimeError,
        match=r'^The secret payload is not valid UTF-8 text\.',
    ) as exc_info:
        _run_backend()
    _assert_sanitized(
        exc_info,
        forbidden=(binary_payload.decode('latin-1'),),
    )
