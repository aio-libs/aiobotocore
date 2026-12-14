import asyncio

import botocore.retryhandler
import wrapt

from aiobotocore._httpx import httpx

botocore.retryhandler.EXCEPTION_MAP['GENERAL_CONNECTION_ERROR'].append(
    asyncio.TimeoutError
)

if httpx is not None:
    # See https://www.python-httpx.org/exceptions/#the-exception-hierarchy
    # All child exceptions of TransportError, except ProxyError,
    # UnsupportedProtocol and CloseError.
    _httpx_retryable_exceptions = [
        httpx.TimeoutException,
        httpx.ProtocolError,
        httpx.ConnectError,
        httpx.ReadError,
        httpx.WriteError,
    ]
    botocore.retryhandler.EXCEPTION_MAP['GENERAL_CONNECTION_ERROR'].extend(
        _httpx_retryable_exceptions
    )


def _text(s, encoding='utf-8', errors='strict'):
    if isinstance(s, bytes):
        return s.decode(encoding, errors)
    return s  # pragma: no cover


# Unfortunately aiohttp changed the behavior of streams:
#   github.com/aio-libs/aiohttp/issues/1907
# We need this wrapper until we have a final resolution
class _IOBaseWrapper(wrapt.ObjectProxy):
    def close(self):
        # this stream should not be closed by aiohttp, like 1.x
        pass
