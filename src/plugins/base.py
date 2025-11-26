from abc import abstractmethod, ABC

from src.core.models import SampleChunk


class BaseSignalPlugin(ABC):
    """Base class for signal processing plugins."""

    @abstractmethod
    def process(self, sample_chunk: SampleChunk) -> SampleChunk:
        """Process the input sample chunk and return the transformed chunk."""
        ...


class PluginChain:
    """Chain multiple signal processing plugins together."""

    def __init__(self, plugins: list[BaseSignalPlugin]):
        self.plugins = plugins

    def list_plugins(self) -> list[str]:
        """List the names of the plugins in the chain."""
        return [plugin.__class__.__name__ for plugin in self.plugins]

    def process(self, sample_chunk: SampleChunk) -> SampleChunk:
        """Process the input chunk through the plugin chain sequentially."""
        chunk = sample_chunk
        for plugin in self.plugins:
            chunk = plugin.process(chunk)
        return chunk
