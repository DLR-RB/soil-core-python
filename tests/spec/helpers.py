"""Helpers shared by the specification conformance tests."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from soil.data import Path, Sample, Timestamp
from soil.messaging import Message, MessageConnection, MessageReceiver
from soil.requests import CompletedRequest, Request

from ..util import SoilAsyncTest


def T(seconds: float) -> Timestamp:
    return Timestamp.fromTimeIntervalSince1970(seconds)


def values(samples: list[Sample]) -> list[Any]:
    return [s.value.value for s in samples]


async def completes(awaitable: Awaitable[Any], timeout: float = 1.0) -> bool:
    """ True if the awaitable finishes within the timeout (without relying on Request.wait()) """
    future = asyncio.ensure_future(awaitable)
    done, _ = await asyncio.wait({future}, timeout=timeout)
    if not done:
        future.cancel()
        return False
    return True


async def settle(delay: float = 0.05) -> None:
    await asyncio.sleep(delay)


class FakeMessageConnection(MessageConnection):
    """ Records sent messages, and lets tests inject received messages. """

    def __init__(self) -> None:
        self.sent: list[Message] = []
        self.receiver = None
        self.open = True

    def send(self, message: Message):
        self.sent.append(message)
        return CompletedRequest()

    def setReceiver(self, receiver: MessageReceiver | None):
        self.receiver = receiver
        return CompletedRequest()

    async def getReceiver(self):
        return self.receiver

    async def isOpen(self) -> bool:
        return self.open

    def close(self):
        self.open = False
        return CompletedRequest()

    def onClose(self, perform: Callable[[], None] | None) -> Request:
        return CompletedRequest()

    async def deliver(self, message: Message) -> None:
        assert self.receiver is not None
        await self.receiver.acceptMessage(message)
        await settle()

    def clear(self) -> None:
        self.sent.clear()


def P(*components: str) -> Path:
    return Path.of(*components)


class SpecTest(SoilAsyncTest):
    """ Async test case that fails, instead of hanging, when a test deadlocks """

    async def asyncSetUp(self) -> None:
        await self.enterAsyncContext(asyncio.timeout(15))
