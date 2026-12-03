from __future__ import annotations

import typing


if typing.TYPE_CHECKING:
    from . import _types


class CredentialPlugin(typing.NamedTuple):
    """Schema for credential plugins."""

    name: str
    inputs: _types.PluginInputs
    backend: object
    plugin_description: str = ''
