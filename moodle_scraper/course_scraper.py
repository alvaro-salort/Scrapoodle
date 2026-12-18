"""
Orquestador de Procesamiento de Curso: extrae contenidos, teoría, páginas y
descarga recursos en paralelo con ThreadPoolExecutor (sin asyncio falso).
No importa Logger ni PoodleUI; publica eventos en BusEventos.
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
import hashlib
from pathlib import Path
from typing import List, Optional, Tuple
from urllib.parse import urlparse

import httpx
from selectolax.lexbor import LexborHTMLParser

from moodle_scraper.config import ScraperConfig
from moodle_scraper.downloader import Downloader
from moodle_scraper.eventos import BusEventos, Evento
from moodle_scraper.integrity import check_directory, write_report
from moodle_scraper.manifest import RunManifest
from moodle_scraper.markdown_writer import CourseMarkdownWriter, extract_image_source
from moodle_scraper.parser import Course, CourseModule, CourseSection, FileItem, MoodleParser
from moodle_scraper.session import MoodleAuthError, MoodleSession
from moodle_scraper.utils import make_absolute_url, redact_sensitive

MAX_IMAGE_BYTES = 25 * 1024 * 1024


@dataclass
class CourseProcessingStats:
    """Métricas de ejecución por curso."""

    files_downloaded: int = 0
    files_skipped: int = 0
    files_failed: int = 0
    images_downloaded: int = 0
    images_skipped: int = 0
    images_failed: int = 0
    pages_extracted: int = 0
    sections_count: int = 0
    links_broken: int = 0


@dataclass
class _DownloadJob:
    """Representa un trabajo de descarga pendiente."""

    url: str
    dest_dir: Path
    fallback_name: str
    source_info: str
    target_module: Optional[CourseModule] = None
    target_file: Optional[FileItem] = None
    is_direct_resource: bool = False
    section_name: str = ""
    remote_size: Optional[int] = None
    remote_mtime: Optional[int] = None


class CourseScraper:
    """Maneja la extracción completa de un curso específico."""

    def __init__(
        self,
        session: MoodleSession,
        config: ScraperConfig,
        bus_eventos: Optional[BusEventos] = None,
    ):
        self.session = session
        self.config = config
        self.bus_eventos = bus_eventos if bus_eventos is not None else BusEventos()
        self.downloader = Downloader(session, config, bus_eventos=self.bus_eventos)

    def _emitir(self, tipo: str, **datos) -> None:
        self.bus_eventos.publicar(Evento(tipo, datos))

    def _log(self, nivel: str, mensaje: str) -> None:
        self._emitir("log", nivel=nivel, mensaje=redact_sensitive(mensaje))

    def process_course(
        self,
        course: Course,
        course_index: int = 0,
        total_courses: int = 0,
    ) -> CourseProcessingStats:
        """
        Ejecuta el pipeline completo para un curso usando API AJAX
        (core_course_get_contents) con fallback a crawling HTML.
        """
        stats = CourseProcessingStats()
        course_view_url = course.url or make_absolute_url(
            self.config.base_url, f"course/view.php?id={course.id}"
        )
        self._emitir("curso_iniciado", curso=course.name, indice=course_index, total=total_courses)

        course_dir = self.config.download_dir / course.sanitized_name
        course_dir.mkdir(parents=True, exist_ok=True)
        manifest = RunManifest(course_dir, course.id, course.name)
        self._log("info", f"Directorio local del curso: {course_dir}")

        sections = self._fetch_course_sections(course, course_view_url)
        if sections is None:
            self._emitir("curso_finalizado", curso=course.name, stats=asdict(stats), error=True)
            return stats

        stats.sections_count = len(sections)
        self._log("info", f"Secciones totales a procesar: {len(sections)}")

        section_jobs: List[Tuple[CourseSection, Path, List[_DownloadJob]]] = []
        for sec in sections:
            sec_display = f"{sec.parent_name} > {sec.name}" if sec.parent_name else sec.name
            self._emitir("seccion_iniciada", nombre=sec_display)
            sec_dir = course_dir / sec.relative_folder_path
            sec_dir.mkdir(parents=True, exist_ok=True)

            download_jobs: List[_DownloadJob] = []
            for mod in sec.modules:
                self._collect_module_jobs(mod, sec, sec_dir, download_jobs, stats)
            section_jobs.append((sec, sec_dir, download_jobs))

        image_paths = self._download_course_images(sections, course_dir, stats, manifest=manifest)

        for sec, sec_dir, download_jobs in section_jobs:
            if download_jobs:
                self._execute_download_jobs(download_jobs, stats, manifest)

            if self.config.save_section_summaries:
                summary_path = sec_dir / "resumen_tema.md"
                CourseMarkdownWriter.generate_section_summary(
                    course,
                    sec,
                    summary_path,
                    image_paths,
                    self.config.base_url,
                    bus_eventos=self.bus_eventos,
                )

        manifest.save()

        if self.config.save_consolidated_markdown:
            consolidated_path = course_dir / "notas_y_teoria_completa.md"
            CourseMarkdownWriter.generate_consolidated_markdown(
                course,
                sections,
                consolidated_path,
                image_paths,
                self.config.base_url,
                bus_eventos=self.bus_eventos,
            )

        link_issues = check_directory(course_dir)
        report_path = write_report(course_dir, link_issues)
        stats.links_broken = len(link_issues)
        if link_issues:
            self._log(
                "warn",
                f"Verificación de enlaces: {len(link_issues)} referencia(s) rota(s). Ver {report_path.name}",
            )
        else:
            self._log("success", "Verificación de enlaces: todas las referencias locales existen.")

        self._log(
            "info",
            f"Resumen de curso '{course.name}': "
            f"{stats.files_downloaded} descargados, "
            f"{stats.files_skipped} omitidos/existentes, "
            f"{stats.files_failed} errores, "
            f"{stats.images_downloaded} imágenes descargadas "
            f"({stats.images_skipped} omitidas, {stats.images_failed} fallidas), "
            f"{stats.links_broken} enlaces rotos, "
            f"{stats.pages_extracted} páginas de teoría procesadas.",
        )
        self._emitir("curso_finalizado", curso=course.name, stats=asdict(stats))
        return stats

    def _fetch_course_sections(self, course: Course, course_view_url: str) -> Optional[List[CourseSection]]:
        """Obtiene secciones vía API AJAX o con fallback a crawling HTML."""
        sections: List[CourseSection] = []

        if self.session.sesskey:
            try:
                ajax_url = f"lib/ajax/service.php?sesskey={self.session.sesskey}&info=core_course_get_contents"
                payload = [{
                    "index": 0,
                    "methodname": "core_course_get_contents",
                    "args": {"courseid": int(course.id)},
                }]
                resp = self.session.post(ajax_url, json=payload)
                if resp.status_code == 200:
                    sections = MoodleParser.parse_course_contents_from_ajax(resp.json(), self.config.base_url)
                    if sections:
                        total_mods = sum(len(s.modules) for s in sections)
                        self._log(
                            "success",
                            f"Estructura obtenida vía API Moodle ({len(sections)} secciones, {total_mods} actividades/recursos)",
                        )
            except MoodleAuthError:
                raise
            except Exception as e:
                self._log("warn", f"No se pudo consultar el servicio AJAX de contenidos: {e}")

        if sections:
            return sections

        try:
            resp = self.session.get(course_view_url)
            resp.raise_for_status()
            course_html = resp.text
        except MoodleAuthError:
            raise
        except (httpx.RequestError, Exception) as e:
            self._log("error", f"No se pudo cargar el curso {course.name} ({course_view_url}): {e}")
            return None

        if MoodleParser.is_onetopic_course(course_html):
            return self._crawl_onetopic_sections(course, course_html)

        tab_links = MoodleParser.extract_section_links_from_html(course_html, self.config.base_url, course.id)
        if len(tab_links) > 1:
            self._log("info", f"Formato multi-sección detectado: {len(tab_links)} pestañas encontradas.")
            seen_sec_ids = set()
            for sec_num, sec_title, tab_url in tab_links:
                try:
                    tab_resp = self.session.get(tab_url)
                    if tab_resp.status_code == 200:
                        for sec in MoodleParser.parse_course_sections(
                            tab_resp.text,
                            self.config.base_url,
                            target_section_number=sec_num,
                            section_title=sec_title,
                        ):
                            if sec.id not in seen_sec_ids:
                                seen_sec_ids.add(sec.id)
                                sections.append(sec)
                except MoodleAuthError:
                    raise
                except Exception as e:
                    self._log("warn", f"No se pudo cargar pestaña {sec_title}: {e}")
            return sections

        return MoodleParser.parse_course_sections(course_html, self.config.base_url)

    def _crawl_onetopic_sections(self, course: Course, course_html: str) -> List[CourseSection]:
        """Recorre pestañas y subpestañas de cursos con formato onetopic."""
        self._log("info", "Formato Onetopic (árbol de pestañas y subtemas) detectado.")
        l0_tabs = MoodleParser.extract_onetopic_level_0_tabs(course_html, self.config.base_url, course.id)
        sections: List[CourseSection] = []
        seen_sec_ids = set()

        def add_sections(parsed: List[CourseSection]) -> None:
            for sec in parsed:
                if sec.id not in seen_sec_ids:
                    seen_sec_ids.add(sec.id)
                    sections.append(sec)

        for l0 in l0_tabs:
            if l0.get("disabled"):
                self._log("info", f"Pestaña oculta o no disponible omitida: {l0.get('title')}")
                continue

            if not l0.get("haschilds"):
                try:
                    tab_resp = self.session.get(l0["url"])
                    if tab_resp.status_code == 200:
                        add_sections(
                            MoodleParser.parse_course_sections(
                                tab_resp.text,
                                self.config.base_url,
                                target_section_number=l0["section"],
                                section_title=l0["title"],
                                parent_name=None,
                            )
                        )
                except MoodleAuthError:
                    raise
                except Exception as e:
                    self._log("warn", f"No se pudo cargar pestaña {l0.get('title')}: {e}")
                continue

            parent_title = l0.get("title", "")
            self._log("info", f"Explorando subpestañas de: {parent_title}")
            try:
                parent_resp = self.session.get(l0["url"])
                if parent_resp.status_code != 200:
                    continue
                l1_tabs = MoodleParser.extract_onetopic_level_1_tabs(
                    parent_resp.text,
                    self.config.base_url,
                    parent_title=parent_title,
                )
                for l1 in l1_tabs:
                    try:
                        if l1.section_number == l0.get("section"):
                            sub_html = parent_resp.text
                        else:
                            child_resp = self.session.get(l1.url)
                            sub_html = child_resp.text if child_resp.status_code == 200 else ""
                        if sub_html:
                            add_sections(
                                MoodleParser.parse_course_sections(
                                    sub_html,
                                    self.config.base_url,
                                    target_section_number=l1.section_number,
                                    section_title=l1.title,
                                    parent_name=l1.parent_name,
                                )
                            )
                    except MoodleAuthError:
                        raise
                    except Exception as e:
                        self._log("warn", f"No se pudo cargar subtema {parent_title} > {l1.title}: {e}")
            except MoodleAuthError:
                raise
            except Exception as e:
                self._log("warn", f"No se pudo cargar pestaña padre {parent_title}: {e}")

        return sections

    def _download_course_images(
        self,
        sections: List[CourseSection],
        course_dir: Path,
        stats: CourseProcessingStats,
        manifest: Optional[RunManifest] = None,
    ) -> dict[str, Path]:
        """
        Descarga imágenes embebidas del mismo origen en paralelo, registrándolas
        en manifest.json para reanudación y validación con --verify.
        """
        if not (self.config.save_section_summaries or self.config.save_consolidated_markdown):
            return {}

        base_netloc = urlparse(self.config.base_url).netloc
        image_sources: dict[str, str] = {}

        def collect(html: str) -> None:
            if not html:
                return
            tree = LexborHTMLParser(html)
            for image in tree.css("img"):
                source = extract_image_source(image)
                if not source or source.startswith(("data:", "cid:")):
                    continue
                absolute_url = make_absolute_url(self.config.base_url, source)
                parsed = urlparse(absolute_url)
                if parsed.scheme not in ("http", "https"):
                    continue
                if parsed.netloc != base_netloc:
                    self._log("info", f"Imagen externa omitida: {absolute_url}")
                    continue
                alt = (image.attributes or {}).get("alt", "") or "imagen"
                image_sources.setdefault(absolute_url, alt)

        for section in sections:
            collect(section.summary_html)
            for mod in section.modules:
                collect(mod.content_html)
                collect(mod.description_html)

        if not image_sources:
            return {}

        image_dir = course_dir / "imagenes"
        image_paths: dict[str, Path] = {}

        def download(task: tuple[str, str]):
            image_url, alt = task
            if manifest is not None and not self.config.overwrite_existing:
                current_path = manifest.is_current(image_url, image_dir)
                if current_path is not None:
                    return image_url, (True, current_path, "Omitido por existencia previa (manifest)")

            suffix = hashlib.sha256(image_url.encode("utf-8")).hexdigest()[:12]
            metadata: dict = {}
            result = self.downloader.download_file(
                image_url,
                image_dir,
                fallback_name=alt,
                source_info="Imagen embebida",
                filename_suffix=suffix,
                allowed_content_prefix="image/",
                max_bytes=MAX_IMAGE_BYTES,
                metadata_out=metadata,
            )
            success, path, msg = result
            if manifest is not None:
                if success and path:
                    size = metadata.get("size", path.stat().st_size if path.exists() else 0)
                    manifest.record(
                        image_url,
                        path,
                        size=size,
                        sha256=metadata.get("sha256", ""),
                        status="ok",
                    )
                else:
                    manifest.record(image_url, status="error", error=msg, dest_dir=image_dir)
            return image_url, result

        results = self._run_in_pool(
            list(image_sources.items()),
            download,
            on_unexpected_error=lambda e: self._record_unexpected_image_error(stats, e),
        )

        for image_url, (success, path, msg) in results:
            if success and path:
                image_paths[image_url] = path
                if "Omitido" in msg:
                    stats.images_skipped += 1
                else:
                    stats.images_downloaded += 1
            else:
                stats.images_failed += 1
                self._log("warn", f"No se pudo descargar la imagen embebida: {image_url}")
        return image_paths

    def _record_unexpected_image_error(self, stats: CourseProcessingStats, error: Exception) -> None:
        stats.images_failed += 1
        self._log("error", f"Error inesperado al descargar imagen: {error}")

    def _collect_module_jobs(
        self,
        mod: CourseModule,
        section: CourseSection,
        sec_dir: Path,
        jobs: List[_DownloadJob],
        stats: CourseProcessingStats,
    ) -> None:
        """Procesa una actividad individual y encola sus descargas."""
        if mod.mod_type == "page" and mod.url and not mod.content_html:
            try:
                page_resp = self.session.get(mod.url)
                if page_resp.status_code == 200:
                    page_data = MoodleParser.parse_page_content(page_resp.text)
                    mod.content_html = page_data.get("html", "")
                    mod.content_text = page_data.get("text", "")
                    stats.pages_extracted += 1
                    self._log("info", f"Página teórica extraída: {mod.name}")
            except MoodleAuthError:
                raise
            except Exception as e:
                self._log("warn", f"No se pudo obtener el contenido de la página {mod.name}: {e}")
        elif mod.mod_type == "url" and mod.url and not mod.external_url:
            try:
                url_resp = self.session.get(mod.url)
                if url_resp.status_code == 200:
                    ext_url = MoodleParser.parse_external_url(url_resp.text)
                    if ext_url:
                        mod.external_url = ext_url
                        self._log("info", f"Enlace externo resuelto: {mod.name} -> {ext_url}")
            except MoodleAuthError:
                raise
            except Exception as e:
                self._log("warn", f"No se pudo resolver URL externa {mod.name}: {e}")
        elif mod.mod_type == "folder" and mod.url and not mod.files:
            try:
                folder_resp = self.session.get(mod.url)
                if folder_resp.status_code == 200:
                    mod.files.extend(
                        MoodleParser.parse_folder_files(
                            folder_resp.text,
                            self.config.base_url,
                            section.name,
                            mod.name,
                        )
                    )
            except MoodleAuthError:
                raise
            except Exception as e:
                self._log("error", f"Error procesando carpeta {mod.name}: {e}")
        elif mod.mod_type == "resource" and mod.url and not mod.files:
            jobs.append(_DownloadJob(
                url=mod.url,
                dest_dir=sec_dir,
                fallback_name=mod.name,
                source_info=f"Recurso: {mod.name}",
                target_module=mod,
                is_direct_resource=True,
                section_name=section.name,
            ))
        elif mod.mod_type == "assign":
            self._log("info", f"Actividad de entrega detectada: {mod.name}")

        for f in mod.files:
            if f.url:
                jobs.append(_DownloadJob(
                    url=f.url,
                    dest_dir=sec_dir,
                    fallback_name=f.name,
                    source_info=f"Archivo de {mod.name}",
                    target_module=mod,
                    target_file=f,
                    section_name=section.name,
                    remote_size=f.size_bytes,
                    remote_mtime=f.timemodified,
                ))

    def _run_in_pool(self, items, worker, on_unexpected_error):
        """
        Ejecuta tareas síncronas en ThreadPoolExecutor propagando MoodleAuthError
        directamente (sin envolverlo en ExceptionGroup).
        """
        if not items:
            return []
        workers = max(1, self.config.max_workers)
        if workers == 1:
            results = []
            for item in items:
                try:
                    results.append(worker(item))
                except MoodleAuthError:
                    raise
                except Exception as exc:
                    on_unexpected_error(exc)
            return results

        results = []
        auth_error: Optional[MoodleAuthError] = None
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = [executor.submit(worker, item) for item in items]
            for future in as_completed(futures):
                try:
                    results.append(future.result())
                except MoodleAuthError as mae:
                    if auth_error is None:
                        auth_error = mae
                    for pending in futures:
                        pending.cancel()
                except Exception as exc:
                    on_unexpected_error(exc)
        if auth_error is not None:
            raise auth_error
        return results

    def _execute_download_jobs(
        self,
        jobs: List[_DownloadJob],
        stats: CourseProcessingStats,
        manifest: Optional[RunManifest] = None,
    ) -> None:
        """Ejecuta los trabajos de descarga deduplicando URLs por carpeta."""
        unique_jobs: List[_DownloadJob] = []
        seen_keys = set()
        for job in jobs:
            key = (str(job.dest_dir), job.url)
            if key not in seen_keys:
                seen_keys.add(key)
                unique_jobs.append(job)

        def run_job(job: _DownloadJob) -> Tuple[bool, Optional[Path], str, _DownloadJob]:
            if manifest is not None and not self.config.overwrite_existing:
                current_path = manifest.is_current(
                    job.url,
                    job.dest_dir,
                    expected_size=job.remote_size,
                    expected_mtime=job.remote_mtime,
                )
                if current_path is not None:
                    return True, current_path, "Omitido por existencia previa (manifest)", job

            metadata: dict = {}
            success, path, msg = self.downloader.download_file(
                job.url,
                job.dest_dir,
                fallback_name=job.fallback_name,
                source_info=job.source_info,
                metadata_out=metadata,
            )

            if manifest is not None:
                if success and path:
                    manifest.record(
                        job.url,
                        path,
                        size=metadata.get("size", path.stat().st_size if path.exists() else 0),
                        sha256=metadata.get("sha256", ""),
                        status="ok",
                        remote_size=job.remote_size,
                        remote_mtime=job.remote_mtime,
                    )
                else:
                    manifest.record(
                        job.url,
                        status="error",
                        error=msg,
                        remote_size=job.remote_size,
                        remote_mtime=job.remote_mtime,
                        dest_dir=job.dest_dir,
                    )
            return success, path, msg, job

        def on_unexpected(exc: Exception) -> None:
            stats.files_failed += 1
            self._log("error", f"Error inesperado en descarga concurrente: {exc}")

        results = self._run_in_pool(unique_jobs, run_job, on_unexpected)
        for success, path, msg, job in results:
            self._handle_download_result(success, path, msg, job, stats)

        if manifest is not None:
            manifest.save()

    def _handle_download_result(
        self,
        success: bool,
        path: Optional[Path],
        msg: str,
        job: _DownloadJob,
        stats: CourseProcessingStats,
    ) -> None:
        """Actualiza estadísticas y registra el nombre local real en su módulo."""
        if success:
            if "Omitido" in msg:
                stats.files_skipped += 1
            else:
                stats.files_downloaded += 1

            if path and job.target_module:
                matched = False
                if job.target_file is not None:
                    job.target_file.local_name = path.name
                    matched = True

                for file_item in job.target_module.files:
                    if file_item.url == job.url:
                        file_item.local_name = path.name
                        matched = True

                if job.is_direct_resource and not matched:
                    if not any(
                        (f.local_name or f.name) == path.name
                        for f in job.target_module.files
                    ):
                        job.target_module.files.append(FileItem(
                            name=path.name,
                            url=job.url,
                            section_name=job.section_name,
                            source_module=job.target_module.name,
                            local_name=path.name,
                        ))
        else:
            stats.files_failed += 1
