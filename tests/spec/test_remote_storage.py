"""Handling responses (Messages.md: handling responses)."""

import asyncio
from typing import Any

from soil.connection import RemoteStorage
from soil.data import Sample, SampleTree
from soil.messaging import Message

from .helpers import FakeMessageConnection, P, SpecTest, T, settle, values


class RemoteStorageTests(SpecTest):

    async def start(self, timeout: float = 0.5, **query: Any):
        connection = FakeMessageConnection()
        remote = await RemoteStorage.create(connection, requestTimeout=timeout)
        task = asyncio.create_task(remote.tree(**query))
        await settle()
        self.assertEqual(len(connection.sent), 1)
        return connection, remote, task, connection.sent[0].id

    async def timedResult(self, connection: FakeMessageConnection, task: asyncio.Task[SampleTree], responses: list[Message]):
        loop = asyncio.get_running_loop()
        began = loop.time()
        for response in responses:
            await connection.deliver(response)
        tree = await task
        return tree, loop.time() - began

    async def testSingleResponseWithoutCountCompletesImmediately(self):
        connection, _, task, rid = await self.start(path=P("a"))
        data = SampleTree([Sample(1, T(1))])
        tree, elapsed = await self.timedResult(connection, task, [Message(path=P("a"), id=rid, data=data)])
        self.assertEqual(values(tree.samples), [1])
        self.assertLess(elapsed, 0.2)

    async def testResponseRootedAboveTheRequestedPath(self):
        connection, _, task, rid = await self.start(path=P("a"))
        data = SampleTree(children={"a": SampleTree([Sample(1, T(1))])})
        tree, elapsed = await self.timedResult(connection, task, [Message(path=P(), id=rid, count=1, data=data)])
        self.assertEqual(values(tree.samples), [1])
        self.assertLess(elapsed, 0.2)

    async def testResponsesAreFilteredByInterval(self):
        connection, _, task, rid = await self.start(path=P("a"), end=T(10))
        data = SampleTree([Sample(1, T(1)), Sample(50, T(50)), Sample(5, T(5))])
        tree, _ = await self.timedResult(connection, task, [Message(path=P("a"), id=rid, count=1, data=data)])
        # Samples outside the interval are dropped, the rest has the requested (descending) order
        self.assertEqual(values(tree.samples), [5, 1])

    async def testResponsesAreFilteredByDepthAndCount(self):
        connection, _, task, rid = await self.start(path=P("a"), depth=0, limitPerNode=1, start=T(0))
        data = SampleTree(
            [Sample(1, T(1)), Sample(2, T(2))],
            {"deep": SampleTree([Sample(9, T(1))])},
        )
        tree, _ = await self.timedResult(connection, task, [Message(path=P("a"), id=rid, count=1, data=data)])
        self.assertEqual(values(tree.samples), [1])
        self.assertEqual(tree.children, {})

    async def testReorderedMessagesAreSortedLikeTheQuery(self):
        connection, _, task, rid = await self.start(path=P("a"), start=T(0))
        messages = [
            Message(path=P("a"), id=rid, count=2, data=SampleTree([Sample(2, T(2))])),
            Message(path=P("a"), id=rid, count=2, data=SampleTree([Sample(1, T(1))])),
        ]
        tree, _ = await self.timedResult(connection, task, messages)
        self.assertEqual(values(tree.samples), [1, 2])

    async def testDescendingQueryIsSortedNewestFirst(self):
        connection, _, task, rid = await self.start(path=P("a"))
        messages = [
            Message(path=P("a"), id=rid, count=2, data=SampleTree([Sample(1, T(1))])),
            Message(path=P("a"), id=rid, count=2, data=SampleTree([Sample(2, T(2))])),
        ]
        tree, _ = await self.timedResult(connection, task, messages)
        self.assertEqual(values(tree.samples), [2, 1])

    async def testLateResponseAfterCancellationIsIgnored(self):
        connection, _, task, rid = await self.start(timeout=5, path=P("a"))
        task.cancel()
        await settle()
        # Must not raise
        await connection.deliver(Message(path=P("a"), id=rid, count=1, data=SampleTree([Sample(1, T(1))])))

    async def testDeleteSendsCountAndNoId(self):
        connection = FakeMessageConnection()
        remote = await RemoteStorage.create(connection)
        await remote.delete(P("a"), count=2)
        message = connection.sent[0]
        self.assertEqual((message.count, message.id), (2, None))

    async def testTimeoutDeliversPartialData(self):
        connection, _, task, rid = await self.start(timeout=0.2, path=P("a"))
        await connection.deliver(Message(path=P("a"), id=rid, count=2, data=SampleTree([Sample(1, T(1))])))
        tree = await task
        self.assertEqual(values(tree.samples), [1])
