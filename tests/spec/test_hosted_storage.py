"""Responding to messages (Messages.md: responses, no acknowledgements)."""

import math

from soil.connection import HostedStorage
from soil.data import Sample, SampleTree, Value
from soil.messaging import Message
from soil.storage import InMemoryStorage

from .helpers import FakeMessageConnection, P, SpecTest, T, settle, values


async def setup() -> tuple[InMemoryStorage, FakeMessageConnection, HostedStorage]:
    storage = InMemoryStorage()
    connection = FakeMessageConnection()
    hosted = await HostedStorage.create(storage, connection)
    return storage, connection, hosted


class NoAcknowledgementTests(SpecTest):

    async def testDataWithIdIsStoredButNotAnswered(self):
        storage, connection, _ = await setup()
        await connection.deliver(Message(path=P("x"), id=7, data=SampleTree([Sample(1, T(1))])))
        self.assertEqual(values(await storage.samples(P("x"))), [1])
        self.assertEqual(connection.sent, [])

    async def testDeletionIsNotAnswered(self):
        _, connection, _ = await setup()
        await connection.deliver(Message.delete(P("x")))
        self.assertEqual(connection.sent, [])

    async def testTwoHostedStoragesDoNotPingPong(self):
        count = 0
        one, two = FakeMessageConnection(), FakeMessageConnection()

        def wire(source: FakeMessageConnection, target: FakeMessageConnection):
            def send(message: Message):
                nonlocal count
                count += 1
                if count < 200 and target.receiver is not None:
                    target.receiver.acceptMessage(message)
                return source.__class__.send(source, message)
            source.send = send

        await HostedStorage.create(InMemoryStorage(), one)
        await HostedStorage.create(InMemoryStorage(), two)
        wire(one, two)
        wire(two, one)
        one.send(Message(path=P("x"), id=1, data=SampleTree([Sample(1, T(1))])))
        await settle(0.3)
        self.assertLess(count, 5)


class ResponseTests(SpecTest):

    async def fill(self, storage: InMemoryStorage):
        await storage.acceptSample(Sample(1, T(1)), P("a", "b")).wait()
        await storage.acceptSample(Sample(2, T(2)), P("a", "b")).wait()
        await storage.acceptSample(Sample(3, T(1)), P("a", "c")).wait()

    async def testNodeDiscoveryWithCountZero(self):
        storage, connection, _ = await setup()
        await self.fill(storage)
        await connection.deliver(Message.request(P("a"), limit=0, id=1))
        paths = sorted(tuple(m.path) for m in connection.sent)
        self.assertEqual(paths, [("a", "b"), ("a", "c")])
        for message in connection.sent:
            self.assertEqual(message.data.totalNumberOfSamples, 0)
            self.assertEqual(message.count, 2)
            self.assertEqual(message.id, 1)

    async def testNoDataRespondsWithOneEmptyMessage(self):
        _, connection, _ = await setup()
        await connection.deliver(Message.request(P("missing"), id=5))
        self.assertEqual(len(connection.sent), 1)
        message = connection.sent[0]
        self.assertEqual((message.path, message.id, message.count), (P("missing"), 5, 1))
        self.assertTrue(message.data.isEmpty)

    async def testNoDataWithoutIdStillResponds(self):
        _, connection, _ = await setup()
        await connection.deliver(Message.request(P("missing")))
        self.assertEqual(len(connection.sent), 1)
        message = connection.sent[0]
        self.assertEqual((message.path, message.id, message.count), (P("missing"), None, 1))

    async def testMultipleMessagesAlwaysCarryCount(self):
        storage, connection, _ = await setup()
        await self.fill(storage)
        await connection.deliver(Message.request(P("a")))
        self.assertEqual(len(connection.sent), 2)
        self.assertEqual([m.count for m in connection.sent], [2, 2])
        self.assertEqual([m.id for m in connection.sent], [None, None])

    async def testSingleMessageResponseHasCountOne(self):
        storage, connection, _ = await setup()
        await self.fill(storage)
        await connection.deliver(Message.request(P("a", "b"), depth=0, id=4))
        self.assertEqual(len(connection.sent), 1)
        self.assertEqual(connection.sent[0].count, 1)

    async def testLargeNodesCanBeSplit(self):
        storage = InMemoryStorage()
        connection = FakeMessageConnection()
        await HostedStorage.create(storage, connection, samplesPerMessage=2)
        for i in range(5):
            await storage.acceptSample(Sample(i, T(i)), P("a")).wait()
        await connection.deliver(Message.request(P("a"), id=2))
        self.assertEqual(len(connection.sent), 3)
        self.assertTrue(all(m.count == 3 and m.id == 2 for m in connection.sent))
        self.assertEqual(sum(len(m.data.samples) for m in connection.sent), 5)
        # Newest first, as requested
        self.assertEqual(values([s for m in connection.sent for s in m.data.samples]), [4, 3, 2, 1, 0])

    async def testNonFiniteDoublesSurvive(self):
        storage, connection, _ = await setup()
        await storage.acceptValue(Value(math.inf), P("x"), T(1)).wait()
        await connection.deliver(Message.request(P("x"), id=1))
        self.assertEqual(connection.sent[0].data.samples[0].value.value, math.inf)
