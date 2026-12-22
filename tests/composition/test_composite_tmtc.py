"""
A TM/TC setup: two devices are mounted in one `CompositeComponent`, which is connected to a
control component (C) over a single connection.

- C writes commands to `root/<device>/cmd/...`, which the device has subscribed to.
- The device publishes responses and telemetry, which are sent to C.
"""

import unittest

from soil.components import Distributor, Observable, Receiver, Subscriber
from soil.composition import CompositeComponent
from soil.connection import BidirectionalObservableStorage
from soil.data import Path, SampleTree, Value
from soil.requests import CompletedRequest, Request
from soil.storage import InMemoryStorage, ObservingStorage
from tests.spec.helpers import SpecTest, T, settle, values
from tests.spec.test_bidirectional import linkedPair


class Device(Subscriber, Distributor, Receiver):
    """Subscribes to its commands, answers them, and sends telemetry."""

    def __init__(self) -> None:
        self.observable: Observable | None = None
        self.receiver: Receiver | None = None
        self.commands: list[tuple[Path, object]] = []

    # Subscriber
    def setObservable(self, observable: Observable | None) -> Request:
        self.observable = observable
        if observable is not None:
            return observable.setReceiver(self)
        return CompletedRequest()

    async def getObservable(self) -> Observable | None:
        return self.observable

    # Distributor
    def setReceiver(self, receiver: Receiver | None) -> Request:
        self.receiver = receiver
        return CompletedRequest()

    async def getReceiver(self) -> Receiver | None:
        return self.receiver

    # Receiver: a command arrives at `cmd/<id>`
    def accept(self, tree: SampleTree, path: Path = Path()) -> Request:
        sample = tree.newestSample
        if sample is not None and len(path) == 2 and path[0] == "cmd":
            self.commands.append((path, sample.value.value))
            return self.distribute(SampleTree.ofValue(Value("done"), T(2)), Path.of("resp", path[1]))
        return CompletedRequest()

    def telemetry(self, value: float) -> Request:
        return self.distribute(SampleTree.ofValue(Value(value), T(1)), Path.of("tm"))


class TmTcTests(SpecTest):

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.composite = CompositeComponent()
        self.a, self.b = Device(), Device()
        await self.composite.mount(Path.of("root", "A"), self.a, filtered=False)  # sends TM on its own
        await self.composite.mount(Path.of("root", "B"), self.b)  # sends only what C subscribed to

        self.storageC = ObservingStorage(InMemoryStorage())
        connectionC, connectionHost = linkedPair()
        self.c = await BidirectionalObservableStorage.create(self.storageC, connectionC)
        self.link = await BidirectionalObservableStorage.create(self.composite, connectionHost)
        await self.composite.setObservable(self.link.remote)
        await self.composite.setProvider(self.link.remote)

    async def command(self, device: str, id: str, value: int) -> None:
        await self.storageC.acceptValue(Value(value), Path.of("root", device, "cmd", id), T(1)).wait()
        await settle()

    async def testCommandsReachOnlyTheirDevice(self):
        assert self.a.observable is not None and self.b.observable is not None
        await self.a.observable.include(Path.of("cmd"), None)
        await self.b.observable.include(Path.of("cmd"), None)
        await settle()

        await self.command("A", "1", 10)
        self.assertEqual(self.a.commands, [(Path.of("cmd", "1"), 10)])
        self.assertEqual(self.b.commands, [])

        await self.command("B", "7", 20)
        self.assertEqual(self.b.commands, [(Path.of("cmd", "7"), 20)])
        self.assertEqual(len(self.a.commands), 1)

    async def testCommandsOutsideTheSubscriptionAreNotDelivered(self):
        assert self.a.observable is not None
        await self.a.observable.include(Path.of("cmd"), None)
        await settle()
        await self.storageC.acceptValue(Value(1), Path.of("root", "A", "other"), T(1)).wait()
        await settle()
        self.assertEqual(self.a.commands, [])

    async def testResponsesAndTelemetryReachC(self):
        assert self.a.observable is not None
        await self.a.observable.include(Path.of("cmd"), None)
        await settle()

        # Response to a command, and telemetry without any subscription of C
        await self.command("A", "1", 10)
        await self.a.telemetry(21.5)
        await settle()
        self.assertEqual(values(await self.storageC.samples(Path.of("root", "A", "resp", "1"))), ["done"])
        self.assertEqual(values(await self.storageC.samples(Path.of("root", "A", "tm"))), [21.5])

    async def testFilteredDeviceSendsOnlyWhatCSubscribed(self):
        await self.b.telemetry(1.0)
        await settle()
        self.assertEqual(await self.storageC.samples(Path.of("root", "B", "tm")), [])

        # C subscribes to the telemetry of B through the composite
        await self.c.remote.include(Path.of("root", "B", "tm"), None)
        await settle()
        await self.b.telemetry(2.0)
        await settle()
        self.assertEqual(values(await self.storageC.samples(Path.of("root", "B", "tm"))), [2.0])

        # The subscription is not shared with A
        self.assertFalse(await self.composite.isSubscribed(Path.of("root", "A", "tm")))

    async def testCommandsAfterLosingSubscriptions(self):
        assert self.a.observable is not None
        await self.a.observable.include(Path.of("cmd"), None)
        await settle()

        # A new connection to C does not know the subscriptions
        await self.storageC.deleteRules(Path(), None)
        await self.command("A", "1", 10)
        self.assertEqual(self.a.commands, [])

        await self.composite.resubscribe()
        await settle()
        await self.command("A", "2", 11)
        self.assertEqual(self.a.commands, [(Path.of("cmd", "2"), 11)])


if __name__ == "__main__":
    unittest.main()
