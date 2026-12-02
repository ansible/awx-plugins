"""Utils for temporarily storing files on disk."""

from __future__ import annotations

import os as _os
import tempfile as _tmp_file
import typing as _t


if _t.TYPE_CHECKING:
    import types as _tps


class CertFiles:
    """A context manager for writing a certificate and key to $TMPDIR.

    The key is optional. It's cleaned up afterwards.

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

    certfile: _t.IO[bytes] | None = None

    def __init__(
        self: _t.Self,
        cert: str | None,
        key: str | None = None,
    ) -> None:
        """Store the public and the private key values."""
        self.cert = cert
        self.key = key

    def __enter__(self: _t.Self) -> str | None:
        """Write the merged public and private key into a file."""
        if not self.cert:
            return None

        # FIXME: This shadows the class attribute which was in the original
        # FIXME: implementation but is rather pointless.
        self.certfile = _tmp_file.NamedTemporaryFile(  # noqa: WPS601
            mode='wb',
            delete=False,
        )
        self.certfile.write(self.cert.encode())
        if self.key:
            self.certfile.write(b'\n')
            self.certfile.write(self.key.encode())
        self.certfile.flush()
        return str(self.certfile.name)

    def __exit__(
        self: _t.Self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: _tps.TracebackType | None,
    ) -> None:
        """Clean up the temporary file upon CM exit."""
        if self.certfile is None:
            return
        self.certfile.close()
        # FIXME: The following expressions contain `typing.Any`
        if _os.path.exists(self.certfile.name):  # type: ignore[misc]
            _os.remove(self.certfile.name)  # type: ignore[misc]
