import unittest

from soil.components import (
    Distributor,
    Observable,
    Provider,
    Receiver,
    Requester,
    Subscriber,
)
from soil.composition import CompositeComponent
from soil.data import Path, Sample, SampleTree, Timestamp, Value
from soil.requests import CompletedRequest, Request
from soil.storage.observing import ObservingStorage


def tree(**values: int) -> SampleTree:
    return SampleTree(children={name: SampleTree([Sample(Value(v), Timestamp.fromTimeIntervalSince1970(1))]) for name, v in values.items()})


def number(t: SampleTree, *path: str) -> int | None:
    node = t.existingNode(Path.of(*path))
    if node is None or not node.samples:
        return None
    return node.samples[0].value.value  # type: ignore


class Recorder(Receiver):
    def __init__(self):
        self.accepted: list[tuple[SampleTree, Path]] = []

    def accept(self, tree: SampleTree, path: Path = Path()) -> Request:
        self.accepted.append((tree, path))
        return CompletedRequest()


class Source(Distributor):
    def __init__(self):
        self.receiver: Receiver | None = None

    def setReceiver(self, receiver):
        self.receiver = receiver
        return CompletedRequest()

    async def getReceiver(self):
        return self.receiver


class FixedProvider(Provider):
    def __init__(self, data: SampleTree):
        self.data = data
        self.calls: list[tuple] = []

    async def tree(self, path=Path(), start=None, end=None, depth=None, limitPerNode=None):
        self.calls.append((path, depth))
        node = self.data.existingNode(path)
        return node.tree(start, end, depth, limitPerNode) if node else SampleTree()


class Asker(Requester):
    def __init__(self):
        self.provider: Provider | None = None

    def setProvider(self, provider):
        self.provider = provider
        return CompletedRequest()

    async def getProvider(self):
        return self.provider


class Watcher(Subscriber, Receiver):
    def __init__(self):
        self.observable: Observable | None = None
        self.received: list[tuple[SampleTree, Path]] = []

    def setObservable(self, observable):
        self.observable = observable
        return CompletedRequest()

    async def getObservable(self):
        return self.observable

    def accept(self, tree, path=Path()):
        self.received.append((tree, path))
        return CompletedRequest()


async def makeStorage() -> ObservingStorage:
    from soil.storage.memory import InMemoryStorage
    return ObservingStorage(InMemoryStorage())


class TestMounting(unittest.IsolatedAsyncioTestCase):

    async def test_rejects_invalid_mounts(self):
        composite = CompositeComponent()
        await composite.mount(Path.of("root", "a"), Recorder())
        with self.assertRaises(ValueError):
            await composite.mount(Path(), Recorder())
        with self.assertRaises(ValueError):
            await composite.mount(Path.of("root", "a"), Recorder())
        with self.assertRaises(ValueError):
            await composite.mount(Path.of("root"), Recorder())
        with self.assertRaises(ValueError):
            await composite.mount(Path.of("root", "a", "b"), Recorder())
        with self.assertRaises(ValueError):
            await composite.mount(Path.of("x"), object())
        await composite.mount(Path.of("root", "b"), Recorder())
        self.assertEqual(composite.paths, [Path.of("root", "a"), Path.of("root", "b")])

    async def test_unmount_removes_handles(self):
        composite = CompositeComponent()
        source = Source()
        await composite.mount(Path.of("a"), source)
        self.assertIsNotNone(source.receiver)
        self.assertIs(await composite.unmount(Path.of("a")), source)
        self.assertIsNone(source.receiver)
        self.assertIsNone(await composite.unmount(Path.of("a")))


class TestReceiving(unittest.IsolatedAsyncioTestCase):

    async def test_accept_inside_mount_strips_prefix(self):
        composite = CompositeComponent()
        a, b = Recorder(), Recorder()
        await composite.mount(Path.of("root", "a"), a)
        await composite.mount(Path.of("root", "b"), b)
        t = tree(x=1)
        await composite.accept(t, Path.of("root", "a", "sub"))
        self.assertEqual(len(a.accepted), 1)
        self.assertIs(a.accepted[0][0], t)
        self.assertEqual(a.accepted[0][1], Path.of("sub"))
        self.assertEqual(b.accepted, [])

    async def test_accept_above_mounts_splits_tree(self):
        composite = CompositeComponent()
        a, b = Recorder(), Recorder()
        await composite.mount(Path.of("root", "a"), a)
        await composite.mount(Path.of("root", "b"), b)
        t = SampleTree(children={"a": tree(x=1), "b": tree(y=2), "other": tree(z=3)})
        await composite.accept(t, Path.of("root"))
        self.assertEqual(a.accepted[0][1], Path())
        self.assertEqual(number(a.accepted[0][0], "x"), 1)
        self.assertEqual(number(b.accepted[0][0], "y"), 2)
        await composite.accept(tree(q=1), Path.of("unmounted"))
        self.assertEqual(len(a.accepted), 1)

    async def test_accept_missing_subtree_not_forwarded(self):
        composite = CompositeComponent()
        a = Recorder()
        await composite.mount(Path.of("a"), a)
        await composite.accept(SampleTree(children={"b": tree(x=1)}), Path())
        self.assertEqual(a.accepted, [])


class TestProviding(unittest.IsolatedAsyncioTestCase):

    async def test_tree_inside_mount(self):
        composite = CompositeComponent()
        provider = FixedProvider(tree(x=5))
        await composite.mount(Path.of("root", "a"), provider)
        result = await composite.tree(Path.of("root", "a", "x"))
        self.assertEqual(provider.calls, [(Path.of("x"), None)])
        self.assertEqual(result.samples[0].value.value, 5)

    async def test_tree_above_mounts_merges_with_depth(self):
        composite = CompositeComponent()
        a, b = FixedProvider(tree(x=1)), FixedProvider(tree(y=2))
        await composite.mount(Path.of("root", "a"), a)
        await composite.mount(Path.of("root", "b"), b)
        full = await composite.tree(Path.of("root"))
        self.assertEqual(number(full, "a", "x"), 1)
        self.assertEqual(number(full, "b", "y"), 2)

        # depth 1 below root reaches the mounts (depth 0 inside), but not their children
        limited = await composite.tree(Path.of("root"), depth=1)
        self.assertEqual(a.calls[-1], (Path(), 0))
        self.assertIsNone(number(limited, "a", "x"))

        # depth 0 does not reach the mounts at all
        calls = len(a.calls)
        empty = await composite.tree(Path.of("root"), depth=0)
        self.assertEqual(len(a.calls), calls)
        self.assertTrue(empty.children == {})

    async def test_tree_without_match_is_empty(self):
        composite = CompositeComponent()
        await composite.mount(Path.of("a"), FixedProvider(tree(x=1)))
        result = await composite.tree(Path.of("b"))
        self.assertEqual(result.children, {})


class TestStorage(unittest.IsolatedAsyncioTestCase):

    async def test_roundtrip_and_delete(self):
        composite = CompositeComponent()
        s1, s2 = await makeStorage(), await makeStorage()
        await composite.mount(Path.of("root", "s1"), s1)
        await composite.mount(Path.of("root", "s2"), s2)
        await composite.accept(SampleTree(children={"s1": tree(x=1), "s2": tree(x=2)}), Path.of("root"))
        self.assertEqual(number(await s1.tree(), "x"), 1)
        self.assertEqual(number(await composite.tree(Path.of("root", "s2")), "x"), 2)

        await composite.delete(Path.of("root", "s1", "x"))
        self.assertIsNone(number(await s1.tree(), "x"))
        self.assertEqual(number(await s2.tree(), "x"), 2)

        await composite.delete(Path.of("root"))
        self.assertIsNone(number(await s2.tree(), "x"))


class TestDistributing(unittest.IsolatedAsyncioTestCase):

    async def test_distribute_adds_prefix_and_filters(self):
        composite = CompositeComponent()
        peer = Recorder()
        await composite.setReceiver(peer)
        source = Source()
        await composite.mount(Path.of("root", "a"), source)

        # No subscription: nothing is forwarded
        assert source.receiver is not None
        await source.receiver.accept(tree(x=1), Path.of("p"))
        self.assertEqual(peer.accepted, [])

        await composite.include(Path.of("root", "a"), None)
        await source.receiver.accept(tree(x=1), Path.of("p"))
        self.assertEqual(len(peer.accepted), 1)
        sent, path = peer.accepted[0]
        full = SampleTree()
        full.mergeAtPath(sent, path)
        self.assertEqual(number(full, "root", "a", "p", "x"), 1)

    async def test_rules_are_forwarded_to_observable_children(self):
        composite = CompositeComponent()
        a, b = await makeStorage(), await makeStorage()
        peer = Recorder()
        await composite.setReceiver(peer)
        await composite.mount(Path.of("root", "a"), a)
        await composite.mount(Path.of("root", "b"), b)

        # A rule at the root with depth reaching only the mounts
        await composite.include(Path.of("root"), None)
        self.assertTrue(await a.isSubscribed(Path.of("x")))
        self.assertTrue(await b.isSubscribed(Path.of("x")))

        await composite.exclude(Path.of("root", "b"), None)
        self.assertTrue(await a.isSubscribed(Path.of("x")))
        self.assertFalse(await b.isSubscribed(Path.of("x")))

        # Writes to a child are sent to the peer with the mount path
        await composite.accept(tree(x=1), Path.of("root", "a"))
        await composite.accept(tree(x=1), Path.of("root", "b"))
        self.assertEqual(len(peer.accepted), 1)
        sent, path = peer.accepted[0]
        self.assertEqual(path[:2], Path.of("root", "a"))
        full = SampleTree()
        full.mergeAtPath(sent, Path(path))
        self.assertEqual(number(full, "root", "a", "x"), 1)

    async def test_shallow_rule_does_not_reach_deeper_mounts(self):
        composite = CompositeComponent()
        a = await makeStorage()
        await composite.mount(Path.of("root", "a"), a)
        await composite.include(Path.of("root"), 0)
        self.assertFalse(await a.isSubscribed(Path()))
        await composite.include(Path.of("root"), 1)
        self.assertTrue(await a.isSubscribed(Path()))
        self.assertFalse(await a.isSubscribed(Path.of("x")))
        await composite.deleteRules(Path.of("root"), None)
        self.assertFalse(await a.isSubscribed(Path()))


class TestRequester(unittest.IsolatedAsyncioTestCase):

    async def test_requests_are_prefixed(self):
        composite = CompositeComponent()
        asker = Asker()
        await composite.mount(Path.of("root", "c"), asker)
        assert asker.provider is not None

        with self.assertRaises(RuntimeError):
            await asker.provider.tree(Path.of("x"))

        peer = FixedProvider(SampleTree(children={"root": SampleTree(children={"c": tree(x=7)})}))
        await composite.setProvider(peer)
        result = await asker.provider.tree(Path.of("x"))
        self.assertEqual(peer.calls, [(Path.of("root", "c", "x"), None)])
        self.assertEqual(result.samples[0].value.value, 7)


class TestSubscriber(unittest.IsolatedAsyncioTestCase):

    async def test_subscriptions_are_prefixed(self):
        composite = CompositeComponent()
        watcher = Watcher()
        await composite.mount(Path.of("root", "w"), watcher)
        assert watcher.observable is not None

        with self.assertRaises(RuntimeError):
            await watcher.observable.include(Path(), None)

        peer = await makeStorage()
        await composite.setObservable(peer)
        await watcher.observable.include(Path.of("temp"), None)
        self.assertTrue(await peer.isSubscribed(Path.of("root", "w", "temp", "x")))
        self.assertFalse(await peer.isSubscribed(Path.of("root", "w", "other")))
        self.assertFalse(await peer.isSubscribed(Path.of("temp")))

        # Update from the peer below the mount, delivered as subscription data
        sink = Recorder()
        await watcher.observable.setReceiver(sink)
        await composite.accept(tree(temp=1), Path.of("root", "w"))
        # The watcher is also a Receiver and gets the data itself
        self.assertEqual(len(watcher.received), 1)
        self.assertEqual(watcher.received[0][1], Path())
        # The separate subscription receiver only gets the subscribed part
        self.assertEqual(len(sink.accepted), 1)

        # Removing the component deletes its rules on the peer
        await composite.unmount(Path.of("root", "w"))
        self.assertFalse(await peer.isSubscribed(Path.of("root", "w", "temp", "x")))
        self.assertIsNone(watcher.observable)

    async def test_no_duplicate_when_receiver_is_component(self):
        composite = CompositeComponent()
        watcher = Watcher()
        await composite.mount(Path.of("w"), watcher)
        assert watcher.observable is not None
        await composite.setObservable(await makeStorage())
        await watcher.observable.setReceiver(watcher)
        await watcher.observable.include(Path(), None)
        await composite.accept(tree(x=1), Path.of("w"))
        self.assertEqual(len(watcher.received), 1)


if __name__ == "__main__":
    unittest.main()


class TestUnfiltered(unittest.IsolatedAsyncioTestCase):

    async def test_unfiltered_component_always_sends(self):
        composite = CompositeComponent()
        peer = Recorder()
        await composite.setReceiver(peer)
        filtered, unfiltered = Source(), Source()
        await composite.mount(Path.of("f"), filtered)
        await composite.mount(Path.of("u"), unfiltered, filtered=False)

        assert filtered.receiver is not None and unfiltered.receiver is not None
        await filtered.receiver.accept(tree(x=1), Path.of("p"))
        await unfiltered.receiver.accept(tree(x=1), Path.of("p"))
        self.assertEqual([path for _, path in peer.accepted], [Path.of("u", "p")])

    async def test_unfiltered_without_receiver_is_dropped(self):
        composite = CompositeComponent()
        source = Source()
        await composite.mount(Path.of("u"), source, filtered=False)
        assert source.receiver is not None
        await source.receiver.accept(tree(x=1))


class TestResubscribe(unittest.IsolatedAsyncioTestCase):

    async def test_rules_are_replayed_below_mount(self):
        composite = CompositeComponent()
        a, b = Watcher(), Watcher()
        await composite.mount(Path.of("root", "a"), a)
        await composite.mount(Path.of("root", "b"), b)
        peer = await makeStorage()
        await composite.setObservable(peer)
        assert a.observable is not None and b.observable is not None
        await a.observable.include(Path.of("cmd"), None)
        await a.observable.include(Path.of("tmp"), None)
        await a.observable.deleteRules(Path.of("tmp"), None)
        await b.observable.include(Path.of("cmd"), 0)

        # A new peer does not know any rule
        fresh = await makeStorage()
        await composite.setObservable(fresh)
        self.assertFalse(await fresh.isSubscribed(Path.of("root", "a", "cmd")))
        await composite.resubscribe()
        self.assertTrue(await fresh.isSubscribed(Path.of("root", "a", "cmd", "x")))
        self.assertFalse(await fresh.isSubscribed(Path.of("root", "a", "tmp")))
        self.assertTrue(await fresh.isSubscribed(Path.of("root", "b", "cmd")))
        self.assertFalse(await fresh.isSubscribed(Path.of("root", "b", "cmd", "x")))

        # Repeating is idempotent
        await composite.resubscribe()
        self.assertTrue(await fresh.isSubscribed(Path.of("root", "a", "cmd")))

    async def test_requires_observable(self):
        with self.assertRaises(RuntimeError):
            await CompositeComponent().resubscribe()
