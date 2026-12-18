"""Observadores concretos del scraper (consola, mascota Poodle y reporte JSONL)."""

import json
from pathlib import Path
from threading import Lock
from typing import TextIO

from moodle_scraper.eventos import BusEventos, Evento
from moodle_scraper.poodle import PoodleUI
from moodle_scraper.utils import Logger, redact_sensitive


class ObservadorConsola:
    """Traduce eventos del pipeline a la salida formateada de Rich."""

    def actualizar(self, evento: Evento) -> None:
        datos = evento.datos

        if evento.tipo == "curso_iniciado":
            Logger.course_header(
                datos.get("curso", ""),
                datos.get("indice", 0),
                datos.get("total", 0),
            )
            return

        if evento.tipo == "seccion_iniciada":
            Logger.section(datos.get("nombre", ""))
            return

        if evento.tipo == "markdown_guardado":
            Logger.text_saved(datos.get("archivo", ""))
            return

        if evento.tipo == "log":
            nivel = datos.get("nivel", "info")
            mensaje = datos.get("mensaje", "")
            metodo = getattr(Logger, nivel, Logger.info)
            metodo(mensaje)
            return

        if evento.tipo == "descarga_iniciada":
            Logger.info(
                f"Descargando: {datos.get('archivo', '')}"
                f"{datos.get('info', '')} ({datos.get('total', '0 B')})..."
            )
            return

        if evento.tipo == "descarga_omitida":
            Logger.skip(f"{datos.get('archivo', '')} ({datos.get('tamano', '0 B')}) ya existe.")
            return

        if evento.tipo == "descarga_completada":
            Logger.success(f"Descargado: {datos.get('archivo', '')} ({datos.get('tamano', '0 B')})")
            return

        if evento.tipo == "descarga_fallida":
            mensaje = datos.get("mensaje")
            if not mensaje:
                mensaje = f"Fallo en descarga: {datos.get('error', '')}: {datos.get('url', '')}"
            Logger.error(mensaje)


class ObservadorPoodle:
    """Único componente que actualiza el estado y el humor de la mascota Poodle."""

    def actualizar(self, evento: Evento) -> None:
        datos = evento.datos

        if evento.tipo == "estado_cambiado":
            PoodleUI.set_status(datos.get("estado", ""), mood=datos.get("mood"))
            return

        if evento.tipo == "curso_iniciado":
            curso = datos.get("curso", "")[:25]
            PoodleUI.set_status(f"Olfateando curso: {curso}", mood="working")
            return

        if evento.tipo == "seccion_iniciada":
            PoodleUI.set_status(f"Sección: {datos.get('nombre', '')[:30]}", mood="reading")
            return

        if evento.tipo == "descarga_iniciada":
            PoodleUI.set_status(f"Trayendo: {datos.get('archivo', '')[:30]}", mood="downloading")
            return

        if evento.tipo == "descarga_completada":
            PoodleUI.set_status("Apunte guardado", mood="happy")
            return

        if evento.tipo == "markdown_guardado":
            PoodleUI.set_status("Notas pasadas a Markdown", mood="reading")
            return

        if evento.tipo == "curso_finalizado":
            PoodleUI.set_status("Curso completado", mood="success")


class ObservadorReporteJSON:
    """Guarda cada evento como una línea JSON Lines (con redacción de secretos)."""

    def __init__(self, ruta: str | Path):
        self.ruta = Path(ruta)
        self.ruta.parent.mkdir(parents=True, exist_ok=True)
        self._lock = Lock()
        self._archivo: TextIO = self.ruta.open("w", encoding="utf-8")

    def _sanear(self, valor):
        if isinstance(valor, str):
            return redact_sensitive(valor)
        if isinstance(valor, dict):
            return {k: self._sanear(v) for k, v in valor.items()}
        if isinstance(valor, list):
            return [self._sanear(v) for v in valor]
        return valor

    def actualizar(self, evento: Evento) -> None:
        linea = json.dumps(
            {
                "tipo": evento.tipo,
                "momento": evento.momento,
                "datos": self._sanear(evento.datos),
            },
            ensure_ascii=False,
            default=str,
        )
        with self._lock:
            if self._archivo.closed:
                self._archivo = self.ruta.open("a", encoding="utf-8")
            self._archivo.write(linea + "\n")
            self._archivo.flush()

    def close(self) -> None:
        with self._lock:
            if not self._archivo.closed:
                self._archivo.close()


def crear_bus_por_defecto() -> BusEventos:
    return BusEventos([ObservadorConsola(), ObservadorPoodle()])
