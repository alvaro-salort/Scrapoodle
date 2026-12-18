"""
Configuración de Scrapoodle usando dataclass de la biblioteca estándar.
Prioriza el login interactivo por CLI y admite .env / variables de entorno / flags.
"""

from dataclasses import dataclass, field
import getpass
import os
from pathlib import Path
from typing import List, Optional
from urllib.parse import urlparse

DEFAULT_BASE_URL = "https://aulas.itu.uncu.edu.ar/itu/"

_PLACEHOLDER_USERS = {"tu_usuario_aqui", "tu_usuario"}
_PLACEHOLDER_PASSWORDS = {"tu_contraseña_aqui", "tu_contrasena_aqui", "tu_password_aqui"}
_PLACEHOLDER_COOKIES = {"tu_cookie_moodlesession_aqui", ""}

_SECRET_ENV_KEYS = {"MOODLE_PASSWORD", "MOODLE_SESSION_COOKIE"}


def _normalize_url(url: str) -> str:
    url = url.strip()
    if url and not url.endswith("/"):
        return url + "/"
    return url


def _parse_bool(value: str, key: str) -> bool:
    normalized = value.strip().lower()
    if normalized in ("1", "true", "yes", "si", "sí", "on"):
        return True
    if normalized in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"Valor booleano inválido para {key}: {value!r}")


def _parse_int(value: str, key: str) -> int:
    try:
        return int(value.strip())
    except ValueError as exc:
        raise ValueError(f"Valor entero inválido para {key}: {value!r}") from exc


def _parse_float(value: str, key: str) -> float:
    try:
        return float(value.strip())
    except ValueError as exc:
        raise ValueError(f"Valor numérico inválido para {key}: {value!r}") from exc


def _parse_env_file(path: Path) -> dict[str, str]:
    """Lee un archivo .env simple ignorando líneas vacías y comentarios (#)."""
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key:
            values[key] = val
    return values


@dataclass
class ScraperConfig:
    """Configuración central de Scrapoodle."""

    user: str = ""
    password: str = ""
    base_url: str = DEFAULT_BASE_URL
    download_dir: Path = field(default_factory=lambda: Path("./downloads"))
    timeout: int = 30
    max_retries: int = 3
    chunk_size_kb: int = 8
    overwrite_existing: bool = False
    save_section_summaries: bool = True
    save_consolidated_markdown: bool = True
    max_workers: int = 3
    request_delay: float = 0.0
    session_cookie: Optional[str] = None

    def __post_init__(self) -> None:
        self.base_url = _normalize_url(self.base_url) if self.base_url else ""
        if not isinstance(self.download_dir, Path):
            self.download_dir = Path(self.download_dir)

    def validate(self) -> List[str]:
        """Valida que los parámetros indispensables sean coherentes."""
        errors: List[str] = []
        parsed = urlparse(self.base_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            errors.append("La URL base de Moodle no es válida (debe iniciar con http:// o https://).")
        if not self.session_cookie:
            if not self.user:
                errors.append("El usuario (MOODLE_USER) no está configurado.")
            if not self.password:
                errors.append("La contraseña (MOODLE_PASSWORD) no está configurada.")
        if self.max_workers < 1:
            errors.append("MAX_WORKERS debe ser al menos 1.")
        if self.request_delay < 0:
            errors.append("REQUEST_DELAY no puede ser negativo.")
        if self.timeout <= 0:
            errors.append("REQUEST_TIMEOUT debe ser mayor a 0.")
        if self.max_retries < 0:
            errors.append("MAX_RETRIES no puede ser negativo.")
        if self.chunk_size_kb <= 0:
            errors.append("CHUNK_SIZE_KB debe ser mayor a 0.")
        return errors

    @property
    def chunk_size(self) -> int:
        """Tamaño de chunk en bytes para streaming."""
        return self.chunk_size_kb * 1024


def load_config(env_path: Optional[str | Path] = None) -> ScraperConfig:
    """
    Carga configuración opcional desde .env y variables de entorno.
    Las variables de entorno del sistema tienen prioridad sobre el archivo .env.
    Si MOODLE_BASE_URL no está definida en ninguna fuente, queda vacía para que
    el CLI permita elegir la URL por defecto (ITU) o la de otra facultad.
    """
    env_values: dict[str, str] = {}
    if env_path is not None:
        candidate = Path(env_path)
        if candidate.exists():
            env_values = _parse_env_file(candidate)
    elif Path(".env").exists():
        env_values = _parse_env_file(Path(".env"))

    def get_raw(key: str) -> Optional[str]:
        if key in os.environ:
            return os.environ[key]
        return env_values.get(key)

    def get_parsed(key: str, default, parser):
        raw = get_raw(key)
        if raw is None or raw.strip() == "":
            return default
        try:
            return parser(raw, key)
        except ValueError:
            if key in _SECRET_ENV_KEYS:
                raise ValueError(f"Valor inválido para {key}.") from None
            raise

    raw_base_url = get_raw("MOODLE_BASE_URL")
    base_url = _normalize_url(raw_base_url) if raw_base_url and raw_base_url.strip() else ""

    raw_download_dir = get_raw("DOWNLOAD_DIR")
    download_dir = Path(raw_download_dir.strip()) if raw_download_dir and raw_download_dir.strip() else Path("./downloads")

    config = ScraperConfig(
        user=(get_raw("MOODLE_USER") or "").strip(),
        password=get_raw("MOODLE_PASSWORD") or "",
        base_url=base_url,
        download_dir=download_dir,
        timeout=get_parsed("REQUEST_TIMEOUT", 30, _parse_int),
        max_retries=get_parsed("MAX_RETRIES", 3, _parse_int),
        chunk_size_kb=get_parsed("CHUNK_SIZE_KB", 8, _parse_int),
        overwrite_existing=get_parsed("OVERWRITE_EXISTING", False, _parse_bool),
        save_section_summaries=get_parsed("SAVE_SECTION_SUMMARIES", True, _parse_bool),
        save_consolidated_markdown=get_parsed("SAVE_CONSOLIDATED_MARKDOWN", True, _parse_bool),
        max_workers=get_parsed("MAX_WORKERS", 3, _parse_int),
        request_delay=get_parsed("REQUEST_DELAY", 0.0, _parse_float),
        session_cookie=(get_raw("MOODLE_SESSION_COOKIE") or "").strip() or None,
    )

    if config.user in _PLACEHOLDER_USERS:
        config.user = ""
    if config.password in _PLACEHOLDER_PASSWORDS:
        config.password = ""
    if config.session_cookie in _PLACEHOLDER_COOKIES:
        config.session_cookie = None

    return config


def prompt_for_base_url(config: ScraperConfig, input_func=input) -> None:
    """Solicita la URL base de Moodle cuando no fue configurada (Enter usa ITU UNCUYO)."""
    if config.base_url:
        return

    val = input_func(f"URL base de Moodle [Enter = {DEFAULT_BASE_URL}]: ").strip()
    config.base_url = _normalize_url(val or DEFAULT_BASE_URL)


def prompt_for_credentials(
    config: ScraperConfig,
    input_func=input,
    password_func=getpass.getpass,
) -> None:
    """Solicita credenciales o cookie de sesión sin mostrar datos sensibles en pantalla."""
    if config.session_cookie:
        return

    if not config.user:
        config.user = input_func(
            "Usuario de Moodle (Enter para usar cookie de sesión): "
        ).strip()

    if not config.user:
        config.session_cookie = password_func("Cookie MoodleSession (entrada oculta): ").strip() or None
        return

    if not config.password:
        config.password = password_func("Contraseña de Moodle (entrada oculta): ")


def prompt_retry_credentials(
    config: ScraperConfig,
    input_func=input,
    password_func=getpass.getpass,
) -> bool:
    """
    Pregunta si se desea reintentar ingresando nuevamente la contraseña
    (o cambiar de usuario/cookie) cuando Moodle rechaza el acceso.
    """
    try:
        choice = input_func(
            "¿Reintentar ingresando la contraseña? [S/n] ('u' para cambiar usuario/cookie): "
        ).strip().lower()
    except (EOFError, OSError):
        return False

    if choice in ("n", "no", "q", "salir", "exit"):
        return False

    if choice in ("u", "user", "usuario"):
        config.user = ""
        config.password = ""
        config.session_cookie = None
        try:
            prompt_for_credentials(config, input_func=input_func, password_func=password_func)
        except (EOFError, OSError):
            return False
        return bool((config.user and config.password) or config.session_cookie)

    if config.user:
        config.password = ""
        config.session_cookie = None
        try:
            config.password = password_func("Contraseña de Moodle (entrada oculta): ")
        except (EOFError, OSError):
            return False
        return bool(config.password)

    config.session_cookie = None
    config.password = ""
    try:
        prompt_for_credentials(config, input_func=input_func, password_func=password_func)
    except (EOFError, OSError):
        return False
    return bool((config.user and config.password) or config.session_cookie)
