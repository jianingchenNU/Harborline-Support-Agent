"""State kept per OBJECT (a fake model, an env) without `id()` reuse.

`dict[id(obj)]` is wrong for fakes: when a model is garbage collected its id can be given to a
NEW object, which then inherits the dead one's script and requests (a flaky test, order- and
GC-dependent). `PerObject` keeps a strong reference to every key object it has seen, so an id is
never reused while its state exists: a fresh fake always starts empty. (Pydantic models are not
hashable and not always weak-referenceable, so a WeakKeyDictionary does not apply.)
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any


class PerObject[V]:
    def __init__(self) -> None:
        self._objects: dict[int, Any] = {}
        self._values: dict[int, V] = {}

    def get(self, obj: Any, default: V | None = None) -> V | None:
        return self._values.get(id(obj), default) if id(obj) in self._objects else default

    def set(self, obj: Any, value: V) -> None:
        self._objects[id(obj)] = obj  # the strong reference: the id stays this object's
        self._values[id(obj)] = value

    def setdefault(self, obj: Any, factory: Callable[[], V]) -> V:
        if id(obj) not in self._objects:
            self.set(obj, factory())
        return self._values[id(obj)]

    def values(self) -> Iterator[V]:
        return iter(list(self._values.values()))

    def clear(self) -> None:
        self._objects.clear()
        self._values.clear()


__all__ = ["PerObject"]
