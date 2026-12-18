"""
Utilidades para Scrapoodle: consola UTF-8, sanitización de nombres,
redacción de secretos y Logger con Rich (sin acoplamiento a PoodleUI).
"""

import re
import sys
import threading
import unicodedata
from pathlib import Path
from urllib.parse import urljoin

from rich.console import Console

ui_lock = threading.Lock()
_log_lock = ui_lock

console = Console(legacy_windows=False, highlight=False, soft_wrap=True)

_SECRET_PATTERNS = [
    re.compile(r"(sesskey=)[^&\s'\")]+", re.IGNORECASE),
    re.compile(r"(logintoken=)[^&\s'\")]+", re.IGNORECASE),
    re.compile(r"(MoodleSession=)[^;\s'\")]+", re.IGNORECASE),
    re.compile(r"(password=)[^&\s'\")]+", re.IGNORECASE),
    re.compile(r"(token=)[^&\s'\")]+", re.IGNORECASE),
]


def configure_utf8_console() -> None:
    """Configura UTF-8 en stdout/stderr para terminales Windows."""
    if sys.platform != "win32":
        return
    for stream in (sys.stdout, sys.stderr):
        try:
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def redact_sensitive(text: str) -> str:
    """Oculta tokens, cookies, sesskey y contraseñas en mensajes o URLs."""
    if not text:
        return ""
    redacted = str(text)
    for pattern in _SECRET_PATTERNS:
        redacted = pattern.sub(r"\1[OCULTO]", redacted)
    return redacted


class Logger:
    """Salida formateada en consola con Rich (desacoplada de la mascota Poodle)."""

    @staticmethod
    def header(title: str) -> None:
        with _log_lock:
            console.print()
            console.rule(f"[bold cyan]{redact_sensitive(title)}[/bold cyan]", style="dim cyan")
            console.print()

    @staticmethod
    def course_header(course_name: str, index: int = 0, total: int = 0) -> None:
        counter = f" [{index}/{total}]" if total > 0 else ""
        label = redact_sensitive(course_name)[:54]
        with _log_lock:
            console.print(f"\n[bold magenta]┌{'─' * 68}┐[/bold magenta]")
            console.print(f"[bold magenta]│[/bold magenta] 🎓 [bold white]CURSO{counter}: {label:<54}[/bold white][bold magenta]│[/bold magenta]")
            console.print(f"[bold magenta]└{'─' * 68}┘[/bold magenta]")

    @staticmethod
    def section(name: str) -> None:
        with _log_lock:
            console.print(f"\n  [bold blue]📁 [SECCIÓN] {redact_sensitive(name)}[/bold blue]")
            console.print(f"  [dim blue]{'─' * 60}[/dim blue]")

    @staticmethod
    def info(msg: str) -> None:
        with _log_lock:
            console.print(f"  [cyan]ℹ[/cyan] {redact_sensitive(msg)}")

    @staticmethod
    def success(msg: str) -> None:
        with _log_lock:
            console.print(f"  [bold green]✔[/bold green] {redact_sensitive(msg)}")

    @staticmethod
    def skip(msg: str) -> None:
        with _log_lock:
            console.print(f"  [yellow]↷ [OMITIDO][/yellow] {redact_sensitive(msg)}")

    @staticmethod
    def warn(msg: str) -> None:
        with _log_lock:
            console.print(f"  [bold yellow]⚠ [AVISO][/bold yellow] {redact_sensitive(msg)}")

    @staticmethod
    def error(msg: str) -> None:
        with _log_lock:
            console.print(f"  [bold red]✖ [ERROR][/bold red] {redact_sensitive(msg)}")

    @staticmethod
    def text_saved(file_name: str) -> None:
        with _log_lock:
            console.print(f"  [green]📝 [TEXTO GUARDADO][/green] {redact_sensitive(file_name)}")


# Nombres reservados en el sistema de archivos de Windows
WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
}


def remove_accents(text: str) -> str:
    """
    Elimina tildes, diéresis y caracteres diacríticos y convierte ñ/Ñ en n/N.
    Ejemplo: 'Álgebra y Estadística - Año 2025' -> 'Algebra y Estadistica - Ano 2025'
    """
    if not text:
        return ""

    replacements = {
        "ñ": "n", "Ñ": "N",
        "á": "a", "é": "e", "í": "i", "ó": "o", "ú": "u",
        "Á": "A", "É": "E", "Í": "I", "Ó": "O", "Ú": "U",
        "ü": "u", "Ü": "U",
    }
    for orig, rep in replacements.items():
        text = text.replace(orig, rep)

    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(c for c in nfkd if not unicodedata.combining(c))


def sanitize_filename(name: str, max_length: int = 150) -> str:
    """
    Sanitiza un nombre de archivo o carpeta para Windows, macOS y Linux,
    removiendo tildes/ñ, caracteres prohibidos y evitando nombres reservados.
    """
    if not name:
        return "sin_nombre"

    name = unicodedata.normalize("NFC", name)
    name = (
        name.replace("&amp;", "&")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", '"')
        .replace("&#039;", "'")
    )
    name = remove_accents(name)

    sanitized = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    sanitized = re.sub(r"\s+", " ", sanitized).strip(" .")

    base_stem = Path(sanitized).stem.upper()
    if base_stem in WINDOWS_RESERVED_NAMES:
        sanitized = f"_{sanitized}"

    if not sanitized:
        sanitized = "archivo"

    if len(sanitized) > max_length:
        ext = Path(sanitized).suffix
        stem = Path(sanitized).stem
        allowed_stem = max_length - len(ext) - 1
        sanitized = f"{stem[:allowed_stem]}{ext}"

    return sanitized


def format_bytes(size_bytes: int | float | None) -> str:
    """Convierte un tamaño en bytes a formato legible (B, KB, MB, GB)."""
    if size_bytes is None:
        return "0 B"
    size = float(size_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0 or unit == "TB":
            return f"{size:.2f} {unit}"
        size /= 1024.0
    return f"{size:.2f} B"


def make_absolute_url(base_url: str, link: str) -> str:
    """Convierte una URL relativa o con prefijo en una URL absoluta bien formada."""
    if not link:
        return ""
    return urljoin(base_url, link.strip())
