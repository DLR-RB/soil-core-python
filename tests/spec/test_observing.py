"""Observable storage and subscriptions over connections."""

from soil.components import Receiver
from soil.connection import HostedObservableStorage, RemoteObservableStorage
from soil.data import Path, Sample, SampleTree, Value
from soil.messaging import Message
from soil.requests import CompletedRequest
from soil.storage import InMemoryStorage, ObservingStorage

from .helpers import FakeMessageConnection, P, SpecTest, T, completes, settle, values


class Collector(Receiver):
    def __init__(self):
        self.received: list[tuple[Path, SampleTree]] = []

    def accept(self, tree: SampleTree, path: Path = Path()):
        self.received.append((path, tree))
        return CompletedRequest()


class ObservingStorageTests(SpecTest):

    async def testWriteCompletesWithoutSubscriber(self):
        inner = InMemoryStorage()
        storage = ObservingStorage(inner)
        self.assertTrue(await completes(storage.acceptValue(Value(1), P("x"))))
        self.assertTrue(await completes(storage.acceptValue(Value(2), P("y"))))
        self.assertEqual(self._require(await inner.currentValue(P("y"))), Value(2))

    async def testSubscriberReceivesMatchingData(self):
        storage = ObservingStorage(InMemoryStorage())
        collector = Collector()
        await storage.setReceiver(collector)
        await storage.include(P("x"), None)
        self.assertTrue(await completes(storage.acceptValue(Value(1), P("x", "y"), T(1))))
        self.assertTrue(await completes(storage.acceptValue(Value(2), P("other"), T(1))))
        self.assertEqual(len(collector.received), 1)
        path, tree = collector.received[0]
        self.assertEqual(path, P("x", "y"))
        self.assertEqual(values(tree.samples), [1])

    async def testSubscriberMayWriteBackIntoTheStorage(self):
        storage = ObservingStorage(InMemoryStorage())

        class Echo(Receiver):
            def accept(self, tree: SampleTree, path: Path = Path()):
                return storage.acceptValue(Value(2), P("out"), T(1))

        await storage.setReceiver(Echo())
        await storage.include(P("in"), None)
        self.assertTrue(await completes(storage.acceptValue(Value(1), P("in"), T(1))))
        await settle()
        self.assertEqual(values(await storage.samples(P("out"))), [2])

    async def testRulesCanBeChangedAfterAWrite(self):
        storage = ObservingStorage(InMemoryStorage())
        await storage.acceptValue(Value(1), P("x")).wait()
        self.assertTrue(await completes(storage.include(P("x"), None)))
        self.assertTrue(await storage.isSubscribed(P("x")))


class SharedObservableTests(SpecTest):

    async def testSecondConnectionCannotStealTheSubscriptionReceiver(self):
        storage = ObservingStorage(InMemoryStorage())
        await HostedObservableStorage.create(storage, FakeMessageConnection())
        with self.assertRaises(ValueError):
            await HostedObservableStorage.create(storage, FakeMessageConnection())


class RemoteObservableStorageTests(SpecTest):

    async def testRequestResponsesAreNotSubscriptionUpdates(self):
        connection = FakeMessageConnection()
        remote = await RemoteObservableStorage.create(connection)
        collector = Collector()
        await remote.setReceiver(collector)
        await remote.include(P(), None)
        await settle()

        # A response to a request (it carries an id) must not be treated as an update
        await connection.deliver(Message.samples([Sample(1, T(1))], P("a"), request=99, totalMessages=1))
        self.assertEqual(collector.received, [])

        # An update has no id
        await connection.deliver(Message.samples([Sample(2, T(2))], P("a")))
        self.assertEqual(len(collector.received), 1)

    async def testUpdateBelowDepthLimitedRuleIsDelivered(self):
        connection = FakeMessageConnection()
        remote = await RemoteObservableStorage.create(connection)
        collector = Collector()
        await remote.setReceiver(collector)
        await remote.include(P("a"), 1)
        await settle()
        await connection.deliver(Message.samples([Sample(2, T(2))], P("a", "b")))
        self.assertEqual(len(collector.received), 1)
