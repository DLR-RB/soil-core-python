"""Lifecycle, error handling and routing of the WebSocket transport."""

import asyncio
import socket
from collections.abc import Callable
from unittest import IsolatedAsyncioTestCase

from websockets import connect
from websockets.exceptions import InvalidHandshake

from soil.framing import FrameReceiver
from soil.interfaces.websocket import (
    WebSocketClient,
    WebSocketConnection,
    WebSocketServer,
)
from soil.requests import CompletedRequest


async def until(condition: Callable[[], bool], timeout: float = 3.0) -> bool:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        if condition():
            return True
        await asyncio.sleep(0.01)
    return False


class Frames(FrameReceiver):
    def __init__(self) -> None:
        self.frames: list[bytes] = []

    def acceptFrame(self, frame: bytes):
        self.frames.append(frame)
        return CompletedRequest()


async def _closeQuietly(connection: WebSocketConnection) -> None:
    try:
        await connection.close()
    except Exception:  # noqa: S110 -- cleanup of an already broken connection
        pass


class WebSocketTestCase(IsolatedAsyncioTestCase):

    async def asyncSetUp(self) -> None:
        self.accepted: list[WebSocketConnection] = []

    async def startServer(self, path: str | None = None, handler: bool = True) -> WebSocketServer:
        server = WebSocketServer(host="127.0.0.1", port=0, path=path)

        async def onConnection(connection: WebSocketConnection) -> None:
            self.accepted.append(connection)

        if handler:
            server.onConnection(onConnection)
        self.assertTrue(await server.serve())
        self.addAsyncCleanup(server.close)
        return server

    async def connect(self, server: WebSocketServer, path: str | None = None, receiver: FrameReceiver | None = None):
        count = len(self.accepted)
        client = await WebSocketClient(host="127.0.0.1", port=server.port, path=path).connect(receiver)
        self.addAsyncCleanup(_closeQuietly, client)
        self.assertTrue(await until(lambda: len(self.accepted) > count))
        self.addAsyncCleanup(_closeQuietly, self.accepted[-1])
        return client, self.accepted[-1]


class WebSocketConnectionTests(WebSocketTestCase):

    async def testFramesAreDeliveredInBothDirections(self):
        server = await self.startServer()
        atClient = Frames()
        client, remote = await self.connect(server, receiver=atClient)
        atServer = Frames()
        await remote.setReceiver(atServer)
        await client.send(b"up")
        await remote.send(b"down")
        self.assertTrue(await until(lambda: atServer.frames == [b"up"] and atClient.frames == [b"down"]))

    async def testTextFramesAreDeliveredAsUtf8Bytes(self):
        server = await self.startServer()
        _, remote = await self.connect(server)
        frames = Frames()
        await remote.setReceiver(frames)
        raw = await connect(f"ws://127.0.0.1:{server.port}", proxy=None)
        await until(lambda: len(self.accepted) == 2)
        await self.accepted[1].setReceiver(frames)
        await raw.send("héllo")
        self.assertTrue(await until(lambda: frames.frames == ["héllo".encode()]))
        await raw.close()

    async def testReceiverCanBeReplaced(self):
        server = await self.startServer()
        client, remote = await self.connect(server)
        first, second = Frames(), Frames()
        await remote.setReceiver(first)
        self.assertIs(await remote.getReceiver(), first)
        await client.send(b"1")
        self.assertTrue(await until(lambda: first.frames == [b"1"]))
        await remote.setReceiver(second)
        await client.send(b"2")
        self.assertTrue(await until(lambda: second.frames == [b"2"]))
        self.assertEqual(first.frames, [b"1"])

    async def testRemoteCloseIsDetectedAndRunsOnClose(self):
        server = await self.startServer()
        client, remote = await self.connect(server)
        closed: list[int] = []
        await remote.onClose(lambda: closed.append(1))
        await client.close()
        self.assertTrue(await until(lambda: closed == [1]))
        self.assertFalse(await remote.isOpen())

    async def testCloseIsIdempotentAndRunsOnCloseOnce(self):
        server = await self.startServer()
        client, _ = await self.connect(server)
        closed: list[int] = []
        await client.onClose(lambda: closed.append(1))
        self.assertTrue(await client.isOpen())
        await client.close()
        await client.close()
        self.assertEqual(closed, [1])
        self.assertFalse(await client.isOpen())

    async def testSendAfterRemoteCloseDoesNotRaiseOrHang(self):
        server = await self.startServer()
        client, remote = await self.connect(server)
        await remote.close()
        self.assertTrue(await until(lambda: not self._open(client)))
        async with asyncio.timeout(2):
            try:
                await client.send(b"late")
            except Exception as exc:
                self.assertEqual(type(exc).__name__, "ActorClosedError")

    def _open(self, connection: WebSocketConnection) -> bool:
        ws = connection._clientConnection
        return ws is not None and ws.state.name == "OPEN"

    async def testClosingTheListenerKeepsEstablishedConnectionsOpen(self):
        # Closing the listener stops new connections, established ones stay usable
        server = await self.startServer()
        client, _ = await self.connect(server)
        await server.close()
        self.assertTrue(await client.isOpen())
        with self.assertRaises(OSError):
            await WebSocketClient(host="127.0.0.1", port=server.port).connect()


class WebSocketServerTests(WebSocketTestCase):

    async def testServeTwiceKeepsTheServerRunning(self):
        server = await self.startServer()
        port = server.port
        self.assertTrue(server.isRunning)
        self.assertTrue(await server.serve())
        self.assertEqual(server.port, port)

    async def testServeOnAnOccupiedPortFails(self):
        server = await self.startServer()
        other = WebSocketServer(host="127.0.0.1", port=server.port)
        self.assertFalse(await other.serve())
        self.assertFalse(other.isRunning)

    async def testCloseStopsTheServerAndIsIdempotent(self):
        server = await self.startServer()
        await server.close()
        await server.close()
        self.assertFalse(server.isRunning)
        await WebSocketServer(port=0).close()

    async def testPathIsNormalised(self):
        server = WebSocketServer(port=0, path="//some/path//")
        self.assertEqual(server.path, "/some/path")
        self.assertIsNone(WebSocketServer(port=0).path)

    async def testMatchingPathIsAccepted(self):
        server = await self.startServer(path="some")
        _, remote = await self.connect(server, path="some")
        self.assertTrue(await remote.isOpen())

    async def testWrongPathIsRejected(self):
        server = await self.startServer(path="some")
        try:
            client = await WebSocketClient(host="127.0.0.1", port=server.port, path="other").connect()
        except (InvalidHandshake, OSError):
            return
        self.addAsyncCleanup(_closeQuietly, client)
        # The handshake succeeded, so the server must close the socket right away
        self.assertTrue(await until(lambda: not self._open(client)))
        self.assertEqual(self.accepted, [])

    async def testConnectionWithoutHandlerIsClosed(self):
        server = await self.startServer(handler=False)
        client = await WebSocketClient(host="127.0.0.1", port=server.port).connect()
        self.addAsyncCleanup(_closeQuietly, client)
        self.assertTrue(await until(lambda: not self._open(client)))

    def _open(self, connection: WebSocketConnection) -> bool:
        ws = connection._clientConnection
        return ws is not None and ws.state.name == "OPEN"


class WebSocketClientTests(IsolatedAsyncioTestCase):

    async def testConnectionUri(self):
        self.assertEqual(WebSocketClient(port=1).connectionUri, "ws://localhost:1")
        self.assertEqual(WebSocketClient(host="h", port=2, path="a/b").connectionUri, "ws://h:2/a/b")
        self.assertEqual(WebSocketClient(port=3, path="").connectionUri, "ws://localhost:3")

    async def testConnectToAClosedPortFails(self):
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        with self.assertRaises(OSError):
            await WebSocketClient(host="127.0.0.1", port=port).connect()
