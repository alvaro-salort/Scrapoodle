"""
Pruebas unitarias para concurrencia (ThreadPoolExecutor), reintentos,
redacción de secretos y autenticación por cookie/credenciales con httpx.
"""

from unittest.mock import MagicMock, patch

import httpx
import pytest

from moodle_scraper.config import ScraperConfig
from moodle_scraper.course_scraper import CourseProcessingStats, CourseScraper, _DownloadJob
from moodle_scraper.eventos import BusEventos
from moodle_scraper.parser import CourseModule
from moodle_scraper.session import MoodleAuthError, MoodleSession
from moodle_scraper.utils import redact_sensitive


def test_config_defaults_and_validation():
    cfg = ScraperConfig(session_cookie="abc123xyz")
    assert cfg.validate() == []
    assert cfg.max_workers == 3
    assert cfg.request_delay == 0.0
    assert cfg.max_retries == 3


def test_session_cookie_login_success():
    cfg = ScraperConfig(session_cookie="valid_cookie_123")
    session = MoodleSession(cfg)

    mock_resp = MagicMock(spec=httpx.Response)
    mock_resp.status_code = 200
    mock_resp.url = "https://aulas.itu.uncu.edu.ar/itu/my/"
    mock_resp.text = """
    <html>
        <div class="userbutton">Juan Perez</div>
        <script>var M = {cfg: {sesskey: "test_sesskey_999"}};</script>
    </html>
    """

    with patch.object(session.client, "request", return_value=mock_resp):
        assert session.login() is True
        assert session.is_authenticated is True
        assert session.sesskey == "test_sesskey_999"
        assert session.user_fullname == "Juan Perez"


def test_session_cookie_is_scoped_to_moodle_host():
    cfg = ScraperConfig(
        base_url="https://moodle.test/moodle/",
        session_cookie="secreto",
    )
    session = MoodleSession(cfg)

    same_host = session.client.build_request("GET", "https://moodle.test/moodle/my/")
    other_host = session.client.build_request("GET", "https://evil.test/x.png")

    assert "MoodleSession=secreto" in same_host.headers.get("cookie", "")
    assert "MoodleSession" not in other_host.headers.get("cookie", "")


def test_login_does_not_log_sesskey_or_username():
    cfg = ScraperConfig(
        base_url="https://moodle.test/moodle/",
        session_cookie="cookie_secreta_xyz",
    )
    eventos = []

    class Cap:
        def actualizar(self, evento):
            eventos.append(evento)

    bus = BusEventos([Cap()])
    session = MoodleSession(cfg, bus_eventos=bus)
    mock_resp = MagicMock(spec=httpx.Response)
    mock_resp.status_code = 200
    mock_resp.url = "https://moodle.test/moodle/my/"
    mock_resp.text = """
    <html>
        <div class="userbutton">Juan Perez</div>
        <script>var M = {cfg: {sesskey: "sesskey_secreto_999"}};</script>
    </html>
    """

    with patch.object(session.client, "request", return_value=mock_resp):
        session.login()

    assert session.sesskey == "sesskey_secreto_999"
    assert eventos
    assert all("sesskey_secreto_999" not in str(e.datos) for e in eventos)
    assert all("cookie_secreta_xyz" not in str(e.datos) for e in eventos)


def test_redact_sensitive_hides_tokens_and_secrets():
    raw = (
        "https://moodle.test/service.php?sesskey=abc123&logintoken=xyz999 "
        "MoodleSession=cookieval; password=mi_clave"
    )
    redacted = redact_sensitive(raw)
    assert "abc123" not in redacted
    assert "xyz999" not in redacted
    assert "cookieval" not in redacted
    assert "mi_clave" not in redacted
    assert "[OCULTO]" in redacted


def test_authenticated_request_detects_login_redirect():
    cfg = ScraperConfig(
        base_url="https://moodle.test/moodle/",
        session_cookie="expirada",
    )
    session = MoodleSession(cfg)
    session.is_authenticated = True
    mock_resp = MagicMock(spec=httpx.Response)
    mock_resp.status_code = 200
    mock_resp.url = "https://moodle.test/moodle/login/index.php"

    with patch.object(session.client, "request", return_value=mock_resp):
        with pytest.raises(MoodleAuthError):
            session.get("course/view.php?id=1")

    mock_resp.close.assert_called_once()


def test_session_cookie_login_failure():
    cfg = ScraperConfig(session_cookie="expired_cookie_123")
    session = MoodleSession(cfg)

    mock_resp = MagicMock(spec=httpx.Response)
    mock_resp.status_code = 200
    mock_resp.url = "https://aulas.itu.uncu.edu.ar/itu/login/index.php"
    mock_resp.text = "<html>Login</html>"

    with patch.object(session.client, "request", return_value=mock_resp):
        with pytest.raises(MoodleAuthError):
            session.login()


def test_get_retries_on_transient_transport_error(monkeypatch):
    cfg = ScraperConfig(base_url="https://moodle.test/", max_retries=2)
    session = MoodleSession(cfg)
    monkeypatch.setattr("moodle_scraper.session.time.sleep", lambda _s: None)

    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectError("red caída")
        return httpx.Response(503) if calls == 2 else httpx.Response(200, text="ok")

    session.client = httpx.Client(transport=httpx.MockTransport(handler))
    resp = session.get("my/")
    assert resp.status_code == 200
    assert calls == 3


def test_concurrent_download_execution(tmp_path):
    cfg = ScraperConfig(max_workers=4)
    session = MoodleSession(cfg)
    scraper = CourseScraper(session, cfg)

    stats = CourseProcessingStats()
    mod = CourseModule(id="1", mod_type="resource", name="Doc1.pdf")

    with patch.object(
        scraper.downloader,
        "download_file",
        return_value=(True, tmp_path / "Doc1.pdf", "Descargado correctamente"),
    ):
        jobs = [
            _DownloadJob(
                url=f"https://example.com/file{i}.pdf",
                dest_dir=tmp_path,
                fallback_name=f"file{i}.pdf",
                source_info=f"Recurso {i}",
                target_module=mod,
                is_direct_resource=True,
                section_name="Tema 1",
            )
            for i in range(5)
        ]

        scraper._execute_download_jobs(jobs, stats)
        assert stats.files_downloaded == 5
        assert stats.files_failed == 0
        assert len(mod.files) == 1


def test_concurrent_download_propagates_moodle_auth_error(tmp_path):
    cfg = ScraperConfig(max_workers=3)
    session = MoodleSession(cfg)
    scraper = CourseScraper(session, cfg)
    stats = CourseProcessingStats()

    with patch.object(
        scraper.downloader,
        "download_file",
        side_effect=MoodleAuthError("sesión expirada"),
    ):
        jobs = [
            _DownloadJob(
                url=f"https://example.com/file{i}.pdf",
                dest_dir=tmp_path,
                fallback_name=f"file{i}.pdf",
                source_info=f"Recurso {i}",
            )
            for i in range(3)
        ]

        with pytest.raises(MoodleAuthError, match="sesión expirada"):
            scraper._execute_download_jobs(jobs, stats)


def test_login_fetches_fresh_logintoken_and_allows_retry():
    cfg = ScraperConfig(
        base_url="https://aulas.itu.uncu.edu.ar/itu/",
        user="alvaro",
        password="wrong_password",
    )
    session = MoodleSession(cfg)

    get_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal get_calls
        if request.method == "GET" and str(request.url) == "https://aulas.itu.uncu.edu.ar/itu/login/index.php":
            get_calls += 1
            return httpx.Response(
                200,
                headers={
                    "Set-Cookie": f"MoodleSession=sess_{get_calls}; path=/itu/; secure; SameSite=None",
                    "Content-Type": "text/html; charset=utf-8",
                },
                content=f'<input type="hidden" name="logintoken" value="token_{get_calls}">'.encode(),
            )
        if request.method == "POST" and str(request.url) == "https://aulas.itu.uncu.edu.ar/itu/login/index.php":
            body = request.content.decode()
            cookie_hdr = request.headers.get("cookie", "")
            expected_token = f"logintoken=token_{get_calls}"
            expected_cookie = f"MoodleSession=sess_{get_calls}"
            if expected_token in body and expected_cookie in cookie_hdr and "password=correct_password" in body:
                return httpx.Response(
                    200,
                    headers={"Content-Type": "text/html; charset=utf-8"},
                    content=b'<html><div class="userbutton">Alvaro ITU</div><script>var M = {cfg: {sesskey: "sk_ok"}};</script></html>',
                )
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html; charset=utf-8"},
                content=b'<html><div id="loginerrormessage">Acceso inv\xc3\xa1lido. Por favor, int\xc3\xa9ntelo otra vez.</div></html>',
            )
        return httpx.Response(404)

    session.client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)

    with pytest.raises(MoodleAuthError) as exc_info:
        session.login()
    assert session.is_invalid_credentials_error(exc_info.value) is True
    assert get_calls == 1

    cfg.password = "correct_password"
    assert session.login() is True
    assert get_calls == 2
    assert session.is_authenticated is True
    assert session.sesskey == "sk_ok"
    assert session.user_fullname == "Alvaro ITU"


def test_extract_user_fullname_ignores_usermenu_dropdown():
    cfg = ScraperConfig(base_url="https://aulas.itu.uncu.edu.ar/itu/")
    session = MoodleSession(cfg)
    dashboard_html = """
    <html>
        <div class="usermenu">
            <div class="dropdown-menu">
                <a href="#">Perfil</a><a href="#">Calificaciones</a><a href="#">Cerrar sesión</a>
            </div>
        </div>
        <div class="logininfo">
            Usted se ha identificado como <a href="https://aulas.itu.uncu.edu.ar/itu/user/profile.php?id=999">JUAN PEREZ</a>
        </div>
    </html>
    """
    assert session._extract_user_fullname(dashboard_html) == "JUAN PEREZ"
