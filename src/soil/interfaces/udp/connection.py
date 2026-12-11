from asyncio import DatagramTransport
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from typing import override

from ...framing import FrameConnection, FrameReceiver
from ...requests import CompletedRequest, Request
from ...utils import Actor, queuedAsync, synchronized


class UdpConnection(Actor, FrameConnection):
    """
    A connection to a remote via UDP.

    UDP does not really have connections, but this class represents a data
    exchange with a remote endpoint.
    There is no support for multiple parallel connections to a single remote
    address.
    """

    def __init__(
        self,
        transport: DatagramTransport,
        remote: tuple[str, int],
        maxPendingFrames: int = 1000,
        onRelease: Callable[['UdpConnection'], None] | None = None,
    ) -> None:
        """
        Create a UDP connection.

        This function is called by UdpSocket instances.

        :param transport: The shared datagram transport.
        :param remote: The address of the remote.
        :param maxPendingFrames: The maximum number of frames buffered while no
                                 receiver is set. The oldest frames are dropped first.
        :param onRelease: Called once when the connection closes, so that the
                          creating socket can forget about it.
        """
        super().__init__()

        self._pending_frames: deque[bytes] = deque(maxlen=maxPendingFrames)
        self._onRelease = onRelease

        #: The shared datagram transport, provided by a UdpSocket instance
        self._transport = transport

        #: The address of the remote
        self._remote = remote

        #: The receiver of frames coming in over this connection
        self._receiver: FrameReceiver | None = None

        #: The callback to execute when the connection is closed
        self._closeCallback: Callable[[], None] | None = None

        """
        Indicate if the connection was closed (manually,
        or by the UDP socket class that created the connection).

        We don't just check for socket.isClosed(), because other connections
        can remain open even if one connection has been closed manually.
        """
        self._open = True

    # MARK: UDP data flow

    @property
    def isClosed(self) -> bool:
        """ Indicate if the connection was closed """
        return not self._open

    async def deliver(self, frame: bytes) -> None:
        """
        Internal function called by the UdpSocket instance that created the
        connection, when a new frame is received for the connection.

        :param frame: The received frame.
        """
        if self._receiver is None:
            self._pending_frames.append(frame)
            return

        await self._receiver.acceptFrame(frame)

    # MARK: FrameConnection

    @override
    @synchronized
    async def send(self, message: bytes) -> None:
        """
        Send a frame over UDP.

        :param message: The message to send.
        """
        if not self._open:
            return
        try:
            self._transport.sendto(message, self._remote)
        except Exception:
            if self._transport.is_closing():
                self.close()

    # MARK: FrameDistributor

    @override
    @synchronized
    async def setReceiver(self, receiver: FrameReceiver | None) -> None:
        self._receiver = receiver

        if receiver is not None:
            while self._pending_frames:
                frame = self._pending_frames.popleft()
                await receiver.acceptFrame(frame)

    @override
    @queuedAsync
    def getReceiver(self) -> FrameReceiver | None:
        return self._receiver

    # MARK: Connection

    @override
    async def isOpen(self) -> bool:
        return self._open and not self._transport.is_closing()

    @override
    def onClose(self, perform: Callable[[], None] | None) -> Request:
        if self._isClosed:
            # The actor is shut down, so nothing can be queued. The connection is closed.
            self._runCallback(perform)
            return CompletedRequest()
        return self._setOnClose(perform)

    @synchronized
    async def _setOnClose(self, perform: Callable[[], None] | None) -> None:
        if not self._open:
            self._runCallback(perform)
            return
        self._closeCallback = perform

    @staticmethod
    def _runCallback(perform: Callable[[], None] | None) -> None:
        """ Run an onClose callback, without letting its failure escape. """
        if perform is None:
            return
        with suppress(Exception):
            perform()

    @override
    @synchronized
    async def close(self) -> None:
        if not self._open:
            return

        self._open = False

        perform, self._closeCallback = self._closeCallback, None
        self._runCallback(perform)

        release, self._onRelease = self._onRelease, None
        if release is not None:
            with suppress(Exception):
                release(self)

        await self.shutdown()
