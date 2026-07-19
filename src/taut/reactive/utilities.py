from __future__ import annotations

from collections.abc import Callable
from typing import cast

from reaktiv import untracked

from .signals import create_memo


def create_selector[T, U](
    source: Callable[[], T],
    equals: Callable[[U, T], bool] | None = None,
) -> Callable[[U], bool]:
    """Create a predicate that checks whether a key matches a source value."""

    compare = equals if equals is not None else lambda key, value: key == value
    current = create_memo(source)

    def selected(key: U) -> bool:
        return compare(key, current())

    return selected


def untrack[T](fn: Callable[[], T]) -> T:
    """Read reactive values inside ``fn`` without subscribing the current effect."""

    return cast(T, untracked(fn))


def on[T, U](
    source: Callable[[], T],
    fn: Callable[[T], U],
    *,
    defer: bool = False,
) -> Callable[[], U | None]:
    """Run ``fn`` when ``source`` changes, without tracking reads inside ``fn``."""

    initialized = False

    def effect() -> U | None:
        nonlocal initialized
        value = source()
        if defer and not initialized:
            initialized = True
            return None
        initialized = True
        return untrack(lambda: fn(value))

    return effect


__all__ = ["create_selector", "on", "untrack"]
