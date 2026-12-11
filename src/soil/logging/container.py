from typing import Protocol

from .logger import Logger


class LogContainer(Protocol):
    """
    A type that contains a logger
    """

    def setLogger(self, logger: Logger | None) -> None:
        ...

    def getLogger(self) -> Logger | None:
        ...

