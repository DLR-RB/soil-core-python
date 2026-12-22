import asyncio

from soil.components import Connection
from soil.connection import (
    BidirectionalObservableStorage,
    HostedObservable,
    HostedObservableStorage,
    HostedStorage,
    RemoteDataConnection,
    RemoteObservable,
    RemoteObservableStorage,
    RemoteStorage,
)
from soil.requests import CompletedRequest
from soil.storage import InMemoryStorage, ObservingStorage

from .helpers import FakeMessageConnection, P, SpecTest, settle


class CallbackConnection(FakeMessageConnection):
    """ Executes the onClose callback when the connection is closed """

    callback = None

    def close(self):
        self.open = False
        if self.callback is not None:
            self.callback()
        return CompletedRequest()

    def onClose(self, perform):
        self.callback = perform
        return CompletedRequest()


FACTORIES = [
    lambda c, s: HostedStorage.create(s, c),
    lambda c, s: HostedObservable.create(s, c),
    lambda c, s: HostedObservableStorage.create(s, c),
    lambda c, s: RemoteStorage.create(c),
    lambda c, s: RemoteObservable.create(c),
    lambda c, s: RemoteObservableStorage.create(c),
    lambda c, s: BidirectionalObservableStorage.create(s, c),
    lambda c, s: RemoteDataConnection.create(c),
]


class TestConnectionLifecycle(SpecTest):

    async def test_allAdaptersShareTheConnectionLifecycle(self):
        for factory in FACTORIES:
            connection = CallbackConnection()
            memory = InMemoryStorage()
            storage = ObservingStorage(memory)
            adapter = await factory(connection, storage)
            with self.subTest(type(adapter).__name__):
                self.assertIsInstance(adapter, Connection)
                self.assertIs(adapter.connection, connection)
                closed = []
                await adapter.onClose(lambda: closed.append(True))
                self.assertTrue(await adapter.isOpen())

                await adapter.close()

                self.assertFalse(await adapter.isOpen())
                self.assertEqual(closed, [True])
                # Closing again has no effect, and does not fail
                await adapter.close()
            # The local storage belongs to the caller, so closing does not stop it
            await storage.shutdown()
            await memory.shutdown()

    async def test_closingFailsPendingRequests(self):
        for factory in (
            lambda c, s: RemoteStorage.create(c),
            lambda c, s: RemoteObservableStorage.create(c),
            lambda c, s: BidirectionalObservableStorage.create(s, c),
        ):
            connection = FakeMessageConnection()
            memory = InMemoryStorage()
            storage = ObservingStorage(memory)
            adapter = await factory(connection, storage)
            remote = getattr(adapter, "remote", adapter)
            with self.subTest(type(adapter).__name__):
                pending = asyncio.create_task(remote.tree(P("a")))
                await settle()
                self.assertFalse(pending.done())

                await adapter.close()

                with self.assertRaises(ConnectionError):
                    await asyncio.wait_for(pending, 1)
                with self.assertRaises(ConnectionError):
                    await asyncio.wait_for(remote.tree(P("a")), 1)
            await storage.shutdown()
            await memory.shutdown()

