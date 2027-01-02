"""The stream proxy as an extension other extensions' streams pass through."""

from typing import final, override

from strawberry_remote.ext.api import DependencyExtension, ExtensionSettings
from strawberry_remote.ext.streamproxy.service import StreamProxy
from strawberry_remote.ext.streamproxy.settings import ProxySettings


@final
class StreamProxyExtension(DependencyExtension):
    def __init__(self) -> None:
        self._service: StreamProxy = StreamProxy()

    @override
    def configure(self, settings: ExtensionSettings) -> None:
        if isinstance(settings, ProxySettings):
            self._service.configure(settings)

    @override
    def service(self) -> StreamProxy:
        return self._service

    @override
    async def close(self) -> None:
        self._service.close()
