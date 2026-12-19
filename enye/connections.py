# Copyright (C) 2026, Enye contributors
# This program is free software: you can redistribute it and/or modify it
# under the terms of the GNU General Public License version 3, as published
# by the Free Software Foundation.
"""Signal handlers that are disconnected when their owner closes."""


class Connections:
    """Signal handlers connected on objects other than their owner, to be
    disconnected together when the owner goes away.

    A handler connected from Python on another object keeps its callback
    (and whatever the callback refers to: usually the owner) alive for as
    long as that object exists. When that object is itself kept by C
    references, as most widgets are by their parents, Python's garbage
    collector cannot see the cycle, and a closed window (with its text
    view, buffer and layout) stayed in memory for the rest of the session.
    """

    def __init__(self):
        self._handlers = []

    def connect(self, obj, signal, callback, *args):
        handler_id = obj.connect(signal, callback, *args)
        self._handlers.append((obj, handler_id))
        return handler_id

    def connect_after(self, obj, signal, callback, *args):
        handler_id = obj.connect_after(signal, callback, *args)
        self._handlers.append((obj, handler_id))
        return handler_id

    def disconnect_all(self):
        handlers, self._handlers = self._handlers, []
        for obj, handler_id in handlers:
            if obj.handler_is_connected(handler_id):
                obj.disconnect(handler_id)
