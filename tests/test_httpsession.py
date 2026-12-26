import subprocess
import sys

import aiohttp
import anyio.to_thread
import botocore
import pytest
from botocore.awsrequest import AWSPreparedRequest

from aiobotocore._httpx import httpx
from aiobotocore.config import AioConfig
from aiobotocore.httpsession import AIOHTTPSession
from aiobotocore.httpxsession import HttpxSession
from aiobotocore.session import AioSession
from tests.mock_server import AIOServer


@pytest.mark.skipif(httpx is None, reason='httpx backend not installed')
def test_httpx_client_without_aiohttp(monkeypatch):
    monkeypatch.setenv('AWS_ACCESS_KEY_ID', 'test')
    monkeypatch.setenv('AWS_SECRET_ACCESS_KEY', 'test')
    subprocess.run(
        [
            sys.executable,
            '-I',
            '-c',
            """
import asyncio
import sys

sys.modules['aiohttp'] = None

import aiobotocore
from aiobotocore.config import AioConfig
from aiobotocore.httpxsession import HttpxSession
from aiobotocore.session import AioSession

async def main():
    session = AioSession()
    config = AioConfig(http_session_cls=HttpxSession)
    async with session.create_client('s3', config=config) as client:
        assert isinstance(client._endpoint.http_session, HttpxSession)

    try:
        async with session.create_client('s3'):
            raise AssertionError('expected missing aiohttp')
    except ImportError as e:
        assert 'aiobotocore[aiohttp]' in str(e)

asyncio.run(main())
""",
        ],
        check=True,
    )


@pytest.mark.skipif(httpx is None, reason='httpx backend not installed')
def test_httpx_role_credentials_without_aiohttp(monkeypatch):
    monkeypatch.delenv('AWS_ACCESS_KEY_ID', raising=False)
    monkeypatch.delenv('AWS_SECRET_ACCESS_KEY', raising=False)
    monkeypatch.setenv('AWS_CONFIG_FILE', '/nonexistent')
    monkeypatch.setenv('AWS_SHARED_CREDENTIALS_FILE', '/nonexistent')
    subprocess.run(
        [
            sys.executable,
            '-I',
            '-c',
            """
import asyncio
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.modules['aiohttp'] = None


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps(
            {
                'AccessKeyId': 'AK',
                'SecretAccessKey': 'SK',
                'Token': 'T',
                'Expiration': '2099-01-01T00:00:00Z',
            }
        ).encode()
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


server = HTTPServer(('127.0.0.1', 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
os.environ['AWS_CONTAINER_CREDENTIALS_FULL_URI'] = (
    f'http://127.0.0.1:{server.server_port}/creds'
)

from aiobotocore.config import AioConfig
from aiobotocore.httpxsession import HttpxSession
from aiobotocore.session import AioSession

async def main():
    session = AioSession()
    session.set_default_client_config(
        AioConfig(http_session_cls=HttpxSession, region_name='us-east-1')
    )
    async with session.create_client('s3'):
        credentials = await session.get_credentials()
        frozen = await credentials.get_frozen_credentials()
        assert frozen.access_key == 'AK'

asyncio.run(main())
""",
        ],
        check=True,
    )


async def test_cannot_create_client_sessions_outside_context():
    session = AioSession()
    s3_client_context = session.create_client(
        's3',
        'us-west-2',
        aws_secret_access_key="xxx",
        aws_access_key_id="xxx",
    )

    async with s3_client_context as s3_client:
        pass

    with pytest.raises(
        botocore.exceptions.HTTPClientError,
        match="'NoneType' object has no attribute 'get'",
    ):
        await s3_client.list_buckets()


@pytest.mark.config_kwargs({'http_session_cls': HttpxSession})
async def test_cannot_create_client_sessions_outside_context_httpx():
    session = AioSession()
    config = AioConfig(
        http_session_cls=HttpxSession,
        retries={'max_attempts': 0},
    )

    async with AIOServer() as server:
        s3_client_context = session.create_client(
            's3',
            'us-west-2',
            endpoint_url=server.endpoint_url,
            aws_secret_access_key='xxx',
            aws_access_key_id='xxx',
            config=config,
        )

        async with s3_client_context as s3_client:
            pass

        http_session = s3_client._endpoint.http_session

        with pytest.raises(botocore.exceptions.HTTPClientError):
            await s3_client.list_buckets()

        assert http_session._session is None
        await s3_client.close()


async def test_ssl_context_built_off_loop_on_first_request(
    mocker, current_http_backend
):
    # Regression for #1469: _build_ssl_context (which calls blocking SSL/file
    # APIs) must run off the event loop. aiohttp dispatches it with
    # asyncio.to_thread; httpx, which also runs on trio, uses anyio.
    if current_http_backend == 'httpx':
        run_sync = mocker.patch(
            'aiobotocore.httpxsession.anyio.to_thread.run_sync',
            wraps=anyio.to_thread.run_sync,
        )
        async with HttpxSession():
            # The httpx session builds its SSL context(s) on entry.
            run_sync.assert_called_once()
            assert run_sync.call_args.args[0].__name__ == '_build_ssl_contexts'
        return

    to_thread = mocker.patch(
        'aiobotocore.httpsession.asyncio.to_thread',
        wraps=__import__('asyncio').to_thread,
    )
    async with AIOHTTPSession() as http:
        await http._get_session(proxy_url=None)
        # First call: SSL build dispatched to a thread.
        to_thread.assert_called_once()
        first_arg = to_thread.call_args.args[0]
        assert first_arg.__name__ == '_build_ssl_contexts'

        # Second call: cached connector, no additional thread dispatch.
        await http._get_session(proxy_url=None)
        to_thread.assert_called_once()


async def test_ssl_context_built_inline_without_file_io(
    mocker, current_http_backend
):
    if current_http_backend == 'httpx':
        run_sync = mocker.patch(
            'aiobotocore.httpxsession.anyio.to_thread.run_sync',
            wraps=anyio.to_thread.run_sync,
        )
        async with HttpxSession(verify=False):
            run_sync.assert_not_called()
        return

    to_thread = mocker.patch(
        'aiobotocore.httpsession.asyncio.to_thread',
        wraps=__import__('asyncio').to_thread,
    )
    async with AIOHTTPSession(verify=False) as http:
        await http._get_session(proxy_url=None)
        to_thread.assert_not_called()


def _prepared_request(context=None):
    return AWSPreparedRequest(
        'GET', 'http://localhost:1/', {}, None, False, context=context
    )


def _spy_on_transport(mocker, current_http_backend):
    if current_http_backend == 'httpx':
        return mocker.patch.object(
            httpx.AsyncClient, 'send', side_effect=RuntimeError('stop')
        )
    return mocker.patch.object(
        aiohttp.ClientSession, 'request', side_effect=RuntimeError('stop')
    )


async def test_read_timeout_override_from_request_context(
    mocker, http_session_cls, current_http_backend
):
    spy = _spy_on_transport(mocker, current_http_backend)

    async with http_session_cls(timeout=(3, 7)) as http:
        with pytest.raises(botocore.exceptions.HTTPClientError):
            await http.send(_prepared_request({'read_timeout': 1.5}))

    if current_http_backend == 'httpx':
        timeout = spy.call_args.args[0].extensions['timeout']
        assert (timeout['connect'], timeout['read']) == (3, 1.5)
    else:
        timeout = spy.call_args.kwargs['timeout']
        assert (timeout.sock_connect, timeout.sock_read) == (3, 1.5)


async def test_read_timeout_falls_back_to_client_config(
    mocker, http_session_cls, current_http_backend
):
    spy = _spy_on_transport(mocker, current_http_backend)

    async with http_session_cls(timeout=(3, 7)) as http:
        with pytest.raises(botocore.exceptions.HTTPClientError):
            await http.send(_prepared_request())

    if current_http_backend == 'httpx':
        timeout = spy.call_args.args[0].extensions['timeout']
        assert (timeout['connect'], timeout['read']) == (3, 7)
    else:
        assert 'timeout' not in spy.call_args.kwargs


async def test_read_timeout_override_ignored_without_request_context(
    http_session_cls,
):
    # AWSPreparedRequest.context is a recent botocore addition.
    async with http_session_cls() as http:
        assert http._get_request_timeout(object()) is None


async def test_read_timeout_override_from_request_created_handler(
    mocker, http_session_cls, current_http_backend
):
    spy = _spy_on_transport(mocker, current_http_backend)
    config = AioConfig(
        http_session_cls=http_session_cls,
        connect_timeout=3,
        read_timeout=7,
        retries={'max_attempts': 0},
    )
    session = AioSession()
    async with session.create_client(
        's3',
        'us-east-1',
        aws_access_key_id='xxx',
        aws_secret_access_key='xxx',
        config=config,
    ) as s3_client:
        s3_client.meta.events.register(
            'request-created.s3.ListBuckets',
            lambda request, **kwargs: request.context.update(read_timeout=1.5),
        )
        with pytest.raises(botocore.exceptions.HTTPClientError):
            await s3_client.list_buckets()

    if current_http_backend == 'httpx':
        timeout = spy.call_args.args[0].extensions['timeout']
        assert (timeout['connect'], timeout['read']) == (3, 1.5)
    else:
        timeout = spy.call_args.kwargs['timeout']
        assert (timeout.sock_connect, timeout.sock_read) == (3, 1.5)


async def test_send_does_not_follow_redirects(http_session_cls):
    # Like botocore's URLLib3Session: redirects go back to botocore, whose S3
    # region redirector re-signs them. Following S3's 307 in the transport
    # drops the Authorization header on the cross-host hop -> AccessDenied.
    async with AIOServer() as server, http_session_cls() as http:
        response = await http.send(
            AWSPreparedRequest(
                'GET', f'{server.endpoint_url}/redirect', {}, None, False
            )
        )

    assert response.status_code == 307
    assert response.headers['location'] == '/ok'


async def test_aiohttp_session_close_is_idempotent():
    # botocore's close() is idempotent; aiobotocore's used to raise
    # "AssertionError: Session was never entered" on the second exit.
    session = AIOHTTPSession()
    async with session:
        client_session = await session._get_session(proxy_url=None)
        # Defensive close inside the context (botocore migration pattern)
        await session.close()
        assert client_session.closed
    # And again after the context exited
    await session.close()


async def test_aiohttp_session_close_does_not_mask_user_exception():
    session = AIOHTTPSession()
    with pytest.raises(RuntimeError, match='the real user bug'):
        async with session:
            await session.close()
            raise RuntimeError('the real user bug')
