"""GCP Secret Manager lookup plugin with OIDC workload identity federation."""

from __future__ import annotations

import re

from awx_plugins.interfaces._temporary_private_django_api import (  # noqa: WPS436
    gettext_noop as _,
)

from google.auth import identity_pool as _identity_pool

from . import _gcp_plumbing
from ._private_api import _types


_SUBJECT_TOKEN_TYPE = 'urn:ietf:params:oauth:token-type:jwt'
_SCOPES = ('https://www.googleapis.com/auth/cloud-platform',)
_TOKEN_LIFETIME_SECONDS = 3600
_REFRESH_FAILURE_HINT = (
    'Check that the workload identity pool provider and its attribute '
    'mappings and conditions accept the controller token, and that the '
    'service account is bound to it with the Workload Identity User role.'
)

_ID_SEGMENT = r'(?!gcp-)[a-z0-9-]{4,32}'
_PROVIDER_AUDIENCE_PATTERN = re.compile(
    r'https://iam\.googleapis\.com/projects/'
    r'(?P<project_number>[0-9]+)/locations/global/'
    rf'workloadIdentityPools/(?P<pool_id>{_ID_SEGMENT})/'
    rf'providers/(?P<provider_id>{_ID_SEGMENT})',
)
_SERVICE_ACCOUNT_EMAIL_PATTERN = re.compile(
    r'[a-z][a-z0-9-]{4,28}[a-z0-9]@'
    r'[a-z][a-z0-9-]{4,28}[a-z0-9]\.iam\.gserviceaccount\.com'
    r'|[a-z][a-z0-9-]{4,28}[a-z0-9]@appspot\.gserviceaccount\.com'
    r'|[0-9]+-compute@developer\.gserviceaccount\.com',
)

url_field: _types.FieldDict = {
    'id': 'url',
    'label': _('Workload Identity Pool Provider URL'),
    'type': 'string',
    'format': 'url',
    'help_text': _(
        'The audience of the AAP workload identity token: the full '
        'provider URL '
        'https://iam.googleapis.com/projects/PROJECT_NUMBER/locations/'
        'global/workloadIdentityPools/POOL_ID/providers/PROVIDER_ID, '
        'with the numeric project number (not the project ID) and the '
        'exact IDs of your workload identity pool and its OIDC '
        'provider.',
    ),
}
service_account_email_field: _types.FieldDict = {
    'id': 'service_account_email',
    'label': _('Service Account Email'),
    'type': 'string',
    'help_text': _(
        'The existing service account to impersonate, for example '
        'my-sa@my-project-id.iam.gserviceaccount.com.',
    ),
}
workload_identity_token_field: _types.FieldDict = {
    'id': 'workload_identity_token',
    'label': _('Workload Identity Token'),
    'type': 'string',
    'secret': True,
    'internal': True,
    'help_text': _(
        'JWT token for workload identity federation with GCP. '
        'Automatically populated by the system.',
    ),
}
secret_project_field: _types.FieldDict = {
    'id': 'secret_project',
    'label': _('Secret Manager Project'),
    'type': 'string',
    'help_text': _(
        'The Google Cloud project (project ID or project number) that '
        'holds the secrets to look up.',
    ),
}
secret_name_metadata: _types.MetadataDict = {
    'id': 'secret_name',
    'label': _('Secret Name'),
    'type': 'string',
    'help_text': _(
        'The ID of the secret to access, for example my-password.',
    ),
}
secret_version_metadata: _types.MetadataDict = {
    'id': 'secret_version',
    'label': _('Secret Version'),
    'type': 'string',
    'help_text': _(
        'The version of the secret to access: a version number, a '
        'version alias, or "latest" (the default when empty).',
    ),
}

gcp_secretmanager_oidc_inputs: _types.PluginInputs = {
    'fields': [
        url_field,
        service_account_email_field,
        secret_project_field,
        workload_identity_token_field,
    ],
    'metadata': [
        secret_name_metadata,
        secret_version_metadata,
    ],
    'required': [
        url_field['id'],
        service_account_email_field['id'],
        secret_project_field['id'],
        secret_name_metadata['id'],
    ],
}


class _InMemorySubjectTokenSupplier(_identity_pool.SubjectTokenSupplier):
    """Supply the platform-issued workload identity token from memory."""

    def __init__(
        self: _InMemorySubjectTokenSupplier,
        workload_identity_token: str,
    ) -> None:
        """Store the token for later use by ``google-auth``.

        :param workload_identity_token: The platform-issued JWT.
        """
        self._token = workload_identity_token

    def get_subject_token(
        self: _InMemorySubjectTokenSupplier,
        context: object,
        request: object,
    ) -> str:
        """Return the stored workload identity token.

        :param context: The ``google-auth`` caller context, unused.
        :param request: The transport request object, unused.
        :returns: The platform-issued JWT, unchanged.
        """
        return self._token


def _parse_provider_audience(url: str | None) -> re.Match[str]:
    """Parse and validate the ``url`` input against the expected form.

    :param url: The ``url`` input value.
    :returns: The successful match, carrying the project number, pool
        ID and provider ID as named groups.
    :raises RuntimeError: If the value does not match the documented
        provider audience form. The message is fixed and never echoes
        the value.
    """
    url_match = _PROVIDER_AUDIENCE_PATTERN.fullmatch(url or '')
    if url_match is None:
        raise RuntimeError(
            'Invalid "url" value: it must be the provider audience '
            'https://iam.googleapis.com/projects/PROJECT_NUMBER/'
            'locations/global/workloadIdentityPools/POOL_ID/providers/'
            'PROVIDER_ID, using the numeric project number and the '
            'exact IDs of your workload identity pool and its OIDC '
            'provider.',
        )
    return url_match


def _validate_service_account_email(
    service_account_email: str | None,
) -> str:
    """Validate the ``service_account_email`` input.

    :param service_account_email: The ``service_account_email`` input
        value.
    :returns: The validated email, unchanged.
    :raises RuntimeError: If the value is not one of the documented
        service account email forms. The message is fixed and never
        echoes the value.
    """
    if (
        not service_account_email
        or not _SERVICE_ACCOUNT_EMAIL_PATTERN.fullmatch(
            service_account_email,
        )
    ):
        raise RuntimeError(
            'Invalid "service_account_email" value: expected an '
            'existing service account email in one of the forms '
            '<sa-id>@<project-id>.iam.gserviceaccount.com, '
            '<project-id>@appspot.gserviceaccount.com or '
            '<project-number>-compute@developer.gserviceaccount.com.',
        )
    return service_account_email


def _build_impersonation_url(service_account_email: str) -> str:
    """Build the constant-host service account impersonation URL.

    :param service_account_email: The validated service account email.
    :returns: The ``generateAccessToken`` URL for that account, on the
        constant IAM Credentials host.
    """
    return (
        f'https://iamcredentials.googleapis.com/v1/projects/-/'
        f'serviceAccounts/{service_account_email}:generateAccessToken'
    )


def _build_credentials(
    *,
    provider_match: re.Match[str],
    impersonation_url: str,
    workload_identity_token: str,
) -> _identity_pool.Credentials:
    """Assemble the federated, impersonating ``google-auth`` credentials.

    :param provider_match: The successful ``url`` match, carrying the
        project number, pool ID and provider ID.
    :param impersonation_url: The impersonation URL for the validated
        service account, on the constant IAM Credentials host.
    :param workload_identity_token: The platform-issued JWT, held in memory
        only.
    :returns: Credentials that exchange the token with the constant STS
        endpoint and impersonate the service account.
    """
    sts_audience = (
        f'//iam.googleapis.com/projects/{provider_match["project_number"]}/'
        f'locations/global/workloadIdentityPools/{provider_match["pool_id"]}/'
        f'providers/{provider_match["provider_id"]}'
    )
    subject_token_supplier = _InMemorySubjectTokenSupplier(
        workload_identity_token,
    )
    # NOTE: `identity_pool.Credentials.__init__` is unannotated upstream
    # NOTE: in google-auth 2.63.4; drop the ignore once it is annotated.
    return _identity_pool.Credentials(  # type: ignore[no-untyped-call]
        audience=sts_audience,
        subject_token_type=_SUBJECT_TOKEN_TYPE,
        subject_token_supplier=subject_token_supplier,
        service_account_impersonation_url=impersonation_url,
        service_account_impersonation_options={
            'token_lifetime_seconds': _TOKEN_LIFETIME_SECONDS,
        },
        scopes=_SCOPES,
    )


def gcp_secretmanager_oidc_backend(**kwargs: str) -> str:
    """Fetch one secret value from Google Cloud Secret Manager.

    Exchanges the platform-issued workload identity token for short-lived
    GCP credentials through Workload Identity Federation, impersonates
    the configured service account, and reads the requested secret
    version. The controller passes every stored input and metadata
    value as keyword arguments.

    :returns: The secret payload, decoded as UTF-8 text.
    :raises RuntimeError: When any input fails validation, the
        workload identity token is missing or empty, or any stage of
        the exchange or the read fails, always with a fixed sanitized
        message.
    """
    workload_identity_token = kwargs.get('workload_identity_token')
    if not workload_identity_token:
        raise RuntimeError(
            'The workload identity token is missing or empty. It is '
            'issued and filled in by the controller when the job runs.',
        )

    credentials = _build_credentials(
        provider_match=_parse_provider_audience(kwargs.get('url')),
        impersonation_url=_build_impersonation_url(
            _validate_service_account_email(
                kwargs.get('service_account_email'),
            ),
        ),
        workload_identity_token=workload_identity_token,
    )
    return _gcp_plumbing.access_secret(
        credentials=credentials,
        project=_gcp_plumbing.validate_secret_project(
            kwargs.get('secret_project'),
        ),
        secret_name=_gcp_plumbing.validate_secret_name(
            kwargs.get('secret_name'),
        ),
        secret_version=_gcp_plumbing.validate_secret_version(
            kwargs.get('secret_version') or 'latest',
        ),
        refresh_failure_hint=_REFRESH_FAILURE_HINT,
    )


gcp_secretmanager_oidc_plugin = _types.CredentialPlugin(
    'Google Cloud Secret Manager Lookup (OIDC)',
    inputs=gcp_secretmanager_oidc_inputs,
    backend=gcp_secretmanager_oidc_backend,
    plugin_description=(
        'Fetches a secret from Google Cloud Secret Manager using OIDC '
        'workload identity federation with service account '
        'impersonation, without storing any static GCP credentials'
    ),
)
