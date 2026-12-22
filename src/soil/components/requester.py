from abc import ABC, abstractmethod

from ..requests import Request
from .provider import Provider


class Requester(ABC):
    """
    A component that actively requests data from a provider.

    The name `Requester` complements `Provider`: a provider makes data available
    when asked, a requester is the component that asks.
    The provider is injected, so that the component does not need to know where the data
    comes from (e.g. a remote storage, or a path-adjusted proxy of a `CompositeComponent`).
    """

    @abstractmethod
    def setProvider(self, provider: Provider | None) -> Request:
        """
        Set the provider from which the component requests data.

        Parameters
        ----------
        provider: Provider | None
            The provider to request data from

        Returns
        -------
        Request
            The request to optionally wait for until the provider is set
        """

    @abstractmethod
    async def getProvider(self) -> Provider | None:
        """
        Get the provider from which the component requests data.

        Returns
        -------
        Provider | None
            The current provider, if set
        """
