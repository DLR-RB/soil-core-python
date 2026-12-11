"""A handler must be able to reply on the connection that delivered a message."""

from collections.abc import Callable

from soil.components import Receiver
from soil.connection import RemoteObservable
from soil.data import Path, Sample, SampleTree
from soil.framing import FrameConnection, FrameReceiver
from soil.messaging import DecodedConnection, Message, MessageEncoding
from soil.requests import CompletedRequest
from soil.requests.request import Request

from .helpers import P, SpecTest, T, completes, settle


class Frames(FrameConnection):
    def __init__(self):
        self.sent: list[bytes] = []
        self.receiver = None

    def send(self, message: bytes):
        self.sent.append(message)
        return CompletedRequest()

    def setReceiver(self, receiver: FrameReceiver | None):
        self.receiver = receiver
        return CompletedRequest()

    async def getReceiver(self):
        return self.receiver

    async def isOpen(self):
        return True

    def close(self):
        return CompletedRequest()

    def onClose(self, perform: Callable[[], None] | None) -> Request:
        return CompletedRequest()


class Echo(MessageEncoding):
    def encode(self, message: Message) -> bytes:
        return b"out"

    def decode(self, data: bytes) -> Message:
        return Message(path=P("in"), data=SampleTree([Sample(1, T(1))]))


class DecodedDeadlockTests(SpecTest):

    async def testSubscriptionHandlerCanReplyOnTheSameConnection(self):
        frames = Frames()
        decoded = await DecodedConnection.create(frames, Echo())
        observable = await RemoteObservable.create(decoded)

        class Reply(Receiver):
            def accept(self, tree: SampleTree, path: Path = Path()):
                return decoded.accept(tree, P("out"))

        await observable.setReceiver(Reply())
        await observable.include(P("in"), None)
        await settle()
        assert frames.receiver is not None
        self.assertTrue(await completes(frames.receiver.acceptFrame(b"x")))
        await settle()
        # The inclusion message and the reply
        self.assertEqual(frames.sent, [b"out", b"out"])
