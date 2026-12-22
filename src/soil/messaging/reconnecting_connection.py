from asyncio import CancelledError, Event, Task, create_task, get_running_loop, sleep
from collections import deque
from collections.abc import Awaitable, Callable
from inspect import isawaitable
from time import monotonic
from typing import override

from ..logging import Logger, NoLogger
from ..requests import CompletedRequest, Request
from .connection import MessageConnection
from .message import Message
from .receiver import MessageReceiver


class ReconnectingConnection(MessageConnection):
    """
    A wrapper that attempts to keep a connection open,
    by running a reconnect action when the connection is closed.

    Messages sent while no connection is available are queued. The queue is
    bounded by `maxQueueSize` (the oldest messages are dropped on overflow)
    and optionally by `maxQueueAge`, so that an extended outage can't
    exhaust memory or deliver hopelessly outdated data.

    State held by the remote peer, such as subscriptions, may be lost when the
    connection drops. Use `onOpen()` to recreate it for every new connection.
    """

    def __init__(self,
        connect: Callable[[], Awaitable[MessageConnection | None]],
        retryInterval: float = 5.0,
        logger: Logger | None = None,
        maxQueueSize: int | None = 1000,
        maxQueueAge: float | None = None,
        retryBackoff: float = 2.0,
        maxRetryInterval: float = 60.0,
    ) -> None:
        """
        :param connect: The action to create a new connection. Returns `None` on failure.
        :param retryInterval: The (initial) interval between connection attempts, in seconds.
        :param logger: An optional logger.
        :param maxQueueSize: The maximum number of messages held while disconnected.
                             When exceeded, the oldest message is dropped.
                             `None` means unbounded, otherwise it must be at least 1.
        :param maxQueueAge: The maximum time in seconds a message may wait in the queue
                            before it is dropped. `None` means messages never expire.
        :param retryBackoff: The factor by which the retry interval grows after each
                             consecutive failed connection attempt (1.0 disables backoff).
        :param maxRetryInterval: The upper limit for the backed-off retry interval.
        """
        if maxQueueSize is not None and maxQueueSize < 1:
            raise ValueError("maxQueueSize must be at least 1, or None")
        if maxQueueAge is not None and maxQueueAge <= 0:
            raise ValueError("maxQueueAge must be positive, or None")
        if retryBackoff < 1.0:
            raise ValueError("retryBackoff must be at least 1.0")
        self.connect = connect
        self.log = logger or NoLogger()
        self.maxQueueSize = maxQueueSize
        self.maxQueueAge = maxQueueAge
        self._retryBackoff = retryBackoff
        self._maxRetryInterval = max(maxRetryInterval, retryInterval)
        self._failedAttempts = 0

        self._receiver: MessageReceiver | None = None

        self._connection: MessageConnection | None = None
        self._connectionRetryInterval: float = retryInterval

        self._transmissionQueue: deque[tuple[float, Message]] = deque()
        """ The queue that holds (enqueue time, message) before being sent """

        self._queueNotEmpty = Event()
        """ Set while the queue contains messages """

        self._connectionTask: Task[None] | None = None
        """ The task that keeps the connection alive and reconnects if needed """

        self._transmissionTask: Task[None] | None = None
        """ The task that transmits messages when the connection is available """

        self.loop = get_running_loop()

        self._onClose: Callable[[], None] | None = None
        """ The callback handler, executed only when the reconnection is stopped,
            not when the wrapped connection is closed """

        self._onOpen: Callable[[], Awaitable[None] | None] | None = None
        """ The callback handler, executed for every new connection """

        self._onOpenTask: Task[None] | None = None
        """ The task running the callback for the latest connection """

        self._isStarted = False

    def start(self) -> None:
        if self._isStarted:
            return
        self._isStarted = True
        if self._transmissionTask is None:
            self._transmissionTask = create_task(self._transmitQueuedMessages())
        if self._connectionTask is None:
            self._connectionTask = create_task(self._keepConnected())

    def stop(self):
        if not self._isStarted:
            return
        self._isStarted = False
        if self._transmissionTask is not None:
            self._transmissionTask.cancel()
            self._transmissionTask = None
        if self._connectionTask is not None:
            self._connectionTask.cancel()
            self._connectionTask = None
        self._cancelOnOpen()
        if self._connection is not None:
            self._connection.close()
            self._connection = None
        if self._onClose is not None:
            self._onClose()

    # MARK: MessageConnection

    @override
    def send(self, message: Message) -> Request:
        self.loop.call_soon_threadsafe(self._enqueue, message)
        return CompletedRequest()

    def _enqueue(self, message: Message) -> None:
        queue = self._transmissionQueue
        if self.maxQueueSize is not None:
            while len(queue) >= self.maxQueueSize:
                queue.popleft()
                self.log.warning("Transmission queue full, dropping oldest message")
        queue.append((monotonic(), message))
        self._queueNotEmpty.set()

    @property
    def queuedMessageCount(self) -> int:
        """ The number of messages waiting to be sent """
        return len(self._transmissionQueue)

    # MARK: MessageDistributor

    @override
    def setReceiver(self, receiver: MessageReceiver | None) -> Request:
        self._receiver = receiver
        if self._connection is not None:
            return self._connection.setReceiver(receiver)
        return CompletedRequest()

    @override
    async def getReceiver(self) -> MessageReceiver | None:
        return self._receiver

    # MARK: Connection

    @override
    async def isOpen(self) -> bool:
        if self._connection is None:
            return False
        return await self._connection.isOpen()

    @override
    def close(self) -> Request:
        self.stop()
        return CompletedRequest()

    @override
    def onClose(self, perform: Callable[[], None] | None) -> Request:
        self._onClose = perform
        return CompletedRequest()

    def onOpen(self, perform: Callable[[], Awaitable[None] | None] | None) -> Request:
        """
        Register a callback to execute when a new connection is opened.

        The callback is executed for the first connection and after every
        reconnect, once the receiver is set on the new connection. It replaces
        any previously registered callback. A connection which is already open
        at the time of registration does not trigger it, so register before
        calling `start()` to be notified of every connection.

        The callback may be synchronous or asynchronous. It runs in a separate
        task, so it does not delay the monitoring of the connection. It is
        cancelled if it is still running when the next connection is opened,
        or when the reconnection is stopped. Errors are logged.

        Messages sent by the callback are queued after the messages which are
        already waiting to be sent.

        :param perform: The callback to execute, or `None` to remove it.
        """
        self._onOpen = perform
        return CompletedRequest()

    # MARK: Reconnection

    async def _isConnectionOpen(self, connection: MessageConnection | None) -> bool:
        """ Check if a connection is open, treating errors as a closed connection """
        if connection is None:
            return False
        try:
            return await connection.isOpen()
        except CancelledError:
            raise
        except Exception:
            return False

    async def _keepConnected(self) -> None:
        while True:
            if await self._isConnectionOpen(self._connection):
                await sleep(self._connectionRetryInterval)
                continue

            if self._connection is not None:
                try:
                    await self._connection.close()
                except CancelledError:
                    raise
                except Exception as exc:
                    self.log.debug(f"Failed to close connection: {exc}")
                self._connection = None
            try:
                self._connection = await self.connect()
            except CancelledError:
                raise
            except Exception as exc:
                self.log.debug(f"Failed to connect: {exc}")
                self._connection = None

            if self._connection is None:
                self._failedAttempts += 1
                await sleep(self._currentRetryInterval())
                continue

            self._failedAttempts = 0
            await self._connection.setReceiver(self._receiver)
            self._startOnOpen()
            await sleep(self._connectionRetryInterval)

    def _startOnOpen(self) -> None:
        """ Run the onOpen callback for a new connection """
        self._cancelOnOpen()
        if self._onOpen is not None:
            self._onOpenTask = create_task(self._runOnOpen(self._onOpen))

    def _cancelOnOpen(self) -> None:
        if self._onOpenTask is not None:
            self._onOpenTask.cancel()
            self._onOpenTask = None

    async def _runOnOpen(self, perform: Callable[[], Awaitable[None] | None]) -> None:
        try:
            result = perform()
            if isawaitable(result):
                await result
        except Exception as exc:
            self.log.error(f"onOpen callback failed: {exc}")

    def _currentRetryInterval(self) -> float:
        """ The delay before the next attempt, grown by the number of failures """
        exponent = max(self._failedAttempts - 1, 0)
        try:
            delay = self._connectionRetryInterval * self._retryBackoff ** exponent
        except OverflowError:
            return self._maxRetryInterval
        return min(delay, self._maxRetryInterval)

    # MARK: Transmission

    async def _transmitQueuedMessages(self) -> None:
        queue = self._transmissionQueue
        while True:
            if not queue:
                self._queueNotEmpty.clear()
                await self._queueNotEmpty.wait()
                continue
            enqueued, message = queue.popleft()
            # Keep the message until it was handed to a connection
            while not await self._trySend(message):
                if self.maxQueueAge is not None and monotonic() - enqueued > self.maxQueueAge:
                    self.log.warning("Dropping queued message that exceeded the maximum age")
                    break
                await sleep(min(self._connectionRetryInterval, 0.05))

    async def _trySend(self, message: Message) -> bool:
        connection = self._connection
        if not await self._isConnectionOpen(connection) or connection is None:
            return False
        try:
            await connection.send(message)
        except CancelledError:
            raise
        except Exception as exc:
            self.log.warning(f"Failed to send message: {exc}")
            # If the connection dropped, then the message is sent again after reconnecting.
            # Otherwise the message can't be sent (e.g. it can't be encoded), so it is dropped
            # instead of blocking all following messages.
            return await self._isConnectionOpen(connection)
        return True
