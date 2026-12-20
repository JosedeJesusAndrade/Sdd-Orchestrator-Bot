"""Flet/APK streaming render: delta accumulation, throttle and final authority.

Covers R-CLI-01/R-APK-01: ``FletProgressHandle`` implements ``DeltaHandle``,
accumulates ``turn.delta`` text with a throttled ``page.update()`` (default
20 fps, trailing edge), and reconciles ``turn.text`` as the authoritative final
without duplicating the bubble. Deterministic with a fake clock/scheduler.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import cast

import flet as ft

import core_config
from flet_app.flet_chat_view import (
    FletChatView,
    FletProgressHandle,
    StreamThrottle,
)
from services.chat_view import DeltaHandle


class FakePage:
    def __init__(self) -> None:
        self.update_calls = 0

    def update(self, *controls: ft.Control) -> None:
        self.update_calls += 1


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class _Timer:
    def __init__(self) -> None:
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True


class FakeScheduler:
    def __init__(self, clock: FakeClock) -> None:
        self._clock = clock
        self._jobs: list[tuple[float, Callable[[], None], _Timer]] = []

    def __call__(self, delay: float, callback: Callable[[], None]) -> _Timer:
        timer = _Timer()
        self._jobs.append((self._clock.now + delay, callback, timer))
        return timer

    def advance(self, seconds: float) -> None:
        self._clock.now += seconds
        ready = [
            job
            for job in self._jobs
            if not job[2].cancelled and job[0] <= self._clock.now
        ]
        self._jobs = [job for job in self._jobs if job not in ready]
        for _at, callback, _timer in ready:
            callback()


def _handle(
    *,
    max_fps: int | None = 20,
) -> tuple[FletProgressHandle, ft.Text, FakePage, FakeClock, FakeScheduler]:
    page = FakePage()
    clock = FakeClock()
    scheduler = FakeScheduler(clock)
    control = ft.Text(value="⏳")
    holder = ft.Container(content=control)
    handle = FletProgressHandle(
        cast(ft.Page, page),
        holder,
        max_fps=max_fps,
        clock=clock,
        schedule=scheduler,
        cancel=lambda timer: timer.cancel(),
    )
    return handle, control, page, clock, scheduler


async def test_progress_handle_implements_delta_handle() -> None:
    handle, _control, _page, _clock, _scheduler = _handle()

    assert isinstance(handle, DeltaHandle)


async def test_delta_accumulates_and_throttles_page_updates_with_trailing_edge() -> None:
    handle, control, page, clock, scheduler = _handle(max_fps=20)

    await handle.delta("Hola ")
    assert control.value == "Hola "
    assert page.update_calls == 1

    # More chunks inside the same 1/20 s window coalesce into one trailing refresh.
    await handle.delta("mun")
    await handle.delta("do")
    assert control.value == "Hola "
    assert page.update_calls == 1

    scheduler.advance(0.05)
    assert control.value == "Hola mundo"
    assert page.update_calls == 2

    # After a full interval has elapsed the next chunk renders immediately.
    clock.now = 0.11
    await handle.delta("!")
    assert control.value == "Hola mundo!"
    assert page.update_calls == 3


async def test_throttle_burst_never_exceeds_fps_budget() -> None:
    handle, control, page, _clock, scheduler = _handle(max_fps=20)

    for index in range(30):
        await handle.delta(str(index % 10))

    assert page.update_calls == 1
    scheduler.advance(0.05)
    assert page.update_calls == 2
    assert control.value == "".join(str(index % 10) for index in range(30))


async def test_show_final_pins_turn_text_and_cancels_pending_trailing() -> None:
    handle, control, page, _clock, scheduler = _handle(max_fps=20)
    await handle.delta("parcial ")
    await handle.delta("viejo")
    assert control.value == "parcial "
    assert page.update_calls == 1

    await handle.show_final("texto final exacto")
    assert handle.final_locked is True
    final = handle.holder.content
    assert isinstance(final, ft.Markdown)
    assert final.value == "texto final exacto"
    assert page.update_calls == 2

    # The cancelled trailing tick must not overwrite the final markdown.
    scheduler.advance(1.0)
    assert handle.holder.content is final
    assert page.update_calls == 2

    # Terminal/progress writes never clobber the pinned final.
    await handle.update("⏳ procesando")
    await handle.finish("✅ Completado.")
    await handle.error("❌ Error")
    assert handle.holder.content is final


async def test_progress_update_keeps_semantics_before_and_during_stream() -> None:
    handle, control, page, _clock, _scheduler = _handle()

    await handle.update("⏳ OpenCode procesando...")
    assert control.value == "⏳ OpenCode procesando..."
    assert page.update_calls == 1

    await handle.delta("texto")
    assert control.value == "texto"
    await handle.update("⏳ progreso tardío")
    assert control.value == "texto"


async def test_finish_before_final_lock_keeps_existing_behavior() -> None:
    handle, control, page, _clock, _scheduler = _handle()

    await handle.finish("✅ Completado.")
    assert control.value == "✅ Completado."
    assert page.update_calls == 1


async def test_stream_throttle_falls_back_to_default_on_invalid_fps() -> None:
    page = FakePage()
    throttle = StreamThrottle(
        cast(ft.Page, page),
        max_fps=999,
        clock=FakeClock(),
        schedule=FakeScheduler(FakeClock()),
    )

    assert throttle.max_fps == core_config.DEFAULT_FLET_STREAM_MAX_FPS == 20
    assert throttle.interval == 1.0 / 20


def test_flet_stream_max_fps_knob_normalization() -> None:
    assert core_config.normalize_flet_stream_max_fps(None) == 20
    assert core_config.normalize_flet_stream_max_fps("1") == 1
    assert core_config.normalize_flet_stream_max_fps("60") == 60
    assert core_config.normalize_flet_stream_max_fps("999") == 20
    assert core_config.normalize_flet_stream_max_fps("nope") == 20
    assert core_config.normalize_flet_stream_max_fps("-5") == 20


async def test_view_stream_keeps_one_bubble_and_final_is_authoritative() -> None:
    page = FakePage()
    column = ft.ListView(controls=[])
    view = FletChatView(cast(ft.Page, page), column, "chat-1", max_fps=20)

    handle = await view.start_progress()
    assert isinstance(handle, DeltaHandle)
    await handle.delta("Hola ")
    await handle.show_final("Hola mundo")
    await handle.finish("✅ Completado.")

    assert len(column.controls) == 1, "streaming must not duplicate the bubble"
    bubble = column.controls[0]
    assert isinstance(bubble, ft.Container)
    holder = bubble.content
    assert isinstance(holder, ft.Container)
    assert isinstance(holder.content, ft.Markdown)
    assert holder.content.value == "Hola mundo"


async def test_show_final_works_without_prior_delta() -> None:
    handle, control, page, _clock, _scheduler = _handle()

    await handle.show_final("solo final")

    final = handle.holder.content
    assert isinstance(final, ft.Markdown)
    assert final.value == "solo final"
    assert control.value == "⏳"
    assert page.update_calls == 1
    assert handle.final_locked is True
    # The event loop stays healthy after out-of-band writes.
    await asyncio.sleep(0)
