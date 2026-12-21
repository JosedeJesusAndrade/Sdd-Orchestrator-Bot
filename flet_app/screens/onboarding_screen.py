"""First-run onboarding screen for the shared Flet/APK client (R-CFG-01..05).

Pure view: it validates the URL locally with :func:`validate_base_url`, renders
actionable errors/progress and emits the user's intent through ``on_submit``.
``main`` owns the async exchange/persistence and calls :meth:`set_loading` /
:meth:`set_error` on every terminal path. Layout is scroll-friendly inside the
shared ``SafeArea`` app shell so the keyboard never hides the fields/button.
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

ONBOARDING_TITLE = "Conectar con la API"
ONBOARDING_SUBTITLE = "Configura el servidor y empareja este dispositivo."
ONBOARDING_URL_LABEL = "URL de la API"
ONBOARDING_URL_HINT = "https://api.ejemplo.com"
ONBOARDING_CODE_LABEL = "Código de emparejamiento"
ONBOARDING_CODE_HINT = "Código de un solo uso"
ONBOARDING_SUBMIT = "Conectar"


class OnboardingScreen:
    """URL + pairing-code form with validation, loading and error state."""

    def __init__(
        self,
        page: ft.Page,
        *,
        runtime: FletAppRuntime,
        initial_url: str = "",
        needs_pairing: bool = True,
        on_submit: Callable[[str, str | None], object],
        initial_error: str | None = None,
    ) -> None:
        self._page = page
        self._runtime = runtime
        self._needs_pairing = needs_pairing
        self._on_submit = on_submit

        self.url_field = ft.TextField(
            label=ONBOARDING_URL_LABEL,
            hint_text=ONBOARDING_URL_HINT,
            value=initial_url,
            autocorrect=False,
            keyboard_type=ft.KeyboardType.URL,
            on_submit=self._handle_submit,
        )
        self.code_field = ft.TextField(
            label=ONBOARDING_CODE_LABEL,
            hint_text=ONBOARDING_CODE_HINT,
            visible=needs_pairing,
            autocorrect=False,
            capitalization=ft.TextCapitalization.CHARACTERS,
            on_submit=self._handle_submit,
        )
        self.progress = ft.ProgressBar(
            visible=False,
            color=DS.colors.accent,
            bgcolor=DS.colors.outline,
        )
        self.error_text = ft.Text(
            value=initial_error or "",
            size=DS.typography.body_size,
            color=DS.colors.danger,
            visible=bool(initial_error),
        )
        self.submit_button = ft.FilledButton(
            content=ONBOARDING_SUBMIT,
            icon=ft.Icons.LINK,
            on_click=self._handle_submit,
            height=DS.sizes.send,
        )
        self.control = self._compose()

    def _compose(self) -> ft.Container:
        form = ft.Column(
            controls=[
                ft.Text(
                    value=ONBOARDING_TITLE,
                    size=DS.typography.title_size,
                    weight=DS.typography.title_weight,
                    color=DS.colors.text_primary,
                ),
                ft.Text(
                    value=ONBOARDING_SUBTITLE,
                    size=DS.typography.body_size,
                    color=DS.colors.text_secondary,
                ),
                self.url_field,
                self.code_field,
                self.error_text,
                self.progress,
                self.submit_button,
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
                    vertical=DS.spacing.xxl,
                ),
                alignment=ft.Alignment.CENTER,
                content=form,
                expand=True,
            )
        )

    def set_loading(self, loading: bool = True) -> None:
        """Toggle the in-flight state (disable inputs, show progress)."""
        self.progress.visible = loading
        self.submit_button.disabled = loading
        self.url_field.disabled = loading
        self.code_field.disabled = loading
        if loading:
            self.error_text.value = ""
            self.error_text.visible = False
        self._flush()

    def set_error(self, message: str | None) -> None:
        """Show an actionable error and re-enable the form."""
        self.progress.visible = False
        self.submit_button.disabled = False
        self.url_field.disabled = False
        self.code_field.disabled = False
        self.error_text.value = message or ""
        self.error_text.visible = bool(message)
        self._flush()

    def _handle_submit(self, _: ft.Event[ft.Control] | None = None) -> None:
        raw_url = (self.url_field.value or "").strip()
        validation = validate_base_url(raw_url, runtime=self._runtime)
        if not validation.ok or validation.value is None:
            self.set_error(
                onboarding_error_message(OnboardingUrlError(validation.error or "url_scheme"))
            )
            return
        code: str | None = None
        if self._needs_pairing:
            clean_code = (self.code_field.value or "").strip()
            if not clean_code:
                self.set_error(
                    onboarding_error_message(OnboardingError("code required", code="code_required"))
                )
                return
            code = clean_code
        self.set_error(None)
        self._on_submit(validation.value, code)

    def _flush(self) -> None:
        try:
            self._page.update()
        except Exception:
            return


def build_onboarding_screen(
    page: ft.Page,
    *,
    runtime: FletAppRuntime,
    initial_url: str = "",
    needs_pairing: bool = True,
    on_submit: Callable[[str, str | None], object],
    initial_error: str | None = None,
) -> OnboardingScreen:
    """Build the onboarding view over the injected submit callback."""
    return OnboardingScreen(
        page,
        runtime=runtime,
        initial_url=initial_url,
        needs_pairing=needs_pairing,
        on_submit=on_submit,
        initial_error=initial_error,
    )


__all__ = [
    "ONBOARDING_TITLE",
    "OnboardingScreen",
    "build_onboarding_screen",
]
