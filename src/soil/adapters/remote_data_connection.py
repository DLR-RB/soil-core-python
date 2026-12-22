from typing import override

from ..components import Distributor, Receiver
from ..data import Path, SampleTree
from ..messaging import MessageConnection
from ..requests import Request
from ._connection_adapter import ConnectionAdapter
from ._remote_data_collector import RemoteDataCollector


class RemoteDataConnection(Distributor, Receiver, ConnectionAdapter):
    """
    Exchange data with a remote component which transmits data without being requested.

    Data given to `accept()` is sent to the remote component. Data received from it is forwarded
    to the registered receiver, where messages grouped via ids are combined into a single tree first.
    """

    def __init__(self, connection: MessageConnection, batches: RemoteDataCollector):
        self._connection = connection
        """ The connection to the remote component """

        self._batches = batches
        """ The object managing active message batches """

    @classmethod
    async def create(
        cls,
        connection: MessageConnection,
        receiver: Receiver | None = None,
        batchTimeout: float = 30.0,
    ) -> 'RemoteDataConnection':
        """
        Create an interface to a remote component.

        Parameters
        ----------
        connection: MessageConnection
            The connection to the component via a transport layer.
        receiver: Receiver | None
            The receiver to get data from the remote
        batchTimeout: float
            The number of seconds to wait for incoming data batches
        """
        batches = RemoteDataCollector(
            receiver=receiver,
            batchTimeout=batchTimeout,
        )
        instance = cls(connection, batches)

        # Register to receive messages from the component
        await connection.setReceiver(batches)
        return instance

    @property
    @override
    def connection(self) -> MessageConnection:
        """ The connection to the remote """
        return self._connection

    # MARK: Distributor

    @override
    def setReceiver(self, receiver: Receiver | None) -> Request:
        """
        Set the receiver for data received over the connection.

        Parameters
        ----------
        receiver: Receiver | None
            The receiver of the data coming in over this connection.
        """
        return self._batches.setReceiver(receiver)

    @override
    async def getReceiver(self) -> Receiver | None:
        """
        Get the receiver of incoming messages of this connection.
        """
        return await self._batches.getReceiver()

    # MARK: Receiver

    @override
    def accept(self, tree: SampleTree, path: Path = Path()) -> Request:
        return self.connection.accept(tree, path)
