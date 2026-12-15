"""Infisical SSH certificate credential plugins.

The plugins lease short-lived SSH certificates from an SSH dynamic secret
stored in `Infisical <https://infisical.com>`_ on behalf of AWX machine
credentials, authenticating as a machine identity.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
import types
import typing as _t

from awx_plugins.interfaces._temporary_private_django_api import (  # noqa: WPS436
    gettext_noop as _,
)

from . import infisical
from ._private_api import _types


_LEASE_REUSE_SECONDS = 60
_LEASE_OUTPUT_KEYS = types.MappingProxyType(
    {
        'private_key': 'PRIVATE_KEY',
        'signed_certificate': 'SIGNED_KEY',
    },
)


project_slug_metadata: _types.MetadataDict = {
    'id': 'project_slug',
    'label': _('Project Slug'),
    'type': 'string',
    'help_text': _('The slug of the project holding the SSH dynamic secret.'),
}

dynamic_secret_name_metadata: _types.MetadataDict = {
    'id': 'dynamic_secret_name',
    'label': _('Dynamic Secret Name'),
    'type': 'string',
    'help_text': _('The name of the SSH dynamic secret to lease from.'),
}

principals_metadata: _types.MetadataDict = {
    'id': 'principals',
    'label': _('Principals'),
    'type': 'string',
    'help_text': _(
        'Comma-separated usernames to issue the certificate for. Each '
        'must be allowed by the dynamic secret.',
    ),
}

ttl_metadata: _types.MetadataDict = {
    'id': 'ttl',
    'label': _('Lease TTL'),
    'type': 'string',
    'help_text': _(
        'The lifetime of the certificate, e.g. 30m or 2h, up to the max '
        'TTL of the dynamic secret (if left empty, its default TTL will '
        'be used). It has to outlast the jobs using the certificate.',
    ),
}

lease_output_metadata: _types.MetadataDict = {
    'id': 'lease_output',
    'label': _('Lease Output'),
    'type': 'string',
    'choices': list(_LEASE_OUTPUT_KEYS),
    'default': 'private_key',
    'help_text': _(
        'Link the SSH Private Key field to the private key and the Signed '
        'SSH Certificate field to the signed certificate. Both fields get '
        'the outputs of one lease as long as the rest of the metadata '
        'matches.',
    ),
}

infisical_ssh_inputs: _types.PluginInputs = {
    'fields': [
        infisical.url_field,
        infisical.cacert_field,
        infisical.token_field,
        infisical.client_id_field,
        infisical.client_secret_field,
        infisical.identity_id_field,
        infisical.client_cert_public_field,
        infisical.client_cert_private_field,
        infisical.organization_slug_field,
    ],
    'metadata': [
        project_slug_metadata,
        infisical.environment_metadata,
        infisical.secret_path_metadata,
        dynamic_secret_name_metadata,
        principals_metadata,
        ttl_metadata,
        lease_output_metadata,
    ],
    'required': [
        infisical.url_field['id'],
        project_slug_metadata['id'],
        infisical.environment_metadata['id'],
        dynamic_secret_name_metadata['id'],
        principals_metadata['id'],
        lease_output_metadata['id'],
    ],
}

infisical_ssh_oidc_inputs: _types.PluginInputs = {
    'fields': [
        infisical.url_field,
        infisical.cacert_field,
        infisical.workload_identity_identity_id_field,
        infisical.workload_identity_auth_method_field,
        infisical.organization_slug_field,
        infisical.workload_identity_token_field,
    ],
    'metadata': [
        project_slug_metadata,
        infisical.environment_metadata,
        infisical.secret_path_metadata,
        dynamic_secret_name_metadata,
        principals_metadata,
        ttl_metadata,
        lease_output_metadata,
    ],
    'required': [
        infisical.url_field['id'],
        infisical.workload_identity_identity_id_field['id'],
        project_slug_metadata['id'],
        infisical.environment_metadata['id'],
        dynamic_secret_name_metadata['id'],
        principals_metadata['id'],
        lease_output_metadata['id'],
    ],
}


class _SshLeaseKwargs(infisical.InfisicalAuthKwargs, total=False):
    """Schema for the inputs and metadata AWX passes to the backend."""

    project_slug: _t.Required[str]
    environment: _t.Required[str]
    secret_path: str
    dynamic_secret_name: _t.Required[str]
    principals: _t.Required[str]
    ttl: str
    lease_output: _t.Required[str]


class _CachedLease(_t.NamedTuple):
    """Outputs of a lease kept around for reuse."""

    reusable_until: float
    outputs: dict[str, str]


_lease_cache: dict[str, _CachedLease] = {}
_lease_cache_lock = threading.Lock()


def _lease_request_body(
    lease_kwargs: _SshLeaseKwargs,
) -> dict[str, object]:
    """Compose the request creating a lease of the SSH dynamic secret.

    :param lease_kwargs: The lease metadata.
    :returns: The request body.
    """
    principals = [
        principal.strip()
        for principal in lease_kwargs['principals'].split(',')
        if principal.strip()
    ]
    request_body: dict[str, object] = {
        'dynamicSecretName': lease_kwargs['dynamic_secret_name'],
        'projectSlug': lease_kwargs['project_slug'],
        'environmentSlug': lease_kwargs['environment'],
        'path': lease_kwargs.get('secret_path') or '/',
        'config': {'principals': principals},
    }
    if lease_kwargs.get('ttl'):
        request_body['ttl'] = lease_kwargs['ttl']
    return request_body


def _create_lease(lease_kwargs: _SshLeaseKwargs) -> dict[str, str]:
    """Lease a freshly generated SSH key pair and its certificate.

    :param lease_kwargs: The credential inputs and the lease metadata.
    :returns: The lease outputs keyed as Infisical names them.
    """
    base_url = lease_kwargs['url'].rstrip('/')
    # https://infisical.com/docs/api-reference/endpoints/dynamic-secrets/create-lease
    with infisical.authenticated_session(lease_kwargs) as sess:
        resp = infisical.post_json(
            sess,
            f'{base_url}/api/v1/dynamic-secrets/leases',
            _lease_request_body(lease_kwargs),
        )
    return {
        output_key: str(output_value)
        for output_key, output_value in resp.json()['data'].items()
    }


def _reusable_outputs(cache_key: str, now: float) -> dict[str, str] | None:
    """Get the outputs of a recent lease, forgetting the stale ones.

    :param cache_key: The digest of the lease request.
    :param now: The current monotonic time.
    :returns: The lease outputs, or :data:`None` without a recent lease.
    """
    with _lease_cache_lock:
        stale_keys = [
            cached_key
            for cached_key, lease in _lease_cache.items()
            if lease.reusable_until <= now
        ]
        for stale_key in stale_keys:
            _lease_cache.pop(stale_key)
        cached_lease = _lease_cache.get(cache_key)
    return None if cached_lease is None else cached_lease.outputs


def _lease_outputs(lease_kwargs: _SshLeaseKwargs) -> dict[str, str]:
    """Get the outputs of a lease, reusing a recent identical one.

    AWX resolves every linked credential field through a separate call
    of the backend, so the private key and the signed certificate of one
    key pair can only reach a machine credential if the calls share a
    lease.

    :param lease_kwargs: The credential inputs and the lease metadata.
    :returns: The lease outputs keyed as Infisical names them.
    """
    lease_request = dict(lease_kwargs)
    lease_request.pop('lease_output', None)
    cache_key = hashlib.sha256(
        json.dumps(lease_request, sort_keys=True).encode('utf-8'),
    ).hexdigest()
    now = time.monotonic()

    outputs = _reusable_outputs(cache_key, now)
    if outputs is None:
        outputs = _create_lease(lease_kwargs)
        with _lease_cache_lock:
            _lease_cache[cache_key] = _CachedLease(
                now + _LEASE_REUSE_SECONDS,
                outputs,
            )
    return outputs


def infisical_ssh_backend(
    **lease_kwargs: _t.Unpack[_SshLeaseKwargs],
) -> str:
    """Lease an SSH certificate from Infisical.

    :param lease_kwargs: The credential inputs and the lease metadata.
    :returns: The private key or the signed certificate of the lease.
    :raises ValueError: If the requested lease output is unknown.
    """
    allowed_outputs = ', '.join(_LEASE_OUTPUT_KEYS)
    try:
        output_key = _LEASE_OUTPUT_KEYS[lease_kwargs['lease_output']]
    except KeyError:
        raise ValueError(
            f'Lease Output must be one of {allowed_outputs}',
        ) from None
    return _lease_outputs(lease_kwargs)[output_key]


infisical_ssh_plugin = _types.CredentialPlugin(
    'Infisical SSH Certificate',
    inputs=infisical_ssh_inputs,
    backend=infisical_ssh_backend,
)

infisical_ssh_oidc_plugin = _types.CredentialPlugin(
    'Infisical SSH Certificate (OIDC)',
    inputs=infisical_ssh_oidc_inputs,
    backend=infisical_ssh_backend,
    plugin_description=(
        'Uses OIDC/JWT authentication for enhanced security with '
        'short-lived tokens'
    ),
)
