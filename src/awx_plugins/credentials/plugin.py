from __future__ import annotations

import os
import tempfile
import typing

from requests.exceptions import HTTPError


if typing.TYPE_CHECKING:
    import types as _tps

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


class CertFiles:
    """A context manager used for writing a certificate and (optional) key to
    $TMPDIR, and cleaning up afterwards.

    This is particularly useful as a shared resource for credential plugins
    that want to pull cert/key data out of the database and persist it
    temporarily to the file system so that it can loaded into the OpenSSL
    certificate chain (generally, for HTTPS requests plugins make via the
    Python requests library)

    with CertFiles(cert_data, key_data) as cert:
        # cert is string representing a path to the certificate or PEM file
        # temporarily written to disk
        requests.post(..., cert=cert)
    """

    certfile: typing.IO[bytes] | None = None

    def __init__(self, cert: str | None, key: str | None = None) -> None:
        self.cert = cert
        self.key = key

    def __enter__(self) -> str | None:
        if not self.cert:
            return None
        self.certfile = tempfile.NamedTemporaryFile('wb', delete=False)
        self.certfile.write(self.cert.encode())
        if self.key:
            self.certfile.write(b'\n')
            self.certfile.write(self.key.encode())
        self.certfile.flush()
        return str(self.certfile.name)

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: _tps.TracebackType | None,
    ) -> None:
        if self.certfile is None:
            return
        self.certfile.close()
        if os.path.exists(self.certfile.name):
            os.remove(self.certfile.name)
