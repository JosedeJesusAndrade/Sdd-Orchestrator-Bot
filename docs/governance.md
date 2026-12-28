# Gobernanza de la pirámide de pruebas

Documento de referencia (español neutro) del cambio `test-pyramid-hardening`.
Describe las reglas de protección de la rama `main`, los jobs de CI, los
presupuestos de ejecución, el contrato del subset `fast`, la política de tests
lentos y las bandas/denominadores de la pirámide.

## Ruleset de GitHub: `Protect main` (id 29346956)

- Condiciones: incluye `refs/heads/main`.
- Required status checks:
  - `fast`
  - `integration`
  - `architecture`
  - `test (3.11)`
  - `test (3.13)`
- `test (3.12)` queda cubierto por los tres tier jobs (`fast`, `integration`,
  `architecture`), por lo que se retiró de required checks y del matrix full.
- `strict_required_status_checks_policy: false`.
- Bypass: `RepositoryRole` con rol `admin`, siempre.
- Recomendación de endurecimiento pendiente (no aplicada): exigir Pull Request
  con revisión y reducir/bypass temporal del admin cuando exista un segundo
  maintainer; los checks requeridos actuales se mantienen sin cambios.

## Workflows de CI y nightly

Todos los workflows declaran `permissions: contents: read` (CodeQL añade
`security-events: write` en su job), `concurrency`, `timeout-minutes`, usan
acciones fijadas por SHA completo con comentario de versión y caché de pip
basado en `requirements.txt`.

### `.github/workflows/ci.yml`

- `fast` (Python 3.12): `python -m pip install -e ".[dev,gui]" -c requirements.txt`,
  `ruff check .`, `mypy . --strict` y
  `pytest tests/ -m "not slow and not integration and not architecture and not e2e"`.
- `integration` (Python 3.12): `pytest tests/ -m integration`.
- `architecture` (Python 3.12): `pytest tests/ -m architecture`.
- `test` (matrix `[3.11, 3.13]`): suite completo no-e2e (`pytest tests/`); no
  duplica Python 3.12.
- `coverage` (no requerido, Python 3.12): extra `nightly`,
  `pytest tests/ --cov --cov-report=xml --cov-report=term --cov-fail-under=90`;
  sube `coverage-xml-pr`. Línea base medida en nightly: ~93.6 % de líneas.
- Los tres tier jobs ejecutan pytest con `--durations=25` para auditar tiempos
  en cada corrida de CI.
- `python scripts/test_metrics.py --check` se omite en CI por votación: es una
  herramienta de desarrollo/verificación local. El guard
  `tests/test_pyramid_metrics.py` sí corre dentro del subset `fast`.

### `.github/workflows/nightly.yml`

- Disparadores: schedule (`0 3 * * *`) y `workflow_dispatch`.
- Job `e2e`: compuerta `RUN_ENGINE_HARNESS=1` con
  `API_ENGINE_CAPACITY_PATH=${{ runner.temp }}/engine_capacity.json`. Si
  `tests/e2e/` no existe, registra un skip explícito
  (`tests/e2e absent, skipping E2E (explicit skip, not a pass)`), no un pase.
- Job `coverage`: `--cov --cov-report=xml --cov-report=term --cov-fail-under=90`
  y sube `coverage.xml` como artefacto. La dependencia `pytest-cov==6.0.0`
  vive únicamente en el extra `nightly` de `pyproject.toml`.

### Seguridad y cadena de suministro

- `codeql.yml`: CodeQL para Python (`build-mode: none`) en push/PR a `main`,
  schedule semanal y dispatch.
- `security.yml`: `pip-audit --requirement requirements.txt --strict` con
  `pip-audit==2.10.1`; check separado y no requerido. Ignora temporalmente
  `CVE-2026-137940` (pillow 13.0.0 transitivo vía `flet-platform-assets` del
  extra dev-only `workshop`, sin versión fijada disponible al 2026-12-28;
  crash local de `ImageMath` no alcanzable desde el código del proyecto).
- `package` (no requerido, en `ci.yml`): smoke de build del wheel y verificación
  de módulos/`LICENSE` empaquetados.
- `dependabot.yml`: actualizaciones semanales agrupadas para pip y
  GitHub Actions.
- `uv.lock` es el lock universal; `requirements.txt` se exporta con
  `uv export --frozen --all-extras --no-hashes --no-emit-project --output-file requirements.txt`
  y se usa como constraints en CI (`-c requirements.txt`).
- `LICENSE` es el texto canónico GPL-3.0; `NOTICE` contiene copyright y la nota
  `GPL-3.0-or-later` (metadata en `pyproject.toml`).

## Presupuestos de ejecución (local Windows)

| Subset | Presupuesto |
|---|---:|
| `fast` | ≤ 90 s |
| `integration` | ≤ 120 s |
| `architecture` | ≤ 60 s (batcheado, un hijo por grupo) |
| Full secuencial (`fast + integration + architecture`) | ≤ 270 s |
| CI wall-clock por PR (jobs paralelos) | ≤ 3 min |

## Contrato del subset `fast`

- Definición oficial:
  `pytest -m "not slow and not integration and not architecture and not e2e"`.
- Regla de comportamiento: sin subproceso, sin red/socket y sin motor real.
- Ningún test conductual (`unit`/`component`/`integration`) del subset `fast`
  debe superar 1 s. Los tests >1 s que no se optimizan se marcan `slow`
  (ortogonal, fuera del subset `fast`).
- Excepción explícita: la regla «fast ≤ 1 s» aplica a tests conductuales
  (`unit`/`component`/`integration`). El guard estático de la pirámide
  (`tests/test_pyramid_metrics.py`, tier `static`) está exento y tiene objetivo
  ≤ 2 s, porque necesita escanear la suite/AST completa para verificar las
  invariantes de clasificación.

## Política de tests lentos (`slow`)

- `slow` es un marcador ortogonal a la categoría (`unit`, `component`,
  `integration`, `architecture`, `static`, `e2e`).
- Se marca `slow` de forma explícita por test/módulo cuando su duración supera
  1 s y no se optimizó; queda excluido del subset `fast`.
- Inventario y disposición completos de los tests >1 s en
  `docs/pyramid-audit/slow-tests-disposition.md`.
- Los tests lentos temporales de determinismo (p. ej. esperas basadas en reloj o
  sleeps de `test_opencode_server_backend.py`) se reemplazarán por esperas
  deterministas (tarea 7.2) y entonces se reevaluará su marca.

## Bandas y denominadores de la pirámide

Denominadores:

- `B = unit + component + integration` (tests conductuales).
- `G = architecture + static` (guardrails).
- `E = e2e`.
- `T = B + G + E` (total recolectado).

Reglas:

| Grupo | Fórmula | Regla | Bloqueante |
|---|---|---|---|
| `unit` | unit / B | 50–65% | No (warning de guía) |
| `component` | component / B | 15–25% | No (warning de guía) |
| `integration` | integration / B | 15–25% | No (guía) |
| Gate duro | (unit + component) / B | ≥ 75% | Sí |
| Guardrails | (architecture + static) / T | ≤ 5% verde; 5–8% warning | Sí si > 8% |
| E2E | e2e / T | ≤ 2% objetivo | Sí si > 2% |

Umbrales compartidos en `tests/pyramid_metrics_core.py`; el guard
`tests/test_pyramid_metrics.py` valida las invariantes de clasificación y las
bandas, y `scripts/test_metrics.py` reporta métricas y `--check`.
