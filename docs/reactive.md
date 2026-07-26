# Reactive Primitives

`taut.tk` uses small Python wrappers around `reaktiv` signals. The public API
keeps reads and writes separate:

```python
count, set_count = create_signal(0)

count()
set_count(1)
set_count(lambda value: value + 1)
```

## API

Import signal helpers from `taut.reactive`:

```python
from taut.reactive import Accessor
from taut.reactive import Mutator
from taut.reactive import create_memo
from taut.reactive import create_selector
from taut.reactive import create_signal
from taut.reactive import is_accessor
from taut.reactive import is_mutator
from taut.reactive import is_signal
from taut.reactive import index_array
from taut.reactive import map_array
from taut.reactive import on
from taut.reactive import read
from taut.reactive import to_accessor
from taut.reactive import untrack
```

Import owned effects and lifecycle helpers from `taut.runtime`:

```python
from taut.runtime import create_effect
from taut.runtime import on_cleanup
from taut.runtime import on_mount
```

## Accessors And Mutators

An `Accessor[T]` is a callable read handle:

```python
label = Label(text=lambda: f"Count: {count()}")
```

A `Mutator[T]` writes a value or updates from the current value:

```python
set_count(3)
set_count(lambda current: current + 1)
```

Writable widgets receive accessors and mutators separately:

```python
text, set_text = create_signal("")
Entry(value=text, on_input=set_text)
```

## `create_signal`

Create a reactive value:

```python
name, set_name = create_signal("Ada")
```

Pass the accessor directly to widgets when the widget should track the value:

```python
Label(text=name)
```

Use a lambda for derived widget values:

```python
Label(text=lambda: f"Hello {name()}")
```

## `create_memo`

Create a cached derived value:

```python
first, set_first = create_signal("Ada")
last, set_last = create_signal("Lovelace")

full_name = create_memo(lambda: f"{first()} {last()}")
```

Memos are accessors:

```python
Label(text=full_name)
```

## `map_array`

`map_array(source, map_fn, fallback=None)` reactively maps a source list and
returns an accessor containing the mapped values:

```python
rows = map_array(
    todos,
    lambda todo, index: {
        "todo": todo,
        "position": index,
    },
    fallback=lambda: {"empty": True},
)

current_rows = rows()
```

Mapped values are cached by item identity. Objects are matched by reference;
built-in primitive values are matched by value. Retained values move rather
than being recreated, and their index accessors update to the new positions.
Duplicate occurrences are supported.

Each mapped value has its own cleanup scope, which is disposed when that item
leaves the source. The mapping callback itself is untracked, so reactive reads
inside it do not become dependencies of the list mapping. Empty, `None`, and
`False` sources produce the optional fallback value.

`For` uses `map_array` internally and adapts its mapped values into transparent
mountable nodes.

## `index_array`

`index_array(source, map_fn, fallback=None)` reactively maps a source list by
position:

```python
rows = index_array(
    todos,
    lambda todo, index: {
        "todo": todo,
        "position": index,
    },
    fallback=lambda: {"empty": True},
)
```

Mapped values remain fixed at their original indices. The callback receives a
reactive item accessor and a plain numeric index, so replacing or reordering
source items updates those accessors without recreating the mapped values.

Each index and the optional fallback have independent cleanup scopes. Mapping
callbacks are untracked, and empty, `None`, and `False` sources produce the
fallback value. `Index` uses `index_array` internally.

## `create_effect`

Create an owned effect with `create_effect(fn)`. The effect runs immediately,
tracks reactive reads, and reruns when those reads change.

```python
create_effect(lambda: print("count", count()))
```

The effect itself is owned by the current component/root scope and is disposed
when that owner is unmounted. Each execution also has a child owner. Before the
effect reruns, that execution owner is disposed, which runs its cleanup and
disposes effects or mapped arrays created during that execution:

```python
def track_count():
    current = count()
    on_cleanup(lambda: print("finished", current))

create_effect(track_count)
```

An effect callback may alternatively accept a cleanup registrar or return a
cleanup callable. All three forms belong to the current execution.

See [Effect Ownership and Lifecycle](effect-lifecycle.md) for a diagram and a
step-by-step example of mounting, rerunning, scheduling, and disposal.

## Lifecycle Helpers

Use `on_mount(fn)` for work that should run after the owner mounts:

```python
on_mount(lambda: print("mounted"))
```

Use `on_cleanup(fn)` to register teardown:

```python
on_cleanup(lambda: print("disposed"))
```

Lifecycle helpers must be called inside a taut.tk owner, such as during
component rendering or an owned effect. Cleanup registered during an effect
belongs to that execution, so it runs before the next execution as well as when
the containing component is disposed.

## `create_selector`

Create a predicate for checking whether a key matches a source value:

```python
selected_id, set_selected_id = create_signal(1)
is_selected = create_selector(selected_id)

Label(
    text="Ada",
    bg=lambda: "#dbeafe" if is_selected(1) else "#ffffff",
)
```

Custom equality is supported:

```python
selected_user, set_selected_user = create_signal({"id": 1})
is_selected = create_selector(
    selected_user,
    equals=lambda key, user: key == user["id"],
)
```

This currently provides the ergonomic API, not Solid's per-key subscription
optimization.

## `on`

Use `on(source, fn)` when an effect should track one explicit source but ignore
other reactive reads inside the callback:

```python
create_effect(
    on(
        selected_id,
        lambda selected: print("selected", selected, "while count is", count()),
    )
)
```

Changing `selected_id` reruns the effect. Changing `count` alone does not.

Use `defer=True` to skip the initial callback:

```python
create_effect(on(selected_id, lambda selected: load(selected), defer=True))
```

## `untrack`

Use `untrack(fn)` for one-off reads that should not subscribe the current
effect:

```python
create_effect(
    lambda: print(
        "tracked",
        selected_id(),
        "untracked",
        untrack(count),
    )
)
```

Changing `selected_id` reruns the effect. Changing `count` alone does not.

## `to_accessor` And `read`

`to_accessor(value)` normalizes values into accessors:

```python
to_accessor("Ada")
to_accessor(lambda: name())
to_accessor(name)
```

`read(value)` unwraps an accessor, signal, callable, or plain value:

```python
read(name)
read(lambda: f"Hello {name()}")
read("plain")
```

These helpers are mostly used by the framework, but they are useful when writing
small abstractions.

## Type Guards

`is_signal`, `is_accessor`, and `is_mutator` are small type guards for utility
code that accepts mixed reactive/plain values.

```python
if is_accessor(value):
    value()
```
