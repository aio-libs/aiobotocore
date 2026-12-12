import botocore.retryhandler

try:
    import aiohttp
except ModuleNotFoundError as e:
    if e.name != 'aiohttp':
        raise
    raise ImportError(
        "Using AIOHTTPSession requires aiohttp. Install 'aiobotocore[aiohttp]'."
    ) from e


botocore.retryhandler.EXCEPTION_MAP['GENERAL_CONNECTION_ERROR'].extend(
    [
        aiohttp.ClientConnectionError,
        aiohttp.ClientPayloadError,
        aiohttp.ServerDisconnectedError,
        aiohttp.http_exceptions.HttpProcessingError,
    ]
)


class _ProxySSLTCPConnector(aiohttp.TCPConnector):
    """A TCPConnector that uses a separate SSL context for the proxy hop.

    aiohttp builds the proxy request with ``ssl=req.ssl``, so the proxy
    connection and the tunnelled endpoint connection would otherwise share one
    context — and the endpoint's client certificate would be offered to the
    proxy. urllib3 passes ``cert_file=None`` when wrapping the proxy socket, so
    botocore never does that; this keeps the two apart the same way.
    """

    def __init__(self, *args, proxy_ssl_context=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._proxy_ssl_context = proxy_ssl_context

    def _update_proxy_auth_header_and_build_proxy_req(self, req):
        proxy_req = super()._update_proxy_auth_header_and_build_proxy_req(req)
        if self._proxy_ssl_context is not None:
            proxy_req._ssl = self._proxy_ssl_context
        return proxy_req
