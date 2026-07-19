from __future__ import annotations

from collections.abc import Callable
from typing import Any
from typing import Generic
from typing import TypeGuard
from typing import TypeVar
from typing import cast
from typing import overload

from reaktiv import Computed
from reaktiv import Signal

T = TypeVar("T")


class Accessor(Generic[T]):
    """Represents retrieving a signal's current value"""

    __slots__ = ("_source",)

    def __init__(self, source: Callable[[], T]) -> None:
        self._source = source

    def __call__(self) -> T:
        return self._source()


type Mutation[T] = T | Callable[[T], T]


class Mutator(Generic[T]):
    """Represents setting / updating a signal value"""

    __slots__ = ("_signal",)

    def __init__(self, signal: Signal[T]) -> None:
        self._signal = signal

    @overload
    def __call__(self, value: T, /) -> None: ...

    @overload
    def __call__(self, update_fn: Callable[[T], T], /) -> None: ...

    def __call__(self, update: Mutation[T], /) -> None:
        if callable(update):
            self._signal.update(cast(Callable[[T], T], update))
            return
        self._signal.set(update)


def create_signal[T](initial: T) -> tuple[Accessor[T], Mutator[T]]:
    signal = Signal(initial)
    return Accessor(signal), Mutator(signal)


def create_memo[T](fn: Callable[[], T]) -> Accessor[T]:
    # Import lazily because runtime depends on stores, which depends on this
    # package. Memo evaluation happens after package initialization is complete.
    from ..runtime import get_current_owner
    from ..runtime import use_owner

    owner = get_current_owner()
    if owner is None:
        computed = Computed(fn)
    else:

        def run() -> T:
            with use_owner(owner):
                return fn()

        computed = Computed(run)
    return Accessor(computed)


def is_signal(value: object) -> TypeGuard[Accessor[Any]]:
    return isinstance(value, Accessor) or isinstance(value, Signal)


def is_accessor(value: object) -> TypeGuard[Accessor[Any]]:
    return isinstance(value, Accessor)


def is_mutator(value: object) -> TypeGuard[Mutator[Any]]:
    return isinstance(value, Mutator)


def to_accessor(value: Any) -> Accessor[Any]:
    if isinstance(value, Accessor):
        return value
    if isinstance(value, Signal):
        return Accessor(value)
    if callable(value):
        return create_memo(value)
    signal = Signal(value)
    return Accessor(signal)


def read(value: Any) -> Any:
    if isinstance(value, Accessor):
        return value()
    if isinstance(value, Signal):
        return value()
    return value() if callable(value) else value


__all__ = [
    "Accessor",
    "Mutation",
    "Mutator",
    "create_memo",
    "create_signal",
    "is_accessor",
    "is_mutator",
    "is_signal",
    "read",
    "to_accessor",
]
