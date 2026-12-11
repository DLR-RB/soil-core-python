"""Subscriptions are per remote component, and responses are not updates."""

import asyncio

from soil.components import Receiver
from soil.connection import (
    HostedObservable,
    HostedObservableStorage,
    RemoteObservableStorage,
)
from soil.data import Path, Sample, SampleTree, Value
from soil.messaging import Message, MessageType
from soil.requests import CompletedRequest
from soil.storage import InMemoryStorage, ObservingStorage

from .helpers import FakeMessageConnection, P, SpecTest, T, settle, values


class Collector(Receiver):
    def __init__(self):
        self.received: list[tuple[Path, SampleTree]] = []

    def accept(self, tree: SampleTree, path: Path = Path()):
        self.received.append((path, tree))
        return CompletedRequest()


async def host() -> tuple[ObservingStorage, FakeMessageConnection]:
    storage = ObservingStorage(InMemoryStorage())
    connection = FakeMessageConnection()
    await HostedObservableStorage.create(storage, connection)
    return storage, connection


def updates(connection: FakeMessageConnection) -> list[Message]:
    return [m for m in connection.sent if m.type == MessageType.DATA]


class PerRemoteSubscriptionTests(SpecTest):

    async def testHostedObservableRefusesASecondConnection(self):
        storage = ObservingStorage(InMemoryStorage())
        await HostedObservable.create(storage, FakeMessageConnection())
        with self.assertRaises(ValueError):
            await HostedObservable.create(storage, FakeMessageConnection())

    async def testRefusedSecondConnectionLeavesTheFirstSubscriptionIntact(self):
        storage, first = await host()
        with self.assertRaises(ValueError):
            await HostedObservableStorage.create(storage, FakeMessageConnection())
        await first.deliver(Message.include(P("x")))
        await storage.acceptValue(Value(1), P("x"), T(1)).wait()
        await settle()
        self.assertEqual(len(updates(first)), 1)

    async def testRemotesWithSeparateObservablesGetOnlyTheirOwnUpdates(self):
        storageA, connA = await host()
        storageB, connB = await host()
        await connA.deliver(Message.include(P("x")))
        await connB.deliver(Message.include(P("y")))

        await storageA.acceptValue(Value(1), P("x"), T(1)).wait()
        await storageA.acceptValue(Value(2), P("y"), T(2)).wait()
        await storageB.acceptValue(Value(3), P("y"), T(3)).wait()
        await storageB.acceptValue(Value(4), P("x"), T(4)).wait()
        await settle()

        self.assertEqual([m.path for m in updates(connA)], [P("x")])
        self.assertEqual([m.path for m in updates(connB)], [P("y")])

    async def testRuleChangesOfOneRemoteDoNotAffectAnother(self):
        storageA, connA = await host()
        storageB, connB = await host()
        await connA.deliver(Message.include(P("x")))
        await connB.deliver(Message.include(P("x")))
        await connA.deliver(Message(type=MessageType.SUBSCRIPTION_DELETION, path=P("x")))

        self.assertFalse(await storageA.isSubscribed(P("x")))
        self.assertTrue(await storageB.isSubscribed(P("x")))
        await storageB.acceptValue(Value(1), P("x"), T(1)).wait()
        await settle()
        self.assertEqual(len(updates(connB)), 1)


class ResponsesAreNotUpdatesTests(SpecTest):

    async def testResponseCompletesTheRequestWithoutReachingTheReceiver(self):
        connection = FakeMessageConnection()
        remote = await RemoteObservableStorage.create(connection)
        collector = Collector()
        await remote.setReceiver(collector)
        await remote.include(P(), None)
        await settle()
        connection.clear()

        task = asyncio.create_task(remote.tree(path=P("a")))
        await settle()
        request = next(m for m in connection.sent if m.type == MessageType.REQUEST)
        await connection.deliver(Message.samples([Sample(1, T(1))], P("a"), request=request.id, totalMessages=1))

        tree = await asyncio.wait_for(task, 1)
        self.assertEqual(values(tree.samples), [1])
        self.assertEqual(collector.received, [])

    async def testUpdateReachesTheReceiverButNotAPendingRequest(self):
        connection = FakeMessageConnection()
        remote = await RemoteObservableStorage.create(connection)
        collector = Collector()
        await remote.setReceiver(collector)
        await remote.include(P(), None)
        task = asyncio.create_task(remote.tree(path=P("a")))
        await settle()

        # An update without id must not complete or contribute to the request
        await connection.deliver(Message.samples([Sample(5, T(5))], P("a")))
        self.assertFalse(task.done())
        self.assertEqual(len(collector.received), 1)
        task.cancel()

    async def testResponseToACancelledRequestIsNotAnUpdate(self):
        connection = FakeMessageConnection()
        remote = await RemoteObservableStorage.create(connection)
        collector = Collector()
        await remote.setReceiver(collector)
        await remote.include(P(), None)
        task = asyncio.create_task(remote.tree(path=P("a")))
        await settle()
        request = next(m for m in connection.sent if m.type == MessageType.REQUEST)
        task.cancel()
        await settle()
        await connection.deliver(Message.samples([Sample(1, T(1))], P("a"), request=request.id, totalMessages=1))
        self.assertEqual(collector.received, [])
