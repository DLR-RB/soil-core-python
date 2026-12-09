"""A handler must be able to reply on the connection that delivered a message."""

from soil.components import Receiver
from soil.connection import RemoteObservable
from soil.data import Path, Sample, SampleTree
from soil.framing import FrameConnection
from soil.messaging import Message
from soil.messaging.decoded import DecodedConnection
from soil.requests import CompletedRequest

from .helpers import P, SpecTest, T, completes, settle


class Frames(FrameConnection):
    def __init__(self):
        self.sent = []
        self.receiver = None

    def send(self, message):
        self.sent.append(message)
        return CompletedRequest()

    def setReceiver(self, receiver):
        self.receiver = receiver
        return CompletedRequest()

    async def getReceiver(self):
        return self.receiver

    async def isOpen(self):
        return True

    def close(self):
        return CompletedRequest()

    def onClose(self, perform):
        return CompletedRequest()


class Echo:
    def encode(self, message):
        return b"out"

    def decode(self, data):
        return Message(path=P("in"), data=SampleTree([Sample(1, T(1))]))


class DecodedDeadlockTests(SpecTest):

    async def testSubscriptionHandlerCanReplyOnTheSameConnection(self):
        frames = Frames()
        decoded = await DecodedConnection.create(frames, Echo())
        observable = await RemoteObservable.create(decoded)

        class Reply(Receiver):
            def accept(self, tree, path=Path()):
                return decoded.accept(tree, P("out"))

        await observable.setReceiver(Reply())
        await observable.include(P("in"), None)
        await settle()
        assert frames.receiver is not None
        self.assertTrue(await completes(frames.receiver.acceptFrame(b"x")))
        await settle()
        # The inclusion message and the reply
        self.assertEqual(frames.sent, [b"out", b"out"])
