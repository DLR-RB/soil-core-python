from asyncio import Future, Task

from ..data import Path, SampleTree, Timestamp
from ..messaging import Message


class DataRequest:
    """
    A request for data that is not completed
    """

    def __init__(
        self,
        path: Path,
        start: Timestamp | None,
        end: Timestamp | None,
        depth: int | None,
        limit: int | None,
        continuation: Future[SampleTree],
        timeout: Task[None],
    ):
        """
        Create a request for tracking
        """

        #: The path contained in the request
        self.path = path

        #: The (start) time of the requested interval
        self.start = start

        #: The end time of the requested interval
        self.end = end

        #: The requested depth of the data to provide
        self.depth = depth

        #: The maximum number of samples per node
        self.limit = limit

        """
        The tree containing the received samples while waiting for more responses

        Note:
            The tree is constructed for the root path.
        """
        self._tree = SampleTree()

        #: The continuation to execute when the request is completed or timed out
        self.continuation = continuation

        #: The timeout task to cancel if the request is completed before timing out
        self._timeout = timeout

        #: The expected number of response messages, extracted from received responses
        self.expectedMessages: int | None = None

        #: The number of already received messages for this request
        self.receivedMessages = 0

    def finish(self):
        """
        Complete the request.

        This function is called regardless if the request is completed or a timeout
        is reached. The timeout task will be canceled (may already be completed),
        and the continuation is resumed with the available data.

        The data that was received is reduced to what was requested
        (interval, depth and count), and sorted in the order of the request.
        """
        self._timeout.cancel()

        if self.continuation.done():
            # The caller is no longer waiting (e.g. cancelled)
            return

        # Here we need get the tree for the correct path,
        # not the tree at the root
        node = self._tree.existingNode(self.path)
        tree = self._select(node, self.depth) if node is not None else SampleTree()

        self.continuation.set_result(tree)

    def _select(self, node: SampleTree, depth: int | None) -> SampleTree:
        """
        Select the samples of the request in the received tree.

        The samples are selected and ordered like the samples of a request
        to a storage, see `SampleTree.getSamples`. Nodes below the depth are dropped.
        """
        ordered = SampleTree()
        for sample in node.samples:
            ordered.insertSampleIntoHistory(sample)
        samples = ordered.getSamples(self.start, self.end, self.limit)

        if depth == 0:
            return SampleTree(samples)

        newDepth = None if depth is None else depth - 1
        children = {
            name: self._select(child, newDepth)
            for name, child in node.children.items()
        }
        return SampleTree(samples, children)

    def fail(self, error: Exception):
        """
        Abort the request, and raise an error for the caller. Received data is discarded.
        """
        self._timeout.cancel()
        if not self.continuation.done():
            self.continuation.set_exception(error)

    def update(self, response: Message) -> bool:
        """
        Add a response message to the data of the request.

        All messages are collected, regardless of their path, since a response
        may contain the requested tree below a different path.
        The data is filtered when the request is finished.

        Returns
        -------
        bool
            True, since the message is part of the response.
        """
        self._updateExpectedMessageCount(response.count)
        self.receivedMessages += 1

        # Messages may arrive in any order, the samples are sorted when finishing
        self._tree.mergeAtPath(response.data, response.path)

        return True

    def _updateExpectedMessageCount(self, count: int | None):
        """
        Update the number of expected messages if the response contains this info.

        Note:
            If a mismatching count is received, then the larger one is used.
        """

        if count is None:
            # A message without a count is a complete response on its own,
            # unless another message states a larger count
            count = 1

        if self.expectedMessages is None:
            # No previous count, so set the received one
            self.expectedMessages = count
            return

        if count == self.expectedMessages:
            return

        # The previous count does not match the received one, which is an application error.
        # The count should always be the same for one request.
        # We just use the higher value, since the component may have "found"
        # additional messages to send.
        # TODO: Propagate warning about count mismatch
        self.expectedMessages = max(self.expectedMessages, count)

    @property
    def hasReceivedAllExpectedMessages(self) -> bool:
        """
        Indicate if the request is completed.

        The request is assumed completed if the number of received messages
        matches the stated number in the messages.
        """
        if self.expectedMessages is None:
            return False
        return self.receivedMessages >= self.expectedMessages