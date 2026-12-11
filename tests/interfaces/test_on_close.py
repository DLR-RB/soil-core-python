"""onClose() must run the callback exactly once, also when registered after closing."""

from collections import deque
from collections.abc import Callable
from typing import Any
from unittest import IsolatedAsyncioTestCase

from soil.framing import SyncByteLengthFraming
from soil.interfaces.udp import UdpSocket
from soil.interfaces.websocket import WebSocketConnection
from soil.messaging import DecodedConnection, Message, MessageEncoding
from soil.requests import CompletedRequest, Request
from soil.stream import DecodedStream, StreamConnection, StreamReceiver

from .test_websocket_lifecycle import WebSocketTestCase, until


class WebSocketOnCloseTests(WebSocketTestCase):

    async def testCallbackRegisteredAfterCloseRunsImmediately(self):
        server = await self.startServer()
        client, _ = await self.connect(server)
        await client.close()
        closed: list[int] = []
        await client.onClose(lambda: closed.append(1))
        self.assertEqual(closed, [1])

    async def testCallbackRegisteredAfterRemoteCloseRunsImmediately(self):
        server = await self.startServer()
        client, remote = await self.connect(server)
        await client.close()
        self.assertTrue(await until(lambda: self._isClosed(remote)))
        closed: list[int] = []
        await remote.onClose(lambda: closed.append(1))
        self.assertEqual(closed, [1])

    async def testFailingCallbackDoesNotBreakClosing(self):
        server = await self.startServer()
        client, _ = await self.connect(server)

        def fail():
            raise RuntimeError("callback")

        await client.onClose(fail)
        await client.close()
        self.assertFalse(await client.isOpen())
        # A failing callback registered after closing is contained as well
        await client.onClose(fail)

    def _isClosed(self, connection: WebSocketConnection) -> bool:
        return connection._clientConnection is None # pyright: ignore[reportPrivateUsage]


class UdpOnCloseTests(IsolatedAsyncioTestCase):

    async def connection(self):
        sock = UdpSocket(0)
        await sock.ready()
        self.addAsyncCleanup(_closeSocket, sock)
        port = sock._transport.get_extra_info("sockname")[1]  # type: ignore
        return sock.connect("127.0.0.1", port + 1)

    async def testCallbackRunsOnceOnClose(self):
        connection = await self.connection()
        closed: list[int] = []
        await connection.onClose(lambda: closed.append(1))
        await connection.close()
        await connection.close()
        self.assertEqual(closed, [1])

    async def testCallbackRegisteredAfterCloseRunsImmediately(self):
        connection = await self.connection()
        await connection.close()
        closed: list[int] = []
        await connection.onClose(lambda: closed.append(1))
        self.assertEqual(closed, [1])

    async def testFailingCallbackDoesNotBreakClosing(self):
        connection = await self.connection()

        def fail():
            raise RuntimeError("callback")

        await connection.onClose(fail)
        await connection.close()
        self.assertFalse(await connection.isOpen())
        await connection.onClose(fail)


async def _closeSocket(sock: UdpSocket) -> None:
    sock.close()


class FakeStream(StreamConnection):
    """ A stream whose closing runs the registered callback, like a real transport. """

    def __init__(self) -> None:
        self.open = True
        self.callback = None

    def send(self, bytes: bytes):
        return CompletedRequest()

    def setReceiver(self, receiver: StreamReceiver | None):
        return CompletedRequest()

    async def getReceiver(self):
        return None

    async def isOpen(self):
        return self.open

    def close(self):
        if self.open:
            self.open = False
            if self.callback is not None:
                self.callback()
        return CompletedRequest()

    def onClose(self, perform: Callable[[], None] | None) -> Request:
        if not self.open:
            if perform is not None:
                perform()
        else:
            self.callback = perform
        return CompletedRequest()


class DecodedOnCloseTests(IsolatedAsyncioTestCase):

    async def testStreamWrapperPassesTheCallbackOn(self):
        stream = FakeStream()
        decoded = await DecodedStream.create(stream, SyncByteLengthFraming())
        closed: list[int] = []
        await decoded.onClose(lambda: closed.append(1))
        await decoded.close()
        self.assertEqual(closed, [1])

    async def testStreamWrapperRunsCallbackRegisteredAfterClose(self):
        stream = FakeStream()
        decoded = await DecodedStream.create(stream, SyncByteLengthFraming())
        await decoded.close()
        closed: list[int] = []
        await decoded.onClose(lambda: closed.append(1))
        self.assertEqual(closed, [1])

    async def testMessageWrapperRunsCallbackRegisteredAfterClose(self):
        class Encoding(MessageEncoding):
            def encode(self, message: Message) -> bytes:
                return b""

            def decode(self, data: bytes) -> Message:
                raise NotImplementedError

        stream = FakeStream()
        frames = await DecodedStream.create(stream, SyncByteLengthFraming())
        decoded = await DecodedConnection.create(frames, Encoding())
        await decoded.close()
        closed: list[int] = []
        await decoded.onClose(lambda: closed.append(1))
        self.assertEqual(closed, [1])


class UdpSocketLifecycleTests(IsolatedAsyncioTestCase):

    async def socket(self, **kwargs: Any) -> UdpSocket:
        sock = UdpSocket(0, localHost="127.0.0.1", **kwargs)
        await sock.ready()
        self.addAsyncCleanup(_closeSocket, sock)
        return sock

    async def testClosedConnectionIsForgotten(self):
        sock = await self.socket()
        connection = sock.connect("127.0.0.1", 9)
        self.assertEqual(len(sock._connections), 1)  # pyright: ignore[reportPrivateUsage]
        await connection.close()
        self.assertEqual(len(sock._connections), 0)  # pyright: ignore[reportPrivateUsage]
        self.assertIsNot(sock.connect("127.0.0.1", 9), connection)

    async def testRepeatedErrorsCloseSocket(self):
        sock = await self.socket(maxConsecutiveErrors=3)
        sock.error_received(OSError("a"))
        sock.error_received(OSError("b"))
        self.assertFalse(sock._closed)  # pyright: ignore[reportPrivateUsage]
        sock.error_received(OSError("c"))
        self.assertTrue(sock._closed)  # pyright: ignore[reportPrivateUsage]

    async def testReceivedDatagramResetsErrorCount(self):
        sock = await self.socket(maxConsecutiveErrors=2)
        sock.error_received(OSError("a"))
        sock.datagram_received(b"x", ("127.0.0.1", 9))
        sock.error_received(OSError("b"))
        self.assertFalse(sock._closed)  # pyright: ignore[reportPrivateUsage]

    async def testPendingFramesAreBounded(self):
        sock = await self.socket()
        connection = sock.connect("127.0.0.1", 9)
        connection._pending_frames = deque(maxlen=2)  # pyright: ignore[reportPrivateUsage]
        for i in range(5):
            await connection.deliver(bytes([i]))
        self.assertEqual(list(connection._pending_frames), [b"\x03", b"\x04"])  # pyright: ignore[reportPrivateUsage]
