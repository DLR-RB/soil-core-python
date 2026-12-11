
from .container import LogContainer
from .logger import Logger
from .optional import OptionalLogger


class LoggerProvider(LogContainer):
    """
    A type that provides a logger
    """

    def __init__(self, logger: Logger | None) -> None:
        self._log: OptionalLogger = OptionalLogger(logger)

    def setLogger(self, logger: Logger | None) -> None:
        return self._log.setLogger(logger)

    def getLogger(self) -> Logger | None:
        return self._log.getLogger()

    @property
    def log(self) -> Logger:
        """
        Get the internal logger.
        If no logger is set, then the returned logger logs nothing.
        """
        return self._log
