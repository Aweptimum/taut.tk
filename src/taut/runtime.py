from __future__ import annotations

from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from dataclasses import field
from inspect import signature
from threading import Lock
from typing import Any
from typing import Generator
from typing import Protocol
from typing import TypeGuard
from typing import cast

from reaktiv import Effect

from .lifecycle import LifecycleState
from .lifecycle import rollback_on_error
from .lifecycle import run_finalizers
from .scheduler import CancelHandle
from .scheduler import EventScheduler
from .stores import MutableList

ThreadDispatcher = Callable[[Callable[[], Any]], CancelHandle]


class Node(Protocol):
    widget: Any | None

    def mount(self, parent: Any | None) -> Any: ...

    def unmount(self) -> None: ...


class FragmentNodeProtocol(Node, Protocol):
    fragment_children: MutableList[Node]


PrimitiveChildFactory = Callable[[Any], Node]
_primitive_child_factory: PrimitiveChildFactory | None = None


def set_primitive_child_factory(factory: PrimitiveChildFactory) -> None:
    global _primitive_child_factory
    _primitive_child_factory = factory


@dataclass
class Mount:
    node: Node
    widget: Any

    def dispose(self) -> None:
        self.node.unmount()


@dataclass
class Owner:
    parent: Owner | None = None
    context: Mapping[Any, Any] = field(default_factory=dict)
    scheduler: EventScheduler | None = None
    error_handler: Callable[[Exception], None] | None = None
    cleanups: list[Callable[[], None]] = field(default_factory=list)
    effects: list[Effect] = field(default_factory=list)
    mounts: list[Callable[[], Any]] = field(default_factory=list)
    mounted: bool = False
    state: LifecycleState = field(default=LifecycleState.ACTIVE, init=False)
    _mount_scope: bool = field(default=True, repr=False, compare=False, kw_only=True)

    def effect(self, fn: Callable[..., Any], *, accepts_cleanup: bool | None = None) -> Effect:
        self._require_active("create an effect")
        if accepts_cleanup is None:
            accepts_cleanup = len(signature(fn).parameters) >= 1

        def run(on_cleanup: Callable[[Callable[[], None]], None]) -> None:
            # The effect itself belongs to this owner, while lifecycle work
            # created by one execution belongs to a disposable child. Reaktiv
            # invokes this cleanup before rerunning the effect.
            execution_owner = Owner(parent=self, _mount_scope=False)

            def dispose_execution() -> None:
                try:
                    execution_owner.dispose()
                except Exception as exc:
                    execution_owner.handle_error(exc)

            on_cleanup(dispose_execution)

            try:
                with use_owner(execution_owner):
                    if accepts_cleanup:
                        result = fn(execution_owner.cleanup)
                    else:
                        result = fn()
                if callable(result):
                    execution_owner.cleanup(cast(Callable[[], None], result))
            except Exception as exc:
                execution_owner.handle_error(exc)

        effect = Effect(run)
        if self.state is LifecycleState.ACTIVE:
            self.effects.append(effect)
        else:
            effect.dispose()
        return effect

    def handle_error(self, error: Exception) -> None:
        error_owner: Owner | None = self
        handler_owner: Owner | None = self
        while handler_owner is not None:
            if handler_owner.error_handler is None:
                handler_owner = handler_owner.parent
                continue

            try:
                # The first handler runs where the error occurred. If a handler
                # itself fails, forwarding below rebinds the new error above
                # that failed boundary.
                assert error_owner is not None
                with use_owner(error_owner):
                    handler_owner.error_handler(error)
                return
            except Exception as next_error:
                error = next_error
                error_owner = handler_owner.parent
                handler_owner = handler_owner.parent
        raise error

    def cleanup(self, fn: Callable[[], None]) -> None:
        self._require_active("register cleanup")
        self.cleanups.append(fn)

    def on_mount(self, fn: Callable[[], Any]) -> None:
        self._require_active("register an on_mount callback")
        if not self._mount_scope:
            mount_owner = self.parent
            while mount_owner is not None and not mount_owner._mount_scope:
                mount_owner = mount_owner.parent
            if mount_owner is None:
                raise RuntimeError("on_mount requires a mount owner")
            mount_owner._require_active("register an on_mount callback")

            def run() -> None:
                self._run_mount(fn)

            if mount_owner.mounted:
                run()
            else:
                mount_owner.mounts.append(run)

                def cancel() -> None:
                    if run in mount_owner.mounts:
                        mount_owner.mounts.remove(run)

                self.cleanup(cancel)
            return

        if self.mounted:
            self._run_mount(fn)
            return
        self.mounts.append(fn)

    def run_mounts(self) -> None:
        self._require_active("run mount callbacks")
        self.mounted = True
        mounts = self.mounts
        self.mounts = []
        run_finalizers(
            "one or more mount callbacks failed",
            *(lambda fn=fn: self._run_mount(fn) for fn in mounts),
        )

    def _run_mount(self, fn: Callable[[], Any]) -> None:
        try:
            with use_owner(self):
                cleanup = fn()
        except Exception as exc:
            self.handle_error(exc)
            return
        if callable(cleanup):
            self.cleanup(cast(Callable[[], None], cleanup))

    def dispose(self) -> None:
        if self.state is not LifecycleState.ACTIVE:
            return

        self.state = LifecycleState.DISPOSING
        effects = list(reversed(self.effects))
        self.effects.clear()
        cleanups = list(reversed(self.cleanups))
        self.cleanups.clear()
        self.mounts.clear()
        self.mounted = False
        try:
            run_finalizers(
                "one or more owner finalizers failed",
                *(effect.dispose for effect in effects),
                *cleanups,
            )
        finally:
            self.state = LifecycleState.DISPOSED

    def _require_active(self, action: str) -> None:
        if self.state is not LifecycleState.ACTIVE:
            raise RuntimeError(f"cannot {action} while owner is {self.state.value}")


_current_owner: ContextVar[Owner | None] = ContextVar("solid_tk_current_owner", default=None)


@contextmanager
def use_owner(owner: Owner):
    token = _current_owner.set(owner)
    try:
        yield
    finally:
        _current_owner.reset(token)


def get_current_owner() -> Owner | None:
    """Return the current reactive owner, if code is running inside one."""

    return _current_owner.get()


def current_owner() -> Owner:
    """Return the current owner or raise when lifecycle APIs are used out of scope."""

    owner = get_current_owner()
    if owner is None:
        raise RuntimeError("lifecycle helpers must be called inside a taut.tk owner")
    return owner


def current_scheduler() -> EventScheduler:
    """Return the nearest mounted event scheduler for the current owner tree."""

    owner = current_owner()
    while owner is not None:
        if owner.scheduler is not None:
            return owner.scheduler
        owner = owner.parent
    raise RuntimeError("event loop helpers require a mounted taut.tk root")


def create_effect(fn: Callable[..., Any]) -> Effect:
    """Create an owned reactive effect disposed with the current owner."""

    return current_owner().effect(fn)


def on_cleanup(fn: Callable[[], None]) -> None:
    """Register cleanup to run when the current owner is disposed."""

    current_owner().cleanup(fn)


def on_mount(fn: Callable[[], Any]) -> None:
    """Run a callback after the current owner is mounted.

    If the callback returns another callable, that returned callable is
    registered as owner cleanup.
    """

    current_owner().on_mount(fn)


def after(ms: int, fn: Callable[[], Any]) -> CancelHandle:
    """Schedule ``fn`` once on the current owner's event scheduler.

    The scheduled callback is cancelled automatically when the owner is
    disposed. When it runs, it restores the owner context so lifecycle helpers
    and context lookups still refer to the component that scheduled it.
    """

    owner = current_owner()

    def run() -> Any:
        with use_owner(owner):
            return fn()

    handle = current_scheduler().after(ms, run)
    owner.cleanup(handle.cancel)
    return handle


def defer(fn: Callable[[], Any]) -> CancelHandle:
    """Schedule ``fn`` for the next event-loop turn."""

    return after(0, fn)


def interval(ms: int, fn: Callable[[], Any]) -> CancelHandle:
    """Run ``fn`` repeatedly on the current owner's event scheduler.

    The next tick is scheduled only after ``fn`` returns, so ticks do not pile up
    concurrently. Returning ``False`` stops the interval. The interval is also
    cancelled automatically when the owner is disposed.
    """

    owner = current_owner()
    scheduler = current_scheduler()
    cancelled = False
    active: CancelHandle | None = None

    class IntervalHandle:
        def cancel(self) -> None:
            nonlocal cancelled
            cancelled = True
            if active is not None:
                active.cancel()

    def tick() -> None:
        nonlocal active
        if cancelled:
            return
        with use_owner(owner):
            result = fn()
        if result is False or cancelled:
            return
        active = scheduler.after(ms, tick)

    handle = IntervalHandle()
    active = scheduler.after(ms, tick)
    owner.cleanup(handle.cancel)
    return handle


class NoopCancelHandle:
    def cancel(self) -> None:
        pass


def to_ui() -> ThreadDispatcher:
    """Capture an owner-bound dispatcher for UI work.

    ``dispatch = to_ui(); dispatch(lambda: set_message("done"))``

    Use this inside a component or lifecycle callback, then pass the returned
    dispatcher to worker code that needs to report back to the UI.

    The dispatcher routes the supplied callback back through the owner
    scheduler, restores owner context when it runs, and no-ops after the owner
    has been disposed. The current Tk backend uses Tk's scheduler; a future
    backend can replace that without changing this API.
    """

    owner = current_owner()
    scheduler = current_scheduler()
    cancelled = False
    handles: list[CancelHandle] = []
    lock = Lock()

    def cleanup() -> None:
        nonlocal cancelled
        with lock:
            cancelled = True
            pending = list(handles)
            handles.clear()
        run_finalizers(
            "one or more UI callbacks failed to cancel",
            *(handle.cancel for handle in pending),
        )

    def dispatch(callback: Callable[[], Any]) -> CancelHandle:
        with lock:
            if cancelled:
                return NoopCancelHandle()

        handle: CancelHandle | None = None

        def run() -> Any:
            try:
                with lock:
                    if cancelled:
                        return None
                with use_owner(owner):
                    return callback()
            finally:
                if handle is not None:
                    with lock:
                        if handle in handles:
                            handles.remove(handle)

        handle = scheduler.to_ui(run)
        with lock:
            if cancelled:
                handle.cancel()
                return NoopCancelHandle()
            handles.append(handle)
            return handle

    owner.cleanup(cleanup)
    return dispatch


class MountedNode:
    widget: Any | None = None

    def __init__(self, children: Iterable[Any] = (), *, owner: Owner | None = None) -> None:
        self.owner = owner if owner is not None else Owner(parent=get_current_owner())
        self.state = LifecycleState.ACTIVE
        self.children = MutableList(
            [normalize_child(child) for child in children],
            wrap=False,
        )

    def mount_children(self) -> None:
        if self.widget is None:
            return
        for child in self.children:
            child.mount(self.widget)

    def append_child(self, child: Any) -> Node:
        node = normalize_child(child)
        self.children.append(node)
        return node

    def unmount_children(self) -> None:
        children = list(reversed(self.children))
        run_finalizers(
            "one or more child nodes failed to unmount",
            *(child.unmount for child in children),
            lambda: self.children.replace([]),
        )

    def unmount(self) -> None:
        widget = self.widget
        finalizers: list[Callable[[], object]] = [
            self.owner.dispose,
            self.unmount_children,
        ]
        if widget is not None:
            finalizers.append(widget.destroy)
        self._teardown(*finalizers)

    def _teardown(self, *finalizers: Callable[[], object]) -> None:
        if self.state is not LifecycleState.ACTIVE:
            return
        self.state = LifecycleState.DISPOSING
        try:
            run_finalizers(
                f"one or more {type(self).__name__} finalizers failed",
                *finalizers,
            )
        finally:
            self.widget = None
            self.state = LifecycleState.DISPOSED

    @contextmanager
    def _mounting(self) -> Generator[None]:
        if self.state is not LifecycleState.ACTIVE:
            raise RuntimeError(f"cannot mount {type(self).__name__} while it is {self.state.value}")
        with rollback_on_error(
            self.unmount,
            message=f"{type(self).__name__} mounting and rollback both failed",
        ):
            yield


class FragmentNode(MountedNode):
    @property
    def fragment_children(self) -> MutableList[Node]:
        return self.children

    def mount(self, parent: Any | None) -> Any:
        self.widget = parent
        self.owner.run_mounts()
        return parent

    def unmount(self) -> None:
        self._teardown(self.owner.dispose, self.unmount_children)


def normalize_child(child: Any) -> Node:
    if hasattr(child, "mount") and hasattr(child, "unmount"):
        return child
    if isinstance(child, Iterable) and not isinstance(child, (str, bytes, bytearray, Mapping)):
        return FragmentNode(child)

    # This is here so that VStack("Hello World!") renders
    if _primitive_child_factory is None:
        raise TypeError(
            "primitive children require a text child factory; taut.tk "
            "before using primitive children"
        )
    return _primitive_child_factory(child)


def Fragment(*children: Any) -> FragmentNode:
    return FragmentNode(children)


def is_fragment_node(node: Any) -> TypeGuard[FragmentNodeProtocol]:
    return hasattr(node, "fragment_children")


def flatten_child_nodes(children: Iterable[Node]) -> list[Node]:
    nodes: list[Node] = []
    for child in children:
        if is_fragment_node(child):
            nodes.extend(flatten_child_nodes(child.fragment_children))
        else:
            nodes.append(child)
    return nodes


def mount_child_tree(parent: Any, child: Node) -> Any:
    """Mount a possibly-transparent node and its visible child widgets."""

    if child.widget is None:
        child.mount(parent)
    mount_fragment_children(parent, [child])
    for visible in flatten_child_nodes([child]):
        if visible.widget is None:
            visible.mount(parent)
    return child.widget


def mount_fragment_children(parent: Any, children: Iterable[Node]) -> None:
    for child in children:
        if not is_fragment_node(child):
            continue
        if child.widget is None:
            child.mount(parent)
        mount_fragment_children(parent, child.fragment_children)


def create_root(app: Callable[[], Node] | Node, *, title: str | None = None) -> Mount:
    from .tk import Tk

    root_node = Tk(title=title) if title is not None else Tk()
    with rollback_on_error(
        root_node.unmount,
        message="root construction and rollback both failed",
    ):
        root = root_node.mount(None)

        with use_owner(root_node.owner):
            child = app() if callable(app) and not hasattr(app, "mount") else app
        node = normalize_child(child)
        expand_root_child(node)
        if node.widget is None:
            mount_child_tree(root, node)
        root_node.children.append(node)
    return Mount(node=root_node, widget=root)


def expand_root_child(node: Node) -> None:
    target: Any = node
    while hasattr(target, "rendered"):
        target = target.rendered
    layout = getattr(target, "layout", None)
    if layout == {"pack": {}}:
        target.layout = {"pack": {"fill": "both", "expand": True}}
