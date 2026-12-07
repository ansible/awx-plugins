"""Microsoft Azure Key Vault Lookup Plugin.

This module defines a credential lookup plugin to authenticate and retrieve
secrets from an Azure Key Vault. If the Client ID, Tenant ID, and Client
Secret are provided it will create a credential with those. If one is missing,
it will attempt to use the Managed Identity of an Azure VM to create a
credential.

Functions:

- :func:`azure_keyvault_backend`: Creates a credential either with the fields
  provided or via the VM environment, and retrieves the secret from the Key
  Vault.
- ``azure_keyvault_plugin``: Defines the credential plugin interface.
"""

import re
import time
from http import HTTPStatus

from awx_plugins.interfaces._temporary_private_django_api import (  # noqa: WPS436
    gettext_noop as _,
)

import jwt
import requests
from azure.core import exceptions as _az_exc
from azure.core.credentials import AccessToken, TokenCredential
from azure.identity import (
    ClientSecretCredential,
    CredentialUnavailableError,
    ManagedIdentityCredential,
)
from azure.keyvault.secrets import SecretClient

# NOTE: `msrestazure` is deprecated and does not provide usable typing.
# NOTE: This suppression should be replaced by in-tree type stubs.
# NOTE: Alternatively, the dependency can be replaced.
from msrestazure import azure_cloud  # type: ignore[import-untyped]

from ._private_api import _types


# https://github.com/Azure/msrestazure-for-python/blob/master/msrestazure/azure_cloud.py
clouds = [
    vars(azure_cloud)[n]
    for n in dir(azure_cloud)
    if n.startswith('AZURE_') and n.endswith('_CLOUD')
]
default_cloud = vars(azure_cloud)['AZURE_PUBLIC_CLOUD']


azure_keyvault_inputs: _types.PluginInputs = {
    'fields': [
        {
            'id': 'url',
            'label': _('Vault URL (DNS Name)'),
            'type': 'string',
            'format': 'url',
        },
        {
            'id': 'client',
            'label': _('Client ID'),
            'type': 'string',
        },
        {
            'id': 'secret',
            'label': _('Client Secret'),
            'type': 'string',
            'secret': True,
        },
        {
            'id': 'tenant',
            'label': _('Tenant ID'),
            'type': 'string',
        },
        {
            'id': 'cloud_name',
            'label': _('Cloud Environment'),
            'help_text': _('Specify which azure cloud environment to use.'),
            'choices': list({default_cloud.name} | {c.name for c in clouds}),
            'default': default_cloud.name,
        },
    ],
    'metadata': [
        {
            'id': 'secret_field',
            'label': _('Secret Name'),
            'type': 'string',
            'help_text': _('The name of the secret to look up.'),
        },
        {
            'id': 'secret_version',
            'label': _('Secret Version'),
            'type': 'string',
            'help_text': _(
                'Used to specify a specific secret version (if left empty, '
                'the latest version will be used).',
            ),
        },
    ],
    'required': [
        'url',
        'secret_field',
    ],
}


azure_keyvault_oidc_inputs: _types.PluginInputs = {
    'fields': [
        {
            'id': 'url',
            'label': _('Vault URL (DNS Name)'),
            'type': 'string',
            'format': 'url',
        },
        {
            'id': 'client',
            'label': _('Client ID'),
            'type': 'string',
        },
        {
            'id': 'tenant',
            'label': _('Tenant ID'),
            'type': 'string',
        },
        {
            'id': 'workload_identity_token',
            'label': _('Workload Identity Token'),
            'type': 'string',
            'secret': True,
            'internal': True,
            'help_text': _('Automatically populated by the system.'),
        },
    ],
    'metadata': azure_keyvault_inputs['metadata'],
    'required': ['url', 'client', 'tenant', 'secret_field'],
}


def _initialize_credential(
    tenant: str = '',
    client: str = '',
    secret: str = '',
) -> TokenCredential:
    explicit_credentials_provided = all((tenant, client, secret))

    if explicit_credentials_provided:
        return ClientSecretCredential(
            tenant_id=tenant,
            client_id=client,
            client_secret=secret,
        )

    return ManagedIdentityCredential()


# WPS211 "too many args" is controlled externally
# pylint: disable-next=too-many-arguments,too-many-positional-arguments
def azure_keyvault_backend(  # noqa: WPS211
    *,
    url: str,
    client: str = '',
    secret: str = '',
    tenant: str = '',
    secret_field: str,
    secret_version: str = '',
    **kwargs: str,
) -> str | None:
    """Get a credential and retrieve a secret from an Azure Key Vault.

    An empty string for an optional parameter counts as not provided.

    :param url: An Azure Key Vault URI.
    :param client: The Client ID  (optional).
    :param secret: The Client Secret  (optional).
    :param tenant: The Tenant ID  (optional).
    :param secret_field: The name of the secret to retrieve from the
        vault.
    :param secret_version: The version of the secret to retrieve
        (optional).
    :returns: The secret from the Key Vault.
    :raises RuntimeError: If the software is not being run on an Azure
        VM.
    """
    chosen_credential = _initialize_credential(tenant, client, secret)
    keyvault = SecretClient(credential=chosen_credential, vault_url=url)
    try:
        keyvault_secret = keyvault.get_secret(
            name=secret_field,
            version=secret_version,
        )
    except CredentialUnavailableError as secret_lookup_err:
        raise RuntimeError(
            'You are not operating on an Azure VM, so the Managed Identity '
            'feature is unavailable. Please provide the full Client ID, '
            'Client Secret, and Tenant ID or run the software on an Azure VM.',
        ) from secret_lookup_err
    except _az_exc.ServiceRequestError as request_err:
        raise RuntimeError(
            f'Failed to connect to Azure Key Vault: {request_err}',
        ) from request_err
    except _az_exc.AzureError as catchall_azure_error:
        raise RuntimeError(
            'Error retrieving secret from Azure Key Vault: '
            f'{catchall_azure_error}',
        ) from catchall_azure_error
    return keyvault_secret.value


_KEYVAULT_SCOPE = 'https://vault.azure.net/.default'
_REQUEST_TIMEOUT = 30
_INVALID_TOKEN_RESPONSE = (
    'Microsoft Entra ID returned an invalid token response.'
)


def _check_assertion_audience(assertion: str, url: str) -> None:
    try:
        claims = jwt.decode(assertion, options={'verify_signature': False})
    except jwt.InvalidTokenError:
        raise RuntimeError(
            'The AAP workload identity token is invalid.',
        ) from None

    # Entra validates the signature and trust; these claims can only deny use.
    audience = claims.get('aud')
    if audience not in (url, [url]):
        raise RuntimeError(
            'The workload identity token audience does not match the vault URL.',
        )


def _parse_token_response(response: requests.Response) -> AccessToken:
    try:
        token_response = response.json()
    except ValueError:
        raise RuntimeError(_INVALID_TOKEN_RESPONSE) from None
    try:
        expires_in = int(token_response['expires_in'])
    except (ValueError, TypeError, KeyError):
        raise RuntimeError(_INVALID_TOKEN_RESPONSE) from None
    token = token_response.get('access_token')
    if not isinstance(token, str) or not token or expires_in <= 0:
        raise RuntimeError(_INVALID_TOKEN_RESPONSE)
    return AccessToken(token, int(time.time()) + expires_in)


class _FederatedCredential:
    """Exchange an AAP assertion for an Azure Key Vault access token."""

    def __init__(
        self: '_FederatedCredential',
        *,
        tenant: str,
        client: str,
        assertion: str,
    ) -> None:
        if not re.fullmatch(
            r'[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?'
            r'(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*',
            tenant,
        ):
            raise RuntimeError('A valid Microsoft Entra tenant is required.')
        self._tenant = tenant
        self._client = client
        self._assertion = assertion

    def get_token(
        self: '_FederatedCredential',
        *scopes: str,
        **kwargs: object,
    ) -> AccessToken:
        """Request a token only for the Azure Public Cloud Key Vault scope.

        :param scopes: The resource scopes requested by the Azure client.
        :param kwargs: Additional Azure credential options.
        :returns: An Azure access token.
        :raises RuntimeError: If the scope or token exchange is invalid.
        """
        if scopes != (_KEYVAULT_SCOPE,):
            raise RuntimeError('Unexpected Azure Key Vault token scope.')
        response = self._request_token()
        return _parse_token_response(response)

    def _request_token(self: '_FederatedCredential') -> requests.Response:
        try:
            response = requests.post(
                f'https://login.microsoftonline.com/{self._tenant}/'
                'oauth2/v2.0/token',
                data={
                    'client_id': self._client,
                    'client_assertion': self._assertion,
                    'client_assertion_type': 'urn:ietf:params:oauth:client-assertion-type:jwt-bearer',
                    'grant_type': 'client_credentials',
                    'scope': _KEYVAULT_SCOPE,
                },
                timeout=_REQUEST_TIMEOUT,
                allow_redirects=False,
            )
        except requests.RequestException:
            raise RuntimeError(
                'Failed to connect to Microsoft Entra ID.',
            ) from None
        if (
            not HTTPStatus.OK
            <= response.status_code
            < HTTPStatus.MULTIPLE_CHOICES
        ):
            raise RuntimeError(
                'Azure workload identity authentication failed.',
            ) from None
        return response


def _describe_vault_error(error: _az_exc.AzureError) -> str:
    if isinstance(error, _az_exc.ServiceRequestError):
        return 'Failed to connect to Azure Key Vault or Microsoft Entra ID.'
    if isinstance(error, _az_exc.ClientAuthenticationError):
        return 'Azure workload identity authentication failed.'
    if isinstance(error, _az_exc.HttpResponseError):
        messages: dict[int | None, str] = {
            HTTPStatus.FORBIDDEN: 'Access to the Azure Key Vault secret was denied.',
            HTTPStatus.NOT_FOUND: 'Azure Key Vault secret or version was not found.',
        }
        return messages.get(
            error.status_code,
            'Azure Key Vault secret lookup failed.',
        )
    return 'Azure Key Vault secret lookup failed.'


def azure_keyvault_oidc_backend(**kwargs: str) -> str | None:
    """Retrieve a Key Vault secret using an AAP workload identity token.

    :param kwargs: Credential and secret lookup fields.
    :returns: The value of the requested secret.
    :raises RuntimeError: If authentication or secret retrieval fails.
    """
    assertion = kwargs.get('workload_identity_token')
    if not assertion:
        raise RuntimeError('An AAP workload identity token is required.')

    _check_assertion_audience(assertion, kwargs['url'])
    credential = _FederatedCredential(
        tenant=kwargs['tenant'],
        client=kwargs['client'],
        assertion=assertion,
    )
    try:
        with SecretClient(
            credential=credential,
            vault_url=kwargs['url'],
        ) as keyvault:
            return keyvault.get_secret(
                name=kwargs['secret_field'],
                version=kwargs.get('secret_version') or None,
            ).value
    except _az_exc.AzureError as error:
        raise RuntimeError(_describe_vault_error(error)) from None


azure_keyvault_plugin = _types.CredentialPlugin(
    'Microsoft Azure Key Vault',
    inputs=azure_keyvault_inputs,
    backend=azure_keyvault_backend,
)

azure_keyvault_oidc_plugin = _types.CredentialPlugin(
    'Microsoft Azure Key Vault (OIDC)',
    inputs=azure_keyvault_oidc_inputs,
    backend=azure_keyvault_oidc_backend,
    plugin_description='Uses AAP workload identity to authenticate to Azure Key Vault',
)
