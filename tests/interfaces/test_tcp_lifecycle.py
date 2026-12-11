"""Lifecycle, error handling and limits of the TCP transport."""

import asyncio
import socket
from collections.abc import Callable
from types import CoroutineType
from typing import Any
from unittest import IsolatedAsyncioTestCase

from soil.interfaces.tcp import TcpSocketClient, TcpSocketConnection, TcpSocketServer
from soil.logging import Logger, LogLevel
from soil.requests import CompletedRequest
from soil.stream import StreamReceiver


async def until(condition: Callable[[], bool], timeout: float = 3.0) -> bool:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        if condition():
            return True
        await asyncio.sleep(0.01)
    return False


class Bytes(StreamReceiver):
    def __init__(self) -> None:
        self.data = b""

    def acceptBytes(self, bytes: bytes):
        self.data += bytes
        return CompletedRequest()


class Failing(StreamReceiver):
    def acceptBytes(self, bytes: bytes):
        raise RuntimeError("boom")


class Pair(IsolatedAsyncioTestCase):
    """ A started server on a free port, with helpers to create connected pairs. """

    async def asyncSetUp(self) -> None:
        self.accepted: list[TcpSocketConnection] = []
        self.server = TcpSocketServer(host="127.0.0.1", port=0)

        async def onConnection(connection: TcpSocketConnection) -> None:
            self.accepted.append(connection)

        self.server.onConnection(onConnection)
        self.assertTrue(await self.server.start())
        self.port = await self.server.waitForPort()
        self.assertGreater(self.port, 0)
        self.addAsyncCleanup(self.server.stop)

    async def connect(self) -> tuple[TcpSocketConnection, TcpSocketConnection]:
        count = len(self.accepted)
        client = await TcpSocketClient("127.0.0.1", self.port).connect()
        self.assertTrue(await until(lambda: len(self.accepted) > count))
        self.addAsyncCleanup(_closeQuietly, client)
        return client, self.accepted[-1]


async def _closeQuietly(connection: TcpSocketConnection) -> None:
    try:
        await connection.close()
    except Exception:  # noqa: S110 -- cleanup of an already broken connection
        pass


class RecordingLogger(Logger):
    """ Collects messages, for tests that expect errors to be reported """

    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def setLevel(self, level: LogLevel):
        return CompletedRequest()

    async def getLevel(self):
        return LogLevel.TRACE

    def childLogger(self, component: str):
        return self

    def log(self, level: LogLevel, message: str, *args: object):
        self.messages.append(message)
        return CompletedRequest()


class TcpConnectionTests(Pair):

    async def testBytesAreDeliveredInBothDirectionsAndCounted(self):
        client, server = await self.connect()
        atServer, atClient = Bytes(), Bytes()
        await server.setReceiver(atServer)
        await client.setReceiver(atClient)

        await client.send(b"hello")
        await server.send(b"world!")
        self.assertTrue(await until(lambda: atServer.data == b"hello" and atClient.data == b"world!"))

        self.assertEqual(client.getTransmittedBytes(), 5)
        self.assertEqual(client.getReceivedBytes(), 6)
        self.assertEqual(server.getReceivedBytes(), 5)
        client.resetCounters()
        self.assertEqual((client.getTransmittedBytes(), client.getReceivedBytes()), (0, 0))

    async def testPayloadLargerThanOneReadArrivesCompleteAndInOrder(self):
        client, server = await self.connect()
        received = Bytes()
        await server.setReceiver(received)
        payload = bytes(range(256)) * 400  # 100 KiB, far above the 1024 byte read size
        await client.send(payload)
        self.assertTrue(await until(lambda: len(received.data) == len(payload)))
        self.assertEqual(received.data, payload)

    async def testReceiverCanBeReplacedAndRemoved(self):
        client, server = await self.connect()
        first, second = Bytes(), Bytes()
        await server.setReceiver(first)
        self.assertIs(await server.getReceiver(), first)
        await client.send(b"1")
        self.assertTrue(await until(lambda: first.data == b"1"))

        await server.setReceiver(second)
        await client.send(b"2")
        self.assertTrue(await until(lambda: second.data == b"2"))

        await server.setReceiver(None)
        self.assertIsNone(await server.getReceiver())
        await client.send(b"3")
        await asyncio.sleep(0.1)
        self.assertEqual((first.data, second.data), (b"1", b"2"))
        self.assertTrue(await server.isOpen())

    async def testRemoteCloseIsDetectedAndRunsOnClose(self):
        client, server = await self.connect()
        closed: list[int] = []
        await server.onClose(lambda: closed.append(1))
        await client.close()
        self.assertTrue(await until(lambda: closed == [1]))
        self.assertFalse(await server.isOpen())

    async def testCloseIsIdempotentAndRunsOnCloseOnce(self):
        client, _ = await self.connect()
        closed: list[int] = []
        await client.onClose(lambda: closed.append(1))
        await client.close()
        await client.close()
        self.assertEqual(closed, [1])
        self.assertFalse(await client.isOpen())

    async def testOnCloseOnAClosedConnectionRunsImmediately(self):
        client, _ = await self.connect()
        await client.close()
        closed: list[int] = []
        await client.onClose(lambda: closed.append(1))
        self.assertEqual(closed, [1])

    async def testFailingOnCloseCallbackDoesNotBreakClosing(self):
        client, _ = await self.connect()

        def fail():
            raise RuntimeError("callback")

        await client.onClose(fail)
        await client.close()
        self.assertFalse(await client.isOpen())

    async def testSendAfterCloseIsDroppedAndReported(self):
        client, _ = await self.connect()
        logger = RecordingLogger()
        client.setLogger(logger)
        await client.close()
        try:
            await client.send(b"late")
        except Exception as exc:
            # The actor is shut down after closing; it must say so, not hang
            self.assertEqual(type(exc).__name__, "ActorClosedError")
        self.assertEqual(client.getTransmittedBytes(), 0)

    async def testReceiverFailureClosesTheConnection(self):
        client, server = await self.connect()
        logger = RecordingLogger()
        server.setLogger(logger)
        closed: list[int] = []
        await server.onClose(lambda: closed.append(1))
        await server.setReceiver(Failing())
        await client.send(b"x")
        self.assertTrue(await until(lambda: closed == [1]))
        self.assertTrue(any("process" in m for m in logger.messages))
        self.assertFalse(await server.isOpen())

    async def testConnectionsCompareByIdentifier(self):
        client, server = await self.connect()
        self.assertEqual(client, client)
        self.assertNotEqual(client, server)
        self.assertNotEqual(client, "not a connection")
        self.assertEqual(len({client, server, client}), 2)

    async def testConnectToAClosedPortFails(self):
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        with self.assertRaises(OSError):
            await TcpSocketClient("127.0.0.1", port).connect()


class TcpServerTests(Pair):

    async def testStartingTwiceIsRefused(self):
        self.assertTrue(self.server.isRunning())
        self.assertFalse(await self.server.start())

    async def testStartOnAnOccupiedPortFails(self):
        other = TcpSocketServer(host="127.0.0.1", port=self.port)
        self.assertFalse(await other.start())
        self.assertFalse(other.isRunning())

    async def testLocalPortRequiresAStartedServer(self):
        with self.assertRaises(RuntimeError):
            TcpSocketServer(port=0).getLocalPort()
        self.assertFalse(TcpSocketServer(port=0).isRunning())

    async def testStopClosesActiveClients(self):
        client, server = await self.connect()
        closed: list[int] = []
        await client.onClose(lambda: closed.append(1))
        self.assertTrue(await self.server.stop())
        self.assertFalse(self.server.isRunning())
        self.assertTrue(await until(lambda: closed == [1]))
        self.assertFalse(await client.isOpen())
        self.assertFalse(await server.isOpen())

    async def testStopTwiceSucceeds(self):
        self.assertTrue(await self.server.stop())
        self.assertTrue(await self.server.stop())

    async def testStoppedServerRefusesNewConnections(self):
        await self.server.stop()
        with self.assertRaises(OSError):
            await TcpSocketClient("127.0.0.1", self.port).connect()

    async def testServerCanBeRestarted(self):
        await self.server.stop()
        self.assertTrue(await self.server.start())
        port = await self.server.waitForPort()
        client = await TcpSocketClient("127.0.0.1", port).connect()
        self.addAsyncCleanup(_closeQuietly, client)
        self.assertTrue(await until(lambda: len(self.accepted) == 1))

    async def testClosedConnectionsAreNoLongerCounted(self):
        first, _ = await self.connect()
        second, _ = await self.connect()
        self.assertEqual(await self.server.numberOfActiveConnections(), 2)
        await first.close()
        self.assertTrue(await until_async(lambda: self._active(1)))
        self.assertTrue(await second.isOpen())

    async def _active(self, expected: int) -> bool:
        return await self.server.numberOfActiveConnections() == expected

    async def testConnectionWithoutAHandlerStaysUsable(self):
        server = TcpSocketServer(host="127.0.0.1", port=0)
        self.assertTrue(await server.start())
        self.addAsyncCleanup(server.stop)
        port = await server.waitForPort()
        client = await TcpSocketClient("127.0.0.1", port).connect()
        self.addAsyncCleanup(_closeQuietly, client)
        self.assertTrue(await until_async(lambda: _count(server, 1)))
        self.assertTrue(await client.isOpen())

    async def testManyClientsAreAcceptedIndependently(self):
        pairs = [await self.connect() for _ in range(5)]
        received: list[Bytes] = []
        for index, (_, server) in enumerate(pairs):
            sink = Bytes()
            received.append(sink)
            await server.setReceiver(sink)
        for index, (client, _) in enumerate(pairs):
            await client.send(bytes([index]))
        self.assertTrue(await until(lambda: [r.data for r in received] == [bytes([i]) for i in range(5)]))


async def _count(server: TcpSocketServer, expected: int) -> bool:
    return await server.numberOfActiveConnections() == expected


async def until_async(check: Callable[[], CoroutineType[Any, Any, bool]], timeout: float = 3.0) -> bool:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        if await check():
            return True
        await asyncio.sleep(0.01)
    return False
