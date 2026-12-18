"""
Gestor de Sesión y Autenticación para Moodle 4.x usando httpx.Client.

Sin caché SQLite ni librerías externas de caché: el control de archivos vigentes
lo centraliza manifest.json. No importa Logger ni PoodleUI; emite eventos en BusEventos.
"""

from contextlib import contextmanager
import functools
import re
import ssl
import threading
import time
from typing import Iterator, Optional, Tuple
from urllib.parse import urljoin, urlparse

import httpx
from selectolax.lexbor import LexborHTMLParser

from moodle_scraper.config import ScraperConfig
from moodle_scraper.eventos import BusEventos, Evento
from moodle_scraper.utils import redact_sensitive

_TRANSIENT_STATUS_CODES = {502, 503, 504}


@functools.lru_cache(maxsize=1)
def _get_ssl_context() -> ssl.SSLContext:
    """Reutiliza el contexto SSL por defecto."""
    return ssl.create_default_context()


class MoodleAuthError(Exception):
    """Excepción lanzada cuando la autenticación falla o la sesión expira."""

    def __init__(self, message: str, *, invalid_credentials: bool = False):
        super().__init__(redact_sensitive(message))
        self.invalid_credentials = invalid_credentials


class MoodleSession:
    """Administra la sesión HTTP, autenticación, rate limit y reintentos con httpx."""

    def __init__(self, config: ScraperConfig, bus_eventos: Optional[BusEventos] = None):
        self.config = config
        self.bus_eventos = bus_eventos if bus_eventos is not None else BusEventos()
        self.sesskey: Optional[str] = None
        self.is_authenticated: bool = False
        self.user_fullname: Optional[str] = None
        self._rate_lock = threading.Lock()
        self._last_request_at = 0.0

        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
            "Connection": "keep-alive",
        }

        cookies = httpx.Cookies()
        if self.config.session_cookie:
            self._set_scoped_cookie(cookies, self.config.session_cookie)

        self.client = httpx.Client(
            headers=headers,
            cookies=cookies,
            timeout=httpx.Timeout(float(config.timeout), connect=10.0),
            follow_redirects=True,
            verify=_get_ssl_context(),
        )

    def _log(self, nivel: str, mensaje: str) -> None:
        self.bus_eventos.publicar(
            Evento("log", {"nivel": nivel, "mensaje": redact_sensitive(mensaje)})
        )

    def _set_scoped_cookie(self, cookies: httpx.Cookies, value: str) -> None:
        hostname = urlparse(self.config.base_url).hostname or ""
        cookies.set("MoodleSession", value, domain=hostname, path="/")

    def _wait_rate_limit(self) -> None:
        delay = self.config.request_delay
        if delay <= 0:
            return
        with self._rate_lock:
            now = time.monotonic()
            wait = delay - (now - self._last_request_at)
            if wait > 0:
                time.sleep(wait)
            self._last_request_at = time.monotonic()

    def close(self) -> None:
        """Cierra el cliente HTTP."""
        try:
            self.client.close()
        except Exception:
            pass

    @staticmethod
    def is_login_url(url: str) -> bool:
        """Indica si una URL corresponde a la página de login de Moodle."""
        path = urlparse(str(url) if url else "").path.lower().rstrip("/")
        return path == "/login/index.php" or path.endswith("/login/index.php")

    @staticmethod
    def is_invalid_credentials_error(error: BaseException) -> bool:
        """Indica si un error de autenticación se debe a credenciales rechazadas."""
        if getattr(error, "invalid_credentials", False):
            return True
        msg = str(error).lower()
        if any(net in msg for net in ("no se pudo conectar", "error de red")):
            return False
        return any(
            kw in msg
            for kw in (
                "acceso inválido",
                "acceso invalido",
                "invalid login",
                "credenciales fueron rechazadas",
                "error de autenticación reportado por moodle",
                "error de autenticacion reportado por moodle",
                "cookie de sesión",
                "cookie de sesion",
                "credenciales incompletas",
            )
        )

    def is_login_response(self, response: httpx.Response) -> bool:
        """Indica si la respuesta terminó en la página de login (sesión expirada)."""
        return self.is_login_url(str(getattr(response, "url", "")))

    def _resolve_url(self, endpoint: str) -> str:
        """Construye una URL absoluta a partir de un endpoint relativo."""
        return urljoin(self.config.base_url, endpoint)

    def extract_logintoken(self) -> Tuple[str, str]:
        """Obtiene el token CSRF (logintoken) y anchor desde login/index.php."""
        login_url = self._resolve_url("login/index.php")
        self._log("info", f"Obteniendo página de login: {login_url}")

        try:
            resp = self._request_with_retry("GET", login_url)
            resp.raise_for_status()
        except Exception as e:
            raise MoodleAuthError(f"No se pudo conectar a la página de login de Moodle: {e}")

        tree = LexborHTMLParser(resp.text)
        token_input = tree.css_first("input[name='logintoken']")
        logintoken = (token_input.attributes.get("value") or "") if token_input else ""

        anchor_input = tree.css_first("input[name='anchor']")
        anchor = (anchor_input.attributes.get("value") or "") if anchor_input else ""

        if not logintoken:
            match = re.search(r'name=["\']logintoken["\']\s+value=["\']([^"\']+)["\']', resp.text)
            if match:
                logintoken = match.group(1)

        if not logintoken:
            self._log("warn", "No se encontró 'logintoken' en el formulario de login. Continuando sin él.")

        return logintoken, anchor

    def login(self, username: Optional[str] = None, password: Optional[str] = None) -> bool:
        """Autentica en Moodle 4.x mediante credenciales o cookie MoodleSession."""
        self.is_authenticated = False
        self.sesskey = None
        self.user_fullname = None

        if self.config.session_cookie and not username and not password:
            self._set_scoped_cookie(self.client.cookies, self.config.session_cookie)
            self._log("info", "Validando sesión mediante cookie MoodleSession...")
            try:
                resp = self.get("my/")
            except Exception as e:
                raise MoodleAuthError(f"Error de red validando cookie de sesión: {e}")

            if self.is_login_response(resp):
                raise MoodleAuthError(
                    "La cookie de sesión (MOODLE_SESSION_COOKIE) es inválida o ha expirado.",
                    invalid_credentials=True,
                )

            tree = LexborHTMLParser(resp.text)
            self.sesskey = self._extract_sesskey(resp.text)
            self.user_fullname = self._extract_user_fullname(tree)
            self.is_authenticated = True

            user_disp = self.user_fullname or "Sesión SSO"
            self._log("success", f"Sesión validada correctamente. Conectado como: {user_disp}")
            if self.sesskey:
                self._log("info", "Clave de sesión obtenida")
            return True

        user = username or self.config.user
        pwd = password or self.config.password

        if not user or not pwd:
            raise MoodleAuthError(
                "Credenciales incompletas. Ingresá usuario y contraseña (o cookie).",
                invalid_credentials=True,
            )

        # Limpiar cookies previas antes de negociar un nuevo token CSRF y sesión
        self.client.cookies.clear()

        logintoken, anchor = self.extract_logintoken()
        login_post_url = self._resolve_url("login/index.php")
        payload = {
            "anchor": anchor,
            "logintoken": logintoken,
            "username": user,
            "password": pwd,
            "rememberusername": "1",
        }

        self._log("info", "Autenticando en Moodle...")
        try:
            self._wait_rate_limit()
            resp = self.client.post(login_post_url, data=payload)
            resp.raise_for_status()
        except Exception as e:
            raise MoodleAuthError(f"Error de red durante el intento de login: {e}")

        tree = LexborHTMLParser(resp.text)
        error_elem = None
        for sel in ("#loginerrormessage", ".alert-danger", ".notifyproblem", "span.error"):
            cand = tree.css_first(sel)
            if cand and cand.text(strip=True):
                error_elem = cand
                break
        if error_elem:
            error_text = error_elem.text(strip=True)
            raise MoodleAuthError(
                f"Error de autenticación reportado por Moodle: {error_text}",
                invalid_credentials=True,
            )

        if self.is_login_response(resp) and tree.css_first("input[name='password']"):
            raise MoodleAuthError(
                "Fallo de autenticación: Las credenciales fueron rechazadas por Moodle.",
                invalid_credentials=True,
            )

        self.sesskey = self._extract_sesskey(resp.text)
        self.user_fullname = self._extract_user_fullname(tree)
        self.is_authenticated = True

        self._log("success", f"Sesión iniciada correctamente: {self.user_fullname or 'Cuenta Moodle'}")
        if self.sesskey:
            self._log("info", "Clave de sesión obtenida")

        return True

    def _extract_sesskey(self, html_content: str) -> Optional[str]:
        """Extrae el sesskey desde configuraciones JS o HTML."""
        for pattern in (
            r'["\']?sesskey["\']?\s*[:=]\s*["\']([a-zA-Z0-9_-]+)["\']',
            r'[?&]sesskey=([a-zA-Z0-9_-]+)',
            r'<input[^>]+name=["\']sesskey["\'][^>]+value=["\']([a-zA-Z0-9_-]+)["\']',
        ):
            match = re.search(pattern, html_content)
            if match:
                return match.group(1)
        return None

    def _extract_user_fullname(self, tree: LexborHTMLParser | str) -> Optional[str]:
        """Extrae el nombre completo del usuario conectado desde el navbar o pie de sesión."""
        if isinstance(tree, str):
            tree = LexborHTMLParser(tree)
        for sel in (".usertext", ".userbutton", ".logininfo a[href*='user/profile.php']"):
            elem = tree.css_first(sel)
            if elem:
                text = elem.text(strip=True)
                if text:
                    return text

        user_menu = tree.css_first(".usermenu")
        if user_menu:
            menu_tree = LexborHTMLParser(user_menu.html or "")
            for drop in menu_tree.css(".dropdown-menu, #user-action-menu, .sr-only, .accesshide"):
                drop.decompose()
            text = menu_tree.text(strip=True)
            if text:
                return text
        return None

    def _request_with_retry(self, method: str, target_url: str, **kwargs) -> httpx.Response:
        retries = max(0, self.config.max_retries)
        attempt = 0
        while True:
            self._wait_rate_limit()
            try:
                response = self.client.request(method, target_url, **kwargs)
            except httpx.TransportError as exc:
                if attempt >= retries:
                    raise
                self._log("warn", f"Error de red transitorio ({exc}); reintentando ({attempt + 1}/{retries})...")
                time.sleep(0.5 * (2 ** attempt))
                attempt += 1
                continue

            if response.status_code in _TRANSIENT_STATUS_CODES and attempt < retries:
                response.close()
                self._log(
                    "warn",
                    f"Respuesta HTTP {response.status_code}; reintentando ({attempt + 1}/{retries})...",
                )
                time.sleep(0.5 * (2 ** attempt))
                attempt += 1
                continue
            return response

    def _check_session_active(self, response: httpx.Response) -> httpx.Response:
        if self.is_authenticated and self.is_login_response(response):
            response.close()
            raise MoodleAuthError("La sesión de Moodle expiró o fue invalidada. Volvé a iniciar sesión.")
        return response

    def get(self, url_or_endpoint: str, **kwargs) -> httpx.Response:
        """Petición GET con rate limit, reintentos transitorios y detección de sesión expirada."""
        target_url = self._resolve_url(url_or_endpoint)
        response = self._request_with_retry("GET", target_url, **kwargs)
        return self._check_session_active(response)

    def post(self, url_or_endpoint: str, **kwargs) -> httpx.Response:
        """Petición POST con rate limit y detección de sesión expirada."""
        self._wait_rate_limit()
        target_url = self._resolve_url(url_or_endpoint)
        response = self.client.post(target_url, **kwargs)
        return self._check_session_active(response)

    @contextmanager
    def stream_get(self, url_or_endpoint: str, **kwargs) -> Iterator[httpx.Response]:
        """Descarga en streaming real (sin cargar el archivo completo en memoria)."""
        target_url = self._resolve_url(url_or_endpoint)
        retries = max(0, self.config.max_retries)
        attempt = 0
        while True:
            self._wait_rate_limit()
            try:
                cm = self.client.stream("GET", target_url, **kwargs)
                response = cm.__enter__()
            except httpx.TransportError as exc:
                if attempt >= retries:
                    raise
                self._log("warn", f"Error de red transitorio ({exc}); reintentando ({attempt + 1}/{retries})...")
                time.sleep(0.5 * (2 ** attempt))
                attempt += 1
                continue

            if response.status_code in _TRANSIENT_STATUS_CODES and attempt < retries:
                cm.__exit__(None, None, None)
                self._log(
                    "warn",
                    f"Respuesta HTTP {response.status_code}; reintentando ({attempt + 1}/{retries})...",
                )
                time.sleep(0.5 * (2 ** attempt))
                attempt += 1
                continue

            try:
                if self.is_authenticated and self.is_login_response(response):
                    raise MoodleAuthError("La sesión de Moodle expiró durante la descarga. Volvé a iniciar sesión.")
                yield response
            finally:
                cm.__exit__(None, None, None)
            return
