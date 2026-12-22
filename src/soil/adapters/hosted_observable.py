from typing import override

from ..components import Observable, Receiver
from ..data import Path, SampleTree
from ..messaging import Message, MessageConnection, MessageReceiver, MessageType
from ..requests import CompletedRequest, Request
from ._connection_adapter import ConnectionAdapter


class HostedObservable(MessageReceiver, Receiver, ConnectionAdapter):
    """
    Provides access to an observable through a transport interface.
    """

    def __init__(self, observable: Observable, connection: MessageConnection):
        """
        Create hosting for an observable over a connection.

        Args:
            observable: The component to expose.
            connection: The connection to use for hosting.
        """
        #: The observed component that is exposed
        self._observable = observable

        self._connection = connection

    @property
    @override
    def connection(self) -> MessageConnection:
        """ The connection over which the observable is exposed """
        return self._connection

    @classmethod
    async def create(cls, observable: Observable, connection: MessageConnection) -> 'HostedObservable':
        """
        Expose an observable over a connection.

        An observable holds a single subscription with a single receiver, and each remote
        component has its own subscription. Each connection therefore needs its own observable.

        Raises:
            ValueError: If the observable already has a receiver (e.g. is hosted on another connection).
        """
        if await observable.getReceiver() is not None:
            raise ValueError(
                "The observable already has a receiver. "
                "Use a separate observable for each connection, since subscriptions are per remote component."
            )
        self = cls(observable, connection)
        await connection.setReceiver(self)
        await observable.setReceiver(self)
        return self

    # MARK: - Subscription Message Handling

    def _didReceiveSubscriptionRequest(self, request: Message) -> Request:
        """
        Process subscription messages received over the connection.

        Args:
            request: The received subscription request message.
        """
        match request.type:
            case MessageType.SUBSCRIPTION_INCLUSION:
                return self._observable.include(request.path, depth=request.depth)

            case MessageType.SUBSCRIPTION_DELETION:
                return self._observable.deleteRules(request.path, depth=request.depth)

            case MessageType.SUBSCRIPTION_EXCLUSION:
                return self._observable.exclude(request.path, depth=request.depth)

            case _:
                 # Non-subscription requests handled elsewhere
                return CompletedRequest()

    # MARK: - Message Receiver

    @override
    def acceptMessage(self, message: Message) -> Request:
        """
        Insertion point for messages received over the connection.

        Only subscription messages are considered when hosting observable
        components.

        Args:
            message: The message received over the connection.

        Note:
            This function is called automatically by the connection, and should
            not be called manually.
        """
        match message.type:
            case (
                MessageType.DATA
                | MessageType.REQUEST
                | MessageType.DELETION
            ):
                return CompletedRequest()

            case (
                MessageType.SUBSCRIPTION_INCLUSION
                | MessageType.SUBSCRIPTION_DELETION
                | MessageType.SUBSCRIPTION_EXCLUSION
            ):
                return self._didReceiveSubscriptionRequest(message)

    # MARK: - Receiver

    @override
    def accept(self, tree: SampleTree, path: Path = Path()) -> Request:
        """
        Receive updates matching the subscriptions from the wrapped observable
        to send over the connection.

        Note:
            This function is called automatically by the wrapped observable.
            It should not be called manually.
        """
        return self.connection.accept(tree, path)
