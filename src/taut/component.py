from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from inspect import signature
from typing import Any
from typing import Generic
from typing import TypeVar
from typing import cast

from .lifecycle import rollback_on_error
from .props import Props
from .runtime import MountedNode
from .runtime import Node
from .runtime import Owner
from .runtime import get_current_owner
from .runtime import is_fragment_node
from .runtime import normalize_child
from .runtime import use_owner

TProps = TypeVar("TProps")


class ComponentNode(MountedNode):
    def __init__(self, component: Any, rendered: Node, *, owner: Owner) -> None:
        super().__init__(owner=owner)
        self.component = component
        self.rendered = rendered
        if is_fragment_node(rendered):
            self.fragment_children = rendered.fragment_children

    def mount(self, parent: Any | None) -> Any:
        with self._mounting():
            self.widget = self.rendered.mount(parent)
            self.owner.run_mounts()
        return self.widget

    def unmount(self) -> None:
        self._teardown(self.owner.dispose, self.rendered.unmount)


def component(fn: Callable[[TProps], Any]) -> Callable[..., ComponentNode]:
    """Wrap a function component in a mountable node factory."""

    @wraps(fn)
    def factory(*children: Any, **props: Any) -> ComponentNode:
        owner = Owner(parent=get_current_owner())
        with rollback_on_error(
            owner.dispose,
            message="component construction and rollback both failed",
        ):
            component_props_values = props_with_children(props, children)
            component_props = Props(component_props_values)
            with use_owner(owner):
                rendered = normalize_child(fn(cast(TProps, component_props)))
            return ComponentNode(fn, rendered, owner=owner)

    return factory


class Component(Generic[TProps]):
    """Base class whose constructor returns a renderable node.

    Subclasses implement ``render`` and read props with ``self.props.name()``.
    Existing reaktiv signals are preserved, while plain values and callbacks are
    wrapped in accessors so component props always have accessor semantics.
    """

    props: TProps

    def __new__(cls, *children: Any, **props: Any) -> ComponentNode:  # type: ignore[override]
        owner = Owner(parent=get_current_owner())
        with rollback_on_error(
            owner.dispose,
            message="component construction and rollback both failed",
        ):
            instance = super().__new__(cls)
            instance.props = cast(TProps, Props(props_with_children(props, children)))
            with use_owner(owner):
                if _accepts_no_args(instance.__init__):
                    instance.__init__()
                elif _accepts_props_object(instance.__init__):
                    instance.__init__(instance.props)
                else:
                    raise TypeError(
                        f"{cls.__name__}.__init__ must accept no arguments or a props object"
                    )
                rendered = normalize_child(instance.render())
            return ComponentNode(instance, rendered, owner=owner)

    def __init__(self, props: TProps | None = None) -> None:
        self.setup()

    def setup(self) -> None:
        pass

    def render(self) -> Node:
        raise NotImplementedError


def _accepts_no_args(init: Callable[..., Any]) -> bool:
    return len(signature(init).parameters) == 0


def _accepts_props_object(init: Callable[..., Any]) -> bool:
    parameters = signature(init).parameters
    return len(parameters) == 1 and "props" in parameters


def props_with_children(props: dict[str, Any], children: tuple[Any, ...]) -> dict[str, Any]:
    if not children:
        return props
    merged = dict(props)
    if "children" in merged:
        merged["children"] = (merged["children"], *children)
    elif len(children) == 1:
        merged["children"] = children[0]
    else:
        merged["children"] = children
    return merged
