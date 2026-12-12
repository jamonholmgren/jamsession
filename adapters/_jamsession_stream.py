"""Plain-text output shared by structured provider streams."""

import sys


class StreamEmitter:
    def __init__(self, mirror=None):
        self._mirror = mirror
        self.emitted = False
        self._boundary = False
        self._trailing_newlines = 0

    def emit(self, text):
        if not text:
            return
        if self._boundary:
            leading = len(text) - len(text.lstrip("\n"))
            text = "\n" * max(0, 2 - self._trailing_newlines - leading) + text
            self._boundary = False
        sys.stdout.write(text)
        sys.stdout.flush()
        if self._mirror is not None:
            self._mirror.write(text)
            self._mirror.flush()
        trailing = len(text) - len(text.rstrip("\n"))
        if trailing == len(text):
            trailing += self._trailing_newlines
        self._trailing_newlines = min(2, trailing)
        self.emitted = True

    def boundary(self):
        self._boundary = self.emitted

    def finish(self):
        self._boundary = False
        if self.emitted and not self._trailing_newlines:
            self.emit("\n")
