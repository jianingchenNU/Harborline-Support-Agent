"""No garbage collection inside a timed call. A test process that has run thousands of tests has a
large heap; one full collection of it takes longer than some limits, and is no cost of the code."""

from __future__ import annotations

import gc
from collections.abc import Iterator
from contextlib import contextmanager


@contextmanager
def no_collection() -> Iterator[None]:
    gc.collect()
    gc.disable()
    try:
        yield
    finally:
        gc.enable()
