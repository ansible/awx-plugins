"""Tests for the Infisical SSH certificate credential plugins.

The stubbed HTTP exchanges follow the Infisical API reference:

* https://infisical.com/docs/api-reference/endpoints/universal-auth/login
* https://infisical.com/docs/api-reference/endpoints/dynamic-secrets/create-lease
* https://infisical.com/docs/api-reference/endpoints/universal-auth/revoke-access-token
"""

from __future__ import annotations

import time
import typing as _t
import uuid

import pytest

from responses import RequestsMock, matchers

from awx_plugins.credentials import infisical_ssh


if _t.TYPE_CHECKING:
    from awx_plugins.credentials._private_api._types import CredentialPlugin


INFISICAL_URL = 'https://infisical.example.com'
LOGIN_URL = f'{INFISICAL_URL}/api/v1/auth/universal-auth/login'
REVOKE_URL = f'{INFISICAL_URL}/api/v1/auth/token/revoke'
LEASE_URL = f'{INFISICAL_URL}/api/v1/dynamic-secrets/leases'

ACCESS_TOKEN = 'the-access-token'
ACCESS_TOKEN_TTL_SECONDS = 7200
PRIVATE_KEY = 'the-private-key'
SIGNED_CERTIFICATE = 'ssh-ed25519-cert-v01@openssh.com AAAA the-certificate'
ANOTHER_PRIVATE_KEY = 'another-private-key'
LEASE_REUSE_SECONDS = 60

universal_auth_inputs = {
    'url': INFISICAL_URL,
    'client_id': 'the-client-id',
    'client_secret': 'the-client-secret',
}
lease_metadata = {
    'project_slug': 'the-project',
    'environment': 'prod',
    'principals': 'ubuntu, deploy',
}
expected_lease_body = {
    'dynamicSecretName': '',
    'projectSlug': 'the-project',
    'environmentSlug': 'prod',
    'path': '/',
    'config': {'principals': ['ubuntu', 'deploy']},
}


@pytest.fixture
def dynamic_secret_name() -> str:
    """Return a dynamic secret name unseen by earlier lease reuse."""
    return uuid.uuid4().hex


def _stub_universal_auth(responses: RequestsMock) -> None:
    """Stub the Universal Auth login and the token revocation endpoints."""
    responses.post(
        LOGIN_URL,
        json={
            'accessToken': ACCESS_TOKEN,
            'expiresIn': ACCESS_TOKEN_TTL_SECONDS,
            'accessTokenMaxTTL': ACCESS_TOKEN_TTL_SECONDS,
            'tokenType': 'Bearer',
        },
    )
    responses.post(REVOKE_URL, json={'message': 'Success'})


def _stub_lease(
    responses: RequestsMock,
    lease_body: dict[str, object],
    *,
    private_key: str = PRIVATE_KEY,
) -> None:
    """Stub the dynamic secret lease creation endpoint."""
    responses.post(
        LEASE_URL,
        json={
            'lease': {'id': uuid.uuid4().hex, 'expireAt': '2026-12-01'},
            'dynamicSecret': {'name': lease_body['dynamicSecretName']},
            'data': {
                'PRIVATE_KEY': private_key,
                'SIGNED_KEY': SIGNED_CERTIFICATE,
            },
        },
        match=(
            matchers.json_params_matcher(lease_body),
            matchers.header_matcher(
                {'Authorization': f'Bearer {ACCESS_TOKEN}'},
            ),
        ),
    )


def test_key_and_certificate_share_lease(
    responses: RequestsMock,
    dynamic_secret_name: str,
) -> None:
    """Check that both outputs of a key pair come from a single lease."""
    _stub_universal_auth(responses)
    _stub_lease(
        responses,
        {**expected_lease_body, 'dynamicSecretName': dynamic_secret_name},
    )

    private_key = infisical_ssh.infisical_ssh_backend(
        dynamic_secret_name=dynamic_secret_name,
        lease_output='private_key',
        **universal_auth_inputs,
        **lease_metadata,
    )
    signed_certificate = infisical_ssh.infisical_ssh_backend(
        dynamic_secret_name=dynamic_secret_name,
        lease_output='signed_certificate',
        **universal_auth_inputs,
        **lease_metadata,
    )

    assert private_key == PRIVATE_KEY
    assert signed_certificate == SIGNED_CERTIFICATE
    responses.assert_call_count(LEASE_URL, 1)


def test_lease_ttl_and_path(
    responses: RequestsMock,
    dynamic_secret_name: str,
) -> None:
    """Check that the folder path and the TTL reach the lease request."""
    _stub_universal_auth(responses)
    _stub_lease(
        responses,
        {
            **expected_lease_body,
            'dynamicSecretName': dynamic_secret_name,
            'path': '/ssh',
            'ttl': '30m',
        },
    )

    private_key = infisical_ssh.infisical_ssh_backend(
        dynamic_secret_name=dynamic_secret_name,
        lease_output='private_key',
        secret_path='/ssh',
        ttl='30m',
        **universal_auth_inputs,
        **lease_metadata,
    )

    assert private_key == PRIVATE_KEY


def test_lease_reuse_expires(
    responses: RequestsMock,
    monkeypatch: pytest.MonkeyPatch,
    dynamic_secret_name: str,
) -> None:
    """Check that a lease is only reused within the reuse window."""
    clock = {'now': 1000.0}
    monkeypatch.setattr(time, 'monotonic', lambda: clock['now'])
    _stub_universal_auth(responses)
    _stub_universal_auth(responses)
    lease_body: dict[str, object] = {
        **expected_lease_body,
        'dynamicSecretName': dynamic_secret_name,
    }
    _stub_lease(responses, lease_body)
    _stub_lease(responses, lease_body, private_key=ANOTHER_PRIVATE_KEY)

    first_private_key = infisical_ssh.infisical_ssh_backend(
        dynamic_secret_name=dynamic_secret_name,
        lease_output='private_key',
        **universal_auth_inputs,
        **lease_metadata,
    )
    clock['now'] += LEASE_REUSE_SECONDS + 1
    second_private_key = infisical_ssh.infisical_ssh_backend(
        dynamic_secret_name=dynamic_secret_name,
        lease_output='private_key',
        **universal_auth_inputs,
        **lease_metadata,
    )

    assert first_private_key == PRIVATE_KEY
    assert second_private_key == ANOTHER_PRIVATE_KEY
    responses.assert_call_count(LEASE_URL, 2)


def test_unknown_lease_output(dynamic_secret_name: str) -> None:
    """Check that an unknown lease output is rejected before any request."""
    with pytest.raises(
        ValueError,
        match=r'^Lease Output must be one of private_key, signed_certificate$',
    ):
        infisical_ssh.infisical_ssh_backend(
            dynamic_secret_name=dynamic_secret_name,
            lease_output='public_key',
            **universal_auth_inputs,
            **lease_metadata,
        )


@pytest.mark.parametrize(
    ('plugin', 'field_type', 'expected_ids'),
    (
        pytest.param(
            infisical_ssh.infisical_ssh_plugin,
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
            id='ssh-fields',
        ),
        pytest.param(
            infisical_ssh.infisical_ssh_plugin,
            'metadata',
            [
                'project_slug',
                'environment',
                'secret_path',
                'dynamic_secret_name',
                'principals',
                'ttl',
                'lease_output',
            ],
            id='ssh-metadata',
        ),
        pytest.param(
            infisical_ssh.infisical_ssh_oidc_plugin,
            'fields',
            [
                'url',
                'cacert',
                'identity_id',
                'auth_method',
                'organization_slug',
                'workload_identity_token',
            ],
            id='ssh-oidc-fields',
        ),
        pytest.param(
            infisical_ssh.infisical_ssh_oidc_plugin,
            'metadata',
            [
                'project_slug',
                'environment',
                'secret_path',
                'dynamic_secret_name',
                'principals',
                'ttl',
                'lease_output',
            ],
            id='ssh-oidc-metadata',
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
            infisical_ssh.infisical_ssh_plugin,
            [
                'url',
                'project_slug',
                'environment',
                'dynamic_secret_name',
                'principals',
                'lease_output',
            ],
            id='ssh',
        ),
        pytest.param(
            infisical_ssh.infisical_ssh_oidc_plugin,
            [
                'url',
                'identity_id',
                'project_slug',
                'environment',
                'dynamic_secret_name',
                'principals',
                'lease_output',
            ],
            id='ssh-oidc',
        ),
    ),
)
def test_plugin_required_inputs(
    plugin: CredentialPlugin,
    expected_required: list[str],
) -> None:
    """Verify the inputs AWX has to insist on before linking a field."""
    assert plugin.inputs['required'] == expected_required


def test_lease_output_choices() -> None:
    """Verify the lease output metadata only offers the known outputs."""
    assert infisical_ssh.lease_output_metadata['choices'] == [
        'private_key',
        'signed_certificate',
    ]
    assert infisical_ssh.lease_output_metadata['default'] == 'private_key'
