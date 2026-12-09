"""D-Bus library shim: prefer `dbus-next`, fall back to its compatible fork `dbus-fast`.

The daemon is written against the `dbus-next` API (as specified); `dbus-fast`
implements the same interface, so either package works.  Ubuntu 26.04 ships
neither by default, which is why the install script resolves an interpreter that
has one of them.
"""
from __future__ import annotations

try:  # preferred (spec)
    from dbus_next.aio import MessageBus  # type: ignore
    from dbus_next.constants import (  # type: ignore
        BusType,
        MessageType,
        NameFlag,
        RequestNameReply,
    )
    from dbus_next.errors import DBusError  # type: ignore
    from dbus_next.service import (  # type: ignore
        PropertyAccess,
        ServiceInterface,
        dbus_property,
        method,
        signal,
    )
    from dbus_next import Message, Variant  # type: ignore

    BACKEND = "dbus-next"
except ImportError:  # compatible fork
    from dbus_fast.aio import MessageBus  # type: ignore
    from dbus_fast.constants import (  # type: ignore
        BusType,
        MessageType,
        NameFlag,
        RequestNameReply,
    )
    from dbus_fast.errors import DBusError  # type: ignore
    from dbus_fast.service import (  # type: ignore
        PropertyAccess,
        ServiceInterface,
        dbus_property,
        method,
        signal,
    )
    from dbus_fast import Message, Variant  # type: ignore

    BACKEND = "dbus-fast"

__all__ = [
    "BACKEND",
    "BusType",
    "DBusError",
    "Message",
    "MessageBus",
    "MessageType",
    "NameFlag",
    "PropertyAccess",
    "RequestNameReply",
    "ServiceInterface",
    "Variant",
    "dbus_property",
    "method",
    "signal",
]
