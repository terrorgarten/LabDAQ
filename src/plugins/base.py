from abc import abstractmethod, ABC

from src.core.models import SampleChunk

class BaseSignalPlugin(ABC):
    """Base class for signal processing plugins."""

    @abstractmethod
    def process(self, sample_chunk: SampleChunk) -> SampleChunk:
        """Process the input signal.

        Args:
            signal: The input signal to be processed.

        Returns:
            The processed signal.
            :param sample_chunk:
        """
        ...

class PluginChain:
    """Chain multiple signal processing plugins together."""

    def __init__(self, plugins: list[BaseSignalPlugin]):
        self.plugins = plugins

    def list_plugins(self) -> list[str]:
        """List the names of the plugins in the chain."""
        return [plugin.__class__.__name__ for plugin in self.plugins]

    def process(self, sample_chunk: SampleChunk) -> SampleChunk:
        """Process the input signal through the chain of plugins.

        Args:
            signal: The input signal to be processed.

        Returns:
            The processed signal.
            :param sample_chunk:
        """
