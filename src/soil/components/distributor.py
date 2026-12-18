from abc import ABC, abstractmethod

from soil.data.path import Path
from soil.data.sampletree import SampleTree
from soil.requests.async_request import AsyncRequest

from ..requests import Request
from .receiver import Receiver


class Distributor(ABC):
    """
    A distributor represents a component that transmits data without being prompted

    The name "distributor" was choosen to emphasize that the component is sending data
    that is not necessarily requested (in contrast to a `provider` or an `observable`).
    A `distributor` is not necessarily the source of the data it sends.
    Rejected terms:
    - transmitter: closest alternative name
    - (data) source: Not necessarily creator of data, could be a relay.
    - producer: Not necessarily creator of data, could be a relay.
    - publisher: Does not necessarily handle subscriptions.
    - dispatcher: suggests complex logic
    - notifier: suggests subscriptions
    - feed: implies continuity
    """

    @abstractmethod
    def setReceiver(self, receiver: Receiver | None) -> Request:
        """
        Set the receiver of data transmitted by the component

        Parameters
        ----------
        receiver: Receiver | None
            The receiver of the transmitted data

        Returns
        -------
        Request
            The request to optionally wait for until the receiver is set
        """

    @abstractmethod
    async def getReceiver(self) -> Receiver | None:
        """
        Get the current receiver of data transmitted by the component

        Returns
        -------
        Receiver | None
            The current receiver, if set
        """

    def distribute(self, tree: SampleTree, path: Path = Path()) -> Request:
        """
        Forward a tree to the stored receiver, if it is set.

        Parameters
        ----------
        tree: SampleTree
            The tree to ingest
        path: Path
            The path of the root node of the provided tree

        Returns
        -------
        Request
            A request handle, to optionally wait until the data is ingested.
        """
        async def distribute():
            receiver = await self.getReceiver()
            if receiver is None:
                return
            await receiver.accept(tree, path).wait()

        return AsyncRequest(distribute())
