from collections.abc import Callable
from typing import override

from ..data import Path, Sample, SampleTree
from ..logging import Logger
from .connection import MessageConnection
from .message import Message
from .message_type import MessageType
from .receiver import MessageReceiver
from ..requests import Request
from ..utils import Actor, synchronized


class MessageSequence:
    """
    The messages of a response (or of a single data message), to be split into messages with a single sample.
    """

    def __init__(self, request: int | None):
        self.request = request

        #: The path of the first message
        self.path: Path | None = None

        #: The (path, sample) pairs to send. Nodes without samples have `None` as sample
        self.messages: list[tuple[Path, Sample | None]] = []

        #: The number of received messages
        self.received: int = 0

        #: The total number of messages to expect
        self.total: int = 0

    def _update(self, count: int | None) -> None:
        if count is not None and count > self.total:
            self.total = count

    def _didReceiveMessage(self) -> None:
        self.received += 1
        self.total = max(self.total, self.received)

    def add(self, message: Message) -> None:
        self._update(message.count)
        if self.path is None:
            self.path = message.path
        self._addTree(message.data, message.path)
        self._didReceiveMessage()

    def _addTree(self, tree: SampleTree, path: Path) -> None:
        for sample in tree.samples:
            self.messages.append((path, sample))

        # Keep the leaf nodes of responses, even without samples,
        # since they describe the structure of the data.
        # The root of a message without any data results in a single empty message instead.
        isEmptyLeaf = not tree.samples and not tree.children
        isEmptyResponse = path == self.path and not self.messages
        if isEmptyLeaf and self.request is not None and not isEmptyResponse:
            self.messages.append((path, None))

        for name, child in tree.children.items():
            self._addTree(child, path + [name])

    @property
    def isComplete(self) -> bool:
        return self.received == self.total

    def countAndId(self) -> tuple[int | None, int | None]:
        """
        The `count` and `id` for the messages.

        Only responses have an id and a count. Other data messages are independent.
        """
        if self.request is not None:
            return len(self.messages), self.request

        return None, None


class DataMessageSplitter(Actor, MessageConnection, MessageReceiver):
    """
    A converter that wraps a connection that sends complex messages and converts them to simple value messages.

    Messages over arbitrary connections may contain multiple samples or additional child data.
    The splitter splits these complex messages into multiple smaller messages only containing a single value,
    to support message encodings that can't handle these fields.

    For trees already split into multiple messages, it waits until all are received,
    and then sets the total count with the same request id for all simple messages.
    """

    def __init__(self, connection: MessageConnection):
        Actor.__init__(self)

        self._connection: MessageConnection = connection
        """ The wrapped connection for which to split the outgoing messages """

        self._receiver: MessageReceiver | None = None
        """ The original receiver of the incoming messages """

        self._log: Logger | None = None
        """ The logger for internal errors """

        self._outgoingMessages: dict[int, MessageSequence] = {}
        """
        The cached outgoing message batches,
        so that the total number of messages can be calculated
        """

        self.shouldWarnAboutMissingReceiver: bool = True
        """ In internal flag to only once create a log message if no receiver is present """

    @classmethod
    async def create(cls, connection: MessageConnection):
        """
        Async constructor.
        """
        self = cls(connection)
        await connection.setReceiver(self)
        return self

    # MARK: Sending

    @override
    @synchronized
    async def send(self, message: Message) -> None:
        if message.type == MessageType.DATA:
            await self._sendData(message)
        else:
            await self._connection.send(message)

    async def _sendData(self, message: Message):
        sequence = self._createOrGet(message.id)
        sequence.add(message)

        if not sequence.isComplete:
            return

        self._remove(sequence)
        await self._sendSequence(sequence)

    async def _sendSequence(self, sequence: MessageSequence):
        count, batch_id = sequence.countAndId()

        if batch_id is not None and not sequence.messages:
            # A response without data is a single empty message
            await self._connection.send(
                Message.samples([], sequence.path or Path(), request=batch_id, totalMessages=1)
            )
            return

        for path, sample in sequence.messages:
            out = Message.samples(
                [] if sample is None else [sample],
                path,
                request=batch_id,
                totalMessages=count,
            )
            await self._connection.send(out)

    def _createOrGet(self, request: int | None) -> MessageSequence:
        if request is None:
            # Sequence is not stored, because it's immediatelly sent
            return MessageSequence(None)

        if request not in self._outgoingMessages:
            self._outgoingMessages[request] = MessageSequence(request)

        return self._outgoingMessages[request]

    def _remove(self, sequence: MessageSequence):
        if sequence.request is not None:
            self._outgoingMessages.pop(sequence.request, None)

    def _removeAll(self):
        self._outgoingMessages.clear()

    # MARK: Receiver management

    @override
    @synchronized
    async def setReceiver(self, receiver: MessageReceiver | None) -> None:
        self._receiver = receiver

    @override
    async def getReceiver(self) -> MessageReceiver | None:
        return self._receiver

    # MARK: Connection API

    @override
    async def isOpen(self):
        return await self._connection.isOpen()

    @override
    @synchronized
    async def close(self) -> None:
        await self._connection.close()
        await self.shutdown()

    @override
    def onClose(self, perform: Callable[[], None] | None) -> Request:
        def wrapped():
            self._removeAll()
            if perform is not None:
                perform()

        return self._connection.onClose(wrapped)

    # MARK: Incoming messages

    @override
    @synchronized
    async def acceptMessage(self, message: Message) -> None:
        if self._receiver is None:
            if self.shouldWarnAboutMissingReceiver:
                if self._log is not None:
                    self._log.warning("No receiver for message")
                self.shouldWarnAboutMissingReceiver = False
            return

        self.shouldWarnAboutMissingReceiver = True

        await self._receiver.acceptMessage(message)
