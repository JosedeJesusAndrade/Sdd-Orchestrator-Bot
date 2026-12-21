"""Mobile layout tests (D10 / R-UI-01..03): viewport helpers, touch targets,
responsive paddings, drawer SafeArea/width policy, keyboard insets and scrollable
dialogs."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import cast

import flet as ft

from flet_app.components.composer import build_composer
from flet_app.components.drawer import Drawer, build_drawer
from flet_app.components.sidebar_tile import session_tile
from flet_app.components.status_strip import status_strip
from flet_app.components.top_bar import build_top_bar
from flet_app.core import layout
from flet_app.core.design_system import DS
from flet_app.core.layout import (
    COMPACT_MAX_WIDTH,
    DRAWER_MAX_WIDTH,
    H_PADDING_COMPACT,
    H_PADDING_REGULAR,
    MIN_TOUCH_TARGET,
    Viewport,
    drawer_width,
    horizontal_padding,
    is_compact,
    viewport_from_page,
)
from flet_app.data.sidebar import SidebarSnapshot
from flet_app.data.state import LoadReady
from flet_app.flet_permission_presenter import build_permission_dialog
from flet_app.screens.chat_screen import build_chat_screen
from flet_app.screens.explorer_screen import ExplorerScreen, build_explorer_screen
from services.agent_sessions import ConversationSummary
from services.permissions import PermissionDecision, PermissionRequest
from services.workdir_service import DirectoryEntry, DirectoryListing

_MAIN = Path(__file__).resolve().parents[1] / "flet_app" / "main.py"
_LAYOUT = Path(__file__).resolve().parents[1] / "flet_app" / "core" / "layout.py"


class FakePage:
    """Minimal ``ft.Page`` stand-in with size, optional media and dialogs."""

    def __init__(
        self,
        *,
        width: float | None = 390,
        height: float | None = 844,
        media: object | None = None,
    ) -> None:
        self.width = width
        self.height = height
        self.media = media
        self.dialogs: list[ft.AlertDialog] = []

    def update(self, *controls: ft.Control) -> None:
        pass

    def show_dialog(self, dialog: ft.AlertDialog) -> None:
        self.dialogs.append(dialog)

    def pop_dialog(self) -> ft.AlertDialog | None:
        return self.dialogs.pop() if self.dialogs else None


class FakeMedia:
    def __init__(
        self,
        *,
        padding: object | None = None,
        view_padding: object | None = None,
        view_insets: object | None = None,
    ) -> None:
        self.padding = padding
        self.view_padding = view_padding
        self.view_insets = view_insets


def _walk(control: object) -> Iterator[object]:
    yield control
    content = getattr(control, "content", None)
    if content is not None and not isinstance(content, str):
        yield from _walk(content)
    children = getattr(control, "controls", None)
    if children:
        for child in children:
            yield from _walk(child)


def _summary() -> ConversationSummary:
    return ConversationSummary(
        real_id="ses_1",
        title="Sesión móvil",
        created_at=1_700_000_000_000,
        updated_at=1_700_000_000_000,
        message_count=2,
        directory="C:/repo",
        agent="opencode",
        is_active=False,
        adopted_name="sesion-movil",
        name="sesion-movil",
        pending=False,
    )


def _snapshot() -> SidebarSnapshot:
    return SidebarSnapshot(
        expanded=True,
        sessions=(_summary(),),
        active_real_id=None,
        workdir="C:/repo",
        model="deepseek/flash",
        state=LoadReady(None),
        error=None,
        profile_name="marie",
        active_name=None,
    )


def _drawer(page: FakePage) -> Drawer:
    return build_drawer(
        cast(ft.Page, page),
        _snapshot(),
        on_toggle=lambda: None,
        on_select=lambda _rid: None,
        on_new_chat=lambda: None,
        on_open_explorer=lambda: None,
        on_open_settings=lambda: None,
    )


async def _noop_decide(request_id: str, decision: PermissionDecision) -> None:
    pass


def _listing(path: Path, *, entries: tuple[DirectoryEntry, ...] = ()) -> DirectoryListing:
    resolved = path.resolve()
    return DirectoryListing(
        path=resolved,
        parent=resolved.parent if resolved.parent != resolved else None,
        entries=entries,
        ancestors=(resolved,),
        is_git=True,
        is_writable=True,
    )


def _explorer(
    page: FakePage,
) -> tuple[ExplorerScreen, FakePage]:
    screen = build_explorer_screen(
        cast(ft.Page, page),
        on_back=lambda: None,
        on_select=lambda _path: None,
        on_enter=lambda _path: None,
        on_create=lambda _name, _init_git: None,
        on_rename=lambda _path, _name: None,
        on_delete=lambda _path: None,
        on_retry=lambda: None,
    )
    return screen, page


# ── Layout helpers (unit) ────────────────────────────────────────────────


def test_layout_constants_and_touch_target() -> None:
    assert COMPACT_MAX_WIDTH == 600
    assert DRAWER_MAX_WIDTH == 360
    assert (H_PADDING_COMPACT, H_PADDING_REGULAR) == (16, 24)
    assert MIN_TOUCH_TARGET == 48
    assert (DS.sizes.send, DS.sizes.status_bar, DS.sizes.touch_target) == (48, 48, 48)


def test_viewport_from_page_reads_size_and_media_insets() -> None:
    media = FakeMedia(
        padding=ft.Padding.only(top=10, bottom=20),
        view_padding=ft.Padding.only(top=32, bottom=16),
        view_insets=ft.Padding.only(bottom=280),
    )
    viewport = viewport_from_page(FakePage(width=390, height=844, media=media))

    assert viewport == Viewport(
        width=390.0,
        height=844.0,
        top_inset=32.0,
        bottom_inset=16.0,
        keyboard_inset=280.0,
    )


def test_viewport_from_page_tolerates_missing_or_partial_fake() -> None:
    bare = viewport_from_page(object())
    assert bare == Viewport(
        width=layout.DEFAULT_VIEWPORT_WIDTH,
        height=layout.DEFAULT_VIEWPORT_HEIGHT,
    )

    partial = viewport_from_page(FakePage(width=None, height=None, media=FakeMedia()))
    assert partial == bare

    padding_only = viewport_from_page(
        FakePage(media=FakeMedia(padding=ft.Padding.only(top=12, bottom=8)))
    )
    assert padding_only.top_inset == 12.0
    assert padding_only.bottom_inset == 8.0
    assert padding_only.keyboard_inset == 0.0


def test_viewport_from_page_accepts_mapping_edges() -> None:
    media = FakeMedia(
        view_padding={"top": 24, "bottom": 12},
        view_insets={"bottom": "300"},
    )
    viewport = viewport_from_page(FakePage(media=media))

    assert viewport.top_inset == 24.0
    assert viewport.bottom_inset == 12.0
    assert viewport.keyboard_inset == 300.0


def test_breakpoints_padding_and_drawer_width() -> None:
    assert is_compact(Viewport(width=320, height=640)) is True
    assert is_compact(Viewport(width=390, height=844)) is True
    assert is_compact(Viewport(width=600, height=900)) is True
    assert is_compact(Viewport(width=1280, height=800)) is False

    assert horizontal_padding(Viewport(width=320, height=640)) == 16
    assert horizontal_padding(Viewport(width=390, height=844)) == 16
    assert horizontal_padding(Viewport(width=600, height=900)) == 16
    assert horizontal_padding(Viewport(width=1280, height=800)) == 24

    assert drawer_width(Viewport(width=320, height=640)) == 320
    assert drawer_width(Viewport(width=390, height=844)) == 390
    assert drawer_width(Viewport(width=600, height=900)) == 600
    assert drawer_width(Viewport(width=1280, height=800)) == 360


def test_layout_module_is_flet_free() -> None:
    source = _LAYOUT.read_text(encoding="utf-8")
    assert "import flet" not in source
    assert "from flet " not in source
    assert "from flet." not in source


# ── Chat screen viewport / touch targets (component) ─────────────────────


def test_chat_screen_apply_viewport_compact_paddings_and_keyboard() -> None:
    chat = build_chat_screen(model="deepseek/flash", workdir=".")

    chat.apply_viewport(Viewport(width=320, height=640, keyboard_inset=300))

    conversation = cast(ft.Padding, chat.conversation_holder.padding)
    assert (conversation.left, conversation.right) == (16, 16)
    composer = cast(ft.Padding, chat.composer_holder.padding)
    assert (composer.left, composer.right) == (16, 16)
    assert composer.bottom == 300
    top = cast(ft.Padding, chat.top_bar.control.padding)
    assert (top.left, top.right) == (16, 16)
    status = cast(ft.Container, chat.status_holder.content)
    status_padding = cast(ft.Padding, status.padding)
    assert (status_padding.left, status_padding.right) == (16, 16)
    greeting = cast(ft.Container, chat.greeting.content)
    greeting_padding = cast(ft.Padding, greeting.padding)
    assert (greeting_padding.left, greeting_padding.right) == (16, 16)


def test_chat_screen_apply_viewport_regular_paddings() -> None:
    chat = build_chat_screen(model="deepseek/flash", workdir=".")

    chat.apply_viewport(Viewport(width=1280, height=800))

    conversation = cast(ft.Padding, chat.conversation_holder.padding)
    assert (conversation.left, conversation.right) == (24, 24)
    composer = cast(ft.Padding, chat.composer_holder.padding)
    assert (composer.left, composer.right) == (24, 24)
    assert composer.bottom == DS.spacing.md
    top = cast(ft.Padding, chat.top_bar.control.padding)
    assert (top.left, top.right) == (24, 24)


def test_chat_screen_apply_viewport_preserves_scrollable_conversation() -> None:
    chat = build_chat_screen(model="deepseek/flash", workdir=".")

    chat.apply_viewport(Viewport(width=320, height=640, keyboard_inset=260))

    assert isinstance(chat.conversation, ft.ListView)
    assert chat.conversation.expand is True
    assert chat.conversation.auto_scroll is True
    assert chat.conversation.build_controls_on_demand is True
    assert chat.conversation_holder.expand is True
    assert chat.conversation_holder.content is chat.conversation


def test_send_status_and_top_bar_touch_targets() -> None:
    composer = build_composer(workdir=".")
    assert (composer.send_button.width, composer.send_button.height) == (48, 48)

    strip = cast(ft.Container, status_strip(None, on_refresh=lambda: None))
    refresh = next(c for c in _walk(strip) if isinstance(c, ft.IconButton))
    assert refresh.width is not None and refresh.width >= MIN_TOUCH_TARGET
    assert refresh.height is not None and refresh.height >= MIN_TOUCH_TARGET

    top_bar = build_top_bar(
        "deepseek/flash",
        on_toggle=lambda: None,
        on_new_chat=lambda: None,
        on_edit=lambda: None,
    )
    buttons = [c for c in _walk(top_bar.control) if isinstance(c, ft.IconButton)]
    assert len(buttons) == 3
    for button in buttons:
        assert button.width is not None and button.width >= MIN_TOUCH_TARGET
        assert button.height is not None and button.height >= MIN_TOUCH_TARGET


def test_model_text_truncates_and_selector_expands() -> None:
    top_bar = build_top_bar("deepseek/deepseek-flash")

    assert top_bar.model_text.max_lines == 1
    assert top_bar.model_text.overflow == ft.TextOverflow.ELLIPSIS
    selector = next(
        c
        for c in _walk(top_bar.control)
        if isinstance(c, ft.Container) and c.tooltip == "Elegir modelo"
    )
    assert selector.expand is True


def test_attach_and_mic_disabled_with_coming_soon_tooltip() -> None:
    composer = build_composer(workdir=".")

    attach = next(
        c
        for c in _walk(composer.control)
        if isinstance(c, ft.IconButton) and c.icon == ft.Icons.ADD
    )
    mic = next(
        c
        for c in _walk(composer.control)
        if isinstance(c, ft.IconButton) and c.icon == ft.Icons.MIC
    )
    for button in (attach, mic):
        assert button.disabled is True
        assert button.tooltip == "Próximamente"
        assert button.width is not None and button.width >= MIN_TOUCH_TARGET


def test_status_strip_uses_responsive_horizontal_padding() -> None:
    compact = cast(
        ft.Container,
        status_strip(None, on_refresh=lambda: None, horizontal_padding=16),
    )
    compact_padding = cast(ft.Padding, compact.padding)
    assert (compact_padding.left, compact_padding.right) == (16, 16)

    regular = cast(ft.Container, status_strip(None, on_refresh=lambda: None))
    regular_padding = cast(ft.Padding, regular.padding)
    assert (regular_padding.left, regular_padding.right) == (24, 24)


# ── Drawer SafeArea / width policy (component) ───────────────────────────


def test_drawer_uses_safe_area_and_width_policy() -> None:
    phone = FakePage(width=390, height=844)
    phone_drawer = _drawer(phone)
    assert phone_drawer.control.width == 390
    assert phone_drawer.content.height == 844
    assert phone_drawer.control.controls == [phone_drawer.content]

    safe_area = cast(ft.SafeArea, phone_drawer.content.content)
    assert safe_area.expand is True
    assert safe_area.avoid_intrusions_top is True
    assert safe_area.avoid_intrusions_bottom is True
    assert safe_area.maintain_bottom_view_padding is True
    assert isinstance(safe_area.content, ft.Column)

    tablet = _drawer(FakePage(width=1280, height=800))
    assert tablet.control.width == 360
    assert tablet.content.height == 800

    boundary = _drawer(FakePage(width=600, height=900))
    assert boundary.control.width == 600


def test_main_resize_and_media_change_apply_viewport() -> None:
    source = _MAIN.read_text(encoding="utf-8")

    assert "viewport_from_page(page)" in source
    assert "drawer_width(viewport)" in source
    assert "drawer.set_width" in source
    assert "drawer.set_height" in source
    assert "chat.apply_viewport(viewport)" in source
    assert "explorer_screen.apply_viewport(viewport)" in source
    assert "page.on_media_change = on_media_change" in source


# ── Dialogs / explorer / tile (component) ────────────────────────────────


def test_permission_dialog_is_scrollable() -> None:
    request = PermissionRequest(
        id="per_1",
        session_id="ses_1",
        permission="bash",
        patterns=tuple(f"pattern-{index} *" for index in range(12)),
        metadata={"command": "git commit -m 'hola'"},
        always=(),
        message_id=None,
        call_id=None,
    )

    dialog = build_permission_dialog(request, _noop_decide)

    assert dialog.scrollable is True
    content = cast(ft.Column, dialog.content)
    assert content.scroll == ft.ScrollMode.AUTO
    assert content.tight is True
    assert len(dialog.actions) == 3


def test_explorer_dialogs_are_scrollable_with_keyboard_inset(tmp_path: Path) -> None:
    page = FakePage(
        media=FakeMedia(view_insets=ft.Padding.only(bottom=220)),
    )
    screen, _ = _explorer(page)
    target = (tmp_path / "viejo").resolve()
    entry = DirectoryEntry(name="viejo", path=target, is_dir=True, is_git=False, is_symlink=False)
    screen.render(_listing(tmp_path, entries=(entry,)))

    cast(Callable[[object], None], screen.new_button.on_click)(None)
    create_dialog = page.dialogs[-1]
    assert create_dialog.scrollable is True
    create_inner = cast(ft.Column, create_dialog.content)
    assert create_inner.scroll == ft.ScrollMode.AUTO
    create_inset = cast(ft.Padding, create_dialog.inset_padding)
    assert create_inset.bottom == 24 + 220

    page.pop_dialog()
    edit = next(
        c
        for c in _walk(screen.entries_view)
        if isinstance(c, ft.IconButton) and c.icon == ft.Icons.EDIT
    )
    cast(Callable[[object], None], edit.on_click)(None)
    rename_dialog = page.dialogs[-1]
    assert rename_dialog.scrollable is True
    rename_content = cast(ft.Column, rename_dialog.content)
    assert rename_content.scroll == ft.ScrollMode.AUTO
    rename_inset = cast(ft.Padding, rename_dialog.inset_padding)
    assert rename_inset.bottom == 24 + 220

    page.pop_dialog()
    delete = next(
        c
        for c in _walk(screen.entries_view)
        if isinstance(c, ft.IconButton) and c.icon == ft.Icons.DELETE_OUTLINE
    )
    cast(Callable[[object], None], delete.on_click)(None)
    assert page.dialogs[-1].scrollable is True


def test_explorer_apply_viewport_updates_paddings() -> None:
    screen, _ = _explorer(FakePage())
    header = cast(ft.Padding, screen.header.padding)
    breadcrumb = cast(ft.Padding, screen.breadcrumb_holder.padding)
    toolbar = cast(ft.Padding, screen.toolbar.padding)
    footer = cast(ft.Padding, screen.footer.padding)
    error = cast(ft.Padding, screen.error_holder.padding)
    assert header.left == 24
    assert breadcrumb.right == 24
    assert toolbar.left == 24
    assert footer.right == 24
    assert error.left == 24

    screen.apply_viewport(Viewport(width=320, height=640))

    for holder in (
        screen.header,
        screen.breadcrumb_holder,
        screen.toolbar,
        screen.footer,
        screen.error_holder,
    ):
        padding = cast(ft.Padding, holder.padding)
        assert padding.left == 16
        assert padding.right == 16


def test_sidebar_tile_edit_field_is_keyboard_safe_and_touch_sized() -> None:
    tile = cast(
        ft.Container,
        session_tile(_summary(), active=False, on_tap=lambda: None, edit_mode=True),
    )

    assert tile.height == DS.sizes.tile_min_height
    assert tile.height is not None and tile.height >= MIN_TOUCH_TARGET
    field = next(c for c in _walk(tile) if isinstance(c, ft.TextField))
    assert field.keyboard_type == ft.KeyboardType.TEXT
    assert field.multiline is False
    assert field.max_lines == 1
