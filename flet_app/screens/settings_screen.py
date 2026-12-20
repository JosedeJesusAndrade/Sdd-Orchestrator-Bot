"""Real Settings screen: current API URL, pairing status and re-pair flow.

Replaces the old ``Ajustes`` placeholder (R-CFG-01, R-CFG-05). It shows the
active API URL and a masked client id, lets the user edit the URL, re-pair
with a fresh code (exchange-only) or disconnect (which clears the token/config
and returns to onboarding). Pure view: every action is an injected callback and
``main`` owns the async API calls/state transitions.
"""

from __future__ import annotations

from collections.abc import Callable

import flet as ft

from flet_app.components.app_background import app_background
from flet_app.core.design_system import DS
from flet_app.onboarding import (
    OnboardingError,
    OnboardingUrlError,
    onboarding_error_message,
    validate_base_url,
)
from flet_app.runtime import FletAppRuntime

SETTINGS_TITLE = "Ajustes"
SETTINGS_BACK = "Volver al chat"
SETTINGS_API_URL_LABEL = "URL actual de la API"
SETTINGS_PAIRING_LABEL = "Estado de emparejamiento"
SETTINGS_PAIRED = "Emparejado"
SETTINGS_UNPAIRED = "Sin emparejar"
SETTINGS_EDIT_URL_LABEL = "Editar URL de la API"
SETTINGS_SAVE_URL = "Guardar URL"
SETTINGS_REPAIR_TITLE = "Re-emparejar dispositivo"
SETTINGS_REPAIR_CODE_LABEL = "Nuevo código de emparejamiento"
SETTINGS_REPAIR = "Re-emparejar"
SETTINGS_DISCONNECT = "Desconectar"
SETTINGS_DISCONNECT_HINT = "Borra el token y la URL guardados en este dispositivo."


def mask_client_id(client_id: str | None) -> str:
    """Return a non-sensitive masked client id for display."""
    if not client_id:
        return SETTINGS_UNPAIRED
    text = client_id.strip()
    if not text:
        return SETTINGS_UNPAIRED
    if len(text) <= 4:
        return "•" * len(text)
    return f"{text[:2]}{'•' * max(4, len(text) - 4)}{text[-2:]}"


def pairing_status_text(client_id: str | None) -> str:
    """Return the pairing status line with the masked client id."""
    if not client_id:
        return SETTINGS_UNPAIRED
    return f"{SETTINGS_PAIRED} · {mask_client_id(client_id)}"


class SettingsScreen:
    """Settings view: URL edit, exchange re-pair, disconnect and back."""

    def __init__(
        self,
        page: ft.Page,
        *,
        runtime: FletAppRuntime,
        current_url: str,
        client_id: str | None,
        on_save_url: Callable[[str], object],
        on_repair: Callable[[str, str], object],
        on_disconnect: Callable[[], object],
        on_back: Callable[[], None],
    ) -> None:
        self._page = page
        self._runtime = runtime
        self._on_save_url = on_save_url
        self._on_repair = on_repair
        self._on_disconnect = on_disconnect
        self._on_back = on_back

        self.url_text = ft.Text(
            value=current_url or "—",
            size=DS.typography.body_size,
            color=DS.colors.text_primary,
            selectable=True,
        )
        self.status_text = ft.Text(
            value=pairing_status_text(client_id),
            size=DS.typography.body_size,
            color=DS.colors.text_secondary,
        )
        self.url_field = ft.TextField(
            label=SETTINGS_EDIT_URL_LABEL,
            value=current_url,
            autocorrect=False,
            keyboard_type=ft.KeyboardType.URL,
        )
        self.code_field = ft.TextField(
            label=SETTINGS_REPAIR_CODE_LABEL,
            autocorrect=False,
            capitalization=ft.TextCapitalization.CHARACTERS,
        )
        self.progress = ft.ProgressBar(
            visible=False,
            color=DS.colors.accent,
            bgcolor=DS.colors.outline,
        )
        self.error_text = ft.Text(
            value="",
            size=DS.typography.body_size,
            color=DS.colors.danger,
            visible=False,
        )
        self.back_button = ft.IconButton(
            icon=ft.Icons.ARROW_BACK,
            icon_color=DS.colors.text_primary,
            icon_size=DS.sizes.icon_lg,
            tooltip=SETTINGS_BACK,
            on_click=self._handle_back,
        )
        self.save_url_button = ft.FilledButton(
            content=SETTINGS_SAVE_URL,
            icon=ft.Icons.CHECK,
            on_click=self._handle_save_url,
            height=DS.sizes.send,
        )
        self.repair_button = ft.TextButton(
            content=SETTINGS_REPAIR,
            icon=ft.Icons.LINK,
            on_click=self._handle_repair,
        )
        self.disconnect_button = ft.TextButton(
            content=SETTINGS_DISCONNECT,
            icon=ft.Icons.LINK_OFF,
            on_click=self._handle_disconnect,
        )
        self.control = self._compose()

    def _compose(self) -> ft.Container:
        def section(title: str, *controls: ft.Control) -> ft.Column:
            return ft.Column(
                controls=[
                    ft.Text(
                        value=title,
                        size=DS.typography.label_size,
                        weight=DS.typography.title_weight,
                        color=DS.colors.text_primary,
                    ),
                    *controls,
                ],
                spacing=DS.spacing.sm,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            )

        header = ft.Row(
            controls=[
                self.back_button,
                ft.Text(
                    value=SETTINGS_TITLE,
                    size=DS.typography.title_size,
                    weight=DS.typography.title_weight,
                    color=DS.colors.text_primary,
                    expand=True,
                ),
            ],
            spacing=DS.spacing.sm,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

        body = ft.Column(
            controls=[
                header,
                section(
                    SETTINGS_API_URL_LABEL,
                    self.url_text,
                    ft.Text(
                        value=SETTINGS_PAIRING_LABEL,
                        size=DS.typography.small_size,
                        color=DS.colors.text_secondary,
                    ),
                    self.status_text,
                ),
                ft.Divider(color=DS.colors.outline),
                section(
                    SETTINGS_EDIT_URL_LABEL,
                    self.url_field,
                    self.save_url_button,
                ),
                ft.Divider(color=DS.colors.outline),
                section(
                    SETTINGS_REPAIR_TITLE,
                    self.code_field,
                    self.repair_button,
                ),
                ft.Divider(color=DS.colors.outline),
                section(
                    SETTINGS_DISCONNECT,
                    ft.Text(
                        value=SETTINGS_DISCONNECT_HINT,
                        size=DS.typography.small_size,
                        color=DS.colors.text_secondary,
                    ),
                    self.disconnect_button,
                ),
                self.error_text,
                self.progress,
            ],
            spacing=DS.spacing.md,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
        )
        return app_background(
            ft.Container(
                padding=ft.Padding.symmetric(
                    horizontal=DS.spacing.xl,
                    vertical=DS.spacing.lg,
                ),
                content=body,
                expand=True,
            )
        )

    def set_state(self, current_url: str, client_id: str | None) -> None:
        """Render the current URL and pairing status."""
        self.url_text.value = current_url or "—"
        self.status_text.value = pairing_status_text(client_id)
        self.url_field.value = current_url
        self._flush()

    def set_loading(self, loading: bool = True) -> None:
        """Toggle the in-flight state (disable actions, show progress)."""
        self.progress.visible = loading
        self.save_url_button.disabled = loading
        self.repair_button.disabled = loading
        self.disconnect_button.disabled = loading
        self.url_field.disabled = loading
        self.code_field.disabled = loading
        if loading:
            self.error_text.value = ""
            self.error_text.visible = False
        self._flush()

    def set_error(self, message: str | None) -> None:
        """Show an actionable error and re-enable the actions."""
        self.progress.visible = False
        self.save_url_button.disabled = False
        self.repair_button.disabled = False
        self.disconnect_button.disabled = False
        self.url_field.disabled = False
        self.code_field.disabled = False
        self.error_text.value = message or ""
        self.error_text.visible = bool(message)
        self._flush()

    def _validated_url(self) -> str | None:
        raw_url = (self.url_field.value or "").strip()
        validation = validate_base_url(raw_url, runtime=self._runtime)
        if not validation.ok or validation.value is None:
            error = validation.error or "url_scheme"
            self.set_error(onboarding_error_message(OnboardingUrlError(error)))
            return None
        return validation.value

    def _handle_save_url(self, _: ft.Event[ft.Control] | None = None) -> None:
        normalized = self._validated_url()
        if normalized is None:
            return
        self.set_error(None)
        self._on_save_url(normalized)

    def _handle_repair(self, _: ft.Event[ft.Control] | None = None) -> None:
        normalized = self._validated_url()
        if normalized is None:
            return
        clean_code = (self.code_field.value or "").strip()
        if not clean_code:
            self.set_error(
                onboarding_error_message(
                    OnboardingError("code required", code="code_required")
                )
            )
            return
        self.set_error(None)
        self._on_repair(normalized, clean_code)

    def _handle_disconnect(self, _: ft.Event[ft.Control] | None = None) -> None:
        self._on_disconnect()

    def _handle_back(self, _: ft.Event[ft.IconButton] | None = None) -> None:
        self._on_back()

    def _flush(self) -> None:
        try:
            self._page.update()
        except Exception:
            return


def build_settings_screen(
    page: ft.Page,
    *,
    runtime: FletAppRuntime,
    current_url: str,
    client_id: str | None,
    on_save_url: Callable[[str], object],
    on_repair: Callable[[str, str], object],
    on_disconnect: Callable[[], object],
    on_back: Callable[[], None],
) -> SettingsScreen:
    """Build the real Settings view over the injected callbacks."""
    return SettingsScreen(
        page,
        runtime=runtime,
        current_url=current_url,
        client_id=client_id,
        on_save_url=on_save_url,
        on_repair=on_repair,
        on_disconnect=on_disconnect,
        on_back=on_back,
    )


__all__ = [
    "SETTINGS_TITLE",
    "SETTINGS_UNPAIRED",
    "SettingsScreen",
    "build_settings_screen",
    "mask_client_id",
    "pairing_status_text",
]
