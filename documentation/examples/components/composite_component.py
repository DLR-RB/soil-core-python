"""
Example: Component Composite

Demonstrates how a `CompositeComponent` combines several components into one, so
that a single peer can interact with all of them. Each component is mounted at
a path (e.g. `root > weather`). The composite adjusts the paths of all interactions:
the peer sees the components below their mount paths, while each component only
sees paths relative to itself.

The example combines three components:

- a storage at `root > weather` (a receiver, provider, storage, and observable),
- a thermometer at `root > sensor` (a distributor that sends data on its own),
- a calibrator at `root > calibration` (a requester that asks for data).

The peer is simulated with a collecting receiver and an in-memory storage.
"""

import asyncio

from soil.components import Distributor, Receiver, Requester
from soil.components.provider import Provider
from soil.composition import CompositeComponent
from soil.data import Path, SampleTree, Value
from soil.requests import CompletedRequest, Request
from soil.storage import InMemoryStorage
from soil.storage.observing import ObservingStorage


class Thermometer(Distributor):
    """A component that distributes measurements without being asked."""

    def __init__(self) -> None:
        self._receiver: Receiver | None = None

    def setReceiver(self, receiver: Receiver | None) -> Request:
        self._receiver = receiver
        return CompletedRequest()

    async def getReceiver(self) -> Receiver | None:
        return self._receiver

    async def measure(self, celsius: float) -> None:
        # The path is relative to the component: `temperature`
        await self.distribute(
            SampleTree.ofValue(Value(celsius)), Path.of("temperature")
        )


class Calibrator(Requester):
    """A component that requests its configuration from the peer."""

    def __init__(self) -> None:
        self._provider: Provider | None = None

    def setProvider(self, provider: Provider | None) -> Request:
        self._provider = provider
        return CompletedRequest()

    async def getProvider(self) -> Provider | None:
        return self._provider

    async def loadOffset(self) -> float | None:
        assert self._provider is not None
        # The path is relative to the component: `offset`
        value = await self._provider.currentValue(Path.of("offset"))
        return value.value if value is not None else None  # type: ignore[return-value]


class Collector(Receiver):
    """The receiver of the peer, printing everything it gets."""

    def accept(self, tree: SampleTree, path: Path = Path()) -> Request:
        sample = tree.newestSample
        if sample is not None:
            print(f"Peer received {list(path)}: {sample.value.value}")
        return CompletedRequest()


async def main():
    composite = CompositeComponent()

    weather = ObservingStorage(InMemoryStorage())
    thermometer = Thermometer()
    calibrator = Calibrator()
    await composite.mount(Path.of("root", "weather"), weather)
    await composite.mount(Path.of("root", "sensor"), thermometer)
    await composite.mount(Path.of("root", "calibration"), calibrator)

    # Connect the composite to the peer: the peer's receiver gets distributed data,
    # and its provider answers the requests of mounted components.
    peer = InMemoryStorage()
    await composite.setReceiver(Collector())
    await composite.setProvider(peer)

    # The peer stores data in the weather storage through the composite.
    await composite.accept(
        SampleTree.ofValue(Value(63)), Path.of("root", "weather", "humidity")
    ).wait()

    # The weather storage itself only sees `humidity`.
    print(f"Weather storage: {(await weather.currentValue(Path.of('humidity'))).value}")  # type: ignore[union-attr]

    # The peer reads everything below the root, with the mount paths added.
    everything = await composite.tree(Path.of("root"))
    for path, node in everything.nodesBelow(Path()):
        if node.samples:
            print(f"Peer read {list(path)}: {node.samples[0].value.value}")

    # Mounted distributors are filtered by the subscription of the peer.
    await thermometer.measure(20.0)  # dropped: nobody subscribed
    await composite.include(Path.of("root", "sensor"), None)
    await thermometer.measure(21.5)  # reaches the peer at root > sensor > temperature

    # A mounted requester asks the peer; its path gets the mount path prepended.
    await peer.accept(
        SampleTree.ofValue(Value(0.5)), Path.of("root", "calibration", "offset")
    ).wait()
    print(f"Calibrator loaded offset: {await calibrator.loadOffset()}")


if __name__ == "__main__":
    asyncio.run(main())
