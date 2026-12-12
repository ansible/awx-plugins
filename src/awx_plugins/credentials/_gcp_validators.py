"""Input checks shared by the GCP Secret Manager credential plugins.

Kept apart from ``_gcp_access`` so that neither module exceeds this
repo's ``wemake-python-styleguide`` cap of 7 functions and classes per
module. Every message is fixed and never echoes the rejected value.
"""

from __future__ import annotations

import re


_SECRET_PROJECT_PATTERN = re.compile(
    r'[a-z][-a-z0-9]{4,28}[a-z0-9]|[0-9]+',
)
_SECRET_NAME_PATTERN = re.compile(
    r'[A-Za-z0-9_-]{1,255}',
)
_SECRET_VERSION_PATTERN = re.compile(
    r'latest|[0-9]+|(?!NEW$)[A-Za-z][A-Za-z0-9_-]{0,62}',
)


def validate_secret_project(project: str | None) -> str:
    """Validate the project holding the secrets.

    :param project: The ``secret_project`` input value: a GCP project ID
        or a project number.
    :returns: The validated project, unchanged.
    :raises RuntimeError: If the value is not a project ID or number.
        The message is fixed and never echoes the value.
    """
    if not project or not _SECRET_PROJECT_PATTERN.fullmatch(project):
        raise RuntimeError(
            'Invalid "secret_project" value: expected a project ID (6 '
            'to 30 characters of lowercase letters, digits and hyphens, '
            'starting with a letter and not ending with a hyphen) or a '
            'project number (digits only).',
        )
    return project


def validate_secret_name(secret_name: str | None) -> str:
    """Validate the Secret Manager secret ID.

    :param secret_name: The ``secret_name`` metadata value.
    :returns: The validated secret ID, unchanged.
    :raises RuntimeError: If the value is not a valid secret ID.
        The message is fixed and never echoes the value.
    """
    if not secret_name or not _SECRET_NAME_PATTERN.fullmatch(secret_name):
        raise RuntimeError(
            'Invalid "secret_name" value: expected the secret ID (1 to '
            '255 characters of letters, digits, underscores and '
            'hyphens).',
        )
    return secret_name


def validate_secret_version(secret_version: str | None) -> str:
    """Validate the Secret Manager version selector.

    :param secret_version: The ``secret_version`` metadata value.
    :returns: The validated version, unchanged.
    :raises RuntimeError: If the value is not ``latest``, a version
        number or a version alias. The message is fixed and never
        echoes the value.
    """
    if not secret_version or not _SECRET_VERSION_PATTERN.fullmatch(
        secret_version,
    ):
        raise RuntimeError(
            'Invalid "secret_version" value: expected "latest", a '
            'version number, or a version alias (up to 63 characters '
            'of letters, digits, underscores and hyphens, starting '
            'with a letter and not equal to "NEW").',
        )
    return secret_version
