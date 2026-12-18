from abc import ABC, abstractmethod

from soil.requests.async_request import AsyncRequest

from ..requests import Request
from .message import Message
from .receiver import MessageReceiver


class MessageDistributor(ABC):
    """
    A message distributor represents a component that transmits message without being prompted
    """

    @abstractmethod
    def setReceiver(self, receiver: MessageReceiver | None) -> Request:
        """
        Set the receiver of messages transmitted by the component

        Parameters
        ----------
        receiver: Receiver | None
            The receiver of the transmitted messages

        Returns
        -------
        Request
            The request to optionally wait for until the receiver is set
        """

    @abstractmethod
    async def getReceiver(self) -> MessageReceiver | None:
        """
        Get the current receiver of messages transmitted by the component

        Returns
        -------
        Receiver | None
            The current receiver, if set
        """

    def distribute(self, message: Message) -> Request:
        """
        Forward a message to the stored receiver, if it is set.

        Parameters
        ----------
        message: Message
            The message to provide to the receiver

        Returns
        -------
        Request
            A request handle, to optionally wait until the message is ingested.
        """
        async def _distribute():
            receiver = await self.getReceiver()
            if receiver is None:
                return
            await receiver.acceptMessage(message).wait()
        return AsyncRequest(_distribute())
