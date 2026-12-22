from asyncio import gather
from collections.abc import Awaitable
from dataclasses import dataclass
from typing import override

from ..components import (
    Distributor,
    Observable,
    ObservableStorage,
    Provider,
    Receiver,
    Requester,
    Storage,
    Subscriber,
)
from ..data import Path, SampleTree, Timestamp
from ..requests import AsyncRequest, CompletedRequest, Request
from ..subscriptions import SubscriptionTree

# MARK: - Path-adjusting handles for the mounted components


class _PrefixReceiver(Receiver):
    """
    The receiver given to a mounted distributor.

    Data is sent below the mount path. If the component is filtered, then it is
    forwarded to the distribution of the composite, which applies the subscription rules of the peer.
    Otherwise it is sent directly to the receiver of the composite.
    """

    def __init__(self, composite: 'CompositeComponent', mount: Path, filtered: bool):
        self._composite = composite
        self._mount = mount
        self._filtered = filtered

    @override
    def accept(self, tree: SampleTree, path: Path = Path()) -> Request:
        if self._filtered:
            return self._composite.distribute(tree, self._mount + path)

        receiver = self._composite._receiver
        if receiver is None:
            return CompletedRequest()
        return receiver.accept(tree, self._mount + path)


class _PrefixProvider(Provider):
    """
    The provider given to a mounted requester.

    Requests are forwarded to the provider of the composite below the mount path.
    """

    def __init__(self, composite: 'CompositeComponent', mount: Path):
        self._composite = composite
        self._mount = mount

    @override
    async def tree(
        self,
        path: Path = Path(),
        start: Timestamp | None = None,
        end: Timestamp | None = None,
        depth: int | None = None,
        limitPerNode: int | None = None,
    ) -> SampleTree:
        provider = self._composite._provider
        if provider is None:
            raise RuntimeError("The composite has no provider to request data from")
        # The result is relative to the requested path, so it needs no adjustment
        return await provider.tree(self._mount + path, start, end, depth, limitPerNode)


class _PrefixObservable(Observable):
    """
    The observable given to a mounted subscriber.

    The component manages its own subscription rules (relative to its mount path),
    and the composite applies them with the mount path to the observable of the composite.
    Data received from the peer below the mount path is delivered to the receiver
    set on this object, after being reduced to the rules of the subscriber.
    """

    def __init__(self, composite: 'CompositeComponent', mount: Path):
        self._composite = composite
        self._mount = mount
        self._subscriptions = SubscriptionTree()
        self._receiver: Receiver | None = None
        self._rules: list[tuple[str, Path, int | None]] = []
        """ The rules made by the component in order, to repeat them for a new connection """

    @property
    def rules(self) -> list[tuple[str, Path, int | None]]:
        """ The effective rule changes ("include", "exclude" or "delete") of the component, in order. """
        return list(self._rules)

    async def resubscribe(self) -> None:
        """ Delete the rules of the component on the peer, and apply all its rules again. """
        peer = self._peer()
        await peer.deleteRules(self._mount, None)
        for kind, path, depth in self._rules:
            match kind:
                case "include":
                    await peer.include(self._mount + path, depth)
                case "exclude":
                    await peer.exclude(self._mount + path, depth)
                case _:
                    await peer.deleteRules(self._mount + path, depth)

    def _peer(self) -> Observable:
        observable = self._composite._observable
        if observable is None:
            raise RuntimeError("The composite has no observable to subscribe to")
        return observable

    @override
    def setReceiver(self, receiver: Receiver | None) -> Request:
        self._receiver = receiver
        return CompletedRequest()

    @override
    async def getReceiver(self) -> Receiver | None:
        return self._receiver

    @override
    def include(self, path: Path, depth: int | None) -> Request:
        peer = self._peer()
        self._subscriptions.include(path, depth)
        self._rules.append(("include", Path(path), depth))
        return peer.include(self._mount + path, depth)

    @override
    def exclude(self, path: Path, depth: int | None) -> Request:
        peer = self._peer()
        self._subscriptions.exclude(path, depth)
        self._rules.append(("exclude", Path(path), depth))
        return peer.exclude(self._mount + path, depth)

    @override
    def deleteRules(self, path: Path, depth: int | None) -> Request:
        peer = self._peer()
        self._subscriptions.deleteRules(path, depth)
        if depth is None:
            # Everything below the path is gone, so earlier rules there don't need to be repeated
            self._rules = [rule for rule in self._rules if not rule[1].hasPrefix(path)]
        else:
            self._rules.append(("delete", Path(path), depth))
        return peer.deleteRules(self._mount + path, depth)

    @override
    async def isSubscribed(self, path: Path) -> bool:
        return self._subscriptions.isSubscribed(path)

    @override
    async def reduce(self, tree: SampleTree, path: Path) -> SampleTree | None:
        return self._subscriptions.reduce(tree, path)


@dataclass(eq=False)
class _Mount:
    """A mounted component with the handles that were given to it."""

    path: Path
    component: object
    receiver: Receiver | None
    provider: Provider | None
    storage: Storage | None
    observable: Observable | None
    distributor: Distributor | None
    requester: Requester | None
    subscriber: Subscriber | None
    prefixReceiver: _PrefixReceiver
    prefixProvider: _PrefixProvider
    prefixObservable: _PrefixObservable
    filtered: bool


@dataclass(frozen=True)
class _Target:
    """The part of an operation that applies to a single mounted component."""

    mount: _Mount

    path: Path
    """ The path of the operation in the component """

    depth: int | None
    """ The remaining depth of the operation in the component """

    relative: Path
    """ The path of the component below the path of the operation (empty if the path is inside the component) """


# MARK: - Composite


class CompositeComponent(ObservableStorage, Requester, Subscriber):
    """
    A component that is composed of several other components.

    Each component is mounted at a path (e.g. `root/comp1`). Towards the single component
    that the composite is connected to (the peer), all data of the mounted component lives below
    that path, while the mounted component only sees paths relative to its mount path.
    The composite proxies all interactions in both directions, and adjusts the paths:

    Peer to mounted component (the composite is a `Receiver`, `Provider`, `Storage` and `Observable`):
    - `accept()` is forwarded to the `Receiver` of the component that contains the path.
      For a path above mount paths, the tree is split, and each part is forwarded.
      Data that is not below any mount path is dropped.
    - `tree()` and `delete()` are routed in the same way to `Provider` and `Storage` components.
      For a path above mount paths, the results of all affected components are merged.
    - `include()`, `exclude()` and `deleteRules()` are applied to the subscription rules of
      the composite, and forwarded to the `Observable` components that they affect.

    Mounted component to peer:
    - A `Distributor` gets a receiver which sends data below its mount path through `distribute()`
      of the composite. The data is reduced to the subscription rules of the composite, and sent to
      the receiver of the composite (`setReceiver()`). If it is mounted with `filtered=False`, then the
      data is always sent to the receiver of the composite (e.g. for telemetry).
    - A `Requester` gets a provider that requests data below its mount path
      from the provider of the composite (`setProvider()`).
    - A `Subscriber` gets an observable that manages rules below its mount path
      on the observable of the composite (`setObservable()`), and receives matching data that
      the peer sends to the composite. Its receiver receives data once, even if it is also
      a `Receiver` of the same component.

    Mount paths must not be empty, and must not overlap (one being the prefix of another).
    A component can implement any of the roles `Receiver`, `Provider`, `Storage`, `Distributor`,
    `Observable`, `Requester` and `Subscriber`, but at least one.

    Notes:
    - To connect the composite to a peer, give it a receiver, and optionally a provider and observable
      of the peer. Use `setReceiver()`, `setProvider()` and `setObservable()` for this.
    - `setObservable()` only forwards the rules of mounted subscribers, it does not register the
      composite for the data. If the peer is accessed through a `RemoteObservableStorage` (`remote`),
      then also call `remote.setReceiver(composite)`, or mounted subscribers receive nothing.
      This is not needed with a `BidirectionalObservableStorage` of the composite, which already
      passes data of the peer to the composite.
    - Subscription rules of the peer that were made before a component is mounted are not
      forwarded to that component, so mount components before the peer subscribes.
      The composite still filters data of such components with the rules.
    - The rules of mounted subscribers are remembered. After the connection to the peer was
      replaced, `resubscribe()` applies them again.
    - Applications must prevent echo loops, e.g. data from the peer that a mounted component
      distributes right away to a peer that has subscribed to the data.
    """

    def __init__(self) -> None:
        self._mounts: list[_Mount] = []
        """ The mounted components """

        self._subscriptions = SubscriptionTree()
        """ The subscription rules of the peer, for the paths of the composite """

        self._receiver: Receiver | None = None
        """ The receiver of data that the mounted components distribute """

        self._provider: Provider | None = None
        """ The provider that mounted requesters request data from """

        self._observable: Observable | None = None
        """ The observable that mounted subscribers subscribe to """

    # MARK: Mounting

    @property
    def paths(self) -> list[Path]:
        """ The mount paths of the mounted components. """
        return [Path(mount.path) for mount in self._mounts]

    def component(self, path: Path) -> object | None:
        """
        Get the component that is mounted at a path.

        Parameters
        ----------
        path: Path
            The exact mount path

        Returns
        -------
        object | None
            The component, if there is one at the path.
        """
        mount = self._mountAt(path)
        return mount.component if mount is not None else None

    async def mount(self, path: Path, component: object, filtered: bool = True) -> None:
        """
        Composite a component at a path.

        The role-specific handles are set on the component, so that its interactions
        are proxied with the path.

        Parameters
        ----------
        path: Path
            The path of the component below the root of the composite.
        component: object
            The component to composite. It must implement at least one of the component roles.
        filtered: bool
            Whether data that the component distributes is reduced to the subscription rules
            of the peer (default). If `False`, then it is always sent to the receiver of the composite,
            e.g. for telemetry that is sent without being requested.

        Raises
        ------
        ValueError
            If the path is empty, overlaps with the path of another component,
            or if the component has no role.
        """
        path = Path(path)
        if path.isEmpty:
            raise ValueError("The mount path must not be empty")
        for other in self._mounts:
            if path.hasPrefix(other.path) or other.path.hasPrefix(path):
                raise ValueError(f"The mount path {list(path)} overlaps with {list(other.path)}")

        mount = _Mount(
            path=path,
            component=component,
            receiver=component if isinstance(component, Receiver) else None,
            provider=component if isinstance(component, Provider) else None,
            storage=component if isinstance(component, Storage) else None,
            observable=component if isinstance(component, Observable) else None,
            distributor=component if isinstance(component, Distributor) else None,
            requester=component if isinstance(component, Requester) else None,
            subscriber=component if isinstance(component, Subscriber) else None,
            prefixReceiver=_PrefixReceiver(self, path, filtered),
            prefixProvider=_PrefixProvider(self, path),
            prefixObservable=_PrefixObservable(self, path),
            filtered=filtered,
        )
        if not any((
            mount.receiver, mount.provider, mount.distributor, mount.requester, mount.subscriber,
        )):
            raise ValueError("The component implements none of the component roles")

        self._mounts.append(mount)

        if mount.distributor is not None:
            await mount.distributor.setReceiver(mount.prefixReceiver)
        if mount.requester is not None:
            await mount.requester.setProvider(mount.prefixProvider)
        if mount.subscriber is not None:
            await mount.subscriber.setObservable(mount.prefixObservable)

    async def unmount(self, path: Path) -> object | None:
        """
        Stop mounting the component at a path.

        The handles are removed from the component, and the subscription rules that it made
        are deleted. The subscription rules of the peer for the path are kept.

        Parameters
        ----------
        path: Path
            The exact mount path.

        Returns
        -------
        object | None
            The component that was removed, or `None` if there was no component at the path.
        """
        mount = self._mountAt(path)
        if mount is None:
            return None
        self._mounts.remove(mount)

        if mount.distributor is not None:
            await mount.distributor.setReceiver(None)
        if mount.requester is not None:
            await mount.requester.setProvider(None)
        if mount.subscriber is not None:
            await mount.subscriber.setObservable(None)
            if self._observable is not None:
                await self._observable.deleteRules(mount.path, None)
        return mount.component

    def _mountAt(self, path: Path) -> _Mount | None:
        for mount in self._mounts:
            if mount.path == path:
                return mount
        return None

    def _targets(self, path: Path, depth: int | None = None) -> list[_Target]:
        """
        Find the mounted components that an operation for a path and depth applies to.

        These are the component that contains the path, or the components below the path
        that are reached by the depth.
        """
        targets: list[_Target] = []
        for mount in self._mounts:
            if path.hasPrefix(mount.path):
                targets.append(_Target(mount, path.removingPrefix(mount.path), depth, Path()))
            elif mount.path.hasPrefix(path):
                relative = mount.path.dropFirst(path.size)
                if depth is not None and depth < relative.size:
                    continue
                remaining = None if depth is None else depth - relative.size
                targets.append(_Target(mount, Path(), remaining, relative))
        return targets

    # MARK: Peer connection

    @override
    def setReceiver(self, receiver: Receiver | None) -> Request:
        """ Set the receiver (of the peer) for data that the mounted components distribute. """
        self._receiver = receiver
        return CompletedRequest()

    @override
    async def getReceiver(self) -> Receiver | None:
        return self._receiver

    @override
    def setProvider(self, provider: Provider | None) -> Request:
        """ Set the provider (of the peer) that mounted requesters request data from. """
        self._provider = provider
        return CompletedRequest()

    @override
    async def getProvider(self) -> Provider | None:
        return self._provider

    @override
    def setObservable(self, observable: Observable | None) -> Request:
        """ Set the observable (of the peer) that mounted subscribers subscribe to. """
        self._observable = observable
        return CompletedRequest()

    @override
    async def getObservable(self) -> Observable | None:
        return self._observable

    async def resubscribe(self) -> None:
        """
        Apply the subscription rules of all mounted subscribers to the observable of the composite again.

        Call this when the connection to the peer was replaced (e.g. in `ReconnectingConnection.onOpen()`),
        because the new peer does not know the subscriptions that were made on the previous connection.
        The rules of each subscriber below its mount path are deleted first, so it can be repeated.

        Raises
        ------
        RuntimeError
            If the composite has no observable.
        """
        if self._observable is None:
            raise RuntimeError("The composite has no observable to subscribe to")
        for mount in list(self._mounts):
            if mount.subscriber is not None:
                await mount.prefixObservable.resubscribe()

    # MARK: Receiver

    @override
    def accept(self, tree: SampleTree, path: Path = Path()) -> Request:
        """
        Forward a tree to the mounted components that it applies to.

        Samples of nodes that are above the mount paths, or not below any mount path, are dropped.
        """
        async def accept() -> None:
            work: list[Awaitable[None]] = []
            for target in self._targets(path):
                subtree = tree.existingNode(target.relative)
                if subtree is None:
                    continue
                mount = target.mount
                if mount.receiver is not None:
                    work.append(mount.receiver.accept(subtree, target.path).wait())

                # The data could be a subscription update.
                # The component already has the data, if it is its own receiver.
                subscription = mount.prefixObservable
                if mount.subscriber is not None and subscription._receiver is not mount.receiver:
                    work.append(subscription.distribute(subtree, target.path).wait())
            await gather(*work)

        return AsyncRequest(accept())

    # MARK: Provider

    @override
    async def tree(
        self,
        path: Path = Path(),
        start: Timestamp | None = None,
        end: Timestamp | None = None,
        depth: int | None = None,
        limitPerNode: int | None = None,
    ) -> SampleTree:
        """
        Read a tree from the mounted components.

        If the path is above mount paths, then the trees of all components that are
        reached by the depth are merged. Nodes above the mount paths have no samples.
        """
        targets = [target for target in self._targets(path, depth) if target.mount.provider is not None]
        trees = await gather(*(
            target.mount.provider.tree(target.path, start, end, target.depth, limitPerNode)  # type: ignore[union-attr]
            for target in targets
        ))

        result = SampleTree()
        for target, tree in zip(targets, trees, strict=True):
            if target.relative.isEmpty:
                return tree
            result.mergeAtPath(tree, target.relative)
        return result

    # MARK: Storage

    @override
    def delete(
        self,
        path: Path = Path(),
        start: Timestamp | None = None,
        end: Timestamp | None = None,
        depth: int | None = None,
        count: int | None = None,
    ) -> Request:
        """
        Delete data in the mounted storages.

        If the path is above mount paths, then all storages that are reached by the depth
        delete the data in their tree.
        """
        async def delete() -> None:
            work: list[Awaitable[None]] = []
            for target in self._targets(path, depth):
                storage = target.mount.storage
                if storage is None:
                    continue
                if count is None:
                    work.append(storage.delete(target.path, start, end, target.depth).wait())
                else:
                    work.append(storage.delete(target.path, start, end, target.depth, count).wait())
            await gather(*work)

        return AsyncRequest(delete())

    # MARK: Observable

    @override
    def include(self, path: Path, depth: int | None) -> Request:
        """ Include a path in the subscription, and forward the rule to the affected observables. """
        self._subscriptions.include(path, depth)
        return self._forward(path, depth, lambda observable, p, d: observable.include(p, d))

    @override
    def exclude(self, path: Path, depth: int | None) -> Request:
        """ Exclude a path from the subscription, and forward the rule to the affected observables. """
        self._subscriptions.exclude(path, depth)
        return self._forward(path, depth, lambda observable, p, d: observable.exclude(p, d))

    @override
    def deleteRules(self, path: Path, depth: int | None) -> Request:
        """ Delete subscription rules, and forward the deletion to the affected observables. """
        self._subscriptions.deleteRules(path, depth)
        return self._forward(path, depth, lambda observable, p, d: observable.deleteRules(p, d))

    def _forward(self, path: Path, depth: int | None, apply) -> Request:
        async def forward() -> None:
            work: list[Awaitable[None]] = []
            for target in self._targets(path, depth):
                observable = target.mount.observable
                if observable is not None:
                    work.append(apply(observable, target.path, target.depth).wait())
            await gather(*work)

        return AsyncRequest(forward())

    @override
    async def isSubscribed(self, path: Path) -> bool:
        return self._subscriptions.isSubscribed(path)

    @override
    async def reduce(self, tree: SampleTree, path: Path) -> SampleTree | None:
        return self._subscriptions.reduce(tree, path)
