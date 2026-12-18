#!/usr/bin/env python3
"""
Demostración visual de la mascota Poodle de Scrapoodle en la terminal.
Muestra el banner animado, la tabla de cursos con scroll nativo y los distintos moods.

Uso:
    python poodle_demo.py
"""

import time

from rich.table import Table

from moodle_scraper.config import DEFAULT_BASE_URL
from moodle_scraper.poodle import PoodleUI
from moodle_scraper.utils import Logger, _log_lock, configure_utf8_console, console


def run_demo():
    configure_utf8_console()
    print("Iniciando demostración de Scrapoodle CLI...")
    PoodleUI.start(
        status="Demostración interactiva",
        user_info="Estudiante (Demo)",
        base_url=DEFAULT_BASE_URL,
    )

    try:
        time.sleep(0.8)
        PoodleUI.set_status("Buscando cursos matriculados...", mood="idle")
        Logger.info("Autenticando en Moodle...")
        time.sleep(0.8)
        Logger.success("Sesión validada con éxito.")
        time.sleep(0.6)

        cursos = [
            (1, "Álgebra y Estadística - Junin_DS", "101"),
            (2, "Arquitectura de Hardware Computacional - Junin_DS", "102"),
            (3, "Bases de Datos Relacionales", "103"),
            (4, "Comunicación y Redes de Datos", "104"),
            (5, "Desarrollo Web Frontend", "105"),
            (6, "Estructuras de Datos y Algoritmos", "106"),
            (7, "Ingeniería de Software I", "107"),
            (8, "Laboratorio de Programación Python", "108"),
            (9, "Metodologías Ágiles y Scrum", "109"),
            (10, "Modelado de Negocios y BPMN", "110"),
            (11, "Programación Orientada a Objetos", "111"),
            (12, "Seguridad de la Información", "112"),
            (13, "Sistemas Operativos Distribuidos", "113"),
            (14, "Taller de Práctica Profesionalizante I", "114"),
            (15, "Arquitectura Cloud y Microservicios", "115"),
            (16, "Big Data y Analítica de Datos", "116"),
            (17, "Computación Gráfica e Interfaces", "117"),
            (18, "Desarrollo Mobile Multiplataforma", "118"),
            (19, "DevOps y CI/CD Pipelines", "119"),
            (20, "Ética Profesional y Legislación Digital", "120"),
            (21, "Inteligencia Artificial y ML", "121"),
            (22, "Ingeniería de Requerimientos", "122"),
            (23, "Internet de las Cosas (IoT)", "123"),
            (24, "Pruebas de Software y QA Automatizado", "124"),
            (25, "Redes Neuronales y Deep Learning", "125"),
            (26, "Seminario de Tecnologías Emergentes", "126"),
            (27, "Taller de Práctica Profesionalizante II", "127"),
            (28, "Trabajo Final de Grado", "128"),
        ]

        table = Table(
            title="[bold cyan]Cursos Disponibles (Demo)[/bold cyan]",
            title_justify="left",
            border_style="cyan dim",
            header_style="bold cyan",
            expand=False,
            padding=(0, 1),
        )
        table.add_column("#", justify="right", style="bold yellow", width=5)
        table.add_column("Materia / Curso", style="bold white")
        table.add_column("ID Moodle", justify="right", style="dim cyan", width=12)

        for idx, name, cid in cursos:
            table.add_row(f"[{idx:2d}]", name, cid)

        with _log_lock:
            console.print()
            console.print(table)
            console.print(
                "  [bold green][ a][/bold green] Descargar TODOS los cursos    "
                "[bold red][ q][/bold red] Salir\n"
            )
            console.print(
                "[dim italic](Nota: Todos los 28 cursos son visibles en el scrollback; "
                "puedes scrollear hacia arriba libremente)[/dim italic]\n"
            )

        time.sleep(1.0)

        cursos_descarga = cursos[:2]
        for idx, (_, c_name, _) in enumerate(cursos_descarga, 1):
            Logger.course_header(c_name, idx, len(cursos_descarga))
            for seccion in ["Módulo 1 - Fundamentos", "Módulo 2 - Casos Prácticos"]:
                Logger.section(seccion)
                for f in range(1, 3):
                    PoodleUI.set_status(f"Trayendo archivo {f}...", mood="working")
                    with _log_lock:
                        console.print(f"    ⬇ Descargando apunte_{f}.pdf (1.4 MB)... [green]OK[/green]")
                    time.sleep(0.15)
                PoodleUI.set_status("Notas pasadas a Markdown...", mood="reading")
                Logger.text_saved(f"resumen_{seccion.lower().replace(' ', '_')}.md")
                time.sleep(0.2)

        PoodleUI.set_status("¡Apuntes listos! 🐾", mood="happy")
        Logger.header("RESUMEN DE DESCARGA")
        with _log_lock:
            console.print("[bold green]✔ Cursos procesados: 2[/bold green]")
            console.print("[bold cyan]✔ Archivos nuevos descargados: 4[/bold cyan]")
            console.print("[bold magenta]✔ Teoría extraída a Markdown: 4 páginas[/bold magenta]")
            console.print("[bold white]⏱ Tiempo total simulado: 2.1s[/bold white]")
            console.print(f"  {PoodleUI.get_badge()}\n")

    except KeyboardInterrupt:
        with _log_lock:
            console.print("\n[yellow]Demo interrumpido.[/yellow]")
    finally:
        PoodleUI.stop()
        console.print("[green]✔ Terminal en estado normal (scrollback activo).[/green]")


if __name__ == "__main__":
    run_demo()
