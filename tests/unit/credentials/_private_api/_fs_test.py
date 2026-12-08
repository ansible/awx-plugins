"""Tests for the shared credential plugin helpers."""

import pathlib

from awx_plugins.credentials._private_api import _fs


def test_cert_files_writes_cert_and_key() -> None:
    """The certificate and key should be on disk inside the context."""
    with _fs.CertFiles(certificate='CERT', private_key='KEY') as cert_path:
        assert cert_path is not None
        written_pem = cert_path.read_text(encoding='utf-8')

    assert written_pem == 'CERT\nKEY'


def test_cert_files_cleans_up_on_exit() -> None:
    """The temporary file should be closed and deleted on exit."""
    cert_files = _fs.CertFiles(certificate='CERT')

    with cert_files as cert_path:
        assert isinstance(cert_path, pathlib.Path)
        assert cert_path.exists()

    assert not cert_path.exists()


def test_cert_files_without_cert() -> None:
    """No file should be written without a certificate."""
    with _fs.CertFiles(certificate=None) as cert_path:
        assert cert_path is None


def test_as_requests_path_without_cert() -> None:
    """A missing certificate should reach ``requests`` as ``None``."""
    with _fs.CertFiles(certificate=None) as cert_path:
        assert _fs.as_requests_path(cert_path) is None


def test_as_requests_path_with_cert() -> None:
    """A written certificate should reach ``requests`` as a string path."""
    with _fs.CertFiles(certificate='CERT') as cert_path:
        assert _fs.as_requests_path(cert_path) == str(cert_path)
