"""The connections, kept in keys/models.json (see schemas.py): a JSON array in an owner-only file,
written whole each time through a temp file, so a reader never sees half of it.

There is no lock: every function reads, changes and writes with no `await` between, on the event
loop, so two never interleave. (A sign-in that renews its tokens over the network will read again
before it writes, as the GitHub one does.)
"""

import uuid

from pydantic import ValidationError

from protean import config
from protean.core.errors import ALREADY_EXISTS, CORRUPT_FILE, NOT_FOUND, AppError
from protean.core.storage import read_json_list, write_json_atomic
from protean.providers.schemas import NAMES, Connection


def new_id() -> str:
    return uuid.uuid4().hex


def connections() -> list[Connection]:
    """Every connection, in the order they were made."""
    out = []
    for n, raw in enumerate(read_json_list(config.MODELS_FILE) or [], start=1):
        try:
            out.append(Connection.model_validate(raw))
        except ValidationError as exc:
            first = exc.errors()[
                0
            ]  # where and why, never what was there: it may be a key
            where = ".".join(str(p) for p in first["loc"])
            raise AppError(
                500,
                CORRUPT_FILE,
                f"models.json is not valid (entry {n}, {where}: {first['msg']}); fix or delete it.",
            ) from None
    return out


def _unset_others(items: list[Connection], keep_id: str) -> list[Connection]:
    """At most one connection is ever `default`: making one the default quietly clears it on every
    other, so the API never has to reject a second one."""
    return [
        c.model_copy(
            update={"default": False, "default_model": None, "default_effort": None}
        )
        if c.id != keep_id and c.default
        else c
        for c in items
    ]


def _save(items: list[Connection]) -> None:
    write_json_atomic(
        config.MODELS_FILE,
        [c.model_dump(by_alias=True, exclude_none=True) for c in items],
    )


def _index(items: list[Connection], connection_id: str) -> int:
    for i, c in enumerate(items):
        if c.id == connection_id:
            return i
    raise AppError(404, NOT_FOUND, "There is no key with that id.")


def _clash(others: list[Connection], provider: str, label: str) -> None:
    """A label is unique within its provider (whatever the case)."""
    for c in others:
        if c.provider == provider and c.label.casefold() == label.casefold():
            raise AppError(
                409,
                ALREADY_EXISTS,
                f"There is already a key named “{label}” for {NAMES[provider]}.",
            )


def _free(others: list[Connection], connection: Connection) -> None:
    _clash(others, connection.provider, connection.label)


def check_label(provider: str, label: str, *, except_id: str | None = None) -> None:
    """Raises the 409 that adding a connection with this label would, before anything is started
    that would end in it."""
    _clash([c for c in connections() if c.id != except_id], provider, label)


def get(connection_id: str) -> Connection:
    items = connections()
    return items[_index(items, connection_id)]


def add(connection: Connection) -> Connection:
    items = connections()
    _free(items, connection)
    items = _unset_others(items, connection.id) if connection.default else items
    _save([*items, connection])
    return connection


def replace(connection: Connection) -> Connection:
    """Put `connection` in the place of the one with its id."""
    items = connections()
    at = _index(items, connection.id)
    _free([c for c in items if c.id != connection.id], connection)
    items = _unset_others(items, connection.id) if connection.default else items
    items[at] = connection
    _save(items)
    return connection


def remove(connection_id: str) -> Connection:
    items = connections()
    gone = items.pop(_index(items, connection_id))
    _save(items)
    return gone


def default_connection() -> Connection | None:
    """The connection flagged `default`, if one is set."""
    return next((c for c in connections() if c.default), None)
