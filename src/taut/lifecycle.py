from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from enum import Enum
from typing import Generator


class LifecycleState(Enum):
    ACTIVE = "active"
    DISPOSING = "disposing"
    DISPOSED = "disposed"


def run_finalizers(
    message: str,
    *finalizers: Callable[[], object],
) -> None:
    """Run every finalizer and raise all failures after teardown completes."""

    errors: list[BaseException] = []
    for finalize in finalizers:
        try:
            finalize()
        except BaseException as error:
            errors.append(error)
    _raise_collected(message, errors)


@contextmanager
def rollback_on_error(
    rollback: Callable[[], object],
    *,
    message: str,
) -> Generator[None]:
    """Run ``rollback`` if guarded construction fails.

    The original construction error is preserved. If rollback also fails, both
    failures are raised together.
    """

    try:
        yield
    except BaseException as construction_error:
        try:
            rollback()
        except BaseException as rollback_error:
            raise BaseExceptionGroup(
                message,
                [construction_error, rollback_error],
            ) from None
        raise


def _raise_collected(
    message: str,
    errors: list[BaseException],
) -> None:
    if not errors:
        return
    if len(errors) == 1:
        raise errors[0]
    raise BaseExceptionGroup(message, errors)


__all__ = ["LifecycleState", "rollback_on_error", "run_finalizers"]
