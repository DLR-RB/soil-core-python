from asyncio import gather
from typing import override

from ..components import ObservableStorage
from ..messaging import Message, MessageConnection, MessageReceiver, MessageType
from ..requests import AsyncRequest, Request
from ._connection_adapter import ConnectionAdapter
from .hosted_observable import HostedObservable
from .hosted_observable_storage import HostedObservableStorage
from .hosted_storage import HostedStorage
from .remote_observable import RemoteObservable
from .remote_observable_storage import RemoteObservableStorage
from .remote_storage import RemoteStorage


class BidirectionalObservableStorage(MessageReceiver, ConnectionAdapter):
    """
    Use a single connection to both host a local storage and access the
    storage of the remote peer.

    Both sides of the connection create a ``BidirectionalObservableStorage``.
    Each side can then send data to, request data from, delete data in, and
    subscribe to data of the other side, through ``remote``, while the other
    side can do the same with the local storage passed to ``create()``.

    Incoming messages are distributed as follows:

    - Requests, deletions and subscription messages are commands from the
      peer, and are processed by the hosted local storage.
    - Data messages with an ``id`` are responses to requests made through
      ``remote``.
    - Data messages without an ``id`` are either data that the peer writes
      to the local storage, or updates of subscriptions made through
      ``remote``. Since both cannot be told apart, such messages are given to
      both the hosted storage and the subscription receiver of ``remote``.

    Note:
        Applications must prevent echo loops (e.g. data received through a
        subscription being written to a storage that the peer is subscribed
        to), and must not send unsolicited data messages with an ``id``.
    """

    def __init__(
        self,
        hosted: HostedObservableStorage,
        remote: RemoteObservableStorage,
        remoteObservable: RemoteObservable,
        remoteStorage: RemoteStorage,
    ):
        self._hosted = hosted
        """ The local storage exposed to the peer """

        self._remote = remote
        """ The access to the storage of the peer """

        self._remoteObservable = remoteObservable
        """ The part of ``remote`` handling subscription updates """

        self._remoteStorage = remoteStorage
        """ The part of ``remote`` handling requests and their responses """

    @classmethod
    async def create(
        cls,
        storage: ObservableStorage,
        connection: MessageConnection,
    ) -> 'BidirectionalObservableStorage':
        """
        Host a storage and connect to the peer's storage over one connection.

        Args:
            storage: The local observable storage to expose to the peer.
                It must not have a receiver set, since the subscription of
                the peer needs to use it.
            connection: The connection to the peer.

        Raises:
            ValueError: If the storage already has a receiver.
        """
        # The parts register themselves as receiver of the connection.
        # This is replaced below, where all messages are distributed.
        hostedObservable = await HostedObservable.create(storage, connection)
        hostedStorage = await HostedStorage.create(storage, connection)
        hosted = HostedObservableStorage(hostedObservable, hostedStorage)

        remoteObservable = await RemoteObservable.create(connection)
        remoteStorage = await RemoteStorage.create(connection)
        remote = RemoteObservableStorage(remoteObservable, remoteStorage)

        self = cls(hosted, remote, remoteObservable, remoteStorage)
        await connection.setReceiver(self)
        return self

    @property
    def remote(self) -> RemoteObservableStorage:
        """
        The storage of the peer.

        Use it to send, request and delete data, and to manage and receive
        subscriptions to the data of the peer.
        """
        return self._remote

    @property
    def hosted(self) -> HostedObservableStorage:
        """ The local storage which is exposed to the peer. """
        return self._hosted

    @property
    @override
    def connection(self) -> MessageConnection:
        """ The connection to the peer. """
        return self._hosted.connection

    async def shutdown(self) -> None:
        """ Stop processing messages, and close the connection. Same as `close()`. """
        await self.close()

    # MARK: - Connection

    @override
    async def _finishPendingWork(self) -> None:
        await self._hosted._finishPendingWork()
        await self._remote._finishPendingWork()

    @override
    async def _release(self) -> None:
        await self._hosted._release()
        await self._remote._release()

    # MARK: - Message Receiver

    @override
    def acceptMessage(self, message: Message) -> Request:
        """
        Distribute a message received over the connection.

        Note:
            This function is called automatically by the connection, and
            should not be called manually.
        """
        if message.type == MessageType.DATA:
            if message.id is not None:
                return self._remoteStorage.acceptMessage(message)

            # Written data or subscription update
            hosted = self._hosted.acceptMessage(message)
            update = self._remoteObservable.acceptMessage(message)

            async def _both() -> None:
                await gather(hosted.wait(), update.wait())

            return AsyncRequest(_both())

        # Requests, deletions and subscription changes are commands for
        # the local storage
        return self._hosted.acceptMessage(message)
