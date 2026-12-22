from typing import override

from ..components import Storage
from ..data import Path, Sample, SampleTree, Timestamp
from ..messaging import Message, MessageConnection, MessageReceiver, MessageType
from ..requests import Request
from ..utils import Actor, synchronized
from ._connection_adapter import ConnectionAdapter


class HostedStorage(Actor, Storage, MessageReceiver, ConnectionAdapter):
    """
    Expose a storage over a transport interface.

    The class can be used to provide access to a storage interface via a remote
    connection. Request messages received over the connection are processed,
    and the requested data is returned. Data received over the connection is
    inserted into the provided storage. Deletion requests are also executed.
    """

    def __init__(self, storage: Storage, connection: MessageConnection, samplesPerMessage: int | None = None):
        Actor.__init__(self)
        if samplesPerMessage is not None and samplesPerMessage <= 0:
            raise ValueError("samplesPerMessage must be greater than 0")
        self._samplesPerMessage = samplesPerMessage
        """ The maximum number of samples in a response message (None: one message per node) """

        self._storage = storage
        """ The storage that is exposed over the connection """

        self._connection = connection
        """ The connection over which the storage is hosted """

    @classmethod
    async def create(
        cls,
        storage: Storage,
        connection: MessageConnection,
        samplesPerMessage: int | None = None,
    ) -> 'HostedStorage':
        """
        Create a hosted storage.

        Args:
            storage: The storage to expose.
            connection: The connection over which the storage should be
                accessible.
            samplesPerMessage: The maximum number of samples in a single response message,
                to keep messages small enough for the transport layer.
                By default, all samples of a node are sent in one message.
        """
        self = cls(storage, connection, samplesPerMessage)

        # Register to receive messages from the component
        await connection.setReceiver(self)

        return self

    @property
    @override
    def connection(self) -> MessageConnection:
        """ The connection over which the storage is hosted """
        return self._connection

    def _send(self, message: Message) -> Request:
        """
        Send a message to the component.

        Args:
            message: The message to send.

        Note:
            If no message callback is available, then the message is discarded.

        Returns:
            The request to send the message.
        """
        return self.connection.send(message)

    # MARK: - Response Handling

    async def _didReceiveData(self, message: Message) -> None:
        """
        Store the data of a data message.

        SOIL has no acknowledgements, so the message is never answered
        (an `id` only identifies a response to a request).

        Args:
            message: The received data message.
        """
        self._storage.accept(message.data, message.path)

    async def _didReceiveRequest(self, message: Message) -> None:
        """
        Processing point for all data requests.

        Args:
            message: The data request.
        """
        # Negative values are treated as 0
        count = None if message.count is None else max(0, message.count)
        depth = None if message.depth is None else max(0, message.depth)

        tree = await self._storage.tree(
            message.path,
            message.time,
            message.end,
            depth,
            count,
        )

        chunks = self._chunks(tree, message.path, count == 0)

        if not chunks:
            # Without data, a single empty message is sent (also without a request id)
            chunks = [(message.path, [])]

        for path, samples in chunks:
            self._send(
                Message.samples(
                    samples = samples,
                    path = path,
                    request = message.id,
                    totalMessages = len(chunks),
                )
            )

    def _chunks(
        self,
        tree: SampleTree,
        path: Path,
        includeEmptyNodes: bool,
    ) -> list[tuple[Path, list[Sample]]]:
        """
        Plan the messages of a response, in the order of the tree.

        Each node with samples results in one message, or in several messages
        if `samplesPerMessage` is set.

        Args:
            tree: The tree to send.
            path: The path of the tree root in the data model.
            includeEmptyNodes: Also include the nodes without any samples and children
                (used to discover the structure of the data).
        """
        chunks: list[tuple[Path, list[Sample]]] = []

        samples = tree.samples
        if samples:
            size = self._samplesPerMessage or len(samples)
            for index in range(0, len(samples), size):
                chunks.append((path, samples[index:index + size]))
        elif includeEmptyNodes and not tree.children:
            chunks.append((path, []))

        for name, child in tree.children.items():
            chunks.extend(self._chunks(child, path + [name], includeEmptyNodes))

        return chunks

    async def _didReceiveDeletion(self, message: Message) -> None:
        """
        The central point to process deletion requests received over the
        connection.

        Deletions have no response.

        Args:
            message: The deletion request message received over the connection.
        """
        depth = None if message.depth is None else max(0, message.depth)
        if message.count is None:
            self._storage.delete(message.path, message.time, message.end, depth)
        else:
            self._storage.delete(message.path, message.time, message.end, depth, max(0, message.count))

    # MARK: - Message Receiver

    @override
    @synchronized
    async def acceptMessage(self, message: Message) -> None:
        """
        The central point where all received messages are processed.

        Args:
            message: The message received over the connection.

        Note:
            This function is called automatically by the connection, and should
            not be called manually.
        """
        match message.type:
            case MessageType.DATA:
                await self._didReceiveData(message)

            case MessageType.REQUEST:
                await self._didReceiveRequest(message)

            case MessageType.DELETION:
                await self._didReceiveDeletion(message)

            case (
                MessageType.SUBSCRIPTION_INCLUSION
                | MessageType.SUBSCRIPTION_DELETION
                | MessageType.SUBSCRIPTION_EXCLUSION
            ):
                return

    # MARK: - Storage

    @override
    def accept(self, tree: SampleTree, path: Path = Path()) -> Request:
        """
        Receive a request to store a tree for a path.

        The provided tree can contain multiple values for each node, and be of
        arbitrary depth.

        Components may choose to ignore parts of the tree due to access rights
        or other reasons.

        Args:
            tree: The tree to store.
            path: The path of the root node of the provided tree.

        Returns:
            A request handle, to optionally wait until the data is stored.

        Note:
            This function is not marked ``async`` in Python because it is viewed
            as a request to store data. To wait until the data is stored, use
            ``await``.

        See Also:
            ``commit()``
        """
        return self._storage.accept(tree, path)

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
        Read a data tree for a given path within a given interval.

        This is the singular function to serve all data retrieval needs.

        The sort order of the result is:
        - ascending, if ``end is None``
        - descending, if ``end is not None`` and ``start is None``
        - ascending, if ``start < end``
        - descending, if ``start > end``

        The ``limitPerNode`` is applied in sort order.

        Args:
            path: The requested path.
            start: The start of the requested interval (exclusive).
            end: The end of the requested interval (inclusive).
            depth: The number of levels below the path to include.
            limitPerNode: The maximum number of values per node.

        Returns:
            The requested sample tree.

        Note:
            This function is asynchronous because providing the data may take
            some time.
        """
        return await self._storage.tree(
            path,
            start,
            end,
            depth,
            limitPerNode,
        )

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
        Delete data from the storage.

        Args:
            path: The path of the node targeted for deletion.
            start: The start of the interval to delete (exclusive).
            end: The end of the interval to delete (inclusive).
            depth: The number of levels to include for deletion below the given
                path.

        Returns:
            A request that can be used to wait until completion.
        """
        if count is None:
            return self._storage.delete(path, start, end, depth)
        return self._storage.delete(path, start, end, depth, count)

    # MARK: - Connection

    @override
    async def _finishPendingWork(self) -> None:
        await self._barrier()

    @synchronized
    async def _barrier(self) -> None:
        """ Completes after all previously queued work of the actor """

    @override
    async def _release(self) -> None:
        await self.shutdown()
