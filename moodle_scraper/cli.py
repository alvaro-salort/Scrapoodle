"""
Interfaz de Línea de Comandos (CLI) interactiva y automatizada para Scrapoodle.
Actúa como composition root del patrón Observer: arma el BusEventos, suscribe
consola, mascota Poodle y reporte JSON opcional, y los inyecta en el pipeline.
"""

import argparse
import time
from pathlib import Path
from typing import List, Optional
from urllib.parse import urlparse

from rich.table import Table

from moodle_scraper.config import ScraperConfig, prompt_retry_credentials
from moodle_scraper.course_scraper import CourseProcessingStats, CourseScraper
from moodle_scraper.course_selector import CourseSelection, CourseSelector
from moodle_scraper.eventos import Evento
from moodle_scraper.observadores import ObservadorReporteJSON, crear_bus_por_defecto
from moodle_scraper.parser import Course, MoodleParser
from moodle_scraper.poodle import PoodleUI
from moodle_scraper.session import MoodleAuthError, MoodleSession
from moodle_scraper.utils import Logger, _log_lock, console, redact_sensitive


class MoodleCLI:
    """Controlador de interacción y flujo CLI de Scrapoodle."""

    def __init__(self, config: ScraperConfig):
        self.config = config
        self.bus_eventos = crear_bus_por_defecto()
        self.session = MoodleSession(config, bus_eventos=self.bus_eventos)
        self.course_scraper = CourseScraper(self.session, config, bus_eventos=self.bus_eventos)
        self.course_selector = CourseSelector(config.base_url)
        self.discovered_courses: List[Course] = []

    def _emit_status(self, estado: str, mood: Optional[str] = None) -> None:
        self.bus_eventos.publicar(Evento("estado_cambiado", {"estado": estado, "mood": mood}))

    def _prompt_credential_retry(self) -> bool:
        """Ofrece reintentar el ingreso de contraseña/credenciales si fueron rechazadas."""
        return prompt_retry_credentials(self.config)

    def run(self, args: Optional[argparse.Namespace] = None) -> int:
        """Punto de entrada principal del flujo CLI."""
        reporte_obs: Optional[ObservadorReporteJSON] = None
        reporte = getattr(args, "reporte_json", None) if args else None
        if reporte:
            ruta_reporte = (
                Path(reporte)
                if isinstance(reporte, str)
                else self.config.download_dir / "reporte_eventos.json"
            )
            reporte_obs = ObservadorReporteJSON(ruta_reporte)
            self.bus_eventos.suscribir(reporte_obs)
            Logger.info(f"Reporte de eventos: {ruta_reporte}")

        try:
            return self._run_flow(args)
        finally:
            if reporte_obs is not None:
                reporte_obs.close()
            self.session.close()

    def _run_flow(self, args: Optional[argparse.Namespace]) -> int:
        self._emit_status("Verificando configuración...", mood="idle")
        errors = self.config.validate()
        if errors:
            for err in errors:
                Logger.error(err)
            Logger.warn("Revisá la URL base o iniciá sesión desde el CLI (o en tu archivo .env).")
            return 1

        while True:
            try:
                self._emit_status("Iniciando sesión en Moodle...", mood="working")
                self.session.login()
                break
            except MoodleAuthError as e:
                self._emit_status("Error de autenticación", mood="sleeping")
                Logger.error(str(e))
                if self.session.is_invalid_credentials_error(e) and self._prompt_credential_retry():
                    continue
                return 1
            except Exception as e:
                self._emit_status("Error al conectar", mood="sleeping")
                Logger.error(f"Error inesperado al iniciar sesión: {redact_sensitive(str(e))}")
                return 1

        try:
            self._emit_status("Buscando cursos matriculados...", mood="working")
            self.discovered_courses = self.discover_enrolled_courses()
        except MoodleAuthError as e:
            self._emit_status("Sesión expirada", mood="sleeping")
            Logger.error(str(e))
            return 2

        if not self.discovered_courses:
            self._emit_status("Sin cursos matriculados", mood="idle")
            Logger.warn("No se encontraron cursos matriculados en la cuenta o la plataforma no los listó.")
            return 0

        self._emit_status("Esperando selección de cursos...", mood="sleeping")
        selected_courses = self._select_courses(args)
        if not selected_courses:
            self._emit_status("Operación cancelada", mood="idle")
            Logger.info("Operación cancelada por el usuario.")
            return 0

        start_time = time.time()
        total_stats = CourseProcessingStats()

        Logger.header(f"INICIANDO DESCARGA DE {len(selected_courses)} CURSO(S)")

        try:
            for idx, course in enumerate(selected_courses, 1):
                self._emit_status(f"Trayendo [{idx}/{len(selected_courses)}]: {course.name[:20]}", mood="working")
                stats = self.course_scraper.process_course(
                    course,
                    course_index=idx,
                    total_courses=len(selected_courses),
                )
                total_stats.files_downloaded += stats.files_downloaded
                total_stats.files_skipped += stats.files_skipped
                total_stats.files_failed += stats.files_failed
                total_stats.images_downloaded += stats.images_downloaded
                total_stats.images_skipped += stats.images_skipped
                total_stats.images_failed += stats.images_failed
                total_stats.pages_extracted += stats.pages_extracted
                total_stats.sections_count += stats.sections_count
                total_stats.links_broken += stats.links_broken
        except MoodleAuthError as e:
            self._emit_status("Sesión expirada", mood="sleeping")
            Logger.error(str(e))
            return 2

        elapsed = time.time() - start_time
        has_errors = (
            total_stats.files_failed > 0
            or total_stats.images_failed > 0
            or total_stats.links_broken > 0
        )
        self._emit_status(
            "¡Listo con algunos avisos!" if has_errors else "¡Apuntes listos! 🐾",
            mood="happy" if not has_errors else "idle",
        )
        self._print_summary(selected_courses, total_stats, elapsed)
        return 1 if has_errors else 0

    def _print_summary(
        self,
        selected_courses: List[Course],
        total_stats: CourseProcessingStats,
        elapsed: float,
    ) -> None:
        Logger.header("RESUMEN GENERAL DE DESCARGA")
        with _log_lock:
            console.print(f"[bold green]✔ Cursos procesados: {len(selected_courses)}[/bold green]")
            console.print(f"[bold cyan]✔ Archivos nuevos descargados: {total_stats.files_downloaded}[/bold cyan]")
            console.print(f"[bold yellow]✔ Archivos omitidos (ya existentes): {total_stats.files_skipped}[/bold yellow]")
            console.print(f"[bold cyan]✔ Imágenes descargadas: {total_stats.images_downloaded}[/bold cyan]")
            console.print(f"[bold yellow]✔ Imágenes omitidas (ya existentes): {total_stats.images_skipped}[/bold yellow]")
            console.print(f"[bold magenta]✔ Páginas teóricas extraídas a Markdown: {total_stats.pages_extracted}[/bold magenta]")
            if total_stats.files_failed > 0:
                console.print(f"[bold red]✖ Errores en archivos: {total_stats.files_failed}[/bold red]")
            if total_stats.images_failed > 0:
                console.print(f"[bold red]✖ Errores en imágenes: {total_stats.images_failed}[/bold red]")
            if total_stats.links_broken > 0:
                console.print(f"[bold red]✖ Enlaces locales rotos: {total_stats.links_broken}[/bold red]")
            console.print(f"[bold white]⏱ Tiempo total: {elapsed:.1f} segundos[/bold white]")
            console.print(f"\n[green]Archivos y teoría organizados en: {self.config.download_dir.resolve()}[/green]")
            if PoodleUI.is_active():
                console.print(f"  {PoodleUI.get_badge()}")
            console.print()

    def discover_enrolled_courses(self) -> List[Course]:
        """Descubre cursos utilizando AJAX, my/courses.php y my/."""
        courses_map = {}
        Logger.info("Buscando cursos matriculados...")

        if self.session.sesskey:
            try:
                ajax_url = (
                    f"lib/ajax/service.php?sesskey={self.session.sesskey}"
                    "&info=core_course_get_enrolled_courses_by_timeline_classification"
                )
                payload = [{
                    "index": 0,
                    "methodname": "core_course_get_enrolled_courses_by_timeline_classification",
                    "args": {
                        "offset": 0,
                        "limit": 0,
                        "classification": "all",
                        "sort": "fullname",
                        "customfieldname": "",
                        "customfieldvalue": "",
                    },
                }]
                resp = self.session.post(ajax_url, json=payload)
                if resp.status_code == 200:
                    ajax_courses = MoodleParser.parse_courses_from_ajax(resp.json(), self.config.base_url)
                    for c in ajax_courses:
                        courses_map[c.id] = c
                    if ajax_courses:
                        Logger.success(f"Se encontraron {len(ajax_courses)} cursos mediante la API de Moodle.")
            except MoodleAuthError:
                raise
            except Exception as e:
                Logger.warn(f"No se pudo consultar el servicio AJAX de cursos: {redact_sensitive(str(e))}")

        if not courses_map:
            for endpoint in ("my/courses.php", "my/"):
                try:
                    resp = self.session.get(endpoint)
                    if resp.status_code == 200:
                        for c in MoodleParser.parse_courses_from_html(resp.text, self.config.base_url):
                            courses_map[c.id] = c
                    if courses_map:
                        break
                except MoodleAuthError:
                    raise
                except Exception as e:
                    Logger.warn(f"No se pudo leer {endpoint}: {redact_sensitive(str(e))}")

        courses = list(courses_map.values())
        courses.sort(key=lambda x: x.name)
        return courses

    def _select_courses(self, args: Optional[argparse.Namespace]) -> List[Course]:
        """Gestiona la selección interactiva o por parámetros CLI."""
        selection = CourseSelection.from_args(args)
        selected_courses = self.course_selector.select_explicit(
            self.discovered_courses,
            selection,
        )
        if selected_courses is not None:
            return selected_courses
        if selection.name_filter:
            Logger.warn(f"No se encontraron cursos que coincidan con el filtro '{selection.name_filter}'")

        host = urlparse(self.config.base_url).hostname or self.config.base_url
        table = Table(
            title=f"[bold cyan]Cursos Disponibles ({host})[/bold cyan]",
            title_justify="left",
            border_style="cyan dim",
            header_style="bold cyan",
            expand=False,
            padding=(0, 1),
        )
        table.add_column("#", justify="right", style="bold yellow", width=5)
        table.add_column("Materia / Curso", style="bold white")
        table.add_column("ID Moodle", justify="right", style="dim cyan", width=12)

        for i, c in enumerate(self.discovered_courses, 1):
            table.add_row(f"[{i:2d}]", c.name, str(c.id))

        with _log_lock:
            console.print()
            console.print(table)
            console.print(
                "  [bold green][ a][/bold green] Descargar TODOS los cursos    "
                "[bold red][ q][/bold red] Salir\n"
            )

        while True:
            choice = input("Seleccione una opción (ej: 1, 1-3, 1,4,7 o 'a'): ").strip().lower()
            if not choice:
                continue
            selected_courses = self.course_selector.select_interactive_choice(
                self.discovered_courses,
                choice,
            )
            if selected_courses is not None:
                return selected_courses

            with _log_lock:
                console.print("[bold red]✖ Selección inválida. Intente de nuevo.[/bold red]")
