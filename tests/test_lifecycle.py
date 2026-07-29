from __future__ import annotations

import pytest
from fakes import FakeTk

from taut import Fragment
from taut import component
from taut import reactive
from taut import runtime
from taut import tk


def raise_error(message):
    raise RuntimeError(message)


def leaf_messages(error):
    if isinstance(error, BaseExceptionGroup):
        return [
            message
            for nested in error.exceptions
            for message in leaf_messages(nested)
        ]
    return [str(error)]


def test_owner_dispose_runs_every_finalizer_and_is_idempotent():
    owner = runtime.Owner()
    events = []

    def fail(message):
        events.append(message)
        raise_error(message)

    owner.cleanup(lambda: events.append("oldest"))
    owner.cleanup(lambda: fail("first failure"))
    owner.cleanup(lambda: events.append("newest"))
    owner.cleanup(lambda: fail("second failure"))

    with pytest.raises(BaseExceptionGroup) as caught:
        owner.dispose()

    assert events == [
        "second failure",
        "newest",
        "first failure",
        "oldest",
    ]
    assert [str(error) for error in caught.value.exceptions] == [
        "second failure",
        "first failure",
    ]
    assert owner.state.value == "disposed"
    assert owner.cleanups == []

    owner.dispose()

    assert events == [
        "second failure",
        "newest",
        "first failure",
        "oldest",
    ]


def test_owner_dispose_is_safe_when_cleanup_disposes_owner_again():
    owner = runtime.Owner()
    events = []

    owner.cleanup(owner.dispose)
    owner.cleanup(lambda: events.append("cleanup"))

    owner.dispose()

    assert events == ["cleanup"]
    assert owner.state.value == "disposed"


def test_disposed_owner_rejects_new_owned_work():
    owner = runtime.Owner()
    owner.dispose()

    with pytest.raises(RuntimeError, match="owner is disposed"):
        owner.cleanup(lambda: None)

    with pytest.raises(RuntimeError, match="owner is disposed"):
        owner.effect(lambda: None)


def test_effect_is_not_retained_if_initial_run_disposes_its_owner():
    owner = runtime.Owner()
    events = []

    def dispose_owner():
        runtime.on_cleanup(lambda: events.append("effect cleanup"))
        owner.dispose()

    with runtime.use_owner(owner):
        runtime.create_effect(dispose_owner)

    assert owner.effects == []
    assert owner.state.value == "disposed"
    assert events == ["effect cleanup"]


def test_component_construction_rolls_back_its_owner():
    source, set_source = reactive.create_signal(0)
    events = []

    @component
    def Broken(props):
        runtime.create_effect(
            lambda: events.append(f"effect:{source()}")
        )
        runtime.on_cleanup(lambda: events.append("cleanup"))
        raise ValueError("render failed")

    with pytest.raises(ValueError, match="render failed"):
        Broken()

    set_source(1)

    assert events == ["effect:0", "cleanup"]


def test_component_construction_preserves_render_and_rollback_errors():
    @component
    def Broken(props):
        runtime.on_cleanup(lambda: raise_error("cleanup failed"))
        raise ValueError("render failed")

    with pytest.raises(BaseExceptionGroup) as caught:
        Broken()

    assert [str(error) for error in caught.value.exceptions] == [
        "render failed",
        "cleanup failed",
    ]


def test_failing_root_factory_disposes_owner_and_destroys_tk(monkeypatch):
    roots = []
    events = []

    class TrackingTk(FakeTk):
        def __init__(self, **props):
            super().__init__(**props)
            roots.append(self)

    monkeypatch.setattr(tk.tk, "Tk", TrackingTk)

    def Broken():
        runtime.on_cleanup(lambda: events.append("cleanup"))
        raise ValueError("factory failed")

    with pytest.raises(ValueError, match="factory failed"):
        runtime.create_root(Broken, title="Demo")

    assert events == ["cleanup"]
    assert len(roots) == 1
    assert roots[0].destroyed is True
    assert roots[0].quit_called is True


def test_failing_child_mount_rolls_back_child_and_root(monkeypatch):
    roots = []

    class TrackingTk(FakeTk):
        def __init__(self, **props):
            super().__init__(**props)
            roots.append(self)

    monkeypatch.setattr(tk.tk, "Tk", TrackingTk)

    @component
    def BrokenMount(props):
        runtime.on_mount(lambda: raise_error("mount failed"))
        return tk.Label(text="App")

    with pytest.raises(RuntimeError, match="mount failed"):
        runtime.create_root(BrokenMount, title="Demo")

    assert len(roots) == 1
    assert len(roots[0].children) == 1
    assert roots[0].children[0].destroyed is True
    assert roots[0].destroyed is True


def test_cleanup_failure_does_not_prevent_widget_destruction():
    @component
    def App(props):
        runtime.on_cleanup(lambda: raise_error("cleanup failed"))
        return tk.Label(text="App")

    mount = runtime.create_root(App, title="Demo")
    label = mount.widget.children[0]

    with pytest.raises(RuntimeError, match="cleanup failed"):
        mount.dispose()

    assert label.destroyed is True
    assert mount.widget.destroyed is True
    assert label.destroy_count == 1
    assert mount.widget.destroy_count == 1

    mount.dispose()

    assert label.destroy_count == 1
    assert mount.widget.destroy_count == 1


def test_mount_callbacks_continue_after_one_fails():
    owner = runtime.Owner()
    events = []

    owner.on_mount(lambda: events.append("first"))
    owner.on_mount(lambda: raise_error("mount failed"))
    owner.on_mount(lambda: events.append("last"))

    with pytest.raises(RuntimeError, match="mount failed"):
        owner.run_mounts()

    assert events == ["first", "last"]
    assert owner.mounts == []

    owner.dispose()


def test_all_child_nodes_unmount_when_multiple_cleanups_fail():
    events = []

    @component
    def FailingChild(props):
        name = props.name()

        def cleanup():
            events.append(name)
            raise_error(f"{name} cleanup failed")

        runtime.on_cleanup(cleanup)
        return tk.Label(text=name)

    mount = runtime.create_root(
        lambda: Fragment(
            FailingChild(name="first"),
            FailingChild(name="second"),
        ),
        title="Demo",
    )
    labels = list(mount.widget.children)

    with pytest.raises(BaseExceptionGroup) as caught:
        mount.dispose()

    assert events == ["second", "first"]
    assert leaf_messages(caught.value) == [
        "second cleanup failed",
        "first cleanup failed",
    ]
    assert all(label.destroyed for label in labels)
    assert mount.widget.destroyed is True


def test_mapped_array_disposes_every_entry_when_cleanups_fail():
    owner = runtime.Owner()
    events = []

    def mapper(item):
        def cleanup():
            events.append(item)
            raise_error(f"{item} cleanup failed")

        runtime.on_cleanup(cleanup)
        return item

    with runtime.use_owner(owner):
        mapped = reactive.map_array(lambda: ["first", "second"], mapper)

    assert mapped() == ["first", "second"]

    with pytest.raises(BaseExceptionGroup) as caught:
        owner.dispose()

    assert events == ["second", "first"]
    assert leaf_messages(caught.value) == [
        "second cleanup failed",
        "first cleanup failed",
    ]


def test_effect_cleanup_failure_is_routed_after_all_cleanup_runs():
    source, set_source = reactive.create_signal(0)
    errors = []
    events = []
    owner = runtime.Owner(error_handler=errors.append)

    def track():
        value = source()
        runtime.on_cleanup(lambda: events.append(f"cleanup:{value}"))
        runtime.on_cleanup(
            lambda: raise_error(f"cleanup {value} failed")
        )

    with runtime.use_owner(owner):
        runtime.create_effect(track)

    set_source(1)

    assert events == ["cleanup:0"]
    assert [str(error) for error in errors] == ["cleanup 0 failed"]

    owner.dispose()

    assert events == ["cleanup:0", "cleanup:1"]
    assert [str(error) for error in errors] == [
        "cleanup 0 failed",
        "cleanup 1 failed",
    ]
