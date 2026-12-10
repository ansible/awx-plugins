"""GCP Secret Manager lookup plugin with a service account JSON key."""

from __future__ import annotations

import json as _json

from awx_plugins.interfaces._temporary_private_django_api import (
    gettext_noop as _,
)

from google.auth import exceptions as _auth_exc
from google.oauth2 import service_account as _service_account

from . import _gcp_plumbing
from ._private_api import _types


_TOKEN_URI = 'https://oauth2.googleapis.com/token'
_INVALID_SERVICE_ACCOUNT_JSON = (
    'Invalid "service_account_json" value: expected the full contents '
    'of a Google Cloud service account JSON key file, with "type": '
    '"service_account", "client_email" and "private_key" set.'
)
_REFRESH_FAILURE_HINT = (
    'Check that the service account key is valid and neither deleted '
    'nor disabled, that the controller clock is correct, and that the '
    'controller can reach oauth2.googleapis.com.'
)
_SCOPES = ('https://www.googleapis.com/auth/cloud-platform',)

service_account_json_field: _types.FieldDict = {
    'id': 'service_account_json',
    'label': _('Service Account JSON Key'),
    'type': 'string',
    'secret': True,
    'multiline': True,
    'help_text': _(
        'The full contents of a Google Cloud service account JSON key '
        'file, pasted unchanged.',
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

gcp_secretmanager_inputs: _types.PluginInputs = {
    'fields': [
        service_account_json_field,
        secret_project_field,
    ],
    'metadata': [
        secret_name_metadata,
        secret_version_metadata,
    ],
    'required': [
        service_account_json_field['id'],
        secret_project_field['id'],
        secret_name_metadata['id'],
    ],
}


def _load_service_account_info(
    service_account_json: str | None,
) -> dict[str, str]:
    """Parse and whitelist the ``service_account_json`` input.

    Accepts only Google service account keys: the value must be a JSON
    object carrying ``"type": "service_account"``, ``client_email``
    and ``private_key``. Only those fields, the optional
    ``private_key_id`` and the constant token endpoint go into the
    returned mapping; every other entry in the key file, including any
    token endpoint, universe domain or trust boundary it names, is
    dropped.

    :param service_account_json: The ``service_account_json`` input
        value: the full contents of a service account JSON key file.
    :returns: The whitelisted service account info, with the constant
        token endpoint filled in.
    :raises RuntimeError: If the value is not a service account key
        JSON. The message is fixed and never echoes the value.
    """
    try:
        parsed_key = _json.loads(service_account_json or '')
    except ValueError:
        raise RuntimeError(_INVALID_SERVICE_ACCOUNT_JSON) from None
    if (
        not isinstance(parsed_key, dict)
        or parsed_key.get('type') != 'service_account'
        or not parsed_key.get('client_email')
        or not parsed_key.get('private_key')
    ):
        raise RuntimeError(_INVALID_SERVICE_ACCOUNT_JSON)
    service_account_info: dict[str, str] = {
        'client_email': parsed_key['client_email'],
        'private_key': parsed_key['private_key'],
        'token_uri': _TOKEN_URI,
    }
    private_key_id = parsed_key.get('private_key_id')
    if private_key_id:
        service_account_info['private_key_id'] = private_key_id
    return service_account_info


def _build_credentials(
    service_account_info: dict[str, str],
) -> _service_account.Credentials:
    """Assemble the key-based ``google-auth`` credentials.

    :param service_account_info: The whitelisted service account info,
        carrying the constant token endpoint.
    :returns: Credentials that sign JWT bearer assertions with the
        stored key and exchange them at that endpoint.
    :raises RuntimeError: If ``google-auth`` rejects the key, for
        example an unreadable private key. The message is fixed and
        never echoes the key.
    """
    # NOTE: `from_service_account_info` is unannotated upstream in
    # NOTE: google-auth 2.63.4; drop the ignore once it is annotated there.
    new_credentials = _service_account.Credentials.from_service_account_info
    try:
        return new_credentials(  # type: ignore[no-untyped-call, no-any-return]
            service_account_info,
            scopes=_SCOPES,
        )
    except (_auth_exc.GoogleAuthError, ValueError):
        raise RuntimeError(_INVALID_SERVICE_ACCOUNT_JSON) from None


def gcp_secretmanager_backend(**kwargs: str) -> str:
    """Fetch one secret value from Google Cloud Secret Manager.

    Signs a JWT bearer assertion with the stored service account key,
    exchanges it at the constant Google token endpoint, and reads the
    requested secret version. The controller passes every stored input
    and metadata value as keyword arguments.

    :returns: The secret payload, decoded as UTF-8 text.
    :raises RuntimeError: When any input fails validation, the key is
        unusable, or any stage of the exchange or the read fails,
        always with a fixed sanitized message.
    """
    credentials = _build_credentials(
        _load_service_account_info(kwargs.get('service_account_json')),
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


gcp_secretmanager_plugin = _types.CredentialPlugin(
    'Google Cloud Secret Manager Lookup',
    inputs=gcp_secretmanager_inputs,
    backend=gcp_secretmanager_backend,
    plugin_description=(
        'Fetches a secret from Google Cloud Secret Manager using a '
        'stored service account JSON key, without workload identity '
        'federation'
    ),
)
