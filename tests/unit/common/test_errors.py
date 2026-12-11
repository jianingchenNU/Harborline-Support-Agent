import pytest

from common import errors
from common.errors import (
    Conflict,
    HarborlineError,
    NotFound,
    PolicyRejected,
    Unauthorized,
    Unavailable,
    ValidationError,
)

ALL = [NotFound, Conflict, PolicyRejected, Unauthorized, Unavailable, ValidationError]


@pytest.mark.parametrize("cls", ALL)
def test_type_is_class_name(cls: type[HarborlineError]) -> None:
    assert cls.type == cls.__name__
    assert issubclass(cls, HarborlineError)
    assert issubclass(cls, Exception)


@pytest.mark.parametrize("cls", ALL)
def test_default_retryable(cls: type[HarborlineError]) -> None:
    assert cls.default_retryable is (cls is Unavailable)


def test_to_dict_shape() -> None:
    e = NotFound("order 1 missing", details={"order_id": "1"})
    assert e.to_dict() == {
        "error": {
            "type": "NotFound",
            "message": "order 1 missing",
            "retryable": False,
            "details": {"order_id": "1"},
        }
    }


def test_details_default_empty() -> None:
    assert Conflict("x").to_dict()["error"]["details"] == {}


def test_retryable_override() -> None:
    assert Unavailable("down", retryable=False).to_dict()["error"]["retryable"] is False
    assert Conflict("c", retryable=True).to_dict()["error"]["retryable"] is True
    assert Unavailable("down").to_dict()["error"]["retryable"] is True


def test_str_is_message() -> None:
    assert str(PolicyRejected("nope")) == "nope"


def test_raise_and_catch_base() -> None:
    with pytest.raises(HarborlineError):
        raise Unauthorized("no")


def test_details_not_shared() -> None:
    a, b = NotFound("a"), NotFound("b")
    a.to_dict()["error"]["details"]["k"] = 1
    assert b.to_dict()["error"]["details"] == {}


def test_module_exports() -> None:
    for cls in ALL:
        assert getattr(errors, cls.__name__) is cls
