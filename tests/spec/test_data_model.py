"""Data model details: names, timestamps, messages, nodes, loggers."""

import unicodedata

from soil.data import Path, Sample, SampleTree, Timestamp, Tree, Value, ValueType
from soil.logging import LogLevel, NoLogger, PrintLogger, SimpleLogger
from soil.messaging import Message
from soil.nodes.provider import DefaultPathProviderNode
from soil.nodes.receiver import DefaultDoubleReceiverNode, DefaultIntReceiverNode
from soil.storage import InMemoryStorage
from soil.subscriptions import SubscriptionTree

from ..util import SoilTest
from .helpers import P, SpecTest, T, values

NFC = "é"
NFD = unicodedata.normalize("NFD", NFC)


class UnicodeEquivalenceTests(SpecTest):

    def testPathsNormaliseComponents(self):
        self.assertEqual(Path.of(NFD), Path.of(NFC))
        path = Path()
        path.append(NFD)
        path.extend([NFD])
        path += [NFD]
        self.assertEqual(list(path), [NFC] * 3)

    def testSampleTreeTreatsEquivalentNamesAsOneNode(self):
        tree = SampleTree()
        tree.child(NFC).addSample(1, T(1))
        tree.child(NFD).addSample(2, T(2))
        self.assertEqual(len(tree.children), 1)
        self.assertIsNotNone(tree.existingChild(NFD))

    def testConstructorMergesEquivalentChildNames(self):
        tree = SampleTree(children={NFC: SampleTree([Sample(1)]), NFD: SampleTree([Sample(2)])})
        self.assertEqual(len(tree.children), 1)
        self.assertEqual(values(tree.children[NFC].samples), [2])  # last one wins

    async def testStorageFindsEquivalentPath(self):
        storage = InMemoryStorage()
        await storage.acceptValue(Value(1), P(NFC), T(1)).wait()
        self.assertEqual(self._require(await storage.currentValue(P(NFD))), Value(1))

    def testGenericTreeAndSubscriptionsNormalise(self):
        tree: Tree[int] = Tree()
        tree.child(NFC)
        tree.child(NFD)
        self.assertEqual(len(tree.children), 1)
        rules = SubscriptionTree()
        rules.include(P(NFC), None)
        self.assertTrue(rules.isSubscribed(P(NFD, "x")))

    def testMapKeysNormalise(self):
        value = Value({NFC: Value(1), NFD: Value(2)})
        self.assertEqual(len(value.mapValue or {}), 1)
        self.assertEqual(value[NFD], Value(2))


class TimestampTests(SoilTest):

    def testNaiveTimestampsAreInterpretedAsUtc(self):
        stamp = Timestamp(2020, 1, 1)
        self.assertIsNotNone(stamp.tzinfo)
        self.assertEqual(stamp.timeIntervalSince1970, 1577836800.0)

    def testFromDatetimeWithoutTimezone(self):
        from datetime import datetime
        stamp = Timestamp.fromDatetime(datetime(2020, 1, 1))
        self.assertEqual(stamp.timeIntervalSince1970, 1577836800.0)

    def testCanBeComparedWithAwareTimestamps(self):
        self.assertLess(Timestamp(2020, 1, 1), Timestamp.current())

    def testArithmeticAndReplaceKeepTheType(self):
        stamp = Timestamp(2020, 1, 1).adding(5)
        self.assertIsInstance(stamp, Timestamp)
        self.assertIsNotNone(stamp.tzinfo)


class MessageEqualityTests(SoilTest):

    def testTimesOneDayApartAreDifferent(self):
        self.assertNotEqual(Message(time=T(0)), Message(time=T(86400)))
        self.assertNotEqual(Message(end=T(0)), Message(end=T(-86400)))

    def testTimesAFractionApartAreDifferentBeyondTolerance(self):
        self.assertNotEqual(Message(time=T(0)), Message(time=T(0.9)))
        self.assertEqual(Message(time=T(0)), Message(time=T(0.0005)))
        self.assertEqual(Message(time=T(0.0005)), Message(time=T(0)))


class ValueTests(SoilTest):

    def testBooleansAreIntegers(self):
        value = Value(True)
        self.assertEqual(value.type, ValueType.INTEGER)
        self.assertEqual(value.value, 1)
        self.assertNotIsInstance(value.value, bool)
        self.assertEqual(str(Value(False)), "0")


class TypedNodeTests(SpecTest):

    async def testSettersReturnARequestInsteadOfACoroutine(self):
        storage = InMemoryStorage()
        for request in (
            DefaultIntReceiverNode(storage, P("i")).setInteger(5),
            DefaultDoubleReceiverNode(storage, P("d")).setDouble(1.5),
        ):
            self.assertFalse(hasattr(request, "cr_code"), "a coroutine was returned")
            await request
        self.assertEqual(self._require(await storage.currentValue(P("i"))), Value(5))

    async def testSettersWriteEvenWithoutAwaiting(self):
        storage = InMemoryStorage()
        DefaultIntReceiverNode(storage, P("i")).setInteger(5)
        from .helpers import settle
        await settle()
        self.assertEqual(self._require(await storage.currentValue(P("i"))), Value(5))

    async def testGetPath(self):
        storage = InMemoryStorage()
        await storage.acceptValue(Value(P("a", "b")), P("p")).wait()
        node = DefaultPathProviderNode(storage, P("p"))
        self.assertEqual(await node.getPath(), P("a", "b"))


class LoggerTests(SpecTest):

    async def testSimpleLoggerFormatsArguments(self):
        storage = InMemoryStorage()
        logger = SimpleLogger(P("l"), storage, LogLevel.TRACE)
        await logger.error("x=%s y=%d", "a", 2)
        self.assertEqual(self._require(await storage.currentValue(P("l", "error"))), Value("x=a y=2"))

    async def testPrintLoggerFormatsLikeTheOthers(self):
        import contextlib
        import io
        logger = PrintLogger(level=LogLevel.TRACE)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            logger.error("x=%s {braces}", 1)
        self.assertIn("x=1 {braces}", out.getvalue())

    async def testChildLoggersInheritTheParentLevel(self):
        for parent in (PrintLogger(level=LogLevel.TRACE), NoLogger()):
            parent.setLevel(LogLevel.TRACE)
            self.assertEqual(await parent.childLogger("c").getLevel(), LogLevel.TRACE)
        self.assertEqual(await PrintLogger(level=LogLevel.ERROR).childLogger("c", LogLevel.DEBUG).getLevel(), LogLevel.DEBUG)
