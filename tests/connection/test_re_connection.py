import unittest
from asyncio import CancelledError, sleep

from soil.connection.re_connection import ReconnectingConnection
from soil.data import Path, Sample, SampleTree
from soil.data.value import Value
from soil.messaging import Message, MessageConnection
from soil.requests import CompletedRequest


class MockConnection(MessageConnection):

    def __init__(self):
        self.sent = []             
        self.hasReceiver  = False  
        self.open = True       
        self.closed = False 
        self.receiver = None

    def send(self, message):
        self.sent.append(message)
        return CompletedRequest()

    def setReceiver(self, receiver):
        self.hasReceiver = True
        self.receiver = receiver
        return CompletedRequest()

    async def getReceiver(self):
        return None

    async def isOpen(self):
        return self.open and not self.closed

    def close(self):
        self.closed = True
        return CompletedRequest()

    def onClose(self, perform):
        return CompletedRequest()

    
class TestReConnection(unittest.IsolatedAsyncioTestCase):

    async def waitUntil(self, condition):
        """ Wait until condition() becomes True (checks every 10 ms). """
        for _ in range(200):
            if condition():
                return
            await sleep(0.01)
        self.fail("Timed out waiting for condition")


    async def test_Start(self):
        connection = MockConnection()

        async def connect():
            return connection

        re_con = ReconnectingConnection(connect, retryInterval=0.01)
        self.addAsyncCleanup(re_con.stop)


        re_con.start()

        await self.waitUntil(lambda: connection.hasReceiver)


    async def test_Send(self):
        connection = MockConnection()

        async def connect():
            return connection

        re_con = ReconnectingConnection(connect, retryInterval=0.01)
        self.addAsyncCleanup(re_con.stop)

        re_con.start()
        await self.waitUntil(lambda: connection.hasReceiver)

        message = Message.tree(SampleTree([Sample(Value(1))]), Path("a"))
        re_con.send(message)

        await self.waitUntil(lambda: len(connection.sent) == 1)
        self.assertIs(connection.sent[0], message)


    async def test_Stop(self):
        connection = MockConnection()

        async def connect():
            return connection

        re_con = ReconnectingConnection(connect, retryInterval=0.01)

        onCloseCalls = []
        re_con.onClose(lambda: onCloseCalls.append(1))

        re_con.start()
        await self.waitUntil(lambda: connection.hasReceiver) 

        re_con.stop()

        self.assertTrue(connection.closed)
        self.assertEqual(len(onCloseCalls), 1)
        self.assertFalse(await re_con.isOpen())


    async def test_SetGetReceiver(self):
        connection = MockConnection()

        async def connect():
            return connection

        re_con = ReconnectingConnection(connect, retryInterval=0.01)
        self.addAsyncCleanup(re_con.stop)

        re_con.setReceiver("my receiver")

        self.assertIs(await re_con.getReceiver(), "my receiver")



    async def test_IsOpenBeforeConnection(self):
        connection = MockConnection()

        async def connect():
            return connection

        re_con = ReconnectingConnection(connect, retryInterval=0.01)
        self.addAsyncCleanup(re_con.stop)

        self.assertFalse(await re_con.isOpen())


    async def test_IsOpenFollowsConnection(self):
        connection = MockConnection()

        async def connect():
            return connection

        re_con = ReconnectingConnection(connect, retryInterval=0.01)
        self.addAsyncCleanup(re_con.stop)

        re_con.start()
        await self.waitUntil(lambda: connection.hasReceiver)

        self.assertTrue(await re_con.isOpen())

        connection.open = False
        self.assertFalse(await re_con.isOpen())


    async def test_SendBeforeConnectionIsQueued(self):
        connection = MockConnection()
        count = [0]

        async def connect():
            count[0] += 1
            if count[0] == 1:
                return None
            return connection

        re_con = ReconnectingConnection(connect, retryInterval=0.01)
        self.addAsyncCleanup(re_con.stop)

        message = Message.tree(SampleTree([Sample(Value(1))]), Path("a"))
        re_con.send(message)

        re_con.start()

        await self.waitUntil(lambda: len(connection.sent) == 1)



    async def test_ReconnectsAfterDrop(self):
        connection1 = MockConnection()
        connection2 = MockConnection()
        calls = 0

        async def connect():
            nonlocal calls
            calls += 1
            if calls == 1:
                return connection1
            return connection2        

        re_con = ReconnectingConnection(connect, retryInterval=0.01)
        self.addAsyncCleanup(re_con.stop)

        re_con.start()
        await self.waitUntil(lambda: connection1.hasReceiver)   

        connection1.open = False    

        await self.waitUntil(lambda: connection2.hasReceiver)  
        self.assertTrue(connection1.closed)  

        message = Message.tree(SampleTree([Sample(Value(1))]), Path("a"))
        re_con.send(message)
        await self.waitUntil(lambda: len(connection2.sent) == 1)




class TestReConnectionOnOpen(unittest.IsolatedAsyncioTestCase):

    async def waitUntil(self, condition):
        for _ in range(200):
            if condition():
                return
            await sleep(0.01)
        self.fail("Timed out waiting for condition")

    def makeReconnection(self, *connections):
        remaining = list(connections)

        async def connect():
            return remaining.pop(0) if remaining else None

        re_con = ReconnectingConnection(connect, retryInterval=0.01)
        self.addAsyncCleanup(re_con.stop)
        return re_con

    async def test_CalledForEveryConnection(self):
        first, second = MockConnection(), MockConnection()
        re_con = self.makeReconnection(first, second)
        calls = []
        re_con.onOpen(lambda: calls.append((first.hasReceiver, second.hasReceiver)))
        re_con.start()

        await self.waitUntil(lambda: len(calls) == 1)
        first.open = False
        await self.waitUntil(lambda: len(calls) == 2)
        # The receiver is already set when the callback runs
        self.assertEqual(calls, [(True, False), (True, True)])

    async def test_AsyncCallbackCanSend(self):
        connection = MockConnection()
        re_con = self.makeReconnection(connection)
        message = Message.include(Path.of("data"))

        async def subscribe():
            await re_con.send(message)

        re_con.onOpen(subscribe)
        re_con.start()

        await self.waitUntil(lambda: connection.sent == [message])

    async def test_FailingCallbackDoesNotStopReconnecting(self):
        first, second = MockConnection(), MockConnection()
        re_con = self.makeReconnection(first, second)
        calls = []

        def fail():
            calls.append(None)
            raise RuntimeError("boom")

        re_con.onOpen(fail)
        re_con.start()

        await self.waitUntil(lambda: len(calls) == 1)
        first.open = False
        await self.waitUntil(lambda: len(calls) == 2)

    async def test_PendingCallbackIsCancelled(self):
        first, second = MockConnection(), MockConnection()
        re_con = self.makeReconnection(first, second)
        started, cancelled = [], []

        async def block():
            started.append(None)
            try:
                await sleep(60)
            except CancelledError:
                cancelled.append(None)
                raise

        re_con.onOpen(block)
        re_con.start()

        # A callback that never finishes must not prevent reconnecting
        await self.waitUntil(lambda: len(started) == 1)
        first.open = False
        await self.waitUntil(lambda: len(started) == 2 and len(cancelled) == 1)
        re_con.stop()
        await self.waitUntil(lambda: len(cancelled) == 2)


class TestReConnectionQueue(unittest.IsolatedAsyncioTestCase):

    @staticmethod
    def message(i: int) -> Message:
        return Message.tree(SampleTree([Sample(Value(i))]), Path("a"))

    async def test_InvalidArguments(self):
        async def connect():
            return None
        with self.assertRaises(ValueError):
            ReconnectingConnection(connect, maxQueueSize=0)
        with self.assertRaises(ValueError):
            ReconnectingConnection(connect, maxQueueAge=0)
        with self.assertRaises(ValueError):
            ReconnectingConnection(connect, retryBackoff=0.5)

    async def test_QueueDropsOldestOnOverflow(self):
        connection = MockConnection()
        ready = False

        async def connect():
            return connection if ready else None

        re_con = ReconnectingConnection(connect, retryInterval=0.01, maxQueueSize=2)
        self.addAsyncCleanup(re_con.stop)

        messages = [self.message(i) for i in range(4)]
        re_con.start()
        for m in messages:
            re_con.send(m)
        await sleep(0.05)
        # One message may be held in flight, the rest is bounded by the queue size
        self.assertLessEqual(re_con.queuedMessageCount, 2)

        ready = True
        for _ in range(200):
            if connection.sent:
                break
            await sleep(0.01)
        await sleep(0.1)
        # The newest messages survive, the oldest were dropped
        self.assertIs(connection.sent[-1], messages[-1])
        self.assertLessEqual(len(connection.sent), 3)
        self.assertNotIn(messages[0], connection.sent)

    async def test_ExpiredMessagesAreDropped(self):
        connection = MockConnection()
        ready = False

        async def connect():
            return connection if ready else None

        re_con = ReconnectingConnection(connect, retryInterval=0.01, maxQueueAge=0.05)
        self.addAsyncCleanup(re_con.stop)
        re_con.start()

        old = self.message(1)
        re_con.send(old)
        await sleep(0.2)
        ready = True
        for _ in range(300):
            if connection.hasReceiver:
                break
            await sleep(0.01)
        fresh = self.message(2)
        re_con.send(fresh)
        await sleep(0.1)
        self.assertEqual(connection.sent, [fresh])

    async def test_RetryIntervalBacksOff(self):
        async def connect():
            return None

        re_con = ReconnectingConnection(
            connect, retryInterval=1.0, retryBackoff=2.0, maxRetryInterval=5.0)
        delays = []
        for failures in range(1, 6):
            re_con._failedAttempts = failures  # pyright: ignore[reportPrivateUsage]
            delays.append(re_con._currentRetryInterval())  # pyright: ignore[reportPrivateUsage]
        self.assertEqual(delays, [1.0, 2.0, 4.0, 5.0, 5.0])
