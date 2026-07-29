from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from inspect import Parameter
from inspect import signature
from typing import Any
from typing import cast

from .lifecycle import LifecycleState
from .lifecycle import run_finalizers
from .reactive import Accessor
from .reactive import create_signal
from .reactive import index_array
from .reactive import is_signal
from .reactive import map_array
from .reactive import to_accessor
from .reactive.arrays import _call_map_fn
from .runtime import MountedNode
from .runtime import Node
from .runtime import Owner
from .runtime import get_current_owner
from .runtime import normalize_child
from .runtime import use_owner
from .stores import MutableList

ErrorFallback = Callable[[Exception, Callable[[], None]], Any] | Callable[[], Any] | Any


class ShowNode(MountedNode):
    def __init__(
        self,
        when: Any,
        children: Callable[[], Any] | Any,
        *,
        fallback: Callable[[], Any] | Any | None = None,
    ) -> None:
        super().__init__()
        self.when = to_accessor(when)
        self.child_source = children
        self.fallback = fallback
        self.active: Node | None = None
        self.active_key: bool | None = None
        self.fragment_children = MutableList[Node](wrap=False)

    def mount(self, parent: Any | None) -> Any:
        with self._mounting():
            self.widget = parent
            with use_owner(self.owner):
                self.update()
            if self.state is LifecycleState.ACTIVE:
                self.owner.effect(self.update)
        return parent

    def update(self) -> None:
        if self.widget is None:
            return
        key = bool(self.when())
        if key == self.active_key:
            return
        if self.active is not None:
            self.active.unmount()
            self.active = None
        self.active_key = key
        source = self.child_source if key else self.fallback
        if source is None:
            self.fragment_children.replace([])
            return
        child = source() if callable(source) else source
        self.active = normalize_child(child)
        self.fragment_children.replace([self.active])

    def unmount(self) -> None:
        active = self.active
        self.active = None
        finalizers = [self.owner.dispose]
        if active is not None:
            finalizers.append(active.unmount)
        finalizers.append(lambda: self.fragment_children.replace([]))
        self._teardown(*finalizers)


class _ScopedNode(MountedNode):
    """Transparent node that owns one mapped row or fallback."""

    def __init__(self, rendered: Node, *, owner: Owner) -> None:
        super().__init__(owner=owner)
        self.rendered = rendered
        self.fragment_children = MutableList([rendered], wrap=False)
        self.disposed = False
        self.owner.cleanup(self._dispose)

    def mount(self, parent: Any | None) -> Any:
        if self.disposed:
            return None
        with self._mounting():
            self.widget = parent
            self.owner.run_mounts()
        return parent

    def unmount(self) -> None:
        self._teardown(self.owner.dispose, self._dispose)

    def _dispose(self) -> None:
        if self.disposed:
            return
        self.disposed = True
        self.widget = None
        run_finalizers(
            "one or more mapped row finalizers failed",
            self.rendered.unmount,
            lambda: self.fragment_children.replace([]),
        )


class ForNode(MountedNode):
    def __init__(
        self,
        each: Any,
        render: Callable[..., Any],
        *,
        fallback: Callable[[], Any] | Any | None = None,
    ) -> None:
        super().__init__()
        self.each = to_accessor(each)
        self.render = render
        self.fallback = fallback
        with use_owner(self.owner):
            self.mapped = map_array(
                self.each,
                self.map_item,
                fallback=self.map_fallback if fallback is not None else None,
            )
        self.active: list[_ScopedNode] = []
        self.fragment_children = MutableList[Node](wrap=False)

    def mount(self, parent: Any | None) -> Any:
        with self._mounting():
            self.widget = parent
            with use_owner(self.owner):
                self.update()
            if self.state is LifecycleState.ACTIVE:
                self.owner.effect(self.update)
        return parent

    def update(self) -> None:
        if self.widget is None:
            return
        self.active = self.mapped()
        self.fragment_children.replace(self.active)

    def map_item(self, item: Any, index: Accessor[int]) -> _ScopedNode:
        owner = get_current_owner()
        assert owner is not None
        rendered = normalize_child(_call_map_fn(self.render, item, index))
        return _ScopedNode(rendered, owner=owner)

    def map_fallback(self) -> _ScopedNode:
        owner = get_current_owner()
        assert owner is not None
        child = self.fallback() if callable(self.fallback) else self.fallback
        return _ScopedNode(normalize_child(child), owner=owner)

    def unmount(self) -> None:
        active = list(reversed(self.active))
        self.active.clear()
        self._teardown(
            self.owner.dispose,
            *(node.unmount for node in active),
            lambda: self.fragment_children.replace([]),
        )


@dataclass
class MatchCase:
    when: Any
    children: Callable[[], Any] | Any


class SwitchNode(MountedNode):
    def __init__(
        self,
        cases: tuple[MatchCase, ...],
        *,
        fallback: Callable[[], Any] | Any | None = None,
    ) -> None:
        super().__init__()
        self.cases = [(to_accessor(case.when), case.children) for case in cases]
        self.fallback = fallback
        self.active: Node | None = None
        self.active_key: Any = object()
        self.fragment_children = MutableList[Node](wrap=False)

    def mount(self, parent: Any | None) -> Any:
        with self._mounting():
            self.widget = parent
            with use_owner(self.owner):
                self.update()
            if self.state is LifecycleState.ACTIVE:
                self.owner.effect(self.update)
        return parent

    def update(self) -> None:
        if self.widget is None:
            return

        next_key: int | None = None
        source = self.fallback
        for index, (when, children) in enumerate(self.cases):
            if bool(when()):
                next_key = index
                source = children
                break

        if next_key == self.active_key:
            return

        if self.active is not None:
            self.active.unmount()
            self.active = None

        self.active_key = next_key
        if source is None:
            self.fragment_children.replace([])
            return

        child = source() if callable(source) else source
        self.active = normalize_child(child)
        self.fragment_children.replace([self.active])

    def unmount(self) -> None:
        active = self.active
        self.active = None
        finalizers = [self.owner.dispose]
        if active is not None:
            finalizers.append(active.unmount)
        finalizers.append(lambda: self.fragment_children.replace([]))
        self._teardown(*finalizers)


class IndexNode(MountedNode):
    def __init__(
        self,
        each: Any,
        render: Callable[..., Any],
        *,
        fallback: Callable[[], Any] | Any | None = None,
    ) -> None:
        super().__init__()
        self.each = to_accessor(each)
        self.render = render
        self.fallback = fallback
        with use_owner(self.owner):
            self.indexed = index_array(
                self.each,
                self.map_item,
                fallback=self.map_fallback if fallback is not None else None,
            )
        self.active: list[_ScopedNode] = []
        self.fragment_children = MutableList[Node](wrap=False)

    def mount(self, parent: Any | None) -> Any:
        with self._mounting():
            self.widget = parent
            with use_owner(self.owner):
                self.update()
            if self.state is LifecycleState.ACTIVE:
                self.owner.effect(self.update)
        return parent

    def update(self) -> None:
        if self.widget is None:
            return
        self.active = self.indexed()
        self.fragment_children.replace(self.active)

    def map_item(self, item: Accessor[Any], index: int) -> _ScopedNode:
        owner = get_current_owner()
        assert owner is not None
        rendered = normalize_child(_call_map_fn(self.render, item, index))
        return _ScopedNode(rendered, owner=owner)

    def map_fallback(self) -> _ScopedNode:
        owner = get_current_owner()
        assert owner is not None
        child = self.fallback() if callable(self.fallback) else self.fallback
        return _ScopedNode(normalize_child(child), owner=owner)

    def unmount(self) -> None:
        active = list(reversed(self.active))
        self.active.clear()
        self._teardown(
            self.owner.dispose,
            *(node.unmount for node in active),
            lambda: self.fragment_children.replace([]),
        )


class DynamicNode(MountedNode):
    def __init__(self, component: Any, **props: Any) -> None:
        super().__init__()
        self.component = component
        self.component_accessor = component if is_signal(component) else None
        self.props = props
        self.active: Node | None = None
        self.active_key: Any = object()
        self.fragment_children = MutableList[Node](wrap=False)

    def mount(self, parent: Any | None) -> Any:
        with self._mounting():
            self.widget = parent
            with use_owner(self.owner):
                self.update()
            if self.state is LifecycleState.ACTIVE:
                self.owner.effect(self.update)
        return parent

    def update(self) -> None:
        if self.widget is None:
            return

        component = self.component_accessor() if self.component_accessor else self.component
        if component is self.active_key:
            return

        if self.active is not None:
            self.active.unmount()
            self.active = None

        self.active_key = component
        child = component(**self.props) if callable(component) else component
        self.active = normalize_child(child)
        self.fragment_children.replace([self.active])

    def unmount(self) -> None:
        active = self.active
        self.active = None
        finalizers = [self.owner.dispose]
        if active is not None:
            finalizers.append(active.unmount)
        finalizers.append(lambda: self.fragment_children.replace([]))
        self._teardown(*finalizers)


def _call_error_fallback(
    fallback: Callable[..., Any],
    error: Exception,
    reset: Callable[[], None],
) -> Any:
    try:
        parameters = signature(fallback).parameters.values()
    except (TypeError, ValueError):
        return fallback(error, reset)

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
    if has_varargs or len(positional) >= 2:
        return fallback(error, reset)
    return fallback()


class ErrorBoundaryNode(MountedNode):
    def __init__(
        self,
        children: Callable[[], Any] | Any,
        *,
        fallback: ErrorFallback = None,
    ) -> None:
        owner = Owner(parent=get_current_owner(), error_handler=self.handle_error)
        super().__init__(owner=owner)
        self.child_source = children
        self.fallback = fallback
        self.error, self.set_error = create_signal(cast(Any, None))
        self.active: Node | None = None
        self.active_kind: str | None = None
        self.mounting_child = False
        self.fragment_children = MutableList[Node](wrap=False)

    def mount(self, parent: Any | None) -> Any:
        with self._mounting():
            self.widget = parent
            with use_owner(self.owner):
                self.update()
            if self.state is LifecycleState.ACTIVE:
                self.owner.effect(self.update)
        return parent

    def update(self) -> None:
        if self.widget is None:
            return

        error = self.error()
        if error is not None:
            self.show_fallback(error)
            return

        if self.active_kind == "child":
            return

        self.unmount_active()
        try:
            self.mounting_child = True
            self.active = self.mount_source(self.child_source, owner=self.owner)
        except Exception as exc:
            self.handle_error(exc)
            self.show_fallback(exc)
            return
        finally:
            self.mounting_child = False
        error = self.error()
        if error is not None:
            self.show_fallback(error)
            return
        self.active_kind = "child"
        self.fragment_children.replace([self.active])

    def mount_source(self, source: Callable[[], Any] | Any, *, owner: Owner) -> Node:
        if self.widget is None:
            raise RuntimeError("cannot mount ErrorBoundary child before boundary")

        node: Node | None = None
        try:
            with use_owner(owner):
                child = source() if callable(source) else source
                node = normalize_child(child)
            return node
        except Exception:
            if node is not None:
                node.unmount()
            raise

    def show_fallback(self, error: Exception) -> None:
        if self.active_kind == "fallback":
            return

        self.unmount_active()
        try:
            self.active = self.mount_fallback(error)
        except Exception as exc:
            self.handle_fallback_error(exc)
            return
        else:
            self.active_kind = "fallback"
            self.fragment_children.replace([self.active])

    def mount_fallback(self, error: Exception) -> Node:
        owner = self.owner.parent
        if owner is None:
            raise error

        if self.fallback is None:
            return self.mount_source(str(error), owner=owner)

        source = self.fallback
        if callable(source):
            fallback = source

            def render_fallback() -> Any:
                return _call_error_fallback(fallback, error, self.reset)

            source = render_fallback
        return self.mount_source(source, owner=owner)

    def handle_fallback_error(self, error: Exception) -> None:
        if self.owner.parent is None:
            raise error
        self.owner.parent.handle_error(error)

    def handle_error(self, error: Exception) -> None:
        self.set_error(error)
        if self.widget is not None and not self.mounting_child:
            self.show_fallback(error)

    def reset(self) -> None:
        self.active_kind = None
        self.set_error(None)

    def unmount_active(self) -> None:
        active = self.active
        self.active = None
        self.active_kind = None
        finalizers = []
        if active is not None:
            finalizers.append(active.unmount)
        finalizers.append(lambda: self.fragment_children.replace([]))
        run_finalizers(
            "one or more ErrorBoundary children failed to unmount",
            *finalizers,
        )

    def unmount(self) -> None:
        self._teardown(self.owner.dispose, self.unmount_active)


def Show(
    when: Any,
    children: Callable[[], Any] | Any,
    *,
    fallback: Callable[[], Any] | Any | None = None,
) -> ShowNode:
    return ShowNode(when, children, fallback=fallback)


def For(
    each: Any,
    render: Callable[..., Any],
    *,
    fallback: Callable[[], Any] | Any | None = None,
) -> ForNode:
    return ForNode(each, render, fallback=fallback)


def Match(when: Any, children: Callable[[], Any] | Any) -> MatchCase:
    return MatchCase(when, children)


def Switch(
    *cases: MatchCase,
    fallback: Callable[[], Any] | Any | None = None,
) -> SwitchNode:
    return SwitchNode(cases, fallback=fallback)


def Index(
    each: Any,
    render: Callable[..., Any],
    *,
    fallback: Callable[[], Any] | Any | None = None,
) -> IndexNode:
    return IndexNode(each, render, fallback=fallback)


def Dynamic(component: Any, **props: Any) -> DynamicNode:
    return DynamicNode(component, **props)


def ErrorBoundary(
    children: Callable[[], Any] | Any,
    *,
    fallback: ErrorFallback = None,
) -> ErrorBoundaryNode:
    return ErrorBoundaryNode(children, fallback=fallback)
