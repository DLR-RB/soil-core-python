from abc import abstractmethod
from collections.abc import Callable
from typing import override

from ..components import Connection
from ..messaging import MessageConnection
from ..requests import AsyncRequest, Request


class ConnectionAdapter(Connection):
    """
    The `Connection` implementation of all components which are attached to a message connection.

    The status and callbacks are those of the message connection.
    Closing first finishes the pending work of the component, then closes the
    message connection, and finally releases the resources of the component.
    """

    @property
    @abstractmethod
    def connection(self) -> MessageConnection:
        """ The connection to the remote """

    @override
    async def isOpen(self) -> bool:
        return await self.connection.isOpen()

    @override
    def close(self) -> Request:
        """ Close the connection to the remote, and stop processing messages. """
        return AsyncRequest(self._close())

    @override
    def onClose(self, perform: Callable[[], None] | None) -> Request:
        return self.connection.onClose(perform)

    async def _close(self) -> None:
        await self._finishPendingWork()
        await self.connection.close()
        await self._release()

    async def _finishPendingWork(self) -> None:
        """ Wait for work which may still need the connection """

    async def _release(self) -> None:
        """ Release the resources of the component after the connection was closed """
