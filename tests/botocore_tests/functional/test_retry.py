"""Taken from https://github.com/boto/botocore/blob/develop/tests/functional/test_retry.py
and adapted for asyncio and pytest.

``BaseRetryTest`` becomes module-level helpers: ``assert_will_retry_n_times``
is an async context manager and the endpoint sleep is patched by an autouse
fixture, since aiobotocore sleeps through ``AioEndpoint._sleep`` rather than
``time.sleep``.
"""

import contextlib
import datetime
import json
from unittest import mock

import pytest
from botocore.config import Config
from botocore.exceptions import ClientError

from aiobotocore.credentials import _AioResilientRefreshableCredentials

from .. import ClientHTTPStubber, create_session
from .test_useragent import (
    get_captured_ua_strings,
    parse_registered_feature_ids,
)

REGION = 'us-west-2'
RETRY_MODES = ('legacy', 'standard', 'adaptive')


@pytest.fixture(autouse=True)
def patched_sleep(mocker):
    mocker.patch(
        'aiobotocore.endpoint.AioEndpoint._sleep',
        new_callable=mocker.AsyncMock,
    )
    mocker.patch(
        'aiobotocore.endpoint.AnyioEndpoint._sleep',
        new_callable=mocker.AsyncMock,
    )


@contextlib.asynccontextmanager
async def assert_will_retry_n_times(
    client, num_retries, status=500, body=b'{}'
):
    num_responses = num_retries + 1
    if not isinstance(body, bytes):
        body = json.dumps(body).encode()
    with ClientHTTPStubber(client) as http_stubber:
        for _ in range(num_responses):
            http_stubber.add_response(status=status, body=body)
        with pytest.raises(
            ClientError, match=f'reached max retries: {num_retries}'
        ):
            yield
        assert len(http_stubber.requests) == num_responses


async def get_feature_id_lists_from_retries(client):
    with ClientHTTPStubber(client) as http_stubber:
        # Add two failed responses followed by a success
        http_stubber.add_response(status=502, body=b'{}')
        http_stubber.add_response(status=502, body=b'{}')
        http_stubber.add_response(status=200, body=b'{}')
        await client.list_tables()
    ua_strings = get_captured_ua_strings(http_stubber)
    return [
        parse_registered_feature_ids(ua_string) for ua_string in ua_strings
    ]


async def sdk_request_headers(session, config, responses):
    async with session.create_client(
        'dynamodb', REGION, config=config
    ) as client:
        with ClientHTTPStubber(client) as http_stubber:
            for status in responses:
                http_stubber.add_response(status=status, body=b'{}')
            await client.list_tables()
            return [
                r.headers['amz-sdk-request'] for r in http_stubber.requests
            ]


async def test_can_override_max_attempts(patched_session, monkeypatch):
    # Legacy mode is no longer the default, so opt in explicitly.
    monkeypatch.setenv('AWS_RETRY_MODE', 'legacy')
    async with patched_session.create_client(
        'dynamodb', REGION, config=Config(retries={'max_attempts': 1})
    ) as client:
        async with assert_will_retry_n_times(client, 1):
            await client.list_tables()


async def test_default_mode_is_standard(patched_session):
    # No retry mode configured anywhere: standard mode with 3 attempts.
    async with patched_session.create_client('codecommit', REGION) as client:
        async with assert_will_retry_n_times(client, 2):
            await client.list_repositories()


async def test_standard_mode_has_default_3_retries(patched_session):
    async with patched_session.create_client(
        'codecommit', REGION, config=Config(retries={'mode': 'standard'})
    ) as client:
        async with assert_will_retry_n_times(client, 2):
            await client.list_repositories()


async def test_standard_mode_dynamodb_has_default_4_attempts(patched_session):
    async with patched_session.create_client(
        'dynamodb', REGION, config=Config(retries={'mode': 'standard'})
    ) as client:
        async with assert_will_retry_n_times(client, 3):
            await client.list_tables()


async def test_default_mode_retries_429_with_empty_body(patched_session):
    # A 429 with an empty body gets the error code "429", which
    # matches neither the throttling list nor the model, so the
    # status code is used.
    async with patched_session.create_client('codecommit', REGION) as client:
        async with assert_will_retry_n_times(client, 2, status=429, body=b''):
            await client.list_repositories()


async def test_standard_mode_does_not_retry_modeled_error_on_429(
    patched_session,
):
    # InvalidOrderException is modeled on ListRepositories without a
    # retryable trait, so the model wins over the 429 status code.
    error_body = {"__type": "InvalidOrderException", "message": "Error"}
    async with patched_session.create_client(
        'codecommit', REGION, config=Config(retries={'mode': 'standard'})
    ) as client:
        with ClientHTTPStubber(client) as http_stubber:
            http_stubber.add_response(
                status=429, body=json.dumps(error_body).encode()
            )
            with pytest.raises(ClientError):
                await client.list_repositories()
            assert len(http_stubber.requests) == 1


async def test_user_agent_has_standard_mode_feature_id_by_default(
    patched_session,
):
    async with patched_session.create_client('dynamodb', REGION) as client:
        feature_lists = await get_feature_id_lists_from_retries(client)
    # Confirm all requests register `'RETRY_MODE_STANDARD': 'E'`
    assert all('E' in feature_list for feature_list in feature_lists)


async def test_user_agent_has_legacy_mode_feature_id(
    patched_session, monkeypatch
):
    monkeypatch.setenv('AWS_RETRY_MODE', 'legacy')
    async with patched_session.create_client('dynamodb', REGION) as client:
        feature_lists = await get_feature_id_lists_from_retries(client)
    # Confirm all requests register `'RETRY_MODE_LEGACY': 'D'`
    assert all('D' in feature_list for feature_list in feature_lists)


@pytest.mark.parametrize('retry_mode', ['standard', 'adaptive'])
async def test_max_present_on_initial_attempt(patched_session, retry_mode):
    config = Config(retries={'mode': retry_mode, 'total_max_attempts': 3})
    headers = await sdk_request_headers(patched_session, config, [200])
    assert headers == [b'attempt=1; max=3']


@pytest.mark.parametrize('retry_mode', ['standard', 'adaptive'])
async def test_max_consistent_across_retries(patched_session, retry_mode):
    config = Config(retries={'mode': retry_mode, 'total_max_attempts': 3})
    headers = await sdk_request_headers(
        patched_session, config, [500, 500, 200]
    )
    assert len(headers) == 3
    assert all(b'max=3' in header for header in headers)


async def test_service_specific_max_attempts(patched_session):
    # DynamoDB overrides the default of 3.
    config = Config(retries={'mode': 'standard'})
    headers = await sdk_request_headers(patched_session, config, [200])
    assert headers == [b'attempt=1; max=4']


def create_client_with_resilient_credentials(
    retry_mode, total_max_attempts, service_name='dynamodb'
):
    now = datetime.datetime.now(datetime.timezone.utc)
    refresh_using = mock.AsyncMock(
        return_value={
            'access_key': 'NEW-ACCESS',
            'secret_key': 'NEW-SECRET',
            'token': 'NEW-TOKEN',
            'expiry_time': (now + datetime.timedelta(hours=1)).isoformat(),
        }
    )
    credentials = _AioResilientRefreshableCredentials(
        'OLD-ACCESS',
        'OLD-SECRET',
        'OLD-TOKEN',
        now + datetime.timedelta(hours=1),
        refresh_using,
        'iam-role',
    )
    credential_provider = mock.Mock()
    credential_provider.load_credentials = mock.AsyncMock(
        return_value=credentials
    )
    session = create_session()
    session.register_component('credential_provider', credential_provider)
    client = session.create_client(
        service_name,
        REGION,
        config=Config(
            retries={
                'mode': retry_mode,
                'total_max_attempts': total_max_attempts,
            }
        ),
    )
    return client, credentials, refresh_using


async def assert_invalid_credential_error_refreshes_retry(
    error_code,
    status=400,
    service_name='dynamodb',
    operation_name='list_tables',
    operation_kwargs=None,
):
    for retry_mode in RETRY_MODES:
        client_creator, _, refresh_using = (
            create_client_with_resilient_credentials(
                retry_mode,
                total_max_attempts=2,
                service_name=service_name,
            )
        )
        async with client_creator as client:
            if service_name == 'sts':
                error_body = (
                    f'<ErrorResponse><Error><Code>{error_code}</Code>'
                    '</Error></ErrorResponse>'
                ).encode()
                api_name = client.meta.method_to_api_mapping[operation_name]
                success_body = (
                    f'<{api_name}Response><{api_name}Result/>'
                    f'</{api_name}Response>'
                ).encode()
            else:
                error_body = json.dumps(
                    {'__type': error_code, 'message': 'invalid credentials'}
                ).encode()
                success_body = b'{"TableNames":[]}'
            with ClientHTTPStubber(client) as http_stubber:
                http_stubber.add_response(status=status, body=error_body)
                http_stubber.add_response(status=200, body=success_body)
                operation = getattr(client, operation_name)
                response = await operation(**(operation_kwargs or {}))

        assert response['ResponseMetadata']['RetryAttempts'] == 1
        assert refresh_using.call_count == 1
        assert len(http_stubber.requests) == 2
        first_auth = http_stubber.requests[0].headers['Authorization']
        second_auth = http_stubber.requests[1].headers['Authorization']
        assert b'Credential=OLD-ACCESS/' in first_auth
        assert b'Credential=NEW-ACCESS/' in second_auth


@pytest.mark.parametrize(
    'error_code', ['ExpiredToken', 'ExpiredTokenException']
)
@pytest.mark.parametrize('status', [400, 403])
async def test_expired_token_refreshes_and_resigns_retry(error_code, status):
    """Adapted from botocore's TestInvalidCredentialRetry
    test_expired_token[_exception]_refreshes_and_resigns_retry[_on_403]."""
    await assert_invalid_credential_error_refreshes_retry(
        error_code, status=status
    )


async def test_modeled_expired_token_exception_does_not_retry_or_invalidate():
    for retry_mode in RETRY_MODES:
        client_creator, credentials, refresh_using = (
            create_client_with_resilient_credentials(
                retry_mode, total_max_attempts=2, service_name='sts'
            )
        )
        async with client_creator as client:
            with ClientHTTPStubber(client) as http_stubber:
                http_stubber.add_response(
                    status=403,
                    body=(
                        b'<ErrorResponse><Error><Code>ExpiredTokenException'
                        b'</Code></Error></ErrorResponse>'
                    ),
                )
                with pytest.raises(ClientError, match='ExpiredTokenException'):
                    await client.assume_role(
                        RoleArn='arn:aws:iam::123456789012:role/test',
                        RoleSessionName='test-session',
                    )

        assert len(http_stubber.requests) == 1
        refresh_using.assert_not_called()
        assert not credentials.refresh_needed()


async def test_unmodeled_operation_in_same_service_refreshes_and_resigns_retry():
    await assert_invalid_credential_error_refreshes_retry(
        'ExpiredTokenException',
        status=403,
        service_name='sts',
        operation_name='get_caller_identity',
    )


async def test_expired_token_on_modeled_operation_refreshes_and_resigns_retry():
    await assert_invalid_credential_error_refreshes_retry(
        'ExpiredToken',
        status=403,
        service_name='sts',
        operation_name='assume_role',
        operation_kwargs={
            'RoleArn': 'arn:aws:iam::123456789012:role/test',
            'RoleSessionName': 'test-session',
        },
    )


async def test_invalid_token_does_not_retry_or_invalidate():
    for retry_mode in RETRY_MODES:
        client_creator, credentials, refresh_using = (
            create_client_with_resilient_credentials(
                retry_mode, total_max_attempts=2
            )
        )
        async with client_creator as client:
            with ClientHTTPStubber(client) as http_stubber:
                http_stubber.add_response(
                    status=400,
                    body=b'{"__type":"InvalidToken","message":"invalid"}',
                )
                with pytest.raises(ClientError):
                    await client.list_tables()

        assert len(http_stubber.requests) == 1
        refresh_using.assert_not_called()
        assert not credentials.refresh_needed()


async def test_max_attempts_prevents_retry_but_not_invalidation():
    for retry_mode in RETRY_MODES:
        client_creator, credentials, refresh_using = (
            create_client_with_resilient_credentials(
                retry_mode, total_max_attempts=1
            )
        )
        async with client_creator as client:
            with ClientHTTPStubber(client) as http_stubber:
                http_stubber.add_response(
                    status=403,
                    body=b'{"__type":"ExpiredTokenException","message":"expired"}',
                )
                with pytest.raises(ClientError):
                    await client.list_tables()

        assert len(http_stubber.requests) == 1
        refresh_using.assert_not_called()
        assert credentials.refresh_needed()
