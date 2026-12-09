"""Range queries and deletions (Messages.md: range intervals, deletion)."""

from soil.connection import HostedStorage
from soil.data import Sample, SampleTree, Timestamp, Value
from soil.messaging import Message, MessageType
from soil.storage import InMemoryStorage

from .helpers import FakeMessageConnection, P, SpecTest, T, values


async def filled() -> InMemoryStorage:
    storage = InMemoryStorage()
    for i in (1, 2, 3, 4):
        await storage.acceptSample(Sample(i, T(i)), P("a")).wait()
    return storage


class RangeOrderTests(SpecTest):

    async def testNoBoundsIsNewestFirst(self):
        storage = await filled()
        self.assertEqual(values(await storage.samples(P("a"))), [4, 3, 2, 1])

    async def testCountOneWithoutBoundsIsTheNewestSample(self):
        storage = await filled()
        self.assertEqual(values(await storage.samples(P("a"), limit=1)), [4])
        sample = self._require(await storage.sample(P("a")))
        self.assertEqual(sample.value, Value(4))

    async def testStartOnlyIsAscendingAndExclusive(self):
        storage = await filled()
        self.assertEqual(values(await storage.samples(P("a"), start=T(1))), [2, 3, 4])
        self.assertEqual(values(await storage.samples(P("a"), start=T(1), limit=2)), [2, 3])

    async def testEndOnlyIsDescendingAndInclusive(self):
        storage = await filled()
        self.assertEqual(values(await storage.samples(P("a"), end=T(3))), [3, 2, 1])
        self.assertEqual(values(await storage.samples(P("a"), end=T(3), limit=1)), [3])

    async def testAscendingInterval(self):
        storage = await filled()
        self.assertEqual(values(await storage.samples(P("a"), T(1), T(3))), [2, 3])

    async def testDescendingInterval(self):
        storage = await filled()
        self.assertEqual(values(await storage.samples(P("a"), T(4), T(2))), [3, 2])
        self.assertEqual(values(await storage.samples(P("a"), T(4), T(2), limit=1)), [3])

    async def testEqualStartAndEndSelectNothing(self):
        storage = await filled()
        self.assertEqual(values(await storage.samples(P("a"), T(2), T(2))), [])

    async def testCountZeroReturnsNodesWithoutSamples(self):
        storage = await filled()
        await storage.acceptValue(Value(1), P("a", "b")).wait()
        tree = await storage.tree(P("a"), limitPerNode=0)
        self.assertEqual(tree.samples, [])
        self.assertIn("b", tree.children)
        self.assertEqual(tree.children["b"].samples, [])


class UntimestampedTests(SpecTest):
    """ Samples without a timestamp are at the "end of time" """

    def testStartInTheFutureStillIncludesIt(self):
        tree = SampleTree([Sample(1)])
        self.assertEqual(values(tree.getSamples(T(32_000_000_000), None, None)), [1])

    def testEndInTheFutureExcludesIt(self):
        tree = SampleTree([Sample(1)])
        self.assertEqual(values(tree.getSamples(None, T(32_000_000_000), None)), [])

    def testIsFirstInDescendingOrder(self):
        tree = SampleTree([Sample(1, T(1)), Sample(2)])
        self.assertEqual(values(tree.getSamples(None, None, None)), [2, 1])


class ProviderTests(SpecTest):

    async def testTreeAtTimeDefaultsToTheCurrentTime(self):
        storage = InMemoryStorage()
        await storage.acceptValue(Value(1), P("a"), Timestamp.current()).wait()
        # A sample created after the module was imported must be visible
        tree = await storage.treeAtTime(P("a"))
        self.assertEqual(values(tree.samples), [1])


class DeletionTests(SpecTest):

    async def testCountZeroDeletesNothing(self):
        storage = await filled()
        await storage.delete(P("a"), count=0).wait()
        self.assertEqual(values(await storage.samples(P("a"))), [4, 3, 2, 1])

    async def testCountOneWithoutBoundsDeletesTheNewest(self):
        storage = await filled()
        await storage.delete(P("a"), count=1).wait()
        self.assertEqual(values(await storage.samples(P("a"))), [3, 2, 1])

    async def testCountWithStartDeletesTheOldestAfterStart(self):
        storage = await filled()
        await storage.delete(P("a"), start=T(1), count=2).wait()
        self.assertEqual(values(await storage.samples(P("a"))), [4, 1])

    async def testCountWithEndDeletesNewestBeforeEnd(self):
        storage = await filled()
        await storage.delete(P("a"), end=T(3), count=1).wait()
        self.assertEqual(values(await storage.samples(P("a"))), [4, 2, 1])

    async def testCountAppliesToEachNode(self):
        storage = await filled()
        await storage.acceptSample(Sample(9, T(1)), P("a", "b")).wait()
        await storage.acceptSample(Sample(10, T(2)), P("a", "b")).wait()
        await storage.delete(P("a"), count=1).wait()
        self.assertEqual(values(await storage.samples(P("a", "b"))), [9])
        self.assertEqual(values(await storage.samples(P("a"))), [3, 2, 1])

    async def testDeletionWithoutCountStillDeletesAll(self):
        storage = await filled()
        await storage.delete(P("a")).wait()
        self.assertEqual(await storage.samples(P("a")), [])

    async def testDeletionMessageCountIsHonoured(self):
        storage = await filled()
        connection = FakeMessageConnection()
        await HostedStorage.create(storage, connection)
        await connection.deliver(Message(type=MessageType.DELETION, path=P("a"), count=0))
        self.assertEqual(values(await storage.samples(P("a"))), [4, 3, 2, 1])
        await connection.deliver(Message(type=MessageType.DELETION, path=P("a"), count=1))
        self.assertEqual(values(await storage.samples(P("a"))), [3, 2, 1])
        self.assertEqual(connection.sent, [])

    async def testDeletionMessageFactoryCarriesCount(self):
        self.assertEqual(Message.delete(P("a"), count=3).count, 3)
