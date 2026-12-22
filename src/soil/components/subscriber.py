from abc import ABC, abstractmethod

from ..requests import Request
from .observable import Observable


class Subscriber(ABC):
    """
    A component that subscribes to the data of an observable.

    The name `Subscriber` complements `Observable`: an observable tracks subscriptions,
    a subscriber manages them. The observable is injected, so that the component does not
    need to know where the data comes from (e.g. a remote observable, or a path-adjusted
    proxy of a `CompositeComponent`).

    The subscriber manages its rules with `include()` and `exclude()` of the observable,
    and sets its own receiver on the observable to receive the matching data.
    """

    @abstractmethod
    def setObservable(self, observable: Observable | None) -> Request:
        """
        Set the observable to which the component subscribes.

        Parameters
        ----------
        observable: Observable | None
            The observable to subscribe to

        Returns
        -------
        Request
            The request to optionally wait for until the observable is set
        """

    @abstractmethod
    async def getObservable(self) -> Observable | None:
        """
        Get the observable to which the component subscribes.

        Returns
        -------
        Observable | None
            The current observable, if set
        """
