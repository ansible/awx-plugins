"""Utils for temporarily storing files on disk."""

from __future__ import annotations

import contextlib as _ctx
import pathlib as _pth
import tempfile as _tmp_file
import typing as _t


@_ctx.contextmanager
def _store_self_cleaned_tmp_files(
    *,
    certificate: str | None,
    private_key: str | None = None,
) -> _t.Generator[_pth.Path | None, None, None]:
    """Write a certificate and key to $TMPDIR.

    Meant for use as a context manager (or a decorator).

    The key is optional. It's cleaned up afterwards.

    This is particularly useful as a shared resource for credential plugins
    that want to pull cert/key data out of the database and persist it
    temporarily to the file system so that it can loaded into the OpenSSL
    certificate chain (generally, for HTTPS requests plugins make via the
    Python requests library)

    with CertFiles(cert_data, key_data) as cert_path:
        # cert is string representing a path to the certificate or PEM file
        # temporarily written to disk
        requests.post(..., cert=str(cert_path))
    """
    if not certificate:
        yield None
        return

    with _tmp_file.NamedTemporaryFile(mode='wb') as cert_fd:
        cert_fd.write(certificate.encode(encoding='utf-8'))
        if private_key is not None:
            cert_fd.write(b'\n')
            cert_fd.write(private_key.encode(encoding='utf-8'))
        cert_fd.flush()
        yield _pth.Path(cert_fd.name)


CertFiles = _store_self_cleaned_tmp_files


def as_trust_store_location_for_requests(
    cert_path: _pth.Path | None,
    /,
) -> str | None:
    """Turn a path yielded by :func:`CertFiles` into a ``requests`` argument.

    ``requests`` only treats a :class:`str` as a CA bundle or client
    certificate path, and treats :data:`None` as "use the default". A
    missing certificate must therefore stay :data:`None` rather than
    become the string ``'None'``, which ``requests`` would look up as a
    file and fail on.

    :param cert_path: The certificate file path :func:`CertFiles`
        yielded, or :data:`None` when there's no certificate.
    :returns: The path as a string, or :data:`None` to keep the
        ``requests`` default.
    """
    # Ref: https://github.com/psf/requests/issues/7656
    return None if cert_path is None else str(cert_path)
