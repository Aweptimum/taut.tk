from __future__ import annotations

from typing import cast

from taut import component
from taut.control import ErrorBoundary
from taut.control import Show
from taut.layout import HStack
from taut.layout import VStack
from taut.reactive import create_signal
from taut.runtime import on_cleanup
from taut.runtime import on_mount
from taut.tk import Button
from taut.tk import Label


@component
def risky_panel(props):
    attempt = props.attempt()
    record = props.record()
    record(f"{attempt}. risky_panel construction started")
    on_cleanup(lambda: record(f"{attempt}. risky_panel owner disposed"))

    if props.phase() == "render":
        record(f"{attempt}. render raises before a ComponentNode is returned")
        raise RuntimeError("the panel crashed while rendering")

    def status_text() -> str:
        if props.phase() == "reactive":
            raise RuntimeError("the panel crashed during a reactive update")
        return "The risky panel is healthy."

    on_mount(lambda: record(f"{attempt}. ComponentNode mounted"))
    return VStack(
        Label(text="Risky panel"),
        Label(text=status_text),
        padx=8,
        pady=8,
        relief="groove",
        bd=1,
    )


@component
def error_boundary_demo(props):
    phase, set_phase = create_signal("ok")
    visible, set_visible = create_signal(True)
    events, set_events = create_signal(cast(tuple[str, ...], ()))
    attempt = 0

    def record(message: str) -> None:
        print(message)
        set_events(lambda current: (*current, message))

    def create_risky_panel():
        nonlocal attempt
        attempt += 1
        return risky_panel(
            phase=phase,
            attempt=attempt,
            record=record,
        )

    def recover(reset) -> None:
        set_phase("ok")
        set_visible(True)
        reset()

    def crash_on_render() -> None:
        set_visible(False)
        set_phase("render")
        set_visible(True)

    return VStack(
        Label(text="Construction rollback and ErrorBoundary demo"),
        Label(
            text=(
                'Click "Crash construction". The failed component returns no node; '
                "ErrorBoundary inserts its fallback node instead."
            ),
            wraplength=560,
            justify="left",
        ),
        HStack(
            Button(text="Healthy", on_click=lambda: set_phase("ok")),
            Button(text="Crash update", on_click=lambda: set_phase("reactive")),
            Button(text="Crash construction", on_click=crash_on_render),
        ),
        ErrorBoundary(
            lambda: Show(visible, create_risky_panel),
            fallback=lambda error, reset: VStack(
                Label(text=lambda: f"Caught: {error}"),
                Button(text="Reset boundary", on_click=lambda: recover(reset)),
                padx=8,
                pady=8,
                relief="ridge",
                bd=1,
            ),
        ),
        Label(text="Lifecycle trace:"),
        Label(
            text=lambda: "\n".join(events()),
            justify="left",
            anchor="w",
            wraplength=560,
        ),
        padx=12,
        pady=12,
    )
