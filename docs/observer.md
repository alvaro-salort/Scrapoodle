# Patrón Observer en Scrapoodle

## 1. Problema original

En las primeras versiones del proyecto, el pipeline de descarga mezclaba lógica de negocio (autenticación, parseo, streaming HTTP y generación de Markdown) con efectos secundarios de presentación (impresión en consola y cambios de estado de la mascota Poodle).

- `course_scraper.py` invocaba `Logger` 28 veces.
- `downloader.py` invocaba `Logger` 9 veces.
- `session.py` invocaba `Logger` 8 veces.
- `markdown_writer.py` invocaba `Logger.text_saved` 2 veces.
- `Logger.header` y `Logger.course_header` en `utils.py` mutaban directamente `PoodleUI`, de modo que `ObservadorConsola` terminaba pisando el estado que luego volvía a actualizar `ObservadorPoodle`.

Agregar una salida nueva (por ejemplo, un reporte estructurado en JSON Lines, un webhook o una barra de progreso) obligaba a tocar varios módulos centrales del scraper.

## 2. Solución con Observer (y composición en el CLI)

Scrapoodle aplica el patrón **Observer** mediante un bus de eventos liviano (`BusEventos`). El **pipeline es completamente ciego** respecto a quién escucha: solo importa `BusEventos` y `Evento` desde `moodle_scraper/eventos.py`.

```mermaid
flowchart LR
    subgraph Pipeline ["Pipeline (sin Logger, sin PoodleUI, sin Rich)"]
        S["MoodleSession"]
        CS["CourseScraper"]
        D["Downloader"]
        MW["CourseMarkdownWriter"]
    end

    BUS["BusEventos"]

    subgraph Observadores ["Observadores concretos"]
        OC["ObservadorConsola (Rich)"]
        OP["ObservadorPoodle (PoodleUI)"]
        OJ["ObservadorReporteJSON (JSONL)"]
    end

    CLI["MoodleCLI (composition root)"]

    CLI -. crea e inyecta .-> BUS
    CLI -. suscribe .-> OC
    CLI -. suscribe .-> OP
    CLI -. suscribe si --reporte-json .-> OJ

    S -- "log" --> BUS
    CS -- "curso_*, seccion_*, log" --> BUS
    D -- "descarga_*, log" --> BUS
    MW -- "markdown_guardado" --> BUS

    BUS --> OC
    BUS --> OP
    BUS --> OJ
```

### Roles del patrón en el código

| Rol GoF | Implementación en Scrapoodle | Responsabilidad |
|---|---|---|
| **Subject / Event Bus** | `BusEventos` (`moodle_scraper/eventos.py`) | Mantiene la lista de suscriptores (`suscribir`, `desuscribir`) y notifica (`publicar`) aislando excepciones por observador. |
| **Evento / Payload** | `Evento` (`moodle_scraper/eventos.py`) | Dataclass inmutable (`frozen=True`) con `tipo`, `datos` y `momento` (UTC ISO 8601). |
| **Observer (interfaz)** | `Observador` (`typing.Protocol`) | Contrato estructural: cualquier objeto con `actualizar(self, evento: Evento) -> None`. |
| **Concrete Observers** | `ObservadorConsola`, `ObservadorPoodle`, `ObservadorReporteJSON` (`moodle_scraper/observadores.py`) | Consola con Rich, único dueño de `PoodleUI`, y reporte JSON Lines con redacción de secretos. |
| **Composition Root** | `MoodleCLI` (`moodle_scraper/cli.py`) | Arma el bus por defecto, suscribe el reporte si se pasó `--reporte-json`, inyecta el bus en el pipeline y cierra los recursos en `finally`. |

### Resultado del desacoplamiento (antes vs. después)

| Archivo del pipeline | Llamadas directas a `Logger` antes | Después | ¿Importa `Logger`, `observadores`, `poodle` o `rich`? |
|---|---:|---:|---|
| `moodle_scraper/course_scraper.py` | 28 | 0 | No |
| `moodle_scraper/downloader.py` | 9 | 0 | No |
| `moodle_scraper/session.py` | 8 | 0 | No |
| `moodle_scraper/markdown_writer.py` | 2 | 0 | No |
| `Logger` → `PoodleUI` (`utils.py`) | 3 acoplamientos | 0 | No |

Esta invariante está protegida por un test automático (`test_pipeline_no_importa_logger_ni_poodle` en `tests/test_eventos.py`).

## 3. Catálogo de eventos

| Evento | Emisor principal | Datos principales |
|---|---|---|
| `estado_cambiado` | `MoodleCLI` | `estado`, `mood` |
| `curso_iniciado` | `CourseScraper` | `curso`, `indice`, `total` |
| `seccion_iniciada` | `CourseScraper` | `nombre` |
| `descarga_iniciada` | `Downloader` | `archivo`, `info`, `total` |
| `descarga_omitida` | `Downloader` | `archivo`, `tamano` |
| `descarga_completada` | `Downloader` | `archivo`, `tamano` |
| `descarga_fallida` | `Downloader` | `archivo`, `url`, `error`, `mensaje` |
| `markdown_guardado` | `CourseMarkdownWriter` | `archivo` |
| `curso_finalizado` | `CourseScraper` | `curso`, `stats` |
| `log` | `MoodleSession`, `CourseScraper`, `Downloader` | `nivel`, `mensaje` |

Todos los mensajes emitidos por el pipeline y los volcados por `ObservadorReporteJSON` pasan por `redact_sensitive` para ocultar `sesskey`, `logintoken`, `MoodleSession`, `password` y `token`.

## 4. Ventajas y desventajas en Scrapoodle

### Ventajas

1. **Principio Abierto/Cerrado (OCP):** agregar una salida nueva (reporte JSONL, métricas, notificaciones de escritorio, GUI futura) consiste en crear una clase con `actualizar(evento)` y suscribirla en `MoodleCLI`, sin modificar el pipeline de descarga.
2. **Aislamiento de fallos:** `BusEventos.publicar` recorre una copia de la lista y envuelve cada observador en `try/except`. Si el archivo de reporte falla (disco lleno o permisos), la descarga del curso continúa y el error queda registrado en `bus.errores`.
3. **Única responsabilidad para la mascota Poodle:** `ObservadorPoodle` es el único punto que llama a `PoodleUI.set_status`, evitando sobrescrituras ocultas desde `Logger`.
4. **Tests unitarios más simples:** si no se pasa un `bus_eventos`, `MoodleSession`, `Downloader` y `CourseScraper` usan un `BusEventos()` silencioso. Se pueden probar sin mockear `Logger`, `console` ni `PoodleUI`.
5. **Reutilización fuera del CLI:** el núcleo (`session` + `course_scraper` + `downloader` + `markdown_writer`) puede integrarse en una API web o interfaz gráfica conectando otros observadores.

### Desventajas y costos reales

1. **Mayor indirección:** para rastrear por qué apareció una línea en pantalla hay que seguir emisor → `Evento` → `ObservadorConsola`, en vez de leer una llamada directa a `print`.
2. **Ejecución sincrónica en el hilo emisor:** si un observador realiza I/O lento (por ejemplo, enviar HTTP por cada descarga), frena el hilo de trabajo que publicó el evento.
3. **Sin cola ni reintentos:** si un observador lanza una excepción, ese evento se pierde para ese observador (solo queda registrado en `bus.errores` y `stderr`).
4. **Contrato dinámico por strings:** `Evento.tipo` y `Evento.datos` son un `str` y un `dict`. Un error de tipeo en una clave (`"tamano"` vs `"tamaño"`) no lo detecta Python al importar; exige disciplina y pruebas.
5. **Costo estructural en proyectos muy chicos:** para un script de un solo archivo y una sola salida, un bus de eventos sería sobreingeniería. En Scrapoodle se justifica porque ya hay 3 salidas independientes (consola Rich, Poodle y reporte JSONL) y es un caso de estudio concreto del patrón.

## 5. Comparación: versión sin Observer vs. versión con Observer

| Aspecto / Escenario | Sin Observer (llamadas directas a `Logger` / `PoodleUI`) | Con Observer (`BusEventos` + observadores) |
|---|---|---|
| **Agregar reporte JSON Lines** | Editar `session.py`, `downloader.py`, `course_scraper.py` y `markdown_writer.py` en cada punto de salida y pasar un flag/file handle por 4 clases. | Crear `ObservadorReporteJSON` y agregar 1 llamada a `bus.suscribir(...)` en `MoodleCLI`. |
| **Ejecutar en modo silencioso / tests** | Hay que hacer monkeypatch de `Logger.*` y `PoodleUI.*` o redirigir `stdout`. | Instanciar las clases sin bus (silencioso por defecto) o pasar un `ObservadorDePrueba` en memoria. |
| **Cambiar cuándo se anima Poodle** | Buscar llamadas a `PoodleUI.set_status` repartidas en `utils.py`, `cli.py` y `main.py`. | Modificar únicamente `ObservadorPoodle`. |
| **Fallo en un destino de salida** | Una excepción escribiendo el reporte puede abortar la descarga del archivo en curso. | El fallo queda aislado en `bus.errores`; los demás observadores y la descarga siguen funcionando. |
| **Acoplamiento del dominio** | El pipeline depende de `rich` y de la interfaz de terminal (`PoodleUI`). | El pipeline depende únicamente de `eventos.py` (stdlib pura). |
| **Simplicidad de lectura puntual** | Más directa: ves `Logger.info(...)` exactamente donde ocurre el evento. | Requiere saltar del emisor al observador correspondiente. |

### Qué mejora concretamente al aplicar el patrón aquí

En la práctica, antes de terminar de limpiar Observer en Scrapoodle había **47 llamadas directas a `Logger`** distribuidas en los 4 módulos del pipeline y **3 efectos secundarios ocultos** desde `Logger` hacia `PoodleUI`. Después de aplicarlo correctamente:

- Se puede pasar `--no-pet` o `--reporte-json` sin añadir condicionales `if reporte:` dentro de las descargas.
- `ObservadorReporteJSON` puede redactar secretos de forma centralizada y mantener el archivo abierto bajo un único `Lock`, con cierre garantizado en el `finally` de `MoodleCLI`.
- El contrato de desacoplamiento es verificable automáticamente mediante `pytest tests/test_eventos.py`.

## 6. Uso

```bash
python main.py --reporte-json
python main.py --reporte-json ./mis_eventos.json
python main.py --no-pet --reporte-json
```

Ejemplo de línea escrita (formato JSON Lines):

```json
{"tipo": "descarga_completada", "momento": "2026-12-18T18:50:00+00:00", "datos": {"archivo": "clase.pdf", "tamano": "2.31 MB"}}
```

## 7. Pruebas

```bash
python -m pytest tests/test_eventos.py -q
```
