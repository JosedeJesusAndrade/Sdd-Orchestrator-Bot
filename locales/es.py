"""Spanish (es) user-facing strings."""

from services.workdir_failures import WorkdirFailureKind

START_WELCOME = "\U0001f44b OpenCode Bot listo.\n\nEnvi\u00e1 cualquier mensaje y se ejecutar\u00e1 con OpenCode CLI.\nSoporta m\u00faltiples sesiones con /session new|list|switch|delete|info\n/help \u2014 ver todos los comandos\n/status \u2014 estado de la sesi\u00f3n\n/new \u2014 reiniciar sesi\u00f3n activa"
HELP_TEXT = "*Comandos disponibles:*\n\n/open `<prompt>` \u2014 Enviar prompt\n/model `<alias>` \u2014 Cambiar modelo (pro, flash, m3...)\n/config \u2014 Configuraci\u00f3n personal\n/cancel \u2014 Cancelar prompt\n/status \u2014 Estado de sesi\u00f3n\n/new \u2014 Reiniciar sesi\u00f3n\n/session new|list|switch|delete|info|discover|adopt\n/help \u2014 Este mensaje\n\nTambi\u00e9n pod\u00e9s enviar mensajes directamente o notas de voz."
STATUS_HEADER = "\U0001f4ca *Estado de la sesi\u00f3n*"
STATUS_NO_SESSION = "\u26aa Sin sesi\u00f3n activa."
STATUS_LINE_MODEL = "\u251c\u2500 Modelo: `{model}`"
STATUS_LINE_SESSION_NAME = "\u251c\u2500 Nombre: `{name}`"
STATUS_LINE_OPENCODE_ID = "\u251c\u2500 ID OpenCode: `{id}`"
STATUS_LINE_PROMPTS = "\u251c\u2500 Prompts: {count}"
STATUS_LINE_UPTIME = "\u2514\u2500 Uptime del bot: {uptime}"
MODEL_CURRENT = "Modelo actual: `{model}`"
MODEL_CHANGED = "\u2705 Modelo cambiado a `{model}`"
MODEL_USAGE = "Uso: /model `<alias>`\nModelo actual: `{model}`"
NEW_SESSION_RESET = "\U0001f504 Sesi\u00f3n `{name}` reiniciada."
CANCEL_NO_PROMPT = "No hay ning\u00fan prompt en ejecuci\u00f3n."
CANCEL_DONE = "\u274c Prompt cancelado."
OPEN_USAGE = "Uso: /open `<prompt>`"
OPEN_BUSY = "\u23f3 Ya hay un prompt en proceso. Us\u00e1 /cancel para cancelarlo."
CONCURRENCY_LIMIT = (
    "\u23f3 Se alcanz\u00f3 el l\u00edmite de turnos concurrentes. Espera a que "
    "termine otro prompt o ajusta API_MAX_CONCURRENT_TURNS (l\u00edmite global) "
    "o API_PER_CLIENT_MAX_CONCURRENT_TURNS (sub-l\u00edmite por cliente)."
)
PROMPT_DENIED = "\u26d4 No tienes permiso para realizar esta acci\u00f3n."
SESSION_USAGE = "Uso: /session `[new|list|switch|delete|info|discover|adopt]` `[nombre]`"
SESSION_NEW_USAGE = "Uso: /session new `<nombre>`"
SESSION_SWITCH_USAGE = "Uso: /session switch `<nombre>`"
SESSION_DELETE_USAGE = "Uso: /session delete `<nombre>`"
SESSION_UNKNOWN_SUB = "Subcomando desconocido: `{sub}`"
SESSION_EXISTS = "\u26a0\ufe0f La sesi\u00f3n `{name}` ya existe."
SESSION_CREATED = "\U0001f195 Sesi\u00f3n `{name}` creada y activada."
SESSION_LIST_EMPTY = "\U0001f4cb No ten\u00e9s sesiones."
SESSION_LIST_HEADER = "\U0001f4cb *Tus sesiones:*"
SESSION_LIST_ITEM_ACTIVE = "\U0001f7e2 `{name}` \u2192 `{id}` ({count} prompts)"
SESSION_LIST_ITEM_INACTIVE = "\u26aa `{name}` \u2192 (nueva)"
SESSION_NOT_FOUND = "\u274c La sesi\u00f3n `{name}` no existe."
SESSION_SWITCHED = "\U0001f500 Sesi\u00f3n cambiada a `{name}`."
SESSION_DELETED = "\U0001f5d1\ufe0f Sesi\u00f3n `{name}` eliminada."
SESSION_DELETE_DEFAULT = "\u26a0\ufe0f No se puede eliminar la sesi\u00f3n default."
SESSION_INFO_HEADER = "\U0001f4cb *Sesi\u00f3n: {name}*"
SESSION_INFO_NO_ID = "(sin ID a\u00fan)"
SESSION_DISCOVER_EMPTY = "\U0001f4cb No se encontraron sesiones OpenCode."
SESSION_DISCOVER_HEADER = "\U0001f4cb *Sesiones OpenCode descubiertas:*"
VOICE_AUDIO_SHORT = "El audio es muy corto, no se detect\u00f3 voz."
VOICE_TRANSCRIBING = "\U0001f3a4 Transcribiendo audio..."
VOICE_TRANSCRIPTION_FAILED = "\u274c No pude transcribir el audio."
VOICE_RESULT = "\U0001f3a4 *Transcripci\u00f3n:*\n{text}"
PROMPT_PROCESSING = "\u23f3 OpenCode procesando..."
PROMPT_PROCESSING_ELAPSED = "\u23f3 OpenCode procesando... ({elapsed}s)"
PROMPT_CANCELLED = "\u23f9\ufe0f Cancelado."
PROMPT_COMPLETED = "\u2705 Completado."
PROMPT_COMPLETED_NO_OUTPUT = "\u2705 Completado (sin output)."
PROMPT_NEW_SESSION = "\U0001f195 Nueva sesi\u00f3n '{name}' iniciada\n\n"
PROMPT_ERROR = "\u274c Error: {error}"
PROMPT_ERROR_CODE = "\u274c Error (c\u00f3digo {code})."
PROMPT_ERROR_CODE_NO_OUTPUT = "\u274c Error (c\u00f3digo {code}): sin output."
PROMPT_DELIVERY_FAILED = "\u26a0\ufe0f No se pudo entregar la respuesta."
PERMISSION_NOT_ACCEPTED = (
    "\u26a0\ufe0f La decisi\u00f3n de permiso no se aplic\u00f3 en el servidor."
)
PERMISSION_NOT_ACCEPTED_NOTICE = (
    "\u26a0\ufe0f Tu decisi\u00f3n de permiso no se pudo aplicar en el servidor. "
    "El agente pudo haber seguido esperando."
)
PROMPT_BUSY = "\u23f3 Ya hay un prompt en proceso."
CONFIG_HEADER = "\u2699\ufe0f *Tu configuraci\u00f3n:*"
CONFIG_UNKNOWN_KEY = "Clave desconocida: `{key}`. Us\u00e1: model, timeout, workdir, provider"
CONFIG_SET = "\u2705 {key} \u2192 `{value}`"
CONFIG_TIMEOUT_SET = "\u2705 timeout \u2192 {value}s (efectivo en el pr\u00f3ximo prompt)"
CONFIG_INVALID_TIMEOUT = "Timeout debe ser un n\u00famero entero mayor que 0 y como m\u00e1ximo 86400 segundos (24 horas)."
CONFIG_INVALID_PROVIDER = (
    "Provider inv\u00e1lido: `{value}`. Elige uno disponible en el cat\u00e1logo."
)
CONFIG_INVALID_WORKDIR = "Configuraci\u00f3n inv\u00e1lida."
CONFIG_INVALID_WORKDIR_OUTSIDE = "El directorio est\u00e1 fuera del directorio permitido."
CONFIG_INVALID_WORKDIR_NOT_FOUND = "El directorio no existe."
CONFIG_INVALID_WORKDIR_PERMISSION = "Sin permisos para acceder al directorio."
CONFIG_INVALID_WORKDIR_FORBIDDEN = "No se puede usar ese directorio."

#: Specific copy per typed workdir failure kind (F3). Keyed by the enum itself,
#: so a missing/renamed kind is a visible test failure instead of a silent
#: fallback to the generic ``CONFIG_INVALID_WORKDIR`` copy.
CONFIG_WORKDIR_FAILURE_COPY: dict[WorkdirFailureKind, str] = {
    WorkdirFailureKind.OUTSIDE_ROOT: CONFIG_INVALID_WORKDIR_OUTSIDE,
    WorkdirFailureKind.SYMLINK_ESCAPE: CONFIG_INVALID_WORKDIR_OUTSIDE,
    WorkdirFailureKind.NOT_FOUND: CONFIG_INVALID_WORKDIR_NOT_FOUND,
    WorkdirFailureKind.PERMISSION_DENIED: CONFIG_INVALID_WORKDIR_PERMISSION,
    WorkdirFailureKind.FORBIDDEN: CONFIG_INVALID_WORKDIR_FORBIDDEN,
    WorkdirFailureKind.NOT_A_DIRECTORY: CONFIG_INVALID_WORKDIR,
    WorkdirFailureKind.INVALID_NAME: CONFIG_INVALID_WORKDIR,
    WorkdirFailureKind.CONFLICT: CONFIG_INVALID_WORKDIR,
    WorkdirFailureKind.DIRECTORY_NOT_EMPTY: CONFIG_INVALID_WORKDIR,
    WorkdirFailureKind.TARGET_EXISTS: CONFIG_INVALID_WORKDIR,
    WorkdirFailureKind.GIT_UNAVAILABLE: CONFIG_INVALID_WORKDIR,
}
