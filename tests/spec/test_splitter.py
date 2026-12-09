"""DataMessageSplitter must follow the response rules."""

from soil.connection import DataMessageSplitter
from soil.data import Sample, SampleTree
from soil.messaging import Message

from .helpers import FakeMessageConnection, P, SpecTest, T, settle


class SplitterTests(SpecTest):

    async def create(self):
        connection = FakeMessageConnection()
        splitter = await DataMessageSplitter.create(connection)
        return connection, splitter

    async def testEmptyResponseIsForwarded(self):
        connection, splitter = await self.create()
        await splitter.send(Message.samples([], P("a"), request=4, totalMessages=1))
        await settle()
        self.assertEqual(len(connection.sent), 1)
        message = connection.sent[0]
        self.assertEqual((message.path, message.id, message.count), (P("a"), 4, 1))
        self.assertTrue(message.data.isEmpty)

    async def testUnsolicitedDataHasNoIdAndNoCount(self):
        connection, splitter = await self.create()
        await splitter.send(Message.samples([Sample(1, T(1)), Sample(2, T(2))], P("a")))
        await settle()
        self.assertEqual(len(connection.sent), 2)
        for message in connection.sent:
            self.assertIsNone(message.id)
            self.assertIsNone(message.count)

    async def testResponseKeepsIdAndCount(self):
        connection, splitter = await self.create()
        await splitter.send(Message.samples([Sample(1, T(1)), Sample(2, T(2))], P("a"), request=9, totalMessages=1))
        await settle()
        self.assertEqual([(m.id, m.count) for m in connection.sent], [(9, 2), (9, 2)])

    async def testNodesWithoutSamplesAreKept(self):
        connection, splitter = await self.create()
        tree = SampleTree(children={"b": SampleTree(), "c": SampleTree([Sample(1, T(1))])})
        await splitter.send(Message.tree(tree, P("a"), request=2, totalMessages=1))
        await settle()
        paths = sorted(tuple(m.path) for m in connection.sent)
        self.assertEqual(paths, [("a", "b"), ("a", "c")])
        self.assertTrue(all(m.count == 2 for m in connection.sent))
