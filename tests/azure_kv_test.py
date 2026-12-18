"""Tests Azure Key Vault credential plugin."""

import io
import json
from collections.abc import Mapping

import pytest
from pytest_mock import MockerFixture

import jwt
import requests
from azure.core.exceptions import AzureError
from azure.identity import CredentialUnavailableError
from azure.keyvault.secrets import (
    KeyVaultSecret,
    SecretClient,
    SecretProperties,
)
from urllib3.response import HTTPResponse

from awx_plugins.credentials import azure_kv


_TEST_KEY = 'local-test-signing-key-32-bytes-long'
_WORKLOAD_TOKEN = jwt.encode(
    {'aud': 'https://example.vault.azure.net'},
    _TEST_KEY,
    algorithm='HS256',
)
_Request = tuple[str, str, dict[str, object]]
_HTTP_OK = 200
_HTTP_BAD_REQUEST = 400
_HTTP_UNAUTHORIZED = 401
_HTTP_FORBIDDEN = 403
_HTTP_NOT_FOUND = 404


class _FakeSecretClient(SecretClient):
    def get_secret(
        self: '_FakeSecretClient',
        name: str,
        version: str | None = None,
        *,
        out_content_type: object | None = None,
        **kwargs: object,
    ) -> KeyVaultSecret:
        props = SecretProperties()
        return KeyVaultSecret(properties=props, value='test-secret')


def test_azure_kv_invalid_env(
    mocker: MockerFixture,
) -> None:
    """Test running outside of Azure raises error.

    When credentials are incomplete (e.g., empty client ID), the code falls
    back to ManagedIdentityCredential. On a non-Azure VM, this raises
    CredentialUnavailableError. Using a fake vault URL in tests would cause
    a DNS error before the credential check, so we mock SecretClient to
    simulate the expected CredentialUnavailableError.
    """
    mock_client = mocker.patch.object(azure_kv, 'SecretClient', autospec=True)
    mock_client.return_value.get_secret.side_effect = (
        CredentialUnavailableError(
            message='ManagedIdentityCredential authentication unavailable.',
        )
    )

    error_msg = (
        'You are not operating on an Azure VM, so the Managed Identity '
        'feature is unavailable. Please provide the full Client ID, '
        'Client Secret, and Tenant ID or run the software on an Azure VM.'
    )

    with pytest.raises(
        RuntimeError,
        match=error_msg,
    ):
        azure_kv.azure_keyvault_backend(
            url='https://keyvault.test',
            client='',
            secret='client-secret',
            tenant='tenant-id',
            secret_field='secret',
            secret_version='',
        )


def test_azure_kv_dns_error() -> None:
    """Test DNS resolution error is converted to RuntimeError."""
    with pytest.raises(
        RuntimeError,
        match=r'^Failed to connect to Azure Key Vault: .',
    ):
        azure_kv.azure_keyvault_backend(
            url='https://keyvault.test',
            client='client-id',
            secret='client-secret',
            tenant='tenant-id',
            secret_field='secret',
            secret_version='',
        )


def test_azure_kv_generic_azure_error(
    mocker: MockerFixture,
) -> None:
    """Test generic AzureError is converted to RuntimeError."""
    mock_client = mocker.patch.object(azure_kv, 'SecretClient', autospec=True)
    mock_client.return_value.get_secret.side_effect = AzureError(
        message='Secret not found or access denied',
    )

    with pytest.raises(
        RuntimeError,
        match=r'^Error retrieving secret from Azure Key Vault: .',
    ):
        azure_kv.azure_keyvault_backend(
            url='https://keyvault.test',
            client='client-id',
            secret='client-secret',
            tenant='tenant-id',
            secret_field='secret',
            secret_version='',
        )


@pytest.mark.parametrize(
    ('client', 'secret', 'tenant'),
    (
        pytest.param('', '', '', id='managed-identity'),
        pytest.param(
            'client-id',
            'client-secret',
            'tenant-id',
            id='client-secret-credential',
        ),
    ),
)
def test_azure_kv_valid_auth(
    monkeypatch: pytest.MonkeyPatch,
    client: str,
    secret: str,
    tenant: str,
) -> None:
    """Test successful Azure authentication via Managed Identity and credentials."""
    monkeypatch.setattr(
        azure_kv,
        'SecretClient',
        _FakeSecretClient,
    )

    keyvault_secret = azure_kv.azure_keyvault_backend(
        url='https://keyvault.test',
        client=client,
        secret=secret,
        tenant=tenant,
        secret_field='secret',
        secret_version='',
    )
    assert keyvault_secret == 'test-secret'


def test_azure_kv_with_cloud_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test that cloud_name input field does not cause a TypeError."""
    monkeypatch.setattr(
        azure_kv,
        'SecretClient',
        _FakeSecretClient,
    )

    keyvault_secret = azure_kv.azure_keyvault_backend(
        url='https://keyvault.test',
        client='client-id',
        secret='client-secret',
        tenant='tenant-id',
        secret_field='secret',
        secret_version='',
        cloud_name='AzureCloud',
    )
    assert keyvault_secret == 'test-secret'


class _AzureService:
    """Azure HTTP boundary used by the real client in tests."""

    def __init__(self: '_AzureService') -> None:
        self.calls: list[_Request] = []
        self.token_status = _HTTP_OK
        self.secret_status = _HTTP_OK
        self.token_body: dict[str, object] | bytes | None = None
        self.failure = ''
        self.challenge_resource = 'https://vault.azure.net'

    def respond(
        self: '_AzureService',
        method: str,
        url: str,
        **kwargs: object,
    ) -> requests.Response:
        """Return responses for the Entra and Key Vault protocols."""
        self.calls.append((method, url, kwargs))
        if 'login.microsoftonline.com' in url:
            return self._entra_response(url)
        return self._vault_response(url, kwargs.get('headers'))

    def _entra_response(self: '_AzureService', url: str) -> requests.Response:
        if self.failure == 'token-connection':
            raise requests.ConnectionError('assertion-sensitive')
        if self.failure == 'invalid-json':
            return _json_response(url, _HTTP_OK, b'invalid-json')
        body: dict[str, object] | bytes = {
            'access_token': 'azure-access-token',
            'expires_in': 3600,
        }
        if self.token_status != _HTTP_OK:
            body = {
                'error': 'invalid_client',
                'error_description': f'assertion-sensitive {_WORKLOAD_TOKEN}',
            }
        if self.token_body is not None:
            body = self.token_body
        return _json_response(url, self.token_status, body)

    def _vault_response(
        self: '_AzureService',
        url: str,
        headers: object,
    ) -> requests.Response:
        if self.failure == 'vault-connection':
            raise requests.ConnectionError('assertion-sensitive')
        if self.failure == 'vault-timeout':
            raise requests.ReadTimeout('assertion-sensitive')
        if isinstance(headers, Mapping) and headers.get('Authorization'):
            body: dict[str, object] = {'value': 'vault-secret'}
            if self.secret_status != _HTTP_OK:
                body = {
                    'error': {
                        'code': 'Failure',
                        'message': 'assertion-sensitive',
                    },
                }
            return _json_response(url, self.secret_status, body)
        response = _json_response(
            url,
            _HTTP_UNAUTHORIZED,
            {
                'error': {
                    'code': 'Unauthorized',
                    'message': 'Authentication required',
                },
            },
        )
        response.headers['WWW-Authenticate'] = (
            'Bearer authorization="https://login.microsoftonline.com/tenant-id", '
            f'resource="{self.challenge_resource}"'
        )
        return response


def _json_response(
    url: str,
    status: int,
    body: dict[str, object] | bytes,
) -> requests.Response:
    response = requests.Response()
    response.url = url
    response.status_code = status
    response.headers['Content-Type'] = 'application/json'
    response.raw = HTTPResponse(
        body=io.BytesIO(
            body if isinstance(body, bytes) else json.dumps(body).encode(),
        ),
        status=status,
        preload_content=False,
    )
    return response


@pytest.fixture
def azure_service(monkeypatch: pytest.MonkeyPatch) -> _AzureService:
    """Intercept Azure HTTP requests while exercising the real SDK clients."""
    service = _AzureService()

    def request(
        session: requests.Session,
        method: str,
        url: str,
        **kwargs: object,
    ) -> requests.Response:
        return service.respond(method, url, **kwargs)

    monkeypatch.setattr(requests.Session, 'request', request)
    return service


@pytest.mark.parametrize(
    ('version', 'secret_path'),
    (
        pytest.param('', '/secrets/example/', id='latest'),
        pytest.param(
            'version-1',
            '/secrets/example/version-1',
            id='versioned',
        ),
    ),
)
def test_azure_oidc_lookup(
    azure_service: _AzureService,
    version: str,
    secret_path: str,
) -> None:
    """Exchange the workload JWT and retrieve the requested secret version."""
    secret = azure_kv.azure_keyvault_oidc_backend(
        url='https://example.vault.azure.net',
        tenant='tenant-id',
        client='client-id',
        workload_identity_token=_WORKLOAD_TOKEN,
        secret_field='example',
        secret_version=version,
    )

    token_request = next(
        request
        for request in azure_service.calls
        if request[0].upper() == 'POST'
    )
    assert secret == 'vault-secret'
    assert secret_path in azure_service.calls[-1][1]
    assert (
        token_request[1]
        == 'https://login.microsoftonline.com/tenant-id/oauth2/v2.0/token'
    )
    assert token_request[2]['data'] == {
        'client_id': 'client-id',
        'client_assertion': _WORKLOAD_TOKEN,
        'client_assertion_type': 'urn:ietf:params:oauth:client-assertion-type:jwt-bearer',
        'grant_type': 'client_credentials',
        'scope': 'https://vault.azure.net/.default',
    }
    assert token_request[2]['allow_redirects'] is False


def test_azure_oidc_missing_workload_token(
    azure_service: _AzureService,
) -> None:
    """Fail closed rather than falling back to a static or managed identity."""
    with pytest.raises(
        RuntimeError,
        match=r'^An AAP workload identity token is required\.$',
    ):
        azure_kv.azure_keyvault_oidc_backend(
            url='https://example.vault.azure.net',
            tenant='tenant-id',
            client='client-id',
            secret_field='example',
        )
    assert not azure_service.calls


@pytest.mark.parametrize(
    'audience',
    (
        None,
        'https://other.vault.azure.net',
        ['https://example.vault.azure.net', 'https://other.vault.azure.net'],
        42,
    ),
)
def test_azure_oidc_handles_rejected_audience(
    azure_service: _AzureService,
    audience: object,
) -> None:
    """Surface a simulated Entra rejection of an assertion's audience."""
    azure_service.token_status = _HTTP_BAD_REQUEST
    assertion = jwt.encode({'aud': audience}, _TEST_KEY, algorithm='HS256')
    with pytest.raises(
        RuntimeError,
        match='Azure workload identity authentication failed',
    ):
        azure_kv.azure_keyvault_oidc_backend(
            url='https://example.vault.azure.net',
            tenant='tenant-id',
            client='client-id',
            workload_identity_token=assertion,
            secret_field='example',
        )
    token_request = next(
        request
        for request in azure_service.calls
        if request[0].upper() == 'POST'
    )
    token_payload = token_request[2]['data']
    assert isinstance(token_payload, dict)
    assert token_payload['client_assertion'] == assertion


def test_azure_oidc_handles_invalid_assertion(
    azure_service: _AzureService,
) -> None:
    """Surface a simulated Entra rejection of a malformed assertion."""
    azure_service.token_status = _HTTP_BAD_REQUEST
    with pytest.raises(
        RuntimeError,
        match='Azure workload identity authentication failed',
    ):
        azure_kv.azure_keyvault_oidc_backend(
            url='https://example.vault.azure.net',
            tenant='tenant-id',
            client='client-id',
            workload_identity_token='malformed-assertion',
            secret_field='example',
        )
    token_request = next(
        request
        for request in azure_service.calls
        if request[0].upper() == 'POST'
    )
    token_payload = token_request[2]['data']
    assert isinstance(token_payload, dict)
    assert token_payload['client_assertion'] == 'malformed-assertion'


def test_azure_oidc_accepts_single_audience_list(
    azure_service: _AzureService,
) -> None:
    """Retrieve a secret when the assertion has a single-item audience list."""
    assertion = jwt.encode(
        {'aud': ['https://example.vault.azure.net']},
        _TEST_KEY,
        algorithm='HS256',
    )
    secret = azure_kv.azure_keyvault_oidc_backend(
        url='https://example.vault.azure.net',
        tenant='tenant-id',
        client='client-id',
        workload_identity_token=assertion,
        secret_field='example',
    )
    assert secret == 'vault-secret'


@pytest.mark.parametrize(
    ('token_status', 'secret_status', 'message'),
    (
        pytest.param(
            _HTTP_BAD_REQUEST,
            _HTTP_OK,
            'Azure workload identity authentication failed',
            id='federation',
        ),
        pytest.param(
            _HTTP_OK,
            _HTTP_UNAUTHORIZED,
            'Azure workload identity authentication failed',
            id='vault-unauthorized',
        ),
        pytest.param(
            _HTTP_OK,
            _HTTP_FORBIDDEN,
            'Access to the Azure Key Vault secret was denied',
            id='forbidden',
        ),
        pytest.param(
            _HTTP_OK,
            _HTTP_NOT_FOUND,
            'Azure Key Vault secret or version was not found',
            id='missing',
        ),
        pytest.param(
            _HTTP_OK,
            _HTTP_BAD_REQUEST,
            'Azure Key Vault secret lookup failed',
            id='invalid-request',
        ),
    ),
)
def test_azure_oidc_errors_are_sanitized(
    azure_service: _AzureService,
    caplog: pytest.LogCaptureFixture,
    token_status: int,
    secret_status: int,
    message: str,
) -> None:
    """Report federation and vault failures without the assertion in the traceback."""
    azure_service.token_status = token_status
    azure_service.secret_status = secret_status
    with pytest.raises(RuntimeError, match=message) as error:
        azure_kv.azure_keyvault_oidc_backend(
            url='https://example.vault.azure.net',
            tenant='tenant-id',
            client='client-id',
            workload_identity_token=_WORKLOAD_TOKEN,
            secret_field='example',
        )
    assert 'assertion-sensitive' not in str(error.value)
    assert _WORKLOAD_TOKEN not in str(error.value)
    assert error.value.__suppress_context__
    assert 'assertion-sensitive' not in caplog.text
    assert _WORKLOAD_TOKEN not in caplog.text


@pytest.mark.parametrize(
    ('token_body', 'expected'),
    (
        pytest.param(
            {
                'error': 'invalid_client',
                'error_description': 'AADSTS5002723: No signing key ID was provided.',
            },
            'AADSTS5002723: No signing key ID was provided.',
            id='json',
        ),
        pytest.param(
            b'Azure token request failed.',
            'Azure token request failed.',
            id='text',
        ),
    ),
)
def test_azure_oidc_reports_entra_failure_details(
    azure_service: _AzureService,
    token_body: dict[str, object] | bytes,
    expected: str,
) -> None:
    """Include the Entra status and response in authentication failures."""
    azure_service.token_status = _HTTP_BAD_REQUEST
    azure_service.token_body = token_body
    with pytest.raises(
        RuntimeError,
        match=r'Azure workload identity authentication failed.*400',
    ) as error:
        azure_kv.azure_keyvault_oidc_backend(
            url='https://example.vault.azure.net',
            tenant='tenant-id',
            client='client-id',
            workload_identity_token=_WORKLOAD_TOKEN,
            secret_field='example',
        )
    assert expected in str(error.value)


@pytest.mark.parametrize(
    'assertion',
    (
        pytest.param(_WORKLOAD_TOKEN, id='workload-token'),
        pytest.param('invalid"assertion', id='escaped-assertion'),
    ),
)
def test_azure_oidc_omits_assertion_response(
    azure_service: _AzureService,
    assertion: str,
) -> None:
    """Do not disclose a response that may include a workload assertion."""
    azure_service.token_status = _HTTP_BAD_REQUEST
    azure_service.token_body = {
        'error': 'invalid_client',
        'error_description': f'assertion-sensitive {assertion}',
    }
    with pytest.raises(
        RuntimeError,
        match=r'HTTP 400: \[response omitted\]',
    ) as error:
        azure_kv.azure_keyvault_oidc_backend(
            url='https://example.vault.azure.net',
            tenant='tenant-id',
            client='client-id',
            workload_identity_token=assertion,
            secret_field='example',
        )
    assert assertion not in str(error.value)


def test_azure_oidc_omits_json_escaped_assertions(
    azure_service: _AzureService,
) -> None:
    """Do not disclose an assertion escaped in an Entra JSON response."""
    azure_service.token_status = _HTTP_BAD_REQUEST
    assertion = _WORKLOAD_TOKEN
    escaped_assertion = assertion.replace('.', r'\u002e')
    azure_service.token_body = (
        f'{{"error_description": "{escaped_assertion}"}}'.encode()
    )
    with pytest.raises(RuntimeError, match=r'HTTP 400: \[response omitted\]'):
        azure_kv.azure_keyvault_oidc_backend(
            url='https://example.vault.azure.net',
            tenant='tenant-id',
            client='client-id',
            workload_identity_token=assertion,
            secret_field='example',
        )


def test_azure_oidc_schema() -> None:
    """Expose the controller token contract without static credential fields."""
    inputs = azure_kv.azure_keyvault_oidc_plugin.inputs
    fields = {field['id']: field for field in inputs['fields']}
    assert set(fields) == {
        'url',
        'tenant',
        'client',
        'workload_identity_token',
    }
    assert fields['workload_identity_token']['internal'] is True
    assert fields['workload_identity_token']['secret'] is True
    assert 'workload_identity_token' not in inputs['required']


@pytest.mark.parametrize(
    'tenant',
    ('', '..', 'tenant/path', 'tenant.example.com/extra'),
)
def test_azure_oidc_invalid_tenant(
    azure_service: _AzureService,
    tenant: str,
) -> None:
    """Reject tenant values that cannot identify an Entra tenant."""
    with pytest.raises(
        RuntimeError,
        match=r'^A valid Microsoft Entra tenant is required\.$',
    ):
        azure_kv.azure_keyvault_oidc_backend(
            url='https://example.vault.azure.net',
            tenant=tenant,
            client='client-id',
            workload_identity_token=_WORKLOAD_TOKEN,
            secret_field='example',
        )
    assert not azure_service.calls


@pytest.mark.parametrize(
    'token_body',
    (
        pytest.param({}, id='missing-token'),
        pytest.param(
            {'access_token': '', 'expires_in': 3600},
            id='empty-token',
        ),
        pytest.param(
            {'access_token': 'token', 'expires_in': 0},
            id='expired-token',
        ),
        pytest.param(
            {'access_token': 'token', 'expires_in': 'invalid'},
            id='invalid-expiry',
        ),
    ),
)
def test_azure_oidc_invalid_token_response(
    azure_service: _AzureService,
    token_body: dict[str, object],
) -> None:
    """Reject malformed token responses rather than accessing the vault."""
    azure_service.token_body = token_body
    with pytest.raises(
        RuntimeError,
        match='Microsoft Entra ID returned an invalid token response',
    ):
        azure_kv.azure_keyvault_oidc_backend(
            url='https://example.vault.azure.net',
            tenant='tenant-id',
            client='client-id',
            workload_identity_token=_WORKLOAD_TOKEN,
            secret_field='example',
        )


def test_azure_oidc_invalid_json(azure_service: _AzureService) -> None:
    """Reject an Entra token response that is not JSON."""
    azure_service.failure = 'invalid-json'
    with pytest.raises(
        RuntimeError,
        match='Microsoft Entra ID returned an invalid token response',
    ):
        azure_kv.azure_keyvault_oidc_backend(
            url='https://example.vault.azure.net',
            tenant='tenant-id',
            client='client-id',
            workload_identity_token=_WORKLOAD_TOKEN,
            secret_field='example',
        )


def test_azure_oidc_network_failure(
    azure_service: _AzureService,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Sanitize network errors from the Entra token endpoint."""
    azure_service.failure = 'token-connection'
    with pytest.raises(
        RuntimeError,
        match='Failed to connect to Microsoft Entra ID',
    ) as error:
        azure_kv.azure_keyvault_oidc_backend(
            url='https://example.vault.azure.net',
            tenant='tenant-id',
            client='client-id',
            workload_identity_token=_WORKLOAD_TOKEN,
            secret_field='example',
        )
    assert 'assertion-sensitive' not in str(error.value)
    assert error.value.__suppress_context__
    assert 'assertion-sensitive' not in caplog.text


def test_azure_oidc_vault_network_failure(
    azure_service: _AzureService,
) -> None:
    """Sanitize connection errors when reaching the Key Vault endpoint."""
    azure_service.failure = 'vault-connection'
    with pytest.raises(
        RuntimeError,
        match='Failed to connect to Azure Key Vault',
    ) as error:
        azure_kv.azure_keyvault_oidc_backend(
            url='https://example.vault.azure.net',
            tenant='tenant-id',
            client='client-id',
            workload_identity_token=_WORKLOAD_TOKEN,
            secret_field='example',
        )
    assert 'assertion-sensitive' not in str(error.value)
    assert error.value.__suppress_context__


def test_azure_oidc_vault_read_timeout(azure_service: _AzureService) -> None:
    """Sanitize errors when a Key Vault response times out."""
    azure_service.failure = 'vault-timeout'
    with pytest.raises(
        RuntimeError,
        match='Azure Key Vault secret lookup failed',
    ) as error:
        azure_kv.azure_keyvault_oidc_backend(
            url='https://example.vault.azure.net',
            tenant='tenant-id',
            client='client-id',
            workload_identity_token=_WORKLOAD_TOKEN,
            secret_field='example',
        )
    assert 'assertion-sensitive' not in str(error.value)
    assert error.value.__suppress_context__


def test_azure_oidc_rejects_unexpected_scope(
    azure_service: _AzureService,
) -> None:
    """Reject a vault challenge requesting a broader Azure resource scope."""
    azure_service.challenge_resource = 'https://azure.net'
    with pytest.raises(
        RuntimeError,
        match='Unexpected Azure Key Vault token scope',
    ):
        azure_kv.azure_keyvault_oidc_backend(
            url='https://scope-check.vault.azure.net',
            tenant='tenant-id',
            client='client-id',
            workload_identity_token=jwt.encode(
                {'aud': 'https://scope-check.vault.azure.net'},
                _TEST_KEY,
                algorithm='HS256',
            ),
            secret_field='example',
        )
    assert not any(
        'login.microsoftonline.com' in request[1]
        for request in azure_service.calls
    )
