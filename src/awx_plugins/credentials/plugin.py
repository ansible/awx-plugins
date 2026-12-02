from __future__ import annotations

import typing

from requests.exceptions import HTTPError


if typing.TYPE_CHECKING:
    from . import _types


class CredentialPlugin(typing.NamedTuple):
    """Schema for credential plugins."""

    name: str
    inputs: _types.PluginInputs
    backend: object
    plugin_description: str = ''


def raise_for_status(resp):  # type: ignore[no-untyped-def]  # FIXME
    resp.raise_for_status()
    if resp.status_code >= 300:
        exc = HTTPError()
        setattr(exc, 'response', resp)
        raise exc
