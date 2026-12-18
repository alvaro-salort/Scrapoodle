import json
from argparse import Namespace
from pathlib import Path
from unittest.mock import MagicMock

from moodle_scraper.cli import MoodleCLI
from moodle_scraper.config import ScraperConfig
from moodle_scraper.course_scraper import CourseProcessingStats
from moodle_scraper.eventos import BusEventos, Evento
from moodle_scraper.markdown_writer import CourseMarkdownWriter
from moodle_scraper.observadores import ObservadorPoodle, ObservadorReporteJSON
from moodle_scraper.parser import Course, CourseSection
from moodle_scraper.poodle import PoodleUI


class ObservadorDePrueba:
    def __init__(self):
        self.eventos = []

    def actualizar(self, evento):
        self.eventos.append(evento)


class ObservadorQueFalla:
    def actualizar(self, evento):
        raise RuntimeError("observador roto")


def test_bus_publica_a_todos_los_observadores():
    primero = ObservadorDePrueba()
    segundo = ObservadorDePrueba()
    bus = BusEventos([primero, segundo])

    evento = Evento("curso_iniciado", {"curso": "Diseno de Software"})
    bus.publicar(evento)

    assert primero.eventos == [evento]
    assert segundo.eventos == [evento]


def test_bus_permite_desuscribir():
    observador = ObservadorDePrueba()
    bus = BusEventos([observador])

    bus.publicar(Evento("log", {"mensaje": "uno"}))
    bus.desuscribir(observador)
    bus.publicar(Evento("log", {"mensaje": "dos"}))

    assert len(observador.eventos) == 1


def test_un_observador_roto_no_corta_la_notificacion(capsys):
    sano = ObservadorDePrueba()
    bus = BusEventos([ObservadorQueFalla(), sano])

    bus.publicar(Evento("descarga_fallida", {"archivo": "apunte.pdf"}))

    assert len(sano.eventos) == 1
    assert len(bus.errores) == 1
    assert "ObservadorQueFalla" in capsys.readouterr().err


def test_reporte_json_escribe_una_linea_por_evento_y_oculta_secretos(tmp_path):
    ruta = tmp_path / "reporte_eventos.json"
    reporte = ObservadorReporteJSON(ruta)
    bus = BusEventos([reporte])

    bus.publicar(Evento("curso_iniciado", {"curso": "Base de Datos"}))
    bus.publicar(
        Evento(
            "descarga_fallida",
            {
                "archivo": "clase.pdf",
                "url": "https://moodle.test/api?sesskey=supersecreto",
            },
        )
    )
    reporte.close()

    lineas = ruta.read_text(encoding="utf-8").splitlines()
    assert len(lineas) == 2

    primero = json.loads(lineas[0])
    segundo = json.loads(lineas[1])
    assert primero["tipo"] == "curso_iniciado"
    assert primero["datos"]["curso"] == "Base de Datos"
    assert segundo["tipo"] == "descarga_fallida"
    assert "supersecreto" not in segundo["datos"]["url"]
    assert "[OCULTO]" in segundo["datos"]["url"]


def test_markdown_writer_emite_evento_sin_usar_logger(tmp_path):
    obs = ObservadorDePrueba()
    bus = BusEventos([obs])
    course = Course(id="1", name="Algoritmos")
    section = CourseSection(id="s1", section_number=1, name="Tema 1")
    out = tmp_path / "resumen_tema.md"

    CourseMarkdownWriter.generate_section_summary(course, section, out, bus_eventos=bus)

    assert len(obs.eventos) == 1
    assert obs.eventos[0].tipo == "markdown_guardado"


def test_observador_poodle_actualiza_estado_por_eventos():
    PoodleUI._disabled = False
    obs = ObservadorPoodle()
    obs.actualizar(Evento("estado_cambiado", {"estado": "Buscando cursos", "mood": "working"}))
    assert PoodleUI.get_status() == "Buscando cursos"
    assert PoodleUI.get_mood() == "working"

    obs.actualizar(Evento("markdown_guardado", {"archivo": "resumen_tema.md"}))
    assert PoodleUI.get_mood() == "reading"


def test_pipeline_no_importa_logger_ni_poodle():
    import ast

    pkg = Path("moodle_scraper")
    forbidden_modules = {"moodle_scraper.observadores", "moodle_scraper.poodle", "rich"}
    forbidden_names = {"Logger", "PoodleUI", "crear_bus_por_defecto"}
    for name in ("session.py", "downloader.py", "markdown_writer.py", "course_scraper.py"):
        tree = ast.parse((pkg / name).read_text(encoding="utf-8"), filename=name)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                assert (node.module or "") not in forbidden_modules, (name, node.module)
                imported = {alias.name for alias in node.names}
                assert not (imported & forbidden_names), (name, imported & forbidden_names)
            elif isinstance(node, ast.Import):
                imported = {alias.name for alias in node.names}
                assert not (imported & forbidden_modules), (name, imported & forbidden_modules)


def test_cli_suscribe_el_reporte_json(tmp_path):
    config = ScraperConfig(
        user="usuario",
        password="secreto",
        base_url="https://moodle.test/moodle/",
    )
    cli = MoodleCLI(config)
    cli.session.login = MagicMock(return_value=True)
    cli.discover_enrolled_courses = MagicMock(return_value=[Course(id="1", name="Curso")])
    cli._select_courses = MagicMock(return_value=[Course(id="1", name="Curso")])
    cli.course_scraper.process_course = MagicMock(return_value=CourseProcessingStats())

    ruta = tmp_path / "eventos.json"
    assert cli.run(Namespace(reporte_json=str(ruta))) == 0

    contenido = ruta.read_text(encoding="utf-8")
    assert "estado_cambiado" in contenido
