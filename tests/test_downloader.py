"""
Pruebas unitarias para resolución de nombres de archivo, cabeceras Content-Disposition
y descargas en streaming con httpx (sin dependencia de requests).
"""

from contextlib import contextmanager
from unittest.mock import MagicMock

import httpx
import pytest

from moodle_scraper.config import ScraperConfig
from moodle_scraper.downloader import Downloader
from moodle_scraper.manifest import sha256_file
from moodle_scraper.session import MoodleAuthError, MoodleSession


def _make_stream_mock(response):
    @contextmanager
    def _cm(_url, **_kwargs):
        yield response

    return _cm


def _make_downloader(response=None):
    session_mock = MagicMock()
    if response is not None:
        session_mock.stream_get.side_effect = _make_stream_mock(response)
    config = ScraperConfig()
    return Downloader(session_mock, config)


def _mock_response(url: str, headers: dict, chunks=None):
    response = MagicMock(spec=httpx.Response)
    response.url = url
    response.headers = headers
    response.raise_for_status.return_value = None
    response.iter_bytes.return_value = chunks if chunks is not None else []
    return response


def test_extract_filename_rfc5987():
    downloader = _make_downloader()
    resp = _mock_response(
        "https://moodle.test/file",
        {"Content-Disposition": "attachment; filename*=UTF-8''Gu%C3%ADa%20de%20Trabajos%20Pr%C3%A1cticos.pdf"},
    )
    assert downloader.extract_filename_from_headers(resp) == "Guía de Trabajos Prácticos.pdf"


def test_extract_filename_standard_quotes():
    downloader = _make_downloader()
    resp = _mock_response(
        "https://moodle.test/file",
        {"Content-Disposition": 'attachment; filename="Teoria_Arquitectura_2025.pptx"'},
    )
    assert downloader.extract_filename_from_headers(resp) == "Teoria_Arquitectura_2025.pptx"


def test_resolve_filename_fallback_with_content_type():
    downloader = _make_downloader()
    resp = _mock_response(
        "https://aulas.itu.uncu.edu.ar/itu/mod/resource/view.php?id=999",
        {"Content-Type": "application/pdf"},
    )
    assert downloader.resolve_filename(resp, fallback_name="Resumen de Cursada") == "Resumen de Cursada.pdf"


def test_resolve_filename_from_url_path():
    downloader = _make_downloader()
    resp = _mock_response(
        "https://aulas.itu.uncu.edu.ar/itu/pluginfile.php/123/mod_resource/content/1/Presentacion.pdf",
        {},
    )
    assert downloader.resolve_filename(resp, fallback_name="Default") == "Presentacion.pdf"


def test_extract_filename_repairs_utf8_read_as_latin1():
    downloader = _make_downloader()
    resp = _mock_response(
        "https://moodle.test/file",
        {"Content-Disposition": 'attachment; filename="PresentaciÃ³n.pdf"'},
    )
    assert downloader.extract_filename_from_headers(resp) == "Presentación.pdf"


def test_resolve_filename_repairs_mojibake_before_sanitizing():
    downloader = _make_downloader()
    resp = _mock_response(
        "https://moodle.test/pluginfile.php/1/InvestigaciÃ³n.pdf",
        {"Content-Disposition": 'attachment; filename="InvestigaciÃ³n.pdf"'},
    )
    filename = downloader.resolve_filename(resp)
    assert filename == "Investigacion.pdf"
    assert "A3" not in filename


def test_download_file_adds_suffix_before_extension(tmp_path):
    response = _mock_response(
        "https://moodle.test/pluginfile.php/1/image.png",
        {"Content-Disposition": 'inline; filename="image.png"', "Content-Length": "4"},
        chunks=[b"data"],
    )
    downloader = _make_downloader(response)

    success, path, _ = downloader.download_file(
        response.url,
        tmp_path,
        filename_suffix="abc123",
    )

    assert success is True
    assert path == tmp_path / "image-abc123.png"
    assert path.read_bytes() == b"data"


def test_download_file_rejects_non_image_content_type(tmp_path):
    response = _mock_response(
        "https://moodle.test/pluginfile.php/1/image.png",
        {"Content-Type": "text/html; charset=utf-8", "Content-Length": "100"},
        chunks=[b"<html>login</html>"],
    )
    downloader = _make_downloader(response)

    success, path, msg = downloader.download_file(
        response.url,
        tmp_path,
        allowed_content_prefix="image/",
    )

    assert success is False
    assert path is None
    assert "Tipo de contenido no permitido" in msg
    assert not (tmp_path / "image.png").exists()


def test_download_file_accepts_octet_stream_for_image_extension(tmp_path):
    response = _mock_response(
        "https://moodle.test/pluginfile.php/1/image.png",
        {"Content-Type": "application/octet-stream", "Content-Length": "4"},
        chunks=[b"data"],
    )
    downloader = _make_downloader(response)

    success, path, _ = downloader.download_file(
        response.url,
        tmp_path,
        allowed_content_prefix="image/",
    )

    assert success is True
    assert path == tmp_path / "image.png"


def test_download_file_rejects_oversized_by_content_length(tmp_path):
    response = _mock_response(
        "https://moodle.test/pluginfile.php/1/image.png",
        {"Content-Type": "image/png", "Content-Length": "100"},
    )
    downloader = _make_downloader(response)

    success, path, msg = downloader.download_file(
        response.url,
        tmp_path,
        allowed_content_prefix="image/",
        max_bytes=10,
    )

    assert success is False
    assert path is None
    assert "tamaño máximo" in msg
    assert list(tmp_path.iterdir()) == []


def test_download_file_rejects_oversized_while_streaming(tmp_path):
    response = _mock_response(
        "https://moodle.test/pluginfile.php/1/image.png",
        {"Content-Type": "image/png", "Content-Disposition": 'inline; filename="image.png"'},
        chunks=[b"0123456789ABCDEF"],
    )
    downloader = _make_downloader(response)

    success, path, msg = downloader.download_file(
        response.url,
        tmp_path,
        allowed_content_prefix="image/",
        max_bytes=5,
    )

    assert success is False
    assert path is None
    assert "tamaño máximo" in msg
    assert list(tmp_path.iterdir()) == []


def test_download_file_rejects_html_when_a_binary_is_expected(tmp_path):
    response = _mock_response(
        "https://moodle.test/pluginfile.php/1/documento.pdf",
        {
            "Content-Type": "text/html; charset=utf-8",
            "Content-Disposition": 'attachment; filename="documento.pdf"',
            "Content-Length": "100",
        },
    )
    downloader = _make_downloader(response)

    success, path, msg = downloader.download_file(response.url, tmp_path)

    assert success is False
    assert path is None
    assert "HTML" in msg
    assert list(tmp_path.iterdir()) == []


def test_download_file_raises_when_moodle_redirects_to_login(tmp_path):
    config = ScraperConfig(base_url="https://moodle.test/moodle/")
    session = MoodleSession(config)
    downloader = Downloader(session, config)

    response = _mock_response(
        "https://moodle.test/moodle/login/index.php",
        {"Content-Type": "text/html"},
    )
    session.stream_get = _make_stream_mock(response)

    with pytest.raises(MoodleAuthError):
        downloader.download_file("https://moodle.test/moodle/pluginfile.php/1/a.pdf", tmp_path)


def test_download_file_rejects_incomplete_download(tmp_path):
    response = _mock_response(
        "https://moodle.test/pluginfile.php/1/documento.pdf",
        {
            "Content-Type": "application/pdf",
            "Content-Disposition": 'attachment; filename="documento.pdf"',
            "Content-Length": "100",
        },
        chunks=[b"corto"],
    )
    downloader = _make_downloader(response)

    success, path, msg = downloader.download_file(response.url, tmp_path)

    assert success is False
    assert path is None
    assert "incompleta" in msg
    assert list(tmp_path.iterdir()) == []


def test_download_file_records_size_and_sha256(tmp_path):
    response = _mock_response(
        "https://moodle.test/pluginfile.php/1/documento.pdf",
        {
            "Content-Type": "application/pdf",
            "Content-Disposition": 'attachment; filename="documento.pdf"',
            "Content-Length": "4",
        },
        chunks=[b"data"],
    )
    downloader = _make_downloader(response)
    metadata = {}

    success, path, _ = downloader.download_file(
        response.url,
        tmp_path,
        metadata_out=metadata,
    )

    assert success is True
    assert path is not None
    assert metadata["size"] == 4
    assert metadata["sha256"] == sha256_file(path)
    assert metadata["url"] == response.url
