<p align="center">
  <img src="docs/banner.svg" alt="Scrapoodle: Scraper para la plataforma Moodle" width="100%">
</p>

# Scrapoodle

Scrapoodle descarga los materiales de un curso de Moodle 4.x y los ordena en carpetas. Convierte páginas, etiquetas y enlaces a Markdown, guarda un `manifest.json` con hashes (incluyendo imágenes embebidas) y verifica que los enlaces locales apunten a archivos existentes.

## Requisitos

- Python 3.10 o superior.
- `pip install -r requirements.txt` (`httpx`, `selectolax`, `rich` y `pytest`).

## Inicio rápido y login

Al ejecutar `python main.py`, Scrapoodle te pide los datos desde la consola:

1. **URL del campus:** presioná Enter para usar `https://aulas.itu.uncu.edu.ar/itu/`, o escribí la URL del Moodle de otra facultad (también disponible como `--base-url URL`).
2. **Usuario o SSO:** ingresá tu usuario, o dejalo vacío (Enter) para autenticarte con tu cookie `MoodleSession` (útil para SSO de Google/Microsoft o CAPTCHAs).
3. **Contraseña / Cookie:** se ingresan con **entrada oculta** (`getpass`), sin eco en pantalla. Los tokens (`sesskey`, `logintoken`, `MoodleSession`, contraseñas) se redactan en consola y en el reporte JSON.

Para automatizar sin prompts, copiá `.env.example` a `.env` (opcional) o usá variables de entorno (`MOODLE_BASE_URL`, `MOODLE_USER`, `MOODLE_PASSWORD`, `MOODLE_SESSION_COOKIE`).

## Uso

```bash
python main.py                  # login interactivo y menú de cursos
python main.py --all            # todos los cursos
python main.py --course-id 1234
python main.py --filter "Algebra"
python main.py --base-url https://campus.otra-facultad.edu.ar/
python main.py --reporte-json   # eventos en downloads/reporte_eventos.json
python main.py --check-links ./downloads
python main.py --verify ./downloads
```

Flags: `--base-url URL`, `--workers N`, `--delay S`, `--overwrite`, `--download-dir DIR`, `--env RUTA`, `--cookie -` (lee por stdin), `--no-pet`, `--reporte-json [RUTA]`.

La consola incluye la mascota Poodle. `--no-pet` la desactiva. `python poodle_demo.py` muestra una vista previa.

<img width="989" height="539" alt="scrapoodle" src="https://github.com/user-attachments/assets/aa2f6156-b6e2-4283-8416-305c7d8a6483" />

## Salida

```text
downloads/
└── Curso/
    ├── notas_y_teoria_completa.md
    ├── manifest.json
    ├── imagenes/
    └── Modulo/
        ├── resumen_tema.md
        └── Clase/
            ├── resumen_tema.md
            └── archivo.pdf
```

Cada curso guarda `manifest.json` con URL, ruta local, tamaño y SHA-256 tanto de archivos como de imágenes embebidas en `imagenes/`. `--verify` revalida los hashes. `--check-links` busca referencias rotas y genera `verificacion_enlaces.txt`.

## Eventos y observadores

El pipeline (`session`, `downloader`, `markdown_writer`, `course_scraper`) publica eventos en `BusEventos` sin importar `Logger`, `PoodleUI` ni `rich`. La consola, la mascota Poodle y el reporte JSON Lines son observadores suscriptos desde `MoodleCLI`. El análisis completo (diagrama, ventajas, desventajas y comparación con una versión sin Observer) está en [`docs/observer.md`](docs/observer.md).

## Tests

```bash
python -m pytest -q
```

## Códigos de salida

- `0`: todo correcto.
- `1`: archivos, imágenes, enlaces o configuración con problemas.
- `2`: sesión de Moodle expirada.
- `130`: interrumpido con Ctrl+C.

## Arquitectura

```text
main.py
poodle_demo.py
moodle_scraper/
├── config.py
├── session.py
├── parser.py
├── downloader.py
├── manifest.py
├── integrity.py
├── markdown_writer.py
├── course_scraper.py
├── course_selector.py
├── eventos.py
├── observadores.py
├── poodle.py
├── cli.py
└── utils.py
tests/
docs/
```
