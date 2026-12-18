from abc import abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..messaging.connection import MessageConnection
    from ..messaging.encoding import MessageEncoding

from ..components import Connection
from ..logging import Logger
from ..requests import Request
from .distributor import FrameDistributor


class FrameConnection(Connection, FrameDistributor):
    """
    A connector to a component that transmits and receives encoded messages.

    This interface defines the methods for bidirectional communication
    using encoded byte messages.
    """

    @abstractmethod
    def send(self, frame: bytes) -> Request:
        """
        Send a frame to the component via the underlying transport layer.

        Parameters:
            frame (bytes):
                The frame to send

        Returns:
            Request:
                The transmission request, which can be awaited to wait for transmission.

        Note:
            The returned request does not wait for frame delivery, only transmission.
        """

    async def apply(self, encoding: 'MessageEncoding', logger: Logger | None = None) -> 'MessageConnection':
        """
        Convert this connector to a message connection using the provided encoding.

        Parameters:
            encoding (MessageEncoding):
                The encoding to use for messages over the connector

        Returns:
            MessageConnection:
                The message-based connection
        """
        from ..messaging.decoded import DecodedConnection
        return await DecodedConnection.create(self, encoding, logger)
