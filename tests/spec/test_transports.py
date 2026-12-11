"""Transports: reconnecting, buffering before a receiver is set, UDP limits."""

import asyncio
import inspect
import socket
from collections.abc import Callable
from typing import Any

from soil.components import Connection
from soil.connection import ReconnectingConnection
from soil.encoding.json import JsonEncoding
from soil.framing import FrameReceiver, SyncByteLengthFraming
from soil.interfaces.tcp import TcpSocketClient, TcpSocketConnection, TcpSocketServer
from soil.interfaces.udp import UdpConnection, UdpSocket
from soil.interfaces.websocket import (
    WebSocketClient,
    WebSocketConnection,
    WebSocketServer,
)
from soil.messaging import Message
from soil.requests import CompletedRequest, Request
from soil.stream import DecodedStream, StreamReceiver

from .helpers import FakeMessageConnection, P, SpecTest, settle


async def until(condition: Callable[[], bool], timeout: float = 5.0) -> bool:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        if condition():
            return True
        await asyncio.sleep(0.02)
    return False


async def stopAsync(connection: ReconnectingConnection) -> None:
    connection.stop()


async def closeAsync(closable: Connection | UdpSocket) -> None:
    await closable.close() if inspect.iscoroutinefunction(closable.close) else closable.close()


class Frames(FrameReceiver):
    def __init__(self):
        self.frames: list[bytes] = []

    def acceptFrame(self, frame: bytes):
        self.frames.append(frame)
        return CompletedRequest()


class ReconnectOverRealTransportTests(SpecTest):

    async def testTcpReconnectsAfterTheServerClosesTheConnection(self):
        accepted: list[TcpSocketConnection] = []

        async def onConnection(connection: TcpSocketConnection):
            accepted.append(connection)

        server = TcpSocketServer(host="127.0.0.1", port=0)
        server.onConnection(onConnection)
        await server.start()
        self.addAsyncCleanup(server.stop)
        client = TcpSocketClient("127.0.0.1", server.getLocalPort())

        async def connect():
            stream = await client.connect()
            return await (await stream.apply(SyncByteLengthFraming())).apply(JsonEncoding())

        connection = ReconnectingConnection(connect, retryInterval=0.05)
        self.addAsyncCleanup(stopAsync, connection)
        connection.start()
        self.assertTrue(await until(lambda: len(accepted) == 1))
        await accepted[0].close()
        self.assertTrue(await until(lambda: len(accepted) == 2), "client did not reconnect")

    async def testWebSocketReconnectsAfterTheServerClosesTheConnection(self):
        accepted: list[WebSocketConnection] = []

        async def onConnection(connection: WebSocketConnection):
            accepted.append(connection)

        server = WebSocketServer(host="127.0.0.1", port=0)
        server.onConnection(onConnection)
        await server.serve()
        self.addAsyncCleanup(server.close)
        client = WebSocketClient(host="127.0.0.1", port=server.port)

        async def connect():
            return await (await client.connect()).apply(JsonEncoding())

        connection = ReconnectingConnection(connect, retryInterval=0.05)
        self.addAsyncCleanup(stopAsync, connection)
        connection.start()
        self.assertTrue(await until(lambda: len(accepted) == 1))
        await accepted[0].close()
        self.assertTrue(await until(lambda: len(accepted) == 2), "client did not reconnect")

    async def testIsOpenIsFalseAfterClose(self):
        accepted: list[TcpSocketConnection] = []

        async def onConnection(connection: TcpSocketConnection):
            accepted.append(connection)

        server = TcpSocketServer(host="127.0.0.1", port=0)
        server.onConnection(onConnection)
        await server.start()
        self.addAsyncCleanup(server.stop)
        stream = await TcpSocketClient("127.0.0.1", server.getLocalPort()).connect()
        await until(lambda: len(accepted) > 0)
        await stream.close()
        self.assertFalse(await stream.isOpen())


class ReconnectQueueTests(SpecTest):

    async def testMessageSurvivesTheConnectionDroppingWhileQueued(self):
        first, second = FakeMessageConnection(), FakeMessageConnection()
        connections = [first, second]

        async def connect():
            return connections.pop(0) if connections else None

        connection = ReconnectingConnection(connect, retryInterval=0.02)
        self.addAsyncCleanup(stopAsync, connection)
        connection.start()
        await until(lambda: first.receiver is not None or True, 0.1)
        await settle(0.1)
        first.open = False                       # connection drops
        connection.send(Message.include(P("a")))  # sent while nothing is connected
        self.assertTrue(await until(lambda: len(second.sent) == 1), "message lost")
        self.assertEqual(first.sent, [])

    async def testSendFailureDoesNotKillTheTransmitTask(self):
        failing = FakeMessageConnection()
        calls: list[Message] = []

        def send(message: Message):
            calls.append(message)
            if len(calls) == 1:
                raise RuntimeError("boom")
            return CompletedRequest()

        failing.send = send

        async def connect():
            return failing

        connection = ReconnectingConnection(connect, retryInterval=0.02)
        self.addAsyncCleanup(stopAsync, connection)
        connection.start()
        await settle(0.1)
        connection.send(Message.include(P("a")))
        connection.send(Message.include(P("b")))
        # The failed message is dropped, and the next one is still transmitted
        self.assertTrue(await until(lambda: len(calls) == 2))
        self.assertEqual([m.path for m in calls], [P("a"), P("b")])


class BufferBeforeReceiverTests(SpecTest):

    async def testWebSocketBuffersFramesUntilReceiverIsSet(self):
        accepted: list[WebSocketConnection] = []

        async def onConnection(connection: WebSocketConnection):
            accepted.append(connection)

        server = WebSocketServer(host="127.0.0.1", port=0)
        server.onConnection(onConnection)
        await server.serve()
        self.addAsyncCleanup(server.close)
        client = await WebSocketClient(host="127.0.0.1", port=server.port).connect()
        self.addAsyncCleanup(closeAsync, client)
        await until(lambda: len(accepted) > 0)
        await client.send(b"one")
        await client.send(b"two")
        await settle(0.2)
        frames = Frames()
        await accepted[0].setReceiver(frames)
        await settle(0.1)
        self.assertEqual(frames.frames, [b"one", b"two"])

    async def testStreamBuffersFramesUntilReceiverIsSet(self):
        from soil.stream import StreamConnection

        class FakeStream(StreamConnection):
            def __init__(self):
                self.receiver = None
            def send(self, bytes: bytes):
                return CompletedRequest()
            def setReceiver(self, receiver: StreamReceiver | None):
                self.receiver = receiver
                return CompletedRequest()
            async def getReceiver(self):
                return self.receiver
            async def isOpen(self):
                return True
            def close(self):
                return CompletedRequest()
            def onClose(self, perform: Callable[[], None] | None) -> Request:
                return CompletedRequest()

        fake = FakeStream()
        framing = SyncByteLengthFraming()
        decoded = await DecodedStream.create(fake, framing)
        if fake.receiver is not None:
            await fake.receiver.acceptBytes(await framing.encodeForStream(b"early"))
        await settle()
        frames = Frames()
        await decoded.setReceiver(frames)
        await settle()
        self.assertEqual(frames.frames, [b"early"])


class UdpTests(SpecTest):

    async def open(self, **kwargs: Any) -> tuple[UdpSocket, int]:
        sock = UdpSocket(0, **kwargs)
        await sock.ready()
        self.addAsyncCleanup(closeAsync, sock)
        port = sock._transport.get_extra_info("sockname")[1]  # type: ignore
        return sock, port

    async def testOversizedDatagramsAreRejectedNotTruncated(self):
        server, port = await self.open(maximumPayloadLength=4)
        frames = Frames()

        async def onConnection(connection: UdpConnection):
            await connection.setReceiver(frames)

        server.onConnection(onConnection)
        raw = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(raw.close)
        raw.sendto(b"toolongpayload", ("127.0.0.1", port))
        raw.sendto(b"ok", ("127.0.0.1", port))
        await settle(0.2)
        self.assertEqual(frames.frames, [b"ok"])

    async def testClosedConnectionIsReplacedOnNextDatagram(self):
        server, port = await self.open()
        seen: list[UdpConnection] = []

        async def onConnection(connection: UdpConnection):
            seen.append(connection)
            await connection.setReceiver(Frames())

        server.onConnection(onConnection)
        raw = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(raw.close)
        raw.sendto(b"a", ("127.0.0.1", port))
        await until(lambda: len(seen) > 0)
        await seen[0].close()
        raw.sendto(b"b", ("127.0.0.1", port))
        self.assertTrue(await until(lambda: len(seen) == 2))
        self.assertTrue(await seen[1].isOpen())
        client_view = server.connect("127.0.0.1", raw.getsockname()[1])
        self.assertTrue(await client_view.isOpen())


class OversizedFrameTests(SpecTest):

    async def testOversizedMessageIsRejectedToTheSender(self):
        from soil.framing import FramingError
        from soil.stream import StreamConnection

        class Sink(StreamConnection):
            def send(self, bytes: bytes):
                return CompletedRequest()
            def setReceiver(self, receiver: StreamReceiver | None):
                return CompletedRequest()
            async def getReceiver(self):
                return None
            async def isOpen(self):
                return True
            def close(self):
                return CompletedRequest()
            def onClose(self, perform: Callable[[], None] | None) -> Request:
                return CompletedRequest()

        decoded = await DecodedStream.create(Sink(), SyncByteLengthFraming(maxPayloadLength=4))
        with self.assertRaises(FramingError):
            await decoded.send(b"too long")
