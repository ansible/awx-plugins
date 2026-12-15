"""Infisical credential plugins.

The plugins look up secrets stored in `Infisical <https://infisical.com>`_
on behalf of AWX credentials, authenticating as a machine identity.
"""

from __future__ import annotations

import contextlib as _ctx
import pathlib
import typing as _t
from urllib.parse import quote

from awx_plugins.interfaces._temporary_private_django_api import (  # noqa: WPS436
    gettext_noop as _,
)

import requests
from requests.adapters import HTTPAdapter

from ._private_api import _fs, _http_responses, _types


if _t.TYPE_CHECKING:
    from collections.abc import Iterator, Mapping


_REQUEST_TIMEOUT_SECONDS = 30
_MAX_CONNECTION_RETRIES = 5
_KUBERNETES_SERVICE_ACCOUNT_JWT_PATH = pathlib.Path(
    '/var/run/secrets/kubernetes.io/serviceaccount/token',
)
_DEFAULT_WORKLOAD_IDENTITY_AUTH_METHOD = 'oidc-auth'


url_field: _types.FieldDict = {
    'id': 'url',
    'label': _('Server URL'),
    'type': 'string',
    'format': 'url',
    'default': 'https://app.infisical.com',
    'help_text': _(
        'The URL of the Infisical instance, e.g. https://app.infisical.com '
        '(US cloud), https://eu.infisical.com (EU cloud) or the URL of a '
        'self-hosted instance.',
    ),
}

cacert_field: _types.FieldDict = {
    'id': 'cacert',
    'label': _('CA Certificate'),
    'type': 'string',
    'multiline': True,
    'help_text': _(
        'The CA certificate used to verify the SSL certificate of '
        'the Infisical server',
    ),
}

token_field: _types.FieldDict = {
    'id': 'token',
    'label': _('Access Token'),
    'type': 'string',
    'secret': True,
    'help_text': _(
        'A pre-issued machine identity access token (Token Auth). '
        'When set, no login is performed and the token is used as is.',
    ),
}

client_id_field: _types.FieldDict = {
    'id': 'client_id',
    'label': _('Universal Auth Client ID'),
    'type': 'string',
    'help_text': _(
        'The Client ID of a machine identity configured with Universal Auth.',
    ),
}

client_secret_field: _types.FieldDict = {
    'id': 'client_secret',
    'label': _('Universal Auth Client Secret'),
    'type': 'string',
    'secret': True,
    'help_text': _(
        'The Client Secret of a machine identity configured with '
        'Universal Auth.',
    ),
}

identity_id_field: _types.FieldDict = {
    'id': 'identity_id',
    'label': _('Machine Identity ID'),
    'type': 'string',
    'help_text': _(
        'The ID of the machine identity to log in as. Required for '
        'Kubernetes Auth and TLS Certificate Auth: combined with a client '
        'certificate it selects TLS Certificate Auth, while on its own '
        'the Kubernetes service account token mounted into the AWX pod '
        'is used.',
    ),
}

client_cert_public_field: _types.FieldDict = {
    'id': 'client_cert_public',
    'label': _('Client Certificate'),
    'type': 'string',
    'multiline': True,
    'help_text': _(
        'The PEM-encoded client certificate used for TLS Certificate '
        'Auth. This should include the certificate and any intermediate '
        'certificates.',
    ),
}

client_cert_private_field: _types.FieldDict = {
    'id': 'client_cert_private',
    'label': _('Client Certificate Key'),
    'type': 'string',
    'multiline': True,
    'secret': True,
    'help_text': _(
        'The certificate private key used for TLS Certificate Auth.',
    ),
}

organization_slug_field: _types.FieldDict = {
    'id': 'organization_slug',
    'label': _('Organization Slug'),
    'type': 'string',
    'help_text': _(
        'The slug of the organization to scope the login session to. '
        'If left empty, the home organization of the machine identity '
        'is used.',
    ),
}

workload_identity_auth_method_field: _types.FieldDict = {
    'id': 'auth_method',
    'label': _('Authentication Method'),
    'type': 'string',
    'choices': ['oidc-auth', 'jwt-auth'],
    'default': _DEFAULT_WORKLOAD_IDENTITY_AUTH_METHOD,
    'help_text': _(
        'The authentication method configured on the machine identity '
        'to validate the workload identity token issued by AWX with.',
    ),
}

workload_identity_identity_id_field: _types.FieldDict = {
    'id': 'identity_id',
    'label': _('Machine Identity ID'),
    'type': 'string',
    'help_text': _(
        'The ID of the machine identity configured with OIDC Auth or '
        'JWT Auth trusting AWX as the token issuer.',
    ),
}

workload_identity_token_field: _types.FieldDict = {
    'id': 'workload_identity_token',
    'label': _('Workload Identity Token'),
    'type': 'string',
    'secret': True,
    'internal': True,
    'help_text': _(
        'JWT token for workload identity authentication. '
        'Automatically populated by the system.',
    ),
}

project_id_metadata: _types.MetadataDict = {
    'id': 'project_id',
    'label': _('Project ID'),
    'type': 'string',
    'help_text': _('The ID of the project to look up the secret in.'),
}

environment_metadata: _types.MetadataDict = {
    'id': 'environment',
    'label': _('Environment Slug'),
    'type': 'string',
    'help_text': _(
        'The slug of the environment to look up the secret in, '
        'e.g. dev, staging or prod.',
    ),
}

secret_path_metadata: _types.MetadataDict = {
    'id': 'secret_path',
    'label': _('Secret Path'),
    'type': 'string',
    'default': '/',
    'help_text': _(
        'The folder path of the secret within the environment, '
        'e.g. /some/folder/. Defaults to the root folder.',
    ),
}

secret_name_metadata: _types.MetadataDict = {
    'id': 'secret_name',
    'label': _('Secret Name'),
    'type': 'string',
    'help_text': _('The key of the secret to look up.'),
}

secret_version_metadata: _types.MetadataDict = {
    'id': 'secret_version',
    'label': _('Secret Version'),
    'type': 'string',
    'help_text': _(
        'Used to specify a specific secret version (if left empty, '
        'the latest version will be used).',
    ),
}

infisical_secrets_inputs: _types.PluginInputs = {
    'fields': [
        url_field,
        cacert_field,
        token_field,
        client_id_field,
        client_secret_field,
        identity_id_field,
        client_cert_public_field,
        client_cert_private_field,
        organization_slug_field,
    ],
    'metadata': [
        project_id_metadata,
        environment_metadata,
        secret_path_metadata,
        secret_name_metadata,
        secret_version_metadata,
    ],
    'required': [
        url_field['id'],
        project_id_metadata['id'],
        environment_metadata['id'],
        secret_name_metadata['id'],
    ],
}

infisical_secrets_oidc_inputs: _types.PluginInputs = {
    'fields': [
        url_field,
        cacert_field,
        workload_identity_identity_id_field,
        workload_identity_auth_method_field,
        organization_slug_field,
        workload_identity_token_field,
    ],
    'metadata': [
        project_id_metadata,
        environment_metadata,
        secret_path_metadata,
        secret_name_metadata,
        secret_version_metadata,
    ],
    'required': [
        url_field['id'],
        workload_identity_identity_id_field['id'],
        project_id_metadata['id'],
        environment_metadata['id'],
        secret_name_metadata['id'],
    ],
}


class InfisicalAuthKwargs(_t.TypedDict, total=False):
    """Schema for the inputs selecting how to authenticate."""

    url: _t.Required[str]
    cacert: str
    token: str
    client_id: str
    client_secret: str
    identity_id: str
    client_cert_public: str
    client_cert_private: str
    organization_slug: str
    auth_method: str
    workload_identity_token: str


class _SecretLookupKwargs(InfisicalAuthKwargs, total=False):
    """Schema for the inputs and metadata AWX passes to the backend."""

    project_id: _t.Required[str]
    environment: _t.Required[str]
    secret_path: str
    secret_name: _t.Required[str]
    secret_version: str


def _login_request(
    auth_kwargs: InfisicalAuthKwargs,
) -> tuple[str, dict[str, str]]:
    """Pick the machine identity login matching the provided inputs.

    :param auth_kwargs: The credential inputs.
    :returns: The authentication method and the login request body.
    :raises ValueError: If no authentication inputs are set.
    """
    client_id = auth_kwargs.get('client_id')
    client_secret = auth_kwargs.get('client_secret')
    if client_id and client_secret:
        # https://infisical.com/docs/api-reference/endpoints/universal-auth/login
        return 'universal-auth', {
            'clientId': client_id,
            'clientSecret': client_secret,
        }

    identity_id = auth_kwargs.get('identity_id')
    if not identity_id:
        raise ValueError(
            'Access Token, Universal Auth, Kubernetes Auth, TLS Certificate '
            'Auth or workload identity authentication parameters must be '
            'set',
        )

    workload_identity_token = auth_kwargs.get('workload_identity_token')
    if workload_identity_token:
        # https://infisical.com/docs/api-reference/endpoints/oidc-auth/login
        # https://infisical.com/docs/api-reference/endpoints/jwt-auth/login
        return (
            auth_kwargs.get('auth_method')
            or _DEFAULT_WORKLOAD_IDENTITY_AUTH_METHOD
        ), {
            'identityId': identity_id,
            'jwt': workload_identity_token,
        }

    if auth_kwargs.get('client_cert_public') and auth_kwargs.get(
        'client_cert_private',
    ):
        # https://infisical.com/docs/api-reference/endpoints/tls-cert-auth/login
        return 'tls-cert-auth', {'identityId': identity_id}

    # https://infisical.com/docs/api-reference/endpoints/kubernetes-auth/login
    return 'kubernetes-auth', {
        'identityId': identity_id,
        'jwt': _KUBERNETES_SERVICE_ACCOUNT_JWT_PATH.read_text(
            encoding='utf-8',
        ).rstrip(),
    }


def post_json(
    sess: requests.Session,
    url: str,
    json_body: Mapping[str, object],
) -> requests.Response:
    """Send a JSON request to an Infisical endpoint.

    :param sess: The HTTP session to send the request with.
    :param url: The endpoint URL.
    :param json_body: The request body.
    :returns: The successful response.
    """
    resp = sess.post(
        url,
        json=json_body,
        timeout=_REQUEST_TIMEOUT_SECONDS,
        allow_redirects=False,
    )
    _http_responses.assert_immediate_success(resp)
    return resp


def _log_in(
    sess: requests.Session,
    base_url: str,
    auth_kwargs: InfisicalAuthKwargs,
) -> str:
    """Obtain an access token by logging in as a machine identity.

    :param sess: The HTTP session to log in with.
    :param base_url: The Infisical URL without a trailing slash.
    :param auth_kwargs: The credential inputs.
    :returns: The access token.
    """
    auth_method, login_body = _login_request(auth_kwargs)
    organization_slug = auth_kwargs.get('organization_slug')
    if organization_slug:
        login_body['organizationSlug'] = organization_slug

    resp = post_json(
        sess,
        f'{base_url}/api/v1/auth/{auth_method}/login',
        login_body,
    )
    return str(resp.json()['accessToken'])


@_ctx.contextmanager
def authenticated_session(
    auth_kwargs: InfisicalAuthKwargs,
) -> Iterator[requests.Session]:
    """Open an HTTP session authorized against Infisical.

    An access token obtained by logging in is revoked once the session
    is closed, while a pre-issued one is left intact.

    :param auth_kwargs: The credential inputs.
    :yields: A session with the ``Authorization`` header set.
    """
    base_url = auth_kwargs['url'].rstrip('/')
    with _ctx.ExitStack() as stack:
        sess = stack.enter_context(requests.Session())
        sess.mount(
            base_url,
            HTTPAdapter(max_retries=_MAX_CONNECTION_RETRIES),
        )
        sess.verify = (
            _fs.as_trust_store_location_for_requests(
                stack.enter_context(
                    _fs.CertFiles(certificate=auth_kwargs.get('cacert')),
                ),
            )
            or True
        )
        sess.cert = _fs.as_trust_store_location_for_requests(
            stack.enter_context(
                _fs.CertFiles(
                    certificate=auth_kwargs.get('client_cert_public'),
                    private_key=auth_kwargs.get('client_cert_private'),
                ),
            ),
        )

        access_token = auth_kwargs.get('token') or _log_in(
            sess,
            base_url,
            auth_kwargs,
        )
        sess.headers['Authorization'] = f'Bearer {access_token}'
        try:
            yield sess
        finally:
            if not auth_kwargs.get('token'):
                # https://infisical.com/docs/api-reference/endpoints/universal-auth/revoke-access-token
                post_json(
                    sess,
                    f'{base_url}/api/v1/auth/token/revoke',
                    {'accessToken': access_token},
                )


def infisical_secrets_backend(
    **lookup_kwargs: _t.Unpack[_SecretLookupKwargs],
) -> str:
    """Look up a secret value stored in Infisical.

    :param lookup_kwargs: The credential inputs and the lookup metadata.
    :returns: The secret value.
    """
    base_url = lookup_kwargs['url'].rstrip('/')
    secret_name = quote(lookup_kwargs['secret_name'], safe='')
    query = {
        'projectId': lookup_kwargs['project_id'],
        'environment': lookup_kwargs['environment'],
        'secretPath': lookup_kwargs.get('secret_path') or '/',
    }
    if lookup_kwargs.get('secret_version'):
        query['version'] = lookup_kwargs['secret_version']

    # https://infisical.com/docs/api-reference/endpoints/secrets/read
    with authenticated_session(lookup_kwargs) as sess:
        resp = sess.get(
            f'{base_url}/api/v4/secrets/{secret_name}',
            params=query,
            timeout=_REQUEST_TIMEOUT_SECONDS,
            allow_redirects=False,
        )
    _http_responses.assert_immediate_success(resp)
    return str(resp.json()['secret']['secretValue'])


infisical_secrets_plugin = _types.CredentialPlugin(
    'Infisical Secret Lookup',
    inputs=infisical_secrets_inputs,
    backend=infisical_secrets_backend,
)

infisical_secrets_oidc_plugin = _types.CredentialPlugin(
    'Infisical Secret Lookup (OIDC)',
    inputs=infisical_secrets_oidc_inputs,
    backend=infisical_secrets_backend,
    plugin_description=(
        'Uses OIDC/JWT authentication for enhanced security with '
        'short-lived tokens'
    ),
)
