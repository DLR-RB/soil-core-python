"""Both sides of one connection host a storage and access the other."""

import asyncio

from soil.connection import BidirectionalObservableStorage
from soil.data import Path, SampleTree, Value
from soil.messaging import Message, MessageReceiver
from soil.requests import CompletedRequest
from soil.storage import InMemoryStorage, ObservingStorage

from .helpers import FakeMessageConnection, P, SpecTest, T, settle, values
from .test_observing import Collector


class LinkedConnection(FakeMessageConnection):
    """ Delivers sent messages to the receiver of the linked connection. """

    def __init__(self) -> None:
        super().__init__()
        self.peer: 'LinkedConnection | None' = None

    def send(self, message: Message):
        assert self.peer is not None
        peer = self.peer

        async def _deliver():
            await asyncio.sleep(0)
            if peer.receiver is not None:
                await peer.receiver.acceptMessage(message).wait()

        asyncio.ensure_future(_deliver())
        return CompletedRequest()


def linkedPair() -> tuple[LinkedConnection, LinkedConnection]:
    a, b = LinkedConnection(), LinkedConnection()
    a.peer, b.peer = b, a
    return a, b


class BidirectionalTests(SpecTest):

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.storageA = ObservingStorage(InMemoryStorage())
        self.storageB = ObservingStorage(InMemoryStorage())
        a, b = linkedPair()
        self.a = await BidirectionalObservableStorage.create(self.storageA, a)
        self.b = await BidirectionalObservableStorage.create(self.storageB, b)

    async def testBothSidesSendData(self):
        await self.a.remote.acceptValue(Value(1), P("toB"), T(1)).wait()
        await self.b.remote.acceptValue(Value(2), P("toA"), T(1)).wait()
        await settle()
        self.assertEqual(values(await self.storageB.samples(P("toB"))), [1])
        self.assertEqual(values(await self.storageA.samples(P("toA"))), [2])

    async def testBothSidesRequestData(self):
        await self.storageA.acceptValue(Value("a"), P("x"), T(1)).wait()
        await self.storageB.acceptValue(Value("b"), P("y"), T(1)).wait()
        self.assertEqual(values(await self.b.remote.samples(P("x"))), ["a"])
        self.assertEqual(values(await self.a.remote.samples(P("y"))), ["b"])

    async def testBothSidesDelete(self):
        await self.storageA.acceptValue(Value("a"), P("x"), T(1)).wait()
        await self.storageB.acceptValue(Value("b"), P("y"), T(1)).wait()
        await self.b.remote.delete(P("x")).wait()
        await self.a.remote.delete(P("y")).wait()
        await settle()
        self.assertEqual(await self.storageA.samples(P("x")), [])
        self.assertEqual(await self.storageB.samples(P("y")), [])

    async def testBothSidesSubscribe(self):
        collectorA, collectorB = Collector(), Collector()
        await self.a.remote.setReceiver(collectorA)
        await self.b.remote.setReceiver(collectorB)
        await self.a.remote.include(P("fromB"), None)
        await self.b.remote.include(P("fromA"), None)
        await settle()

        await self.storageA.acceptValue(Value(1), P("fromA"), T(1)).wait()
        await self.storageB.acceptValue(Value(2), P("fromB"), T(1)).wait()
        await settle()

        self.assertEqual([p for p, _ in collectorB.received], [P("fromA")])
        self.assertEqual([p for p, _ in collectorA.received], [P("fromB")])
