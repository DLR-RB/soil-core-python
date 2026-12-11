import logging

from .sync import SyncByteLengthFraming


class LoggingFraming(SyncByteLengthFraming):
    """
    Framing that writes the transmitted bytes (as hex) to the log, for debugging streams.

    The bytes are written to stdout by default, or to the given standard
    library logger at DEBUG level.
    """

    def __init__(self, logger: logging.Logger | None = None) -> None:
        super().__init__()
        self._logger = logger

    def _emit(self, message: str) -> None:
        if self._logger is not None:
            self._logger.debug(message)
        else:
            print(message)

    async def encodeForStream(self, message: bytes) -> bytes:
        framed = await super().encodeForStream(message)
        self._emit(f"Sending bytes: {framed.hex()}")
        return framed

    async def processStreamBytes(self, data: bytes) -> list[bytes]:
        payloads = await super().processStreamBytes(data)
        for payload in payloads:
            self._emit(f"Received payload: {payload.hex()}")
        return payloads
