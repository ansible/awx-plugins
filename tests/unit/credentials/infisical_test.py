"""Tests for the Infisical credential plugins.

The stubbed HTTP exchanges follow the Infisical API reference:

* https://infisical.com/docs/api-reference/endpoints/universal-auth/login
* https://infisical.com/docs/api-reference/endpoints/secrets/read
* https://infisical.com/docs/api-reference/endpoints/universal-auth/revoke-access-token
"""

from __future__ import annotations

import typing as _t
from http import HTTPStatus

import pytest

import requests
from responses import RequestsMock, matchers

from awx_plugins.credentials import infisical


if _t.TYPE_CHECKING:
    import pathlib

    from awx_plugins.credentials._private_api._types import CredentialPlugin


INFISICAL_URL = 'https://infisical.example.com'
LOGIN_URL_PREFIX = f'{INFISICAL_URL}/api/v1/auth'
REVOKE_URL = f'{INFISICAL_URL}/api/v1/auth/token/revoke'
SECRET_URL = f'{INFISICAL_URL}/api/v4/secrets/DB_PASSWORD'

ACCESS_TOKEN = 'the-access-token'
ACCESS_TOKEN_TTL_SECONDS = 7200
PRE_ISSUED_TOKEN = 'the-pre-issued-token'
IDENTITY_ID = 'f6f5e2d7-3b1c-4a9e-8d2f-1c3b5a7e9d0f'
WORKLOAD_IDENTITY_TOKEN = 'the-workload-identity-jwt'
SECRET_VALUE = 'the-secret-value'

lookup_metadata = {
    'project_id': 'c0ffee00-1234-4abc-9def-00000000c0de',
    'environment': 'prod',
    'secret_name': 'DB_PASSWORD',
}
default_secret_query = {
    'projectId': lookup_metadata['project_id'],
    'environment': lookup_metadata['environment'],
    'secretPath': '/',
}


def _stub_login(
    responses: RequestsMock,
    auth_method: str,
    login_body: dict[str, str],
) -> None:
    """Stub the machine identity login endpoint."""
    responses.post(
        f'{LOGIN_URL_PREFIX}/{auth_method}/login',
        json={
            'accessToken': ACCESS_TOKEN,
            'expiresIn': ACCESS_TOKEN_TTL_SECONDS,
            'accessTokenMaxTTL': ACCESS_TOKEN_TTL_SECONDS,
            'tokenType': 'Bearer',
        },
        match=(matchers.json_params_matcher(login_body),),
    )


def _stub_secret(
    responses: RequestsMock,
    *,
    bearer_token: str = ACCESS_TOKEN,
    query: dict[str, str] | None = None,
) -> None:
    """Stub the secret retrieval endpoint."""
    responses.get(
        SECRET_URL,
        json={
            'secret': {
                'secretKey': lookup_metadata['secret_name'],
                'secretValue': SECRET_VALUE,
            },
        },
        match=(
            matchers.query_param_matcher(query or default_secret_query),
            matchers.header_matcher(
                {'Authorization': f'Bearer {bearer_token}'},
            ),
        ),
    )


def _stub_revoke(responses: RequestsMock) -> None:
    """Stub the access token revocation endpoint."""
    responses.post(
        REVOKE_URL,
        json={'message': 'Success'},
        match=(matchers.json_params_matcher({'accessToken': ACCESS_TOKEN}),),
    )


def test_universal_auth_lookup(responses: RequestsMock) -> None:
    """Check that Universal Auth logs in, looks up and revokes the token."""
    _stub_login(
        responses,
        'universal-auth',
        {'clientId': 'the-client-id', 'clientSecret': 'the-client-secret'},
    )
    _stub_secret(responses)
    _stub_revoke(responses)

    secret_value = infisical.infisical_secrets_backend(
        url=INFISICAL_URL,
        client_id='the-client-id',
        client_secret='the-client-secret',
        **lookup_metadata,
    )

    assert secret_value == SECRET_VALUE
    assert responses.calls[-1].request.url == REVOKE_URL


def test_pre_issued_token_lookup(responses: RequestsMock) -> None:
    """Check that a pre-issued token is used as is and never revoked."""
    _stub_secret(responses, bearer_token=PRE_ISSUED_TOKEN)

    secret_value = infisical.infisical_secrets_backend(
        url=f'{INFISICAL_URL}/',
        token=PRE_ISSUED_TOKEN,
        **lookup_metadata,
    )

    assert secret_value == SECRET_VALUE
    assert [call.request.url for call in responses.calls] == [
        (
            f'{SECRET_URL}?projectId={default_secret_query["projectId"]}'
            '&environment=prod&secretPath=%2F'
        ),
    ]


@pytest.mark.parametrize(
    ('login_inputs', 'auth_method', 'login_body'),
    (
        pytest.param(
            {
                'identity_id': IDENTITY_ID,
                'workload_identity_token': WORKLOAD_IDENTITY_TOKEN,
            },
            'oidc-auth',
            {'identityId': IDENTITY_ID, 'jwt': WORKLOAD_IDENTITY_TOKEN},
            id='workload-identity-default-oidc-auth',
        ),
        pytest.param(
            {
                'identity_id': IDENTITY_ID,
                'workload_identity_token': WORKLOAD_IDENTITY_TOKEN,
                'auth_method': 'jwt-auth',
            },
            'jwt-auth',
            {'identityId': IDENTITY_ID, 'jwt': WORKLOAD_IDENTITY_TOKEN},
            id='workload-identity-jwt-auth',
        ),
        pytest.param(
            {
                'identity_id': IDENTITY_ID,
                'client_cert_public': 'the-client-certificate',
                'client_cert_private': 'the-client-certificate-key',
            },
            'tls-cert-auth',
            {'identityId': IDENTITY_ID},
            id='tls-cert-auth',
        ),
        pytest.param(
            {
                'client_id': 'the-client-id',
                'client_secret': 'the-client-secret',
                'organization_slug': 'the-org',
            },
            'universal-auth',
            {
                'clientId': 'the-client-id',
                'clientSecret': 'the-client-secret',
                'organizationSlug': 'the-org',
            },
            id='universal-auth-scoped-to-org',
        ),
    ),
)
def test_machine_identity_login(
    responses: RequestsMock,
    login_inputs: dict[str, str],
    auth_method: str,
    login_body: dict[str, str],
) -> None:
    """Check that the inputs select the documented login request."""
    _stub_login(responses, auth_method, login_body)
    _stub_secret(responses)
    _stub_revoke(responses)

    secret_value = infisical.infisical_secrets_backend(
        url=INFISICAL_URL,
        **login_inputs,
        **lookup_metadata,
    )

    assert secret_value == SECRET_VALUE


def test_kubernetes_auth_lookup(
    responses: RequestsMock,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    """Check that an identity ID alone logs in with the pod's SA token."""
    service_account_jwt_path = tmp_path / 'token'
    service_account_jwt_path.write_text('the-service-account-jwt\n')
    monkeypatch.setattr(
        infisical,
        '_KUBERNETES_SERVICE_ACCOUNT_JWT_PATH',
        service_account_jwt_path,
    )
    _stub_login(
        responses,
        'kubernetes-auth',
        {'identityId': IDENTITY_ID, 'jwt': 'the-service-account-jwt'},
    )
    _stub_secret(responses)
    _stub_revoke(responses)

    secret_value = infisical.infisical_secrets_backend(
        url=INFISICAL_URL,
        identity_id=IDENTITY_ID,
        **lookup_metadata,
    )

    assert secret_value == SECRET_VALUE


def test_secret_path_and_version_lookup(responses: RequestsMock) -> None:
    """Check that the folder path and the version reach the query string."""
    _stub_secret(
        responses,
        bearer_token=PRE_ISSUED_TOKEN,
        query={**default_secret_query, 'secretPath': '/db/', 'version': '3'},
    )

    secret_value = infisical.infisical_secrets_backend(
        url=INFISICAL_URL,
        token=PRE_ISSUED_TOKEN,
        secret_path='/db/',
        secret_version='3',
        **lookup_metadata,
    )

    assert secret_value == SECRET_VALUE


def test_missing_auth_inputs() -> None:
    """Check that a lookup without any authentication inputs is rejected."""
    expected_error_msg = (
        r'^Access Token, Universal Auth, Kubernetes Auth, TLS Certificate '
        r'Auth or workload identity authentication parameters must be set$'
    )
    with pytest.raises(ValueError, match=expected_error_msg):
        infisical.infisical_secrets_backend(
            url=INFISICAL_URL,
            **lookup_metadata,
        )


def test_failed_lookup_revokes_token(responses: RequestsMock) -> None:
    """Check that the token is revoked even when the lookup fails."""
    _stub_login(
        responses,
        'universal-auth',
        {'clientId': 'the-client-id', 'clientSecret': 'the-client-secret'},
    )
    responses.get(
        SECRET_URL,
        status=HTTPStatus.NOT_FOUND,
        json={'statusCode': HTTPStatus.NOT_FOUND, 'message': 'Not found'},
    )
    _stub_revoke(responses)

    with pytest.raises(
        requests.HTTPError,
        match=r'^404 Client Error: Not Found for url: ',
    ):
        infisical.infisical_secrets_backend(
            url=INFISICAL_URL,
            client_id='the-client-id',
            client_secret='the-client-secret',
            **lookup_metadata,
        )

    assert responses.calls[-1].request.url == REVOKE_URL


@pytest.mark.parametrize(
    ('plugin', 'field_type', 'expected_ids'),
    (
        pytest.param(
            infisical.infisical_secrets_plugin,
            'fields',
            [
                'url',
                'cacert',
                'token',
                'client_id',
                'client_secret',
                'identity_id',
                'client_cert_public',
                'client_cert_private',
                'organization_slug',
            ],
            id='secrets-fields',
        ),
        pytest.param(
            infisical.infisical_secrets_plugin,
            'metadata',
            [
                'project_id',
                'environment',
                'secret_path',
                'secret_name',
                'secret_version',
            ],
            id='secrets-metadata',
        ),
        pytest.param(
            infisical.infisical_secrets_oidc_plugin,
            'fields',
            [
                'url',
                'cacert',
                'identity_id',
                'auth_method',
                'organization_slug',
                'workload_identity_token',
            ],
            id='secrets-oidc-fields',
        ),
        pytest.param(
            infisical.infisical_secrets_oidc_plugin,
            'metadata',
            [
                'project_id',
                'environment',
                'secret_path',
                'secret_name',
                'secret_version',
            ],
            id='secrets-oidc-metadata',
        ),
    ),
)
def test_plugin_input_ids(
    plugin: CredentialPlugin,
    field_type: _t.Literal['fields', 'metadata'],
    expected_ids: list[str],
) -> None:
    """Verify plugin input fields/metadata are present with expected IDs."""
    actual_ids = [field['id'] for field in plugin.inputs[field_type]]
    assert actual_ids == expected_ids


@pytest.mark.parametrize(
    ('plugin', 'expected_required'),
    (
        pytest.param(
            infisical.infisical_secrets_plugin,
            ['url', 'project_id', 'environment', 'secret_name'],
            id='secrets',
        ),
        pytest.param(
            infisical.infisical_secrets_oidc_plugin,
            ['url', 'identity_id', 'project_id', 'environment', 'secret_name'],
            id='secrets-oidc',
        ),
    ),
)
def test_plugin_required_inputs(
    plugin: CredentialPlugin,
    expected_required: list[str],
) -> None:
    """Verify the inputs AWX has to insist on before linking a secret."""
    assert plugin.inputs['required'] == expected_required


def test_oidc_plugin_internal_field() -> None:
    """Verify the OIDC plugin exposes only the AWX-populated token field."""
    internal_fields = [
        field
        for field in infisical.infisical_secrets_oidc_plugin.inputs['fields']
        if field.get('internal')
    ]
    assert internal_fields == [infisical.workload_identity_token_field]
    assert infisical.workload_identity_token_field['secret'] is True


def test_non_oidc_plugin_has_no_internal_fields() -> None:
    """Verify the plain plugin never expects AWX-populated fields."""
    internal_fields = [
        field
        for field in infisical.infisical_secrets_plugin.inputs['fields']
        if field.get('internal')
    ]
    assert internal_fields == []
