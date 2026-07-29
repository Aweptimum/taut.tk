from __future__ import annotations

from collections import defaultdict
from collections import deque
from collections.abc import Callable
from collections.abc import Iterable
from dataclasses import dataclass
from inspect import Parameter
from inspect import signature
from math import isnan
from typing import Any
from typing import Generic
from typing import Literal
from typing import TypeVar

from reaktiv import Signal

from ..lifecycle import rollback_on_error
from ..lifecycle import run_finalizers
from .signals import Accessor
from .signals import Mutator
from .signals import create_memo
from .signals import create_signal
from .utilities import untrack

T = TypeVar("T")
U = TypeVar("U")


class _ObjectIdentity:
    """Hashable identity token for non-primitive mapped items."""

    __slots__ = ("value",)

    def __init__(self, value: Any) -> None:
        self.value = value

    def __hash__(self) -> int:
        return id(self.value)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _ObjectIdentity) and self.value is other.value


def _map_item_key(item: Any) -> Any:
    """Return a Python equivalent of JavaScript Map item identity."""

    item_type = type(item)
    if item is None:
        return ("none",)
    if item_type is bool:
        return ("bool", item)
    if item_type is int:
        return ("number", item)
    if item_type is float:
        return ("number-nan",) if isnan(item) else ("number", item)
    if item_type is str:
        return ("str", item)
    if item_type is bytes:
        return ("bytes", item)
    return _ObjectIdentity(item)


def _same_index_item(left: Any, right: Any) -> bool:
    """Return the Python equivalent of JavaScript strict item equality."""

    left_type = type(left)
    right_type = type(right)
    if left is None or right is None:
        return left is right
    if left_type is bool or right_type is bool:
        return left_type is right_type and left == right
    if left_type in (int, float) and right_type in (int, float):
        return bool(left == right)
    if left_type is right_type and left_type in (str, bytes):
        return bool(left == right)
    return left is right


def _call_map_fn(map_fn: Callable[..., U], item: Any, index: Any) -> U:
    """Pass mapping metadata while allowing Python one-argument callbacks."""

    try:
        parameters = signature(map_fn).parameters.values()
    except (TypeError, ValueError):
        return map_fn(item, index)

    positional = [
        parameter
        for parameter in parameters
        if parameter.kind
        in (
            Parameter.POSITIONAL_ONLY,
            Parameter.POSITIONAL_OR_KEYWORD,
        )
    ]
    has_varargs = any(parameter.kind == Parameter.VAR_POSITIONAL for parameter in parameters)
    return map_fn(item, index) if has_varargs or len(positional) >= 2 else map_fn(item)


@dataclass
class _MapEntry(Generic[T, U]):
    item: T
    key: Any
    value: U
    owner: Any
    index: Accessor[int]
    set_index: Mutator[int]


class _MappedArray(Generic[T, U]):
    def __init__(
        self,
        source: Callable[[], Iterable[T] | Literal[False] | None],
        map_fn: Callable[..., U],
        fallback: Callable[[], U] | None,
    ) -> None:
        from ..runtime import get_current_owner

        self.source = source
        self.map_fn = map_fn
        self.fallback = fallback
        self.owner = get_current_owner()
        self.entries: list[_MapEntry[T, U]] = []
        self.fallback_entry: _MapEntry[Any, U] | None = None
        self.disposed = False
        if self.owner is not None:
            self.owner.cleanup(self.dispose)

    def __call__(self) -> list[U]:
        if self.disposed:
            return []
        source = self.source()
        items = [] if source is None or source is False else list(source)
        return untrack(lambda: self.reconcile(items))

    def reconcile(self, items: list[T]) -> list[U]:
        if not items:
            return self.show_fallback()

        self.dispose_fallback()
        available: defaultdict[Any, deque[_MapEntry[T, U]]] = defaultdict(deque)
        for entry in self.entries:
            available[entry.key].append(entry)

        next_entries: list[_MapEntry[T, U]] = []
        created: list[_MapEntry[T, U]] = []
        with rollback_on_error(
            lambda: run_finalizers(
                "one or more new map_array entries failed to roll back",
                *(entry.owner.dispose for entry in reversed(created)),
            ),
            message="map_array reconciliation and rollback both failed",
        ):
            for position, item in enumerate(items):
                key = _map_item_key(item)
                matches = available[key]
                if matches:
                    entry = matches.popleft()
                    entry.set_index(position)
                else:
                    entry = self.create_entry(item, key, position)
                    created.append(entry)
                next_entries.append(entry)

        stale = [entry for stale_entries in available.values() for entry in stale_entries]
        self.entries = next_entries
        run_finalizers(
            "one or more stale map_array entries failed to dispose",
            *(entry.owner.dispose for entry in stale),
        )
        return [entry.value for entry in self.entries]

    def create_entry(self, item: T, key: Any, position: int) -> _MapEntry[T, U]:
        from ..runtime import Owner
        from ..runtime import use_owner

        owner = Owner(parent=self.owner)
        index, set_index = create_signal(position)
        with rollback_on_error(
            owner.dispose,
            message="map_array entry construction and rollback both failed",
        ):
            with use_owner(owner):
                value = _call_map_fn(self.map_fn, item, index)
        return _MapEntry(item, key, value, owner, index, set_index)

    def show_fallback(self) -> list[U]:
        entries = list(reversed(self.entries))
        self.entries.clear()
        run_finalizers(
            "one or more map_array entries failed to dispose",
            *(entry.owner.dispose for entry in entries),
        )

        if self.fallback is None:
            return []
        if self.fallback_entry is None:
            from ..runtime import Owner
            from ..runtime import use_owner

            owner = Owner(parent=self.owner)
            with rollback_on_error(
                owner.dispose,
                message="map_array fallback construction and rollback both failed",
            ):
                with use_owner(owner):
                    value = self.fallback()
            index, set_index = create_signal(0)
            self.fallback_entry = _MapEntry(None, ("fallback",), value, owner, index, set_index)
        return [self.fallback_entry.value]

    def dispose_fallback(self) -> None:
        fallback_entry = self.fallback_entry
        if fallback_entry is None:
            return
        self.fallback_entry = None
        fallback_entry.owner.dispose()

    def dispose(self) -> None:
        if self.disposed:
            return
        self.disposed = True
        entries = list(reversed(self.entries))
        self.entries.clear()
        fallback_entry = self.fallback_entry
        self.fallback_entry = None
        finalizers = [entry.owner.dispose for entry in entries]
        if fallback_entry is not None:
            finalizers.append(fallback_entry.owner.dispose)
        run_finalizers(
            "one or more map_array entries failed to dispose",
            *finalizers,
        )


def map_array[T, U](
    source: Callable[[], Iterable[T] | Literal[False] | None],
    map_fn: Callable[..., U],
    *,
    fallback: Callable[[], U] | None = None,
) -> Accessor[list[U]]:
    """Reactively map a list while retaining results by item identity.

    Objects are matched by reference identity and built-in primitives by value.
    The mapping callback receives the item and a reactive index accessor. Its
    reads are untracked, and each mapped value owns an independently disposable
    lifecycle scope. Empty, ``None``, and ``False`` sources use ``fallback``.
    """

    mapped = _MappedArray(source, map_fn, fallback)
    return create_memo(mapped)


@dataclass
class _IndexEntry(Generic[T, U]):
    item: T
    value: U
    owner: Any
    accessor: Accessor[T]
    set_item: Callable[[T], None]


@dataclass
class _OwnedValue(Generic[U]):
    value: U
    owner: Any


class _IndexedArray(Generic[T, U]):
    def __init__(
        self,
        source: Callable[[], Iterable[T] | Literal[False] | None],
        map_fn: Callable[..., U],
        fallback: Callable[[], U] | None,
    ) -> None:
        from ..runtime import get_current_owner

        self.source = source
        self.map_fn = map_fn
        self.fallback = fallback
        self.owner = get_current_owner()
        self.entries: list[_IndexEntry[T, U]] = []
        self.fallback_entry: _OwnedValue[U] | None = None
        self.disposed = False
        if self.owner is not None:
            self.owner.cleanup(self.dispose)

    def __call__(self) -> list[U]:
        if self.disposed:
            return []
        source = self.source()
        items = [] if source is None or source is False else list(source)
        return untrack(lambda: self.reconcile(items))

    def reconcile(self, items: list[T]) -> list[U]:
        if not items:
            return self.show_fallback()

        self.dispose_fallback()
        retained = min(len(items), len(self.entries))
        for index in range(retained):
            entry = self.entries[index]
            item = items[index]
            if not _same_index_item(entry.item, item):
                entry.item = item
                entry.set_item(item)

        previous_length = len(self.entries)

        def rollback_created() -> None:
            created = list(reversed(self.entries[previous_length:]))
            del self.entries[previous_length:]
            run_finalizers(
                "one or more new index_array entries failed to roll back",
                *(entry.owner.dispose for entry in created),
            )

        with rollback_on_error(
            rollback_created,
            message="index_array reconciliation and rollback both failed",
        ):
            for index in range(previous_length, len(items)):
                self.entries.append(self.create_entry(items[index], index))

        removed = list(reversed(self.entries[len(items) :]))
        del self.entries[len(items) :]
        run_finalizers(
            "one or more stale index_array entries failed to dispose",
            *(entry.owner.dispose for entry in removed),
        )
        return [entry.value for entry in self.entries]

    def create_entry(self, item: T, index: int) -> _IndexEntry[T, U]:
        from ..runtime import Owner
        from ..runtime import use_owner

        owner = Owner(parent=self.owner)
        signal = Signal(item, equal=_same_index_item)
        accessor = Accessor(signal)
        with rollback_on_error(
            owner.dispose,
            message="index_array entry construction and rollback both failed",
        ):
            with use_owner(owner):
                value = _call_map_fn(self.map_fn, accessor, index)
        return _IndexEntry(item, value, owner, accessor, signal.set)

    def show_fallback(self) -> list[U]:
        entries = list(reversed(self.entries))
        self.entries.clear()
        run_finalizers(
            "one or more index_array entries failed to dispose",
            *(entry.owner.dispose for entry in entries),
        )

        if self.fallback is None:
            return []
        if self.fallback_entry is None:
            from ..runtime import Owner
            from ..runtime import use_owner

            owner = Owner(parent=self.owner)
            with rollback_on_error(
                owner.dispose,
                message="index_array fallback construction and rollback both failed",
            ):
                with use_owner(owner):
                    value = self.fallback()
            self.fallback_entry = _OwnedValue(value, owner)
        return [self.fallback_entry.value]

    def dispose_fallback(self) -> None:
        fallback_entry = self.fallback_entry
        if fallback_entry is None:
            return
        self.fallback_entry = None
        fallback_entry.owner.dispose()

    def dispose(self) -> None:
        if self.disposed:
            return
        self.disposed = True
        entries = list(reversed(self.entries))
        self.entries.clear()
        fallback_entry = self.fallback_entry
        self.fallback_entry = None
        finalizers = [entry.owner.dispose for entry in entries]
        if fallback_entry is not None:
            finalizers.append(fallback_entry.owner.dispose)
        run_finalizers(
            "one or more index_array entries failed to dispose",
            *finalizers,
        )


def index_array[T, U](
    source: Callable[[], Iterable[T] | Literal[False] | None],
    map_fn: Callable[..., U],
    *,
    fallback: Callable[[], U] | None = None,
) -> Accessor[list[U]]:
    """Reactively map a list while retaining results by index.

    The mapping callback receives a reactive item accessor and its fixed numeric
    index. Its reads are untracked, and each mapped value owns an independently
    disposable lifecycle scope. Empty, ``None``, and ``False`` sources use
    ``fallback``.
    """

    indexed = _IndexedArray(source, map_fn, fallback)
    return create_memo(indexed)


__all__ = ["index_array", "map_array"]
