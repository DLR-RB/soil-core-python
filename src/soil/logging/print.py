from typing import override

from ..data.path import Path
from ..requests import CompletedRequest, Request
from .formatting import formatMessage
from .level import LogLevel
from .logger import Logger


class PrintLogger(Logger):
    """
    A logger that prints log messages.
    """

    def __init__(self, path: Path = Path(), level: LogLevel | None = None) -> None:
        self._level: LogLevel = level if level is not None else LogLevel.WARNING
        self.path: Path = path

    @override
    def setLevel(self, level: LogLevel | None) -> Request:
        self._level = level if level is not None else LogLevel.WARNING
        return CompletedRequest()

    @override
    async def getLevel(self) -> LogLevel:
        return self._level

    @override
    def childLogger(self, component: str, level: LogLevel | None = None) -> Logger:
        # Without a level, the child uses the level of this logger
        return PrintLogger(self.path.appending(component), level if level is not None else self._level)

    @override
    def log(self, level: LogLevel, message: str, *args: object) -> Request:
        if level >= self._level:
            msg = formatMessage(message, args) if args else message
            print(f"[{str(level).upper()}][{self.path}] {msg}")
        return CompletedRequest()
