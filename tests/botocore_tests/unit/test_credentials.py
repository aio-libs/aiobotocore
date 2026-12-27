"""
These tests have been taken from
https://github.com/boto/botocore/blob/develop/tests/unit/test_credentials.py
and adapted to work with asyncio and pytest
"""

import asyncio
import base64
import json
import logging
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from functools import partial
from unittest import TestCase, mock
from urllib.parse import urlsplit

import botocore.exceptions
import pytest
import wrapt
from botocore.configprovider import ConfigValueStore
from botocore.credentials import (
    Credentials,
    JSONFileCache,
    ReadOnlyCredentials,
)
from botocore.exceptions import (
    ClientError,
    LoginError,
    MissingDependencyException,
)
from botocore.stub import Stubber
from botocore.utils import (
    FileWebIdentityTokenLoader,
    SSOTokenLoader,
    datetime2timestamp,
)
from dateutil.tz import tzlocal, tzutc

from aiobotocore import credentials
from aiobotocore._async_primitives import (
    AsyncPrimitives,
    infer_async_primitives,
)
from aiobotocore._httpx import httpx
from aiobotocore.config import AioConfig
from aiobotocore.credentials import (
    AioAssumeRoleProvider,
    AioCanonicalNameCredentialSourcer,
    AioContainerProvider,
    AioEnvProvider,
    AioInstanceMetadataProvider,
    AioLoginProvider,
    AioProfileProviderBuilder,
    AioSSOCredentialFetcher,
    AioSSOProvider,
)
from aiobotocore.httpxsession import is_httpx_session_cls
from aiobotocore.session import AioSession
from tests.botocore_tests import random_chars, requires_crt, skip_if_crt
from tests.botocore_tests.helpers import StubbedSession

SAMPLE_SIGN_IN_DPOP_PEM = (
    '-----BEGIN EC PRIVATE KEY-----\n'
    'MHcCAQEEIDXxfh2F6vl+AX+tK/jvY5ll6aZ9n8sI2ODsWCmrsx'
    'SDoAoGCCqGSM49\nAwEHoUQDQgAERKnl1X15pEx7ebbMQ0dFw6'
    'VeOuCjEuh3NT8dwnBHYyF/7YDy8+Fu\nCx+4wgiSs9sRD3LaDK'
    'CjIbbmEq07Jw59YQ==\n-----END EC PRIVATE KEY-----\n'
)


# From class TestCredentials(BaseEnvVar):
@pytest.mark.parametrize(
    "access,secret", [('foo\xe2\x80\x99', 'bar\xe2\x80\x99'), ('foo', 'bar')]
)
def test_credentials_normalization(access, secret):
    c = credentials.AioCredentials(access, secret)
    assert isinstance(c.access_key, str)
    assert isinstance(c.secret_key, str)


# From class TestAssumeRoleCredentialFetcher(BaseEnvVar):
def assume_role_client_creator(with_response):
    class _Client:
        def __init__(self, resp):
            self._resp = resp

            self._called = []
            self._call_count = 0

        async def assume_role(self, *args, **kwargs):
            self._call_count += 1
            self._called.append((args, kwargs))

            if isinstance(self._resp, list):
                return self._resp.pop(0)
            return self._resp

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc_val, exc_tb):
            pass

    return mock.Mock(return_value=_Client(with_response))


def some_future_time():
    timeobj = datetime.now(tzlocal())
    return timeobj + timedelta(hours=24)


def get_expected_creds_from_response(response):
    expiration = response['Credentials']['Expiration']
    if isinstance(expiration, datetime):
        expiration = expiration.isoformat()
    return {
        'access_key': response['Credentials']['AccessKeyId'],
        'secret_key': response['Credentials']['SecretAccessKey'],
        'token': response['Credentials']['SessionToken'],
        'expiry_time': expiration,
        'account_id': response.get('Credentials', {}).get('AccountId'),
    }


# From class CredentialResolverTest(BaseEnvVar):
@pytest.fixture
def credential_provider():
    def _f(method, canonical_name, creds='None'):
        # 'None' so that we can differentiate from None
        provider = mock.Mock()
        provider.METHOD = method
        provider.CANONICAL_NAME = canonical_name

        async def load():
            if creds != 'None':
                return creds

            return mock.Mock()

        provider.load = load
        return provider

    return _f


async def test_assumerolefetcher_no_cache():
    response = {
        'Credentials': {
            'AccessKeyId': 'foo',
            'SecretAccessKey': 'bar',
            'SessionToken': 'baz',
            'Expiration': some_future_time().isoformat(),
        },
    }
    refresher = credentials.AioAssumeRoleCredentialFetcher(
        assume_role_client_creator(response),
        credentials.AioCredentials('a', 'b', 'c'),
        'myrole',
    )

    expected_response = get_expected_creds_from_response(response)
    response = await refresher.fetch_credentials()

    assert response == expected_response


async def test_assumerolefetcher_cache_key_with_role_session_name():
    response = {
        'Credentials': {
            'AccessKeyId': 'foo',
            'SecretAccessKey': 'bar',
            'SessionToken': 'baz',
            'Expiration': some_future_time().isoformat(),
        },
    }
    cache = {}
    client_creator = assume_role_client_creator(response)
    role_session_name = 'my_session_name'

    refresher = credentials.AioAssumeRoleCredentialFetcher(
        client_creator,
        credentials.AioCredentials('a', 'b', 'c'),
        'myrole',
        cache=cache,
        extra_args={'RoleSessionName': role_session_name},
    )
    await refresher.fetch_credentials()

    # This is the sha256 hex digest of the expected assume role args.
    cache_key = '2964201f5648c8be5b9460a9cf842d73a266daf2'
    assert cache_key in cache
    assert cache[cache_key] == response


async def test_assumerolefetcher_cache_in_cache_but_expired():
    response = {
        'Credentials': {
            'AccessKeyId': 'foo',
            'SecretAccessKey': 'bar',
            'SessionToken': 'baz',
            'Expiration': some_future_time().isoformat(),
        },
    }
    client_creator = assume_role_client_creator(response)
    cache = {
        'development--myrole': {
            'Credentials': {
                'AccessKeyId': 'foo-cached',
                'SecretAccessKey': 'bar-cached',
                'SessionToken': 'baz-cached',
                'Expiration': datetime.now(tzlocal()),
            }
        }
    }

    refresher = credentials.AioAssumeRoleCredentialFetcher(
        client_creator,
        credentials.AioCredentials('a', 'b', 'c'),
        'myrole',
        cache=cache,
    )
    expected = get_expected_creds_from_response(response)
    response = await refresher.fetch_credentials()

    assert response == expected


async def test_assumerolefetcher_mfa():
    response = {
        'Credentials': {
            'AccessKeyId': 'foo',
            'SecretAccessKey': 'bar',
            'SessionToken': 'baz',
            'Expiration': some_future_time().isoformat(),
        },
    }
    client_creator = assume_role_client_creator(response)
    prompter = mock.Mock(return_value='token-code')
    mfa_serial = 'mfa'

    refresher = credentials.AioAssumeRoleCredentialFetcher(
        client_creator,
        credentials.AioCredentials('a', 'b', 'c'),
        'myrole',
        extra_args={'SerialNumber': mfa_serial},
        mfa_prompter=prompter,
    )
    await refresher.fetch_credentials()

    # Slighly different to the botocore mock
    client = client_creator.return_value
    assert client._call_count == 1
    call_kwargs = client._called[0][1]
    assert call_kwargs['SerialNumber'] == 'mfa'
    assert call_kwargs['RoleArn'] == 'myrole'
    assert call_kwargs['TokenCode'] == 'token-code'


async def test_assumerolefetcher_account_id_with_valid_arn():
    response = {
        'Credentials': {
            'AccessKeyId': 'foo',
            'SecretAccessKey': 'bar',
            'SessionToken': 'baz',
            'Expiration': some_future_time().isoformat(),
            'AccountId': '123456789012',
        },
        'AssumedRoleUser': {
            'AssumedRoleId': 'myroleid',
            'Arn': 'arn:aws:iam::123456789012:role/RoleA',
        },
    }
    client_creator = assume_role_client_creator(with_response=response)
    refresher = credentials.AioAssumeRoleCredentialFetcher(
        client_creator,
        credentials.AioCredentials('a', 'b', 'c'),
        'myrole',
    )
    expected_response = get_expected_creds_from_response(response)
    response = await refresher.fetch_credentials()
    assert response == expected_response
    assert response['account_id'] == '123456789012'


async def test_assumerolefetcher_account_id_with_invalid_arn():
    response = {
        'Credentials': {
            'AccessKeyId': 'foo',
            'SecretAccessKey': 'bar',
            'SessionToken': 'baz',
            'Expiration': some_future_time().isoformat(),
        },
        'AssumedRoleUser': {
            'AssumedRoleId': 'myroleid',
            'Arn': 'invalid-arn',
        },
    }
    client_creator = assume_role_client_creator(with_response=response)
    refresher = credentials.AioAssumeRoleCredentialFetcher(
        client_creator,
        credentials.AioCredentials('a', 'b', 'c'),
        'myrole',
    )
    expected_response = get_expected_creds_from_response(response)
    response = await refresher.fetch_credentials()
    assert response == expected_response
    assert response['account_id'] is None


@mock.patch('aiobotocore.credentials.register_feature_ids')
async def test_assumerolefetcher_feature_ids_registered_during_get_credentials(
    mock_register,
):
    response = {
        'Credentials': {
            'AccessKeyId': 'foo',
            'SecretAccessKey': 'bar',
            'SessionToken': 'baz',
            'Expiration': some_future_time(),
        }
    }
    client_creator = assume_role_client_creator(with_response=response)
    fetcher = credentials.AioAssumeRoleCredentialFetcher(
        client_creator,
        credentials.AioCredentials('a', 'b', 'c'),
        'myrole',
    )

    test_feature_ids = {'test_feature_1', 'test_feature_2'}
    fetcher.feature_ids = test_feature_ids

    await fetcher.fetch_credentials()
    # Verify register_credential_feature_ids was called with test feature IDs
    mock_register.assert_called_once_with(test_feature_ids)


async def test_recursive_assume_role(assume_role_setup):
    self = assume_role_setup

    config = (
        '[profile A]\n'
        'role_arn = arn:aws:iam::123456789:role/RoleA\n'
        'source_profile = B\n\n'
        '[profile B]\n'
        'role_arn = arn:aws:iam::123456789:role/RoleB\n'
        'source_profile = C\n\n'
        '[profile C]\n'
        'aws_access_key_id = abc123\n'
        'aws_secret_access_key = def456\n'
    )
    self.write_config(config)

    profile_b_creds = self.create_random_credentials()
    profile_b_response = self.create_assume_role_response(profile_b_creds)
    profile_a_creds = self.create_random_credentials()
    profile_a_response = self.create_assume_role_response(profile_a_creds)

    async with self.create_session(profile='A') as (session, stubber):
        stubber.add_response('assume_role', profile_b_response)
        stubber.add_response('assume_role', profile_a_response)

        actual_creds = await session.get_credentials()
        await self.assert_creds_equal(actual_creds, profile_a_creds)
        stubber.assert_no_pending_responses()


# From class TestAssumeRole(BaseAssumeRoleTest):
async def test_assume_role_resolves_account_id(assume_role_setup):
    self = assume_role_setup

    config = (
        '[profile A]\n'
        'role_arn = arn:aws:iam::1234567890:role/RoleA\n'
        'source_profile = B\n\n'
        '[profile B]\n'
        'aws_access_key_id = foo\n'
        'aws_secret_access_key = bar\n'
    )
    self.write_config(config)
    expected_creds = self.create_random_credentials()
    response = self.create_assume_role_response(expected_creds)

    async with self.create_session(profile='A') as (session, stubber):
        stubber.add_response('assume_role', response)

        actual_creds = await session.get_credentials()
        await self.assert_creds_equal(actual_creds, expected_creds)
        # So calling .account_id would cause deferred credentials to be loaded,
        # according to the source, you're supposed to call get_frozen_credentials
        # so will do that.
        actual_creds = await actual_creds.get_frozen_credentials()
        assert actual_creds.account_id == '1234567890'


# From class TestAssumeRoleWithWebIdentityCredentialFetcher(BaseEnvVar):
def assume_role_web_identity_client_creator(with_response):
    class _Client:
        def __init__(self, resp):
            self._resp = resp

            self._called = []
            self._call_count = 0

        async def assume_role_with_web_identity(self, *args, **kwargs):
            self._call_count += 1
            self._called.append((args, kwargs))

            if isinstance(self._resp, list):
                return self._resp.pop(0)
            return self._resp

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc_val, exc_tb):
            pass

    return mock.Mock(return_value=_Client(with_response))


async def test_webidentfetcher_no_cache():
    response = {
        'Credentials': {
            'AccessKeyId': 'foo',
            'SecretAccessKey': 'bar',
            'SessionToken': 'baz',
            'Expiration': some_future_time().isoformat(),
        },
    }
    refresher = credentials.AioAssumeRoleWithWebIdentityCredentialFetcher(
        assume_role_web_identity_client_creator(response),
        lambda: 'totally.a.token',
        'myrole',
    )

    expected_response = get_expected_creds_from_response(response)
    response = await refresher.fetch_credentials()

    assert response == expected_response


async def test_webidentfetcher_account_id_with_valid_arn():
    response = {
        'Credentials': {
            'AccessKeyId': 'foo',
            'SecretAccessKey': 'bar',
            'SessionToken': 'baz',
            'Expiration': some_future_time().isoformat(),
            'AccountId': '123456789012',
        },
        'AssumedRoleUser': {
            'AssumedRoleId': 'myroleid',
            'Arn': 'arn:aws:iam::123456789012:role/RoleA',
        },
    }
    client_creator = assume_role_web_identity_client_creator(
        with_response=response
    )
    refresher = credentials.AioAssumeRoleWithWebIdentityCredentialFetcher(
        client_creator,
        lambda: 'totally.a.token',
        'myrole',
    )
    expected_response = get_expected_creds_from_response(response)
    response = await refresher.fetch_credentials()
    assert response == expected_response
    assert response['account_id'] == '123456789012'


async def test_webidentfetcher_account_id_with_invalid_arn():
    response = {
        'Credentials': {
            'AccessKeyId': 'foo',
            'SecretAccessKey': 'bar',
            'SessionToken': 'baz',
            'Expiration': some_future_time().isoformat(),
        },
        'AssumedRoleUser': {
            'AssumedRoleId': 'myroleid',
            'Arn': 'invalid-arn',
        },
    }
    client_creator = assume_role_web_identity_client_creator(
        with_response=response
    )
    refresher = credentials.AioAssumeRoleWithWebIdentityCredentialFetcher(
        client_creator,
        lambda: 'totally.a.token',
        'myrole',
    )
    expected_response = get_expected_creds_from_response(response)
    response = await refresher.fetch_credentials()
    assert response == expected_response
    assert response['account_id'] is None


@mock.patch('aiobotocore.credentials.register_feature_ids')
async def test_webidentfetcher_feature_ids_registered_during_get_credentials(
    mock_register,
):
    response = {
        'Credentials': {
            'AccessKeyId': 'foo',
            'SecretAccessKey': 'bar',
            'SessionToken': 'baz',
            'Expiration': some_future_time(),
        }
    }
    client_creator = assume_role_web_identity_client_creator(
        with_response=response
    )
    fetcher = credentials.AioAssumeRoleWithWebIdentityCredentialFetcher(
        client_creator,
        lambda: 'totally.a.token',
        'myrole',
    )

    test_feature_ids = {'test_feature_1', 'test_feature_2'}
    fetcher.feature_ids = test_feature_ids

    await fetcher.fetch_credentials()
    # Verify register_credential_feature_ids was called with test feature IDs
    mock_register.assert_called_once_with(test_feature_ids)


async def test_credresolver_load_credentials_single_provider(
    credential_provider,
):
    provider1 = credential_provider(
        'provider1',
        'CustomProvider1',
        credentials.AioCredentials('a', 'b', 'c'),
    )
    resolver = credentials.AioCredentialResolver(providers=[provider1])

    creds = await resolver.load_credentials()
    assert creds.access_key == 'a'
    assert creds.secret_key == 'b'
    assert creds.token == 'c'


async def test_credresolver_no_providers(credential_provider):
    provider1 = credential_provider('provider1', 'CustomProvider1', None)
    resolver = credentials.AioCredentialResolver(providers=[provider1])

    creds = await resolver.load_credentials()
    assert creds is None


# From class TestCanonicalNameSourceProvider(BaseEnvVar):
async def test_canonicalsourceprovider_source_creds(credential_provider):
    creds = credentials.AioCredentials('a', 'b', 'c')
    provider1 = credential_provider('provider1', 'CustomProvider1', creds)
    provider2 = credential_provider('provider2', 'CustomProvider2')
    provider = credentials.AioCanonicalNameCredentialSourcer(
        providers=[provider1, provider2]
    )

    result = await provider.source_credentials('CustomProvider1')
    assert result is creds


async def test_canonicalsourceprovider_source_creds_case_insensitive(
    credential_provider,
):
    creds = credentials.AioCredentials('a', 'b', 'c')
    provider1 = credential_provider('provider1', 'CustomProvider1', creds)
    provider2 = credential_provider('provider2', 'CustomProvider2')
    provider = credentials.AioCanonicalNameCredentialSourcer(
        providers=[provider1, provider2]
    )

    result = await provider.source_credentials('cUsToMpRoViDeR1')
    assert result is creds


# From class TestAssumeRoleCredentialProvider(unittest.TestCase):
@pytest.fixture
def assumerolecredprovider_config_loader():
    fake_config = {
        'profiles': {
            'development': {
                'role_arn': 'myrole',
                'source_profile': 'longterm',
            },
            'longterm': {
                'aws_access_key_id': 'akid',
                'aws_secret_access_key': 'skid',
            },
            'non-static': {
                'role_arn': 'myrole',
                'credential_source': 'Environment',
            },
            'chained': {
                'role_arn': 'chained-role',
                'source_profile': 'development',
            },
        }
    }

    def _f(config=None):
        return lambda: config or fake_config

    return _f


async def test_assumerolecredprovider_assume_role_no_cache(
    credential_provider, assumerolecredprovider_config_loader
):
    creds = credentials.AioCredentials('a', 'b', 'c')
    provider1 = credential_provider('provider1', 'CustomProvider1', creds)
    provider2 = credential_provider('provider2', 'CustomProvider2')
    provider = credentials.AioCanonicalNameCredentialSourcer(
        providers=[provider1, provider2]
    )

    result = await provider.source_credentials('cUsToMpRoViDeR1')
    assert result is creds

    response = {
        'Credentials': {
            'AccessKeyId': 'foo',
            'SecretAccessKey': 'bar',
            'SessionToken': 'baz',
            'Expiration': some_future_time().isoformat(),
        },
    }
    client_creator = assume_role_client_creator(response)
    provider = credentials.AioAssumeRoleProvider(
        assumerolecredprovider_config_loader(),
        client_creator,
        cache={},
        profile_name='development',
    )

    creds = await provider.load()

    # So calling .access_key would cause deferred credentials to be loaded,
    # according to the source, you're supposed to call get_frozen_credentials
    # so will do that.
    creds = await creds.get_frozen_credentials()
    assert creds.access_key == 'foo'
    assert creds.secret_key == 'bar'
    assert creds.token == 'baz'


# MFA
async def test_assumerolecredprovider_mfa(
    credential_provider, assumerolecredprovider_config_loader
):
    fake_config = {
        'profiles': {
            'development': {
                'role_arn': 'myrole',
                'source_profile': 'longterm',
                'mfa_serial': 'mfa',
            },
            'longterm': {
                'aws_access_key_id': 'akid',
                'aws_secret_access_key': 'skid',
            },
            'non-static': {
                'role_arn': 'myrole',
                'credential_source': 'Environment',
            },
            'chained': {
                'role_arn': 'chained-role',
                'source_profile': 'development',
            },
        }
    }

    response = {
        'Credentials': {
            'AccessKeyId': 'foo',
            'SecretAccessKey': 'bar',
            'SessionToken': 'baz',
            'Expiration': some_future_time().isoformat(),
        },
    }
    client_creator = assume_role_client_creator(response)
    prompter = mock.Mock(return_value='token-code')
    provider = credentials.AioAssumeRoleProvider(
        assumerolecredprovider_config_loader(fake_config),
        client_creator,
        cache={},
        profile_name='development',
        prompter=prompter,
    )

    creds = await provider.load()
    # So calling .access_key would cause deferred credentials to be loaded,
    # according to the source, you're supposed to call get_frozen_credentials
    # so will do that.
    await creds.get_frozen_credentials()

    client = client_creator.return_value
    assert client._call_count == 1
    call_kwargs = client._called[0][1]
    assert call_kwargs['SerialNumber'] == 'mfa'
    assert call_kwargs['RoleArn'] == 'myrole'
    assert call_kwargs['TokenCode'] == 'token-code'


async def test_assumerolecredprovider_mfa_cannot_refresh_credentials(
    credential_provider, assumerolecredprovider_config_loader
):
    fake_config = {
        'profiles': {
            'development': {
                'role_arn': 'myrole',
                'source_profile': 'longterm',
                'mfa_serial': 'mfa',
            },
            'longterm': {
                'aws_access_key_id': 'akid',
                'aws_secret_access_key': 'skid',
            },
            'non-static': {
                'role_arn': 'myrole',
                'credential_source': 'Environment',
            },
            'chained': {
                'role_arn': 'chained-role',
                'source_profile': 'development',
            },
        }
    }

    expiration_time = some_future_time()
    response = {
        'Credentials': {
            'AccessKeyId': 'foo',
            'SecretAccessKey': 'bar',
            'SessionToken': 'baz',
            'Expiration': expiration_time.isoformat(),
        },
    }
    client_creator = assume_role_client_creator(response)
    prompter = mock.Mock(return_value='token-code')
    provider = credentials.AioAssumeRoleProvider(
        assumerolecredprovider_config_loader(fake_config),
        client_creator,
        cache={},
        profile_name='development',
        prompter=prompter,
    )

    local_now = mock.Mock(return_value=datetime.now(tzlocal()))
    with mock.patch('aiobotocore.credentials._local_now', local_now):
        creds = await provider.load()
        await creds.get_frozen_credentials()

        local_now.return_value = expiration_time
        with pytest.raises(credentials.RefreshWithMFAUnsupportedError):
            await creds.get_frozen_credentials()


# From class TestAssumeRoleWithWebIdentityCredentialProvider
async def test_assumerolewebidentprovider_no_cache():
    future = datetime.now(tzlocal()) + timedelta(hours=24)

    response = {
        'Credentials': {
            'AccessKeyId': 'foo',
            'SecretAccessKey': 'bar',
            'SessionToken': 'baz',
            'Expiration': future.isoformat(),
        },
    }

    # client
    client_creator = assume_role_web_identity_client_creator(response)

    mock_loader = mock.Mock(spec=FileWebIdentityTokenLoader)
    mock_loader.return_value = 'totally.a.token'
    mock_loader_cls = mock.Mock(return_value=mock_loader)

    config = {
        'profiles': {
            'some-profile': {
                'role_arn': 'arn:aws:iam::123:role/role-name',
                'web_identity_token_file': '/some/path/token.jwt',
            }
        }
    }

    provider = credentials.AioAssumeRoleWithWebIdentityProvider(
        load_config=lambda: config,
        client_creator=client_creator,
        cache={},
        profile_name='some-profile',
        token_loader_cls=mock_loader_cls,
    )

    creds = await provider.load()
    creds = await creds.get_frozen_credentials()
    assert creds.access_key == 'foo'
    assert creds.secret_key == 'bar'
    assert creds.token == 'baz'

    mock_loader_cls.assert_called_with('/some/path/token.jwt')


# From class TestContainerProvider(BaseEnvVar):
def full_url(url):
    return f'http://{credentials.AioContainerMetadataFetcher.IP_ADDRESS}{url}'


async def test_containerprovider_can_retrieve_account_id():
    environ = {
        'AWS_CONTAINER_CREDENTIALS_RELATIVE_URI': '/latest/credentials?id=foo'
    }
    fetcher = mock.AsyncMock()
    fetcher.full_url = full_url
    timeobj = datetime.now(tzlocal())
    timestamp = (timeobj + timedelta(hours=24)).isoformat()
    fetcher.retrieve_full_uri.return_value = {
        "AccessKeyId": "access_key",
        "SecretAccessKey": "secret_key",
        "Token": "token",
        "Expiration": timestamp,
        "AccountId": "account_id",
    }
    provider = credentials.AioContainerProvider(environ, fetcher)
    creds = await provider.load()

    fetcher.retrieve_full_uri.assert_called_with(
        full_url('/latest/credentials?id=foo'), headers=None
    )
    assert creds.method == 'container-role'
    creds = await creds.get_frozen_credentials()
    assert creds.access_key == 'access_key'
    assert creds.secret_key == 'secret_key'
    assert creds.token == 'token'
    assert creds.account_id == 'account_id'


# From class TestEnvVar(BaseEnvVar):
async def test_envvarprovider_env_var_present():
    environ = {
        'AWS_ACCESS_KEY_ID': 'foo',
        'AWS_SECRET_ACCESS_KEY': 'bar',
    }
    provider = credentials.AioEnvProvider(environ)
    creds = await provider.load()
    assert isinstance(creds, credentials.AioCredentials)

    assert creds.access_key == 'foo'
    assert creds.secret_key == 'bar'
    assert creds.method == 'env'


async def test_envvarprovider_env_var_absent():
    environ = {}
    provider = credentials.AioEnvProvider(environ)
    creds = await provider.load()
    assert creds is None


async def test_envvarprovider_env_var_expiry():
    expiry_time = datetime.now(tzlocal()) - timedelta(hours=1)
    environ = {
        'AWS_ACCESS_KEY_ID': 'foo',
        'AWS_SECRET_ACCESS_KEY': 'bar',
        'AWS_CREDENTIAL_EXPIRATION': expiry_time.isoformat(),
    }
    provider = credentials.AioEnvProvider(environ)
    creds = await provider.load()
    assert isinstance(creds, credentials.AioRefreshableCredentials)

    del environ['AWS_CREDENTIAL_EXPIRATION']

    with pytest.raises(botocore.exceptions.PartialCredentialsError):
        await creds.get_frozen_credentials()


async def test_envvarprovider_envvars_found_with_account_id():
    environ = {
        'AWS_ACCESS_KEY_ID': 'foo',
        'AWS_SECRET_ACCESS_KEY': 'bar',
        'AWS_ACCOUNT_ID': 'baz',
    }
    provider = credentials.AioEnvProvider(environ)
    creds = await provider.load()
    assert creds is not None
    assert creds.access_key == 'foo'
    assert creds.secret_key == 'bar'
    assert creds.account_id == 'baz'
    assert creds.method == 'env'


async def test_envvarprovider_can_override_account_id_env_var_mapping():
    environ = {
        'AWS_ACCESS_KEY_ID': 'foo',
        'AWS_SECRET_ACCESS_KEY': 'bar',
        'AWS_SESSION_TOKEN': 'baz',
        'FOO_ACCOUNT_ID': 'bin',
    }
    provider = credentials.AioEnvProvider(
        environ, {'account_id': 'FOO_ACCOUNT_ID'}
    )
    creds = await provider.load()
    assert creds.access_key == 'foo'
    assert creds.secret_key == 'bar'
    assert creds.token == 'baz'
    assert creds.account_id == 'bin'


# From class TestConfigFileProvider(BaseEnvVar):
@pytest.fixture
def profile_config():
    parser = mock.Mock()
    profile_config = {
        'aws_access_key_id': 'a',
        'aws_secret_access_key': 'b',
        'aws_session_token': 'c',
        # Non creds related configs can be in a session's # config.
        'region': 'us-west-2',
        'output': 'json',
    }
    parsed = {'profiles': {'default': profile_config}}
    parser.return_value = parsed
    return parser


async def test_configprovider_file_exists(profile_config):
    provider = credentials.AioConfigProvider(
        'cli.cfg', 'default', profile_config
    )
    creds = await provider.load()
    assert isinstance(creds, credentials.AioCredentials)

    assert creds.access_key == 'a'
    assert creds.secret_key == 'b'
    assert creds.method == 'config-file'


async def test_configprovider_file_missing_profile(profile_config):
    provider = credentials.AioConfigProvider(
        'cli.cfg', 'NOT-default', profile_config
    )
    creds = await provider.load()
    assert creds is None


async def test_configprovider_config_file_with_account_id():
    profile_config = {
        'aws_access_key_id': 'foo',
        'aws_secret_access_key': 'bar',
        'aws_session_token': 'baz',
        'aws_account_id': 'bin',
    }
    parsed = {'profiles': {'default': profile_config}}
    parser = mock.Mock()
    parser.return_value = parsed
    provider = credentials.AioConfigProvider('cli.cfg', 'default', parser)
    creds = await provider.load()
    assert creds is not None
    assert creds.access_key == 'foo'
    assert creds.secret_key == 'bar'
    assert creds.token == 'baz'
    assert creds.method == 'config-file'
    assert creds.account_id == 'bin'


# From class TestSharedCredentialsProvider(BaseEnvVar):
async def test_sharedcredentials_file_exists():
    parser = mock.Mock()
    parser.return_value = {
        'default': {
            'aws_access_key_id': 'foo',
            'aws_secret_access_key': 'bar',
        }
    }

    provider = credentials.AioSharedCredentialProvider(
        creds_filename='~/.aws/creds',
        profile_name='default',
        ini_parser=parser,
    )
    creds = await provider.load()
    assert isinstance(creds, credentials.AioCredentials)

    assert creds.access_key == 'foo'
    assert creds.secret_key == 'bar'
    assert creds.method == 'shared-credentials-file'


async def test_sharedcredentials_file_missing():
    parser = mock.Mock()
    parser.side_effect = botocore.exceptions.ConfigNotFound(path='foo')

    provider = credentials.AioSharedCredentialProvider(
        creds_filename='~/.aws/creds', profile_name='dev', ini_parser=parser
    )
    creds = await provider.load()
    assert creds is None


async def test_sharedcredentials_credentials_file_exists_with_account_id():
    parser = mock.Mock()
    parser.return_value = {
        'default': {
            'aws_access_key_id': 'foo',
            'aws_secret_access_key': 'bar',
            'aws_session_token': 'baz',
            'aws_account_id': 'bin',
        }
    }
    provider = credentials.AioSharedCredentialProvider(
        creds_filename='~/.aws/creds',
        profile_name='default',
        ini_parser=parser,
    )
    creds = await provider.load()
    assert creds is not None
    assert creds.access_key == 'foo'
    assert creds.secret_key == 'bar'
    assert creds.token == 'baz'
    assert creds.method == 'shared-credentials-file'
    assert creds.account_id == 'bin'


# From class TestBotoProvider(BaseEnvVar):
async def test_botoprovider_file_exists():
    parser = mock.Mock()
    parser.return_value = {
        'Credentials': {
            'aws_access_key_id': 'a',
            'aws_secret_access_key': 'b',
        }
    }

    provider = credentials.AioBotoProvider(environ={}, ini_parser=parser)
    creds = await provider.load()
    assert isinstance(creds, credentials.AioCredentials)

    assert creds.access_key == 'a'
    assert creds.secret_key == 'b'
    assert creds.method == 'boto-config'


async def test_botoprovider_file_missing():
    parser = mock.Mock()
    parser.side_effect = botocore.exceptions.ConfigNotFound(path='foo')

    provider = credentials.AioBotoProvider(environ={}, ini_parser=parser)
    creds = await provider.load()
    assert creds is None


# From class TestOriginalEC2Provider(BaseEnvVar):
async def test_originalec2provider_file_exists():
    envrion = {'AWS_CREDENTIAL_FILE': 'foo.cfg'}
    parser = mock.Mock()
    parser.return_value = {
        'AWSAccessKeyId': 'a',
        'AWSSecretKey': 'b',
    }

    provider = credentials.AioOriginalEC2Provider(
        environ=envrion, parser=parser
    )
    creds = await provider.load()
    assert isinstance(creds, credentials.AioCredentials)

    assert creds.access_key == 'a'
    assert creds.secret_key == 'b'
    assert creds.method == 'ec2-credentials-file'


async def test_originalec2provider_file_missing():
    provider = credentials.AioOriginalEC2Provider(environ={})
    creds = await provider.load()
    assert creds is None


# From class TestCreateCredentialResolver
@pytest.fixture
def mock_session():
    def _f(config_loader: ConfigValueStore | None = None) -> AioSession:
        if not config_loader:
            config_loader = ConfigValueStore()

        fake_instance_variables = {
            'credentials_file': 'a',
            'legacy_config_file': 'b',
            'config_file': 'c',
            'metadata_service_timeout': 1,
            'metadata_service_num_attempts': 1,
            'imds_use_ipv6': 'false',
        }

        def fake_get_component(self, key):
            if key == 'config_provider':
                return config_loader
            return None

        def fake_set_config_variable(self, logical_name, value):
            fake_instance_variables[logical_name] = value

        session = mock.Mock(spec=AioSession)
        session.get_component = fake_get_component
        session.full_config = {}
        # A real string, not a Mock: it becomes the IMDS request's User-Agent
        # header, and httpx rejects non-str/bytes header values.
        session.user_agent.return_value = 'aiobotocore-test'

        for name, value in fake_instance_variables.items():
            config_loader.set_config_variable(name, value)

        session.get_config_variable = config_loader.get_config_variable
        session.set_config_variable = fake_set_config_variable

        return session

    return _f


async def test_createcredentialresolver(mock_session, http_session_cls):
    session = mock_session()

    resolver = credentials.create_credential_resolver(
        session,
        async_primitives=infer_async_primitives(http_session_cls),
    )
    assert isinstance(resolver, credentials.AioCredentialResolver)

    if infer_async_primitives(http_session_cls) is AsyncPrimitives.ANYIO:
        assert isinstance(
            resolver.providers[0], credentials.AnyioAssumeRoleProvider
        )
        assert isinstance(
            resolver.providers[-2], credentials.AnyioContainerProvider
        )
        assert isinstance(
            resolver.providers[-1],
            credentials.AnyioInstanceMetadataProvider,
        )


def test_createcredentialresolver_uses_anyio_credential_providers(
    mock_session,
):
    if httpx is None:
        pytest.skip('requires an HTTPX backend')

    resolver = credentials.create_credential_resolver(
        mock_session(), async_primitives=AsyncPrimitives.ANYIO
    )

    assert isinstance(
        resolver.providers[0], credentials.AnyioAssumeRoleProvider
    )
    credential_sources = resolver.providers[0]._credential_sourcer._providers
    assert isinstance(credential_sources[0], credentials.AnyioEnvProvider)
    assert any(
        isinstance(provider, credentials.AnyioProcessProvider)
        for provider in resolver.providers
    )
    assert any(
        isinstance(
            provider,
            credentials.AnyioAssumeRoleWithWebIdentityProvider,
        )
        for provider in resolver.providers
    )
    assert any(
        isinstance(provider, credentials.AnyioSSOProvider)
        for provider in resolver.providers
    )
    assert any(
        isinstance(provider, credentials.AnyioLoginProvider)
        for provider in resolver.providers
    )
    assert isinstance(
        resolver.providers[-2], credentials.AnyioContainerProvider
    )
    assert isinstance(
        resolver.providers[-1], credentials.AnyioInstanceMetadataProvider
    )


async def test_get_credentials(mock_session, http_session_cls):
    session = mock_session()

    resolver = credentials.create_credential_resolver(
        session,
        async_primitives=infer_async_primitives(http_session_cls),
    )
    creds = await resolver.load_credentials()

    assert creds is None


async def test_get_credentials_uses_session_async_primitives(
    mock_session, http_session_cls
):
    session = mock_session()
    session._async_primitives = infer_async_primitives(http_session_cls)
    resolver = mock.Mock()
    resolver.load_credentials = mock.AsyncMock(return_value=None)

    with mock.patch(
        'aiobotocore.credentials.create_credential_resolver',
        return_value=resolver,
    ) as create_resolver:
        await credentials.get_credentials(session)

    create_resolver.assert_called_once_with(
        session, async_primitives=session._async_primitives
    )
    resolver.load_credentials.assert_awaited_once_with()


class Self:
    pass


class _AsyncCtx:
    def __init__(self, value):
        self._value = value

    async def __aenter__(self):
        return self._value

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        pass


# From class TestSSOCredentialFetcher:
@pytest.fixture
async def ssl_credential_fetcher_setup(session, http_session_cls):
    async with session.create_client(
        'sso',
        region_name='us-east-1',
        config=AioConfig(http_session_cls=http_session_cls),
    ) as sso:
        self = Self()
        self.sso = sso
        self.stubber = Stubber(self.sso)
        self.mock_session = mock.Mock(spec=AioSession)
        self.mock_session.create_client.return_value = _AsyncCtx(sso)

        self.cache = {}
        self.sso_region = 'us-east-1'
        self.start_url = 'https://d-92671207e4.awsapps.com/start'
        self.role_name = 'test-role'
        self.account_id = '1234567890'
        self.access_token = {
            'accessToken': 'some.sso.token',
            'expiresAt': '2018-10-18T22:26:40Z',
        }
        # This is just an arbitrary point in time we can pin to
        self.now = datetime(2008, 9, 23, 12, 26, 40, tzinfo=tzutc())
        # The SSO endpoint uses ms whereas the OIDC endpoint uses seconds
        self.now_timestamp = 1222172800000
        self.mock_time_fetcher = mock.Mock(return_value=self.now)

        self.loader = mock.Mock(spec=SSOTokenLoader)
        self.loader.return_value = self.access_token
        self.fetcher = AioSSOCredentialFetcher(
            self.start_url,
            self.sso_region,
            self.role_name,
            self.account_id,
            self.mock_session.create_client,
            token_loader=self.loader,
            cache=self.cache,
            time_fetcher=self.mock_time_fetcher,
        )

        tc = TestCase()
        self.assertEqual = tc.assertEqual
        self.assertRaises = tc.assertRaises
        self.assertFalse = tc.assertFalse
        yield self


@pytest.fixture
def base_env_var_setup():
    self = Self()
    self.environ = {}
    with mock.patch('os.environ', self.environ):
        yield self


def _some_future_time():
    timeobj = datetime.now(tzlocal())
    return timeobj + timedelta(hours=24)


def _create_assume_role_response(credentials, expiration=None):
    if expiration is None:
        expiration = _some_future_time()

    response = {
        'Credentials': {
            'AccessKeyId': credentials.access_key,
            'SecretAccessKey': credentials.secret_key,
            'SessionToken': credentials.token,
            'Expiration': expiration,
        },
        'AssumedRoleUser': {
            'AssumedRoleId': 'myroleid',
            'Arn': 'arn:aws:iam::1234567890:user/myuser',
        },
    }

    return response


def _create_random_credentials():
    return Credentials(
        f'fake-{random_chars(15)}',
        f'fake-{random_chars(35)}',
        f'fake-{random_chars(45)}',
        # The account_id gets resolved from the
        # Arn in create_assume_role_response().
        account_id='1234567890',
    )


async def _assert_creds_equal(c1, c2):
    c1_frozen = c1
    if not isinstance(c1_frozen, ReadOnlyCredentials):
        c1_frozen = await c1.get_frozen_credentials()
    c2_frozen = c2
    if not isinstance(c2_frozen, ReadOnlyCredentials):
        c2_frozen = c2.get_frozen_credentials()
    assert c1_frozen == c2_frozen


def _write_config(self, config):
    with open(self.config_file, 'w') as f:
        f.write(config)


@pytest.fixture
def base_assume_role_test_setup(base_env_var_setup):
    self = base_env_var_setup
    with tempfile.TemporaryDirectory() as td_name:
        self.tempdir = td_name
        self.config_file = os.path.join(self.tempdir, 'config')
        self.environ['AWS_CONFIG_FILE'] = self.config_file
        self.environ['AWS_SHARED_CREDENTIALS_FILE'] = str(uuid.uuid4())

        self.some_future_time = _some_future_time
        self.create_assume_role_response = _create_assume_role_response
        self.create_random_credentials = _create_random_credentials
        self.assert_creds_equal = _assert_creds_equal
        self.write_config = partial(_write_config, self)

        yield self


def _mock_provider(provider_cls):
    mock_instance = mock.Mock(spec=provider_cls)
    mock_instance.load.return_value = None
    mock_instance.METHOD = provider_cls.METHOD
    mock_instance.CANONICAL_NAME = provider_cls.CANONICAL_NAME
    return mock_instance


class DummyContextWrapper(wrapt.ObjectProxy):
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        pass


@asynccontextmanager
async def _create_session(self, profile=None):
    session = StubbedSession(profile=profile)

    # We have to set bogus credentials here or otherwise we'll trigger
    # an early credential chain resolution.
    async with session.create_client(
        'sts',
        aws_access_key_id='spam',
        aws_secret_access_key='eggs',
    ) as sts:
        self.mock_client_creator.return_value = DummyContextWrapper(sts)
        assume_role_provider = AioAssumeRoleProvider(
            load_config=lambda: session.full_config,
            client_creator=self.mock_client_creator,
            cache={},
            profile_name=profile,
            credential_sourcer=AioCanonicalNameCredentialSourcer(
                [
                    self.env_provider,
                    self.container_provider,
                    self.metadata_provider,
                ]
            ),
            profile_provider_builder=AioProfileProviderBuilder(
                session,
                sso_token_cache=JSONFileCache(self.tempdir),
            ),
        )
        async with session.stub('sts') as stubber:
            stubber.activate()

            component_name = 'credential_provider'
            resolver = session.get_component(component_name)
            available_methods = [p.METHOD for p in resolver.providers]
            replacements = {
                'env': self.env_provider,
                'iam-role': self.metadata_provider,
                'container-role': self.container_provider,
                'assume-role': assume_role_provider,
            }
            for name, provider in replacements.items():
                try:
                    index = available_methods.index(name)
                except ValueError:
                    # The provider isn't in the session
                    continue

                resolver.providers[index] = provider

            session.register_component('credential_provider', resolver)
            yield session, stubber


@pytest.fixture
def assume_role_setup(base_assume_role_test_setup, http_session_cls):
    self = base_assume_role_test_setup

    self.environ['AWS_ACCESS_KEY_ID'] = 'access_key'
    self.environ['AWS_SECRET_ACCESS_KEY'] = 'secret_key'

    self.mock_provider = _mock_provider
    self.create_session = partial(_create_session, self)

    self.metadata_provider = self.mock_provider(AioInstanceMetadataProvider)
    self.env_provider = self.mock_provider(AioEnvProvider)
    self.container_provider = self.mock_provider(AioContainerProvider)
    self.mock_client_creator = mock.Mock(spec=AioSession.create_client)
    self.actual_client_region = None

    current_dir = os.path.dirname(os.path.abspath(__file__))
    credential_process = os.path.join(
        current_dir, 'utils', 'credentialprocess.py'
    )
    self.credential_process = f'{sys.executable} {credential_process}'

    yield self


async def test_sso_credential_fetcher_can_fetch_credentials(
    ssl_credential_fetcher_setup,
):
    self = ssl_credential_fetcher_setup
    expected_params = {
        'roleName': self.role_name,
        'accountId': self.account_id,
        'accessToken': self.access_token['accessToken'],
    }
    expected_response = {
        'roleCredentials': {
            'accessKeyId': 'foo',
            'secretAccessKey': 'bar',
            'sessionToken': 'baz',
            'expiration': self.now_timestamp + 1000000,
        }
    }
    self.stubber.add_response(
        'get_role_credentials',
        expected_response,
        expected_params=expected_params,
    )
    with self.stubber:
        credentials = await self.fetcher.fetch_credentials()
    self.assertEqual(credentials['access_key'], 'foo')
    self.assertEqual(credentials['secret_key'], 'bar')
    self.assertEqual(credentials['token'], 'baz')
    self.assertEqual(credentials['expiry_time'], '2008-09-23T12:43:20Z')
    cache_key = '048db75bbe50955c16af7aba6ff9c41a3131bb7e'
    expected_cached_credentials = {
        'ProviderType': 'sso',
        'Credentials': {
            'AccessKeyId': 'foo',
            'SecretAccessKey': 'bar',
            'SessionToken': 'baz',
            'Expiration': '2008-09-23T12:43:20Z',
            'AccountId': '1234567890',
        },
    }
    self.assertEqual(self.cache[cache_key], expected_cached_credentials)


async def test_sso_cred_fetcher_raises_helpful_message_on_unauthorized_exception(
    ssl_credential_fetcher_setup,
):
    self = ssl_credential_fetcher_setup
    expected_params = {
        'roleName': self.role_name,
        'accountId': self.account_id,
        'accessToken': self.access_token['accessToken'],
    }
    self.stubber.add_client_error(
        'get_role_credentials',
        service_error_code='UnauthorizedException',
        expected_params=expected_params,
    )
    with self.assertRaises(botocore.exceptions.UnauthorizedSSOTokenError):
        with self.stubber:
            await self.fetcher.fetch_credentials()


async def test_sso_cred_fetcher_expired_legacy_token_has_expected_behavior(
    ssl_credential_fetcher_setup,
):
    self = ssl_credential_fetcher_setup
    # Mock the current time to be in the future after the access token has expired
    now = datetime(2018, 10, 19, 12, 26, 40, tzinfo=tzutc())
    mock_client = mock.AsyncMock()
    create_mock_client = mock.Mock(return_value=mock_client)
    fetcher = AioSSOCredentialFetcher(
        self.start_url,
        self.sso_region,
        self.role_name,
        self.account_id,
        create_mock_client,
        token_loader=self.loader,
        cache=self.cache,
        time_fetcher=mock.Mock(return_value=now),
    )
    # since the cached token is expired, an UnauthorizedSSOTokenError should be
    # raised and GetRoleCredentials should not be called.
    with self.assertRaises(botocore.exceptions.UnauthorizedSSOTokenError):
        await fetcher.fetch_credentials()
    self.assertFalse(mock_client.get_role_credentials.called)


@mock.patch('aiobotocore.credentials.register_feature_ids')
async def test_sso_cred_fetcher_feature_ids_registered_during_get_credentials(
    mock_register, ssl_credential_fetcher_setup
):
    self = ssl_credential_fetcher_setup
    response = {
        'roleCredentials': {
            'accessKeyId': 'foo',
            'secretAccessKey': 'bar',
            'sessionToken': 'baz',
            'expiration': self.now_timestamp + 1000000,
        }
    }
    params = {
        'roleName': self.role_name,
        'accountId': self.account_id,
        'accessToken': self.access_token['accessToken'],
    }
    self.stubber.add_response(
        'get_role_credentials',
        response,
        expected_params=params,
    )

    self.stubber.activate()
    try:
        fetcher = AioSSOCredentialFetcher(
            self.start_url,
            self.sso_region,
            self.role_name,
            self.account_id,
            self.mock_session.create_client,
            token_loader=self.loader,
            cache=self.cache,
            time_fetcher=self.mock_time_fetcher,
        )
        test_feature_ids = {'test_feature_1', 'test_feature_2'}
        fetcher.feature_ids = test_feature_ids
        await fetcher.fetch_credentials()
        mock_register.assert_called_once_with(test_feature_ids)
    finally:
        self.stubber.deactivate()


# from TestSSOProvider
@pytest.fixture
async def sso_provider_setup(session, http_session_cls):
    self = Self()
    with mock.patch(
        'aiobotocore.credentials.AioLoginProvider.load',
        return_value=None,
    ):
        async with session.create_client(
            'sso',
            region_name='us-east-1',
            config=AioConfig(http_session_cls=http_session_cls),
        ) as sso:
            self.sso = sso
            self.stubber = Stubber(self.sso)
            self.mock_session = mock.Mock(spec=AioSession)
            self.mock_session.create_client.return_value = _AsyncCtx(sso)

            self.sso_region = 'us-east-1'
            self.start_url = 'https://d-92671207e4.awsapps.com/start'
            self.role_name = 'test-role'
            self.account_id = '1234567890'
            self.access_token = 'some.sso.token'

            self.profile_name = 'sso-profile'
            self.config = {
                'sso_region': self.sso_region,
                'sso_start_url': self.start_url,
                'sso_role_name': self.role_name,
                'sso_account_id': self.account_id,
            }
            self.expires_at = datetime.now(tzlocal()) + timedelta(hours=24)
            self.cached_creds_key = '048db75bbe50955c16af7aba6ff9c41a3131bb7e'
            self.cached_token_key = '13f9d35043871d073ab260e020f0ffde092cb14b'
            self.cache = {
                self.cached_token_key: {
                    'accessToken': self.access_token,
                    'expiresAt': self.expires_at.strftime(
                        '%Y-%m-%dT%H:%M:%S%Z'
                    ),
                }
            }
            self._mock_load_config = partial(_mock_load_config, self)
            self._add_get_role_credentials_response = partial(
                _add_get_role_credentials_response, self
            )
            self.provider = AioSSOProvider(
                load_config=self._mock_load_config,
                client_creator=self.mock_session.create_client,
                profile_name=self.profile_name,
                cache=self.cache,
                token_cache=self.cache,
            )

            self.expected_get_role_credentials_params = {
                'roleName': self.role_name,
                'accountId': self.account_id,
                'accessToken': self.access_token,
            }
            expiration = datetime2timestamp(self.expires_at)
            self.expected_get_role_credentials_response = {
                'roleCredentials': {
                    'accessKeyId': 'foo',
                    'secretAccessKey': 'bar',
                    'sessionToken': 'baz',
                    'expiration': int(expiration * 1000),
                }
            }

            tc = TestCase()
            self.assertEqual = tc.assertEqual
            self.assertRaises = tc.assertRaises

            yield self


def _mock_load_config(self):
    return {
        'profiles': {
            self.profile_name: self.config,
        }
    }


def _add_get_role_credentials_response(self):
    self.stubber.add_response(
        'get_role_credentials',
        self.expected_get_role_credentials_response,
        self.expected_get_role_credentials_params,
    )


async def test_load_sso_credentials_without_cache(sso_provider_setup):
    self = sso_provider_setup
    _add_get_role_credentials_response(self)
    with self.stubber:
        credentials = await self.provider.load()
        credentials = await credentials.get_frozen_credentials()
        self.assertEqual(credentials.access_key, 'foo')
        self.assertEqual(credentials.secret_key, 'bar')
        self.assertEqual(credentials.token, 'baz')


async def test_load_sso_credentials_with_cache(sso_provider_setup):
    self = sso_provider_setup

    cached_creds = {
        'Credentials': {
            'AccessKeyId': 'cached-akid',
            'SecretAccessKey': 'cached-sak',
            'SessionToken': 'cached-st',
            'Expiration': self.expires_at.strftime('%Y-%m-%dT%H:%M:%S%Z'),
        }
    }
    self.cache[self.cached_creds_key] = cached_creds
    credentials = await self.provider.load()
    credentials = await credentials.get_frozen_credentials()
    self.assertEqual(credentials.access_key, 'cached-akid')
    self.assertEqual(credentials.secret_key, 'cached-sak')
    self.assertEqual(credentials.token, 'cached-st')


async def test_load_sso_credentials_with_cache_expired(sso_provider_setup):
    self = sso_provider_setup
    cached_creds = {
        'Credentials': {
            'AccessKeyId': 'expired-akid',
            'SecretAccessKey': 'expired-sak',
            'SessionToken': 'expired-st',
            'Expiration': '2002-10-22T20:52:11UTC',
        }
    }
    self.cache[self.cached_creds_key] = cached_creds

    self._add_get_role_credentials_response()
    with self.stubber:
        credentials = await self.provider.load()
        credentials = await credentials.get_frozen_credentials()

        self.assertEqual(credentials.access_key, 'foo')
        self.assertEqual(credentials.secret_key, 'bar')
        self.assertEqual(credentials.token, 'baz')


async def test_required_config_not_set(sso_provider_setup):
    self = sso_provider_setup
    del self.config['sso_start_url']
    # If any required configuration is missing we should get an error
    with self.assertRaises(botocore.exceptions.InvalidConfigError):
        await self.provider.load()


async def test_load_sso_credentials_with_account_id(sso_provider_setup):
    self = sso_provider_setup
    self._add_get_role_credentials_response()
    with self.stubber:
        credentials = await self.provider.load()
        credentials = await credentials.get_frozen_credentials()

        self.assertEqual(credentials.access_key, 'foo')
        self.assertEqual(credentials.secret_key, 'bar')
        self.assertEqual(credentials.token, 'baz')
        self.assertEqual(credentials.account_id, '1234567890')


# From class TestProcessProvider(BaseEnvVar):
@pytest.fixture()
def process_provider(http_session_cls):
    # The httpx backend (which also runs on trio) needs the anyio provider:
    # its thread fallback uses anyio, whereas the aiohttp one uses asyncio.
    provider_cls = (
        credentials.AnyioProcessProvider
        if is_httpx_session_cls(http_session_cls)
        else credentials.AioProcessProvider
    )

    def _f(profile_name='default', loaded_config=None, invoked_process=None):
        load_config = mock.Mock(return_value=loaded_config)
        popen_mock = mock.Mock(
            return_value=invoked_process or mock.Mock(),
            spec=asyncio.create_subprocess_exec,
        )
        return popen_mock, provider_cls(
            profile_name, load_config, popen=popen_mock
        )

    return _f


async def test_processprovider_falls_back_to_sync_when_subprocess_unsupported(
    process_provider, mocker
):
    # Regression for #1415: ``asyncio.SelectorEventLoop`` on Windows raises
    # ``NotImplementedError`` from ``loop.subprocess_exec``. Verify the
    # provider catches this and runs the credential process synchronously
    # in a worker thread instead of bubbling the error to the caller.
    config = {'profiles': {'default': {'credential_process': 'my-process'}}}
    stdout = json.dumps(
        {
            'Version': 1,
            'AccessKeyId': 'foo',
            'SecretAccessKey': 'bar',
            'SessionToken': 'baz',
            'Expiration': '2999-01-01T00:00:00Z',
        }
    ).encode('utf-8')

    async def popen_raises_not_implemented(*args, **kwargs):
        # Mimic SelectorEventLoop on Windows.
        raise NotImplementedError

    completed = mocker.Mock(stdout=stdout, stderr=b'', returncode=0)
    sync_run = mocker.patch(
        'aiobotocore.credentials.subprocess.run', return_value=completed
    )

    _, provider = process_provider(loaded_config=config)
    provider._popen = popen_raises_not_implemented

    creds = await provider.load()
    assert creds is not None
    frozen = await creds.get_frozen_credentials()
    assert frozen.access_key == 'foo'
    assert frozen.secret_key == 'bar'
    assert frozen.token == 'baz'
    sync_run.assert_called_once_with(
        ['my-process'], capture_output=True, check=False
    )


async def test_processprovider_can_retrieve_account_id(process_provider):
    config = {'profiles': {'default': {'credential_process': 'my-process'}}}
    invoked_process = mock.AsyncMock()
    stdout = json.dumps(
        {
            'Version': 1,
            'AccessKeyId': 'foo',
            'SecretAccessKey': 'bar',
            'SessionToken': 'baz',
            'Expiration': '2999-01-01T00:00:00Z',
            'AccountId': '123456789012',
        }
    )
    invoked_process.communicate.return_value = (stdout.encode('utf-8'), b'')
    invoked_process.returncode = 0

    popen_mock, provider = process_provider(
        loaded_config=config, invoked_process=invoked_process
    )
    creds = await provider.load()
    assert isinstance(creds, credentials.AioRefreshableCredentials)
    assert creds is not None
    assert creds.method == 'custom-process'

    creds = await creds.get_frozen_credentials()
    assert creds.access_key == 'foo'
    assert creds.secret_key == 'bar'
    assert creds.token == 'baz'
    assert creds.account_id == '123456789012'
    popen_mock.assert_called_with(
        'my-process',
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


async def test_processprovider_can_retrieve_account_id_via_profile_config(
    process_provider,
):
    config = {
        'profiles': {
            'default': {
                'credential_process': 'my-process',
                'aws_account_id': '123456789012',
            }
        }
    }
    invoked_process = mock.AsyncMock()
    stdout = json.dumps(
        {
            'Version': 1,
            'AccessKeyId': 'foo',
            'SecretAccessKey': 'bar',
            'SessionToken': 'baz',
            'Expiration': '2999-01-01T00:00:00Z',
        }
    )
    invoked_process.communicate.return_value = (stdout.encode('utf-8'), b'')
    invoked_process.returncode = 0

    popen_mock, provider = process_provider(
        loaded_config=config, invoked_process=invoked_process
    )
    creds = await provider.load()
    assert isinstance(creds, credentials.AioRefreshableCredentials)
    assert creds is not None
    assert creds.method == 'custom-process'

    creds = await creds.get_frozen_credentials()
    assert creds.access_key == 'foo'
    assert creds.secret_key == 'bar'
    assert creds.token == 'baz'
    assert creds.account_id == '123456789012'
    popen_mock.assert_called_with(
        'my-process',
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


async def test_session_retrieve_creds_via_real_subprocess(
    http_session_cls, tmp_path
):
    session = AioSession()
    session.set_default_client_config(
        AioConfig(http_session_cls=http_session_cls)
    )
    script = tmp_path / 'credential_process.py'
    script.write_text(
        "\n".join(
            [
                "import json",
                "print(json.dumps({",
                "    'Version': 1,",
                "    'AccessKeyId': 'foo',",
                "    'SecretAccessKey': 'bar',",
                "    'SessionToken': 'baz',",
                "}))",
            ]
        )
    )
    config_file = tmp_path / 'config'
    config_file.write_text(
        "\n".join(
            [
                "[default]",
                f"credential_process = {shlex.join([sys.executable, str(script)])}",
                "",
            ]
        )
    )
    session.set_config_variable('config_file', str(config_file))
    session.set_config_variable('profile', 'default')
    creds = await session.get_credentials()

    assert isinstance(creds, credentials.AioCredentials)
    assert creds is not None
    assert creds.access_key == 'foo'
    assert creds.secret_key == 'bar'
    assert creds.token == 'baz'
    assert creds.method == 'custom-process'


@pytest.fixture
def mock_base_assume_role_credential_fetcher():
    return credentials.AioBaseAssumeRoleCredentialFetcher(
        client_creator=mock.Mock(),
        role_arn='arn:aws:iam::123456789012:role/RoleA',
    )


def test_add_account_id_to_response_with_valid_arn(
    mock_base_assume_role_credential_fetcher,
):
    response = {
        'Credentials': {},
        'AssumedRoleUser': {
            'AssumedRoleId': 'myroleid',
            'Arn': 'arn:aws:iam::123456789012:role/RoleA',
        },
    }
    mock_base_assume_role_credential_fetcher._add_account_id_to_response(
        response
    )
    assert 'AccountId' in response['Credentials']
    assert response['Credentials']['AccountId'] == '123456789012'


def test_add_account_id_to_response_with_invalid_arn(
    mock_base_assume_role_credential_fetcher, caplog
):
    response = {
        'Credentials': {},
        'AssumedRoleUser': {
            'AssumedRoleId': 'myroleid',
            'Arn': 'invalid-arn',
        },
    }
    with caplog.at_level(logging.DEBUG):
        mock_base_assume_role_credential_fetcher._add_account_id_to_response(
            response
        )
    assert 'AccountId' not in response['Credentials']
    assert 'Unable to extract account ID from Arn' in caplog.text


# From class TestRefreshableCredentials(TestCredentials):
@pytest.fixture
def refreshable_creds():
    def _f(mock_time_return_value=None, refresher_return_value='METADATA'):
        refresher = mock.AsyncMock()
        future_time = datetime.now(tzlocal()) + timedelta(hours=24)
        expiry_time = datetime.now(tzlocal()) - timedelta(minutes=30)
        metadata = {
            'access_key': 'NEW-ACCESS',
            'secret_key': 'NEW-SECRET',
            'token': 'NEW-TOKEN',
            'expiry_time': future_time.isoformat(),
            'role_name': 'rolename',
        }
        refresher.return_value = (
            metadata
            if refresher_return_value == 'METADATA'
            else refresher_return_value
        )
        mock_time = mock.Mock()
        mock_time.return_value = mock_time_return_value
        creds = credentials.AioRefreshableCredentials(
            'ORIGINAL-ACCESS',
            'ORIGINAL-SECRET',
            'ORIGINAL-TOKEN',
            expiry_time,
            refresher,
            'iam-role',
            time_fetcher=mock_time,
        )
        return creds

    return _f


# From class TestDeferredRefreshableCredentials(unittest.TestCase):
@pytest.fixture
def deferrable_creds():
    def _f(mock_time_return_value=None, refresher_return_value='METADATA'):
        refresher = mock.AsyncMock()
        future_time = datetime.now(tzlocal()) + timedelta(hours=24)
        metadata = {
            'access_key': 'NEW-ACCESS',
            'secret_key': 'NEW-SECRET',
            'token': 'NEW-TOKEN',
            'expiry_time': future_time.isoformat(),
            'role_name': 'rolename',
        }
        refresher.return_value = (
            metadata
            if refresher_return_value == 'METADATA'
            else refresher_return_value
        )
        mock_time = mock.Mock()
        mock_time.return_value = mock_time_return_value or datetime.now(
            tzlocal()
        )
        creds = credentials.AioDeferredRefreshableCredentials(
            refresher, 'iam-role', time_fetcher=mock_time
        )
        return creds

    return _f


async def test_refreshablecredentials_get_credentials_set(refreshable_creds):
    creds = refreshable_creds(
        mock_time_return_value=(
            datetime.now(tzlocal()) - timedelta(minutes=60)
        )
    )

    assert not creds.refresh_needed()

    credentials_set = await creds.get_frozen_credentials()
    assert isinstance(credentials_set, credentials.ReadOnlyCredentials)
    assert credentials_set.access_key == 'ORIGINAL-ACCESS'
    assert credentials_set.secret_key == 'ORIGINAL-SECRET'
    assert credentials_set.token == 'ORIGINAL-TOKEN'


async def test_refreshablecredentials_refresh_returns_empty_dict(
    refreshable_creds,
):
    creds = refreshable_creds(
        mock_time_return_value=datetime.now(tzlocal()),
        refresher_return_value={},
    )

    assert creds.refresh_needed()

    with pytest.raises(botocore.exceptions.CredentialRetrievalError):
        await creds.get_frozen_credentials()


async def test_refreshablecredentials_refresh_returns_none(refreshable_creds):
    creds = refreshable_creds(
        mock_time_return_value=datetime.now(tzlocal()),
        refresher_return_value=None,
    )

    assert creds.refresh_needed()

    with pytest.raises(botocore.exceptions.CredentialRetrievalError):
        await creds.get_frozen_credentials()


async def test_refreshablecredentials_refresh_returns_partial(
    refreshable_creds,
):
    creds = refreshable_creds(
        mock_time_return_value=datetime.now(tzlocal()),
        refresher_return_value={'access_key': 'akid'},
    )

    assert creds.refresh_needed()

    with pytest.raises(botocore.exceptions.CredentialRetrievalError):
        await creds.get_frozen_credentials()


async def test_refreshablecredentials_refresh_needed(refreshable_creds):
    # The expiry time was set for 30 minutes ago, so if we say the current
    # time is now(), then we should need a refresh.
    creds = refreshable_creds(mock_time_return_value=datetime.now(tzlocal()))

    assert creds.refresh_needed()
    # We should refresh creds if we try to get any of the cred vars.
    assert await creds.get_access_key() == 'NEW-ACCESS'
    assert await creds.get_secret_key() == 'NEW-SECRET'
    assert await creds.get_token() == 'NEW-TOKEN'


async def test_refreshablecredentials_no_expiration():
    creds = credentials.AioRefreshableCredentials(
        'ORIGINAL-ACCESS',
        'ORIGINAL-SECRET',
        'ORIGINAL-TOKEN',
        None,
        mock.AsyncMock(),
        'iam-role',
        time_fetcher=mock.Mock(),
    )

    assert not creds.refresh_needed()


async def test_refreshablecredentials_no_refresh_needed(refreshable_creds):
    # The expiry time was 30 minutes ago, let's say it's an hour ago
    # currently. That would mean we don't need a refresh.
    creds = refreshable_creds(
        mock_time_return_value=(
            datetime.now(tzlocal()) - timedelta(minutes=60)
        )
    )

    assert not creds.refresh_needed()

    assert await creds.get_access_key() == 'ORIGINAL-ACCESS'
    assert await creds.get_secret_key() == 'ORIGINAL-SECRET'
    assert await creds.get_token() == 'ORIGINAL-TOKEN'
    creds._refresh_using.assert_not_called()


# Adapted from
# TestRefreshableCredentials.test_concurrent_reader_gets_refreshed_frozen_credentials
# Upstream pauses inside the synchronous ``_publish_refresh`` using threads.
# That method has no await point in aiobotocore, so no other task can run
# during it; pause inside the (async) refresher instead.
async def test_refreshablecredentials_concurrent_reader_gets_refreshed_frozen_credentials(
    refreshable_creds,
):
    creds = refreshable_creds(
        mock_time_return_value=datetime.now(tzlocal()) + timedelta(hours=1)
    )
    refresh_started = asyncio.Event()
    resume_refresh = asyncio.Event()
    metadata = creds._refresh_using.return_value

    async def refresher():
        refresh_started.set()
        await asyncio.wait_for(resume_refresh.wait(), timeout=1)
        return metadata

    creds._refresh_using = mock.AsyncMock(side_effect=refresher)
    expected_credentials = credentials.ReadOnlyCredentials(
        'NEW-ACCESS',
        'NEW-SECRET',
        'NEW-TOKEN',
        None,
    )

    refresh = asyncio.create_task(creds.get_frozen_credentials())
    try:
        await asyncio.wait_for(refresh_started.wait(), timeout=1)
        reader = asyncio.create_task(creds.get_frozen_credentials())
        await asyncio.sleep(0)
        assert creds.refresh_needed()
    finally:
        resume_refresh.set()

    assert await asyncio.wait_for(refresh, timeout=1) == expected_credentials
    assert await asyncio.wait_for(reader, timeout=1) == expected_credentials
    assert creds._refresh_using.call_count == 1


async def test_refreshablecredentials_staged_expiry_time_cleared_on_success(
    refreshable_creds,
):
    creds = refreshable_creds(mock_time_return_value=datetime.now(tzlocal()))

    await creds.get_frozen_credentials()

    assert creds._staged_expiry_time is None
    assert creds._expiry_time is not None


async def test_refreshablecredentials_staged_expiry_time_cleared_on_set_from_data_failure(
    refreshable_creds,
):
    creds = refreshable_creds(
        mock_time_return_value=datetime.now(tzlocal()),
        refresher_return_value={'access_key': 'akid'},
    )

    with pytest.raises(botocore.exceptions.CredentialRetrievalError):
        await creds.get_frozen_credentials()

    assert creds._staged_expiry_time is None


async def test_refreshablecredentials_staged_expiry_time_cleared_on_publish_failure(
    refreshable_creds,
):
    now = datetime.now(tzlocal())
    creds = refreshable_creds(mock_time_return_value=now)
    original_expiry_time = creds._expiry_time
    metadata = creds._refresh_using.return_value
    publish_refresh = creds._publish_refresh

    # Fail once after ``_set_from_data()`` staged the new expiry time, then
    # behave normally.
    def failing_publish_refresh():
        assert creds._staged_expiry_time is not None
        creds._publish_refresh = publish_refresh
        raise RuntimeError('publish failed')

    creds._publish_refresh = failing_publish_refresh

    with pytest.raises(RuntimeError, match='publish failed'):
        await creds.get_frozen_credentials()

    # The staged value must not leak into a later publish, and the expiry
    # time must not have been advanced by the failed refresh.
    assert creds._staged_expiry_time is None
    assert creds._expiry_time == original_expiry_time
    assert creds.refresh_needed()

    # A later refresh recovers.
    frozen = await creds.get_frozen_credentials()

    assert frozen.access_key == 'NEW-ACCESS'
    assert frozen.secret_key == 'NEW-SECRET'
    assert frozen.token == 'NEW-TOKEN'
    assert creds._staged_expiry_time is None
    assert creds._expiry_time == datetime.fromisoformat(
        metadata['expiry_time']
    )
    assert creds._refresh_using.call_count == 2


async def test_deferrablecredentials_get_credentials_set(deferrable_creds):
    creds = deferrable_creds()

    creds._refresh_using.assert_not_called()

    await creds.get_frozen_credentials()
    assert creds._refresh_using.call_count == 1


async def test_deferrablecredentials_refresh_only_called_once(
    deferrable_creds,
):
    creds = deferrable_creds()

    creds._refresh_using.assert_not_called()

    for _ in range(5):
        await creds.get_frozen_credentials()

    assert creds._refresh_using.call_count == 1


# From class TestInstanceMetadataProvider(BaseEnvVar):
async def test_instancemetadata_load():
    timeobj = datetime.now(tzlocal())
    timestamp = (timeobj + timedelta(hours=24)).isoformat()

    fetcher = mock.AsyncMock()
    fetcher.retrieve_iam_role_credentials = mock.AsyncMock(
        return_value={
            'access_key': 'a',
            'secret_key': 'b',
            'token': 'c',
            'expiry_time': timestamp,
            'role_name': 'myrole',
        }
    )

    provider = credentials.AioInstanceMetadataProvider(
        iam_role_fetcher=fetcher
    )
    creds = await provider.load()
    assert creds is not None
    assert creds.method == 'iam-role'

    creds = await creds.get_frozen_credentials()
    assert creds.access_key == 'a'
    assert creds.secret_key == 'b'
    assert creds.token == 'c'


async def test_containerprovider_assume_role_no_cache():
    environ = {
        'AWS_CONTAINER_CREDENTIALS_RELATIVE_URI': '/latest/credentials?id=foo'
    }
    fetcher = mock.AsyncMock()
    fetcher.full_url = full_url

    timeobj = datetime.now(tzlocal())
    timestamp = (timeobj + timedelta(hours=24)).isoformat()
    fetcher.retrieve_full_uri.return_value = {
        "AccessKeyId": "access_key",
        "SecretAccessKey": "secret_key",
        "Token": "token",
        "Expiration": timestamp,
    }
    provider = credentials.AioContainerProvider(environ, fetcher)
    # Will return refreshable credentials
    creds = await provider.load()

    url = full_url('/latest/credentials?id=foo')
    fetcher.retrieve_full_uri.assert_called_with(url, headers=None)

    assert creds.method == 'container-role'

    creds = await creds.get_frozen_credentials()
    assert creds.access_key == 'access_key'
    assert creds.secret_key == 'secret_key'
    assert creds.token == 'token'


async def test_processprovider_retrieve_refereshable_creds(process_provider):
    config = {
        'profiles': {'default': {'credential_process': 'my-process /somefile'}}
    }
    invoked_process = mock.AsyncMock()
    stdout = json.dumps(
        {
            'Version': 1,
            'AccessKeyId': 'foo',
            'SecretAccessKey': 'bar',
            'SessionToken': 'baz',
            'Expiration': '2999-01-01T00:00:00Z',
        }
    )
    invoked_process.communicate.return_value = (stdout.encode('utf-8'), b'')
    invoked_process.returncode = 0

    popen_mock, provider = process_provider(
        loaded_config=config, invoked_process=invoked_process
    )
    creds = await provider.load()
    assert isinstance(creds, credentials.AioRefreshableCredentials)
    assert creds is not None
    assert creds.method == 'custom-process'

    creds = await creds.get_frozen_credentials()
    assert creds.access_key == 'foo'
    assert creds.secret_key == 'bar'
    assert creds.token == 'baz'
    popen_mock.assert_called_with(
        'my-process',
        '/somefile',
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


async def test_processprovider_retrieve_creds(process_provider):
    config = {'profiles': {'default': {'credential_process': 'my-process'}}}
    invoked_process = mock.AsyncMock()
    stdout = json.dumps(
        {
            'Version': 1,
            'AccessKeyId': 'foo',
            'SecretAccessKey': 'bar',
            'SessionToken': 'baz',
        }
    )
    invoked_process.communicate.return_value = (stdout.encode('utf-8'), b'')
    invoked_process.returncode = 0

    popen_mock, provider = process_provider(
        loaded_config=config, invoked_process=invoked_process
    )
    creds = await provider.load()
    assert isinstance(creds, credentials.AioCredentials)
    assert creds is not None
    assert creds.access_key == 'foo'
    assert creds.secret_key == 'bar'
    assert creds.token == 'baz'
    assert creds.method == 'custom-process'


async def test_processprovider_bad_version(process_provider):
    config = {'profiles': {'default': {'credential_process': 'my-process'}}}
    invoked_process = mock.AsyncMock()
    stdout = json.dumps(
        {
            'Version': 2,
            'AccessKeyId': 'foo',
            'SecretAccessKey': 'bar',
            'SessionToken': 'baz',
            'Expiration': '2999-01-01T00:00:00Z',
        }
    )
    invoked_process.communicate.return_value = (stdout.encode('utf-8'), b'')
    invoked_process.returncode = 0

    popen_mock, provider = process_provider(
        loaded_config=config, invoked_process=invoked_process
    )
    with pytest.raises(botocore.exceptions.CredentialRetrievalError):
        await provider.load()


async def test_processprovider_missing_field(process_provider):
    config = {'profiles': {'default': {'credential_process': 'my-process'}}}
    invoked_process = mock.AsyncMock()
    stdout = json.dumps(
        {
            'Version': 1,
            'SecretAccessKey': 'bar',
            'SessionToken': 'baz',
            'Expiration': '2999-01-01T00:00:00Z',
        }
    )
    invoked_process.communicate.return_value = (stdout.encode('utf-8'), b'')
    invoked_process.returncode = 0

    popen_mock, provider = process_provider(
        loaded_config=config, invoked_process=invoked_process
    )
    with pytest.raises(botocore.exceptions.CredentialRetrievalError):
        await provider.load()


async def test_processprovider_bad_exitcode(process_provider):
    config = {'profiles': {'default': {'credential_process': 'my-process'}}}
    invoked_process = mock.AsyncMock()
    stdout = 'lah'
    invoked_process.communicate.return_value = (stdout.encode('utf-8'), b'')
    invoked_process.returncode = 1

    popen_mock, provider = process_provider(
        loaded_config=config, invoked_process=invoked_process
    )
    with pytest.raises(botocore.exceptions.CredentialRetrievalError):
        await provider.load()


async def test_processprovider_bad_config(process_provider):
    config = {'profiles': {'default': {'credential_process': None}}}
    invoked_process = mock.AsyncMock()
    stdout = json.dumps(
        {
            'Version': 2,
            'AccessKeyId': 'foo',
            'SecretAccessKey': 'bar',
            'SessionToken': 'baz',
            'Expiration': '2999-01-01T00:00:00Z',
        }
    )
    invoked_process.communicate.return_value = (stdout.encode('utf-8'), b'')
    invoked_process.returncode = 0

    popen_mock, provider = process_provider(
        loaded_config=config, invoked_process=invoked_process
    )
    creds = await provider.load()
    assert creds is None


async def test_session_credentials(session):
    with mock.patch(
        'aiobotocore.credentials.AioCredentialResolver.load_credentials'
    ) as mock_obj:
        mock_obj.return_value = 'somecreds'

        creds = await session.get_credentials()
        assert creds == 'somecreds'


def _load_login_test_cases():
    test_dir = os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        'login',
        'login-provider-test-cases.json',
    )
    with open(test_dir) as f:
        data = json.load(f)
    return data


class TestAioLoginProvider:
    FROZEN_TIME = datetime(2025, 11, 19, 0, 0, 0, tzinfo=tzutc())

    @requires_crt()
    @pytest.mark.parametrize(
        "test_case", _load_login_test_cases(), ids=lambda x: x["documentation"]
    )
    async def test_login_credentials(self, test_case, http_session_cls):
        tempdir = tempfile.mkdtemp()
        config_file = os.path.join(tempdir, 'config')
        cache_dir = os.path.join(tempdir, 'cache')
        os.makedirs(cache_dir)

        config_contents = test_case.get('configContents')
        with open(config_file, 'w') as f:
            f.write(config_contents)

        cache_contents = test_case.get('cacheContents', {})
        for filename, cache_data in cache_contents.items():
            cache_file_path = os.path.join(cache_dir, filename)
            with open(cache_file_path, 'w') as f:
                json.dump(cache_data, f)

        original_config_file = os.environ.get('AWS_CONFIG_FILE')
        original_cache_dir = os.environ.get('AWS_LOGIN_CACHE_DIRECTORY')

        os.environ['AWS_CONFIG_FILE'] = config_file
        os.environ['AWS_LOGIN_CACHE_DIRECTORY'] = cache_dir

        try:
            session = AioSession(profile='signin')
            session.set_default_client_config(
                AioConfig(http_session_cls=http_session_cls)
            )
            token_cache = JSONFileCache(cache_dir)

            def load_config():
                profile_config = session.get_scoped_config()
                return {'profiles': {'signin': profile_config}}

            mock_client = mock.AsyncMock()
            mock_client.__aenter__.return_value = mock_client
            # client.meta is sync: AsyncMock makes register() an unawaited coro.
            mock_client.meta = mock.MagicMock()
            mock_client.exceptions.AccessDeniedException = (
                botocore.exceptions.ClientError
            )

            for api_call in test_case.get('mockApiCalls', []):
                if (
                    'responseCode' in api_call
                    and api_call['responseCode'] >= 400
                ):
                    mock_client.create_oauth2_token.side_effect = ClientError(
                        {}, 'CreateOAuth2Token'
                    )
                else:
                    mock_client.create_oauth2_token.return_value = api_call[
                        'response'
                    ]

            with mock.patch(
                'aiobotocore.credentials._local_now',
                return_value=self.FROZEN_TIME,
            ):
                provider = credentials.AioLoginProvider(
                    load_config=load_config,
                    client_creator=lambda service_name, **kwargs: mock_client,
                    profile_name='signin',
                    token_cache=token_cache,
                )

                try:
                    # Get frozen credentials to trigger the refresh if needed
                    refreshable_creds = await provider.load()
                    frozen_creds = (
                        await refreshable_creds.get_frozen_credentials()
                    )

                    outcomes = test_case.get('outcomes', [])
                    for outcome in outcomes:
                        if outcome.get('result') == 'credentials':
                            self._validate_creds(frozen_creds, outcome)

                        elif outcome.get('result') == 'cacheContents':
                            for (
                                cache_filename,
                                expected_cache_data,
                            ) in outcome.items():
                                if cache_filename == 'result':
                                    continue

                                self._validate_cached_token_contents(
                                    cache_dir,
                                    cache_filename,
                                    expected_cache_data,
                                )

                    self._validate_refresh_calls(
                        mock_client, test_case.get('mockApiCalls', [])
                    )

                except LoginError as e:
                    if any(
                        outcome.get('result') == 'error'
                        for outcome in test_case.get('outcomes')
                    ):
                        pass  # verify that an error was raised as expected
                    else:
                        raise e  # pragma: no cover

        finally:
            if original_config_file is not None:
                os.environ['AWS_CONFIG_FILE'] = (  # pragma: no cover
                    original_config_file
                )
            elif 'AWS_CONFIG_FILE' in os.environ:
                del os.environ['AWS_CONFIG_FILE']

            if original_cache_dir is not None:
                os.environ['AWS_LOGIN_CACHE_DIRECTORY'] = (  # pragma: no cover
                    original_cache_dir
                )
            elif 'AWS_LOGIN_CACHE_DIRECTORY' in os.environ:
                del os.environ['AWS_LOGIN_CACHE_DIRECTORY']

            shutil.rmtree(tempdir)

    @staticmethod
    def _validate_refresh_calls(mock_client, mock_api_calls):
        if not mock_api_calls:
            mock_client.create_oauth2_token.assert_not_called()
            return

        call_args_list = mock_client.create_oauth2_token.call_args_list

        for i, expected_api_call in enumerate(mock_api_calls):
            actual_call = call_args_list[i]
            actual_kwargs = actual_call.kwargs if actual_call.kwargs else {}
            expected_request = expected_api_call['request']

            assert 'tokenInput' in actual_kwargs
            assert (
                expected_request['tokenInput'] == actual_kwargs['tokenInput']
            )

    @staticmethod
    def _validate_cached_token_contents(
        cache_dir, cache_filename, expected_cache_data
    ):
        cache_file_path = os.path.join(cache_dir, cache_filename)
        assert os.path.exists(cache_file_path)

        with open(cache_file_path) as f:
            actual_cache_data = json.load(f)

        assert actual_cache_data == expected_cache_data

    @staticmethod
    def _validate_creds(resolved_credentials, expected_output):
        assert resolved_credentials is not None

        if 'accessKeyId' in expected_output:
            assert (
                resolved_credentials.access_key
                == expected_output['accessKeyId']
            )

        if 'secretAccessKey' in expected_output:
            assert (
                resolved_credentials.secret_key
                == expected_output['secretAccessKey']
            )

        if 'sessionToken' in expected_output:
            assert (
                resolved_credentials.token == expected_output['sessionToken']
            )

        if 'accountId' in expected_output:
            assert (
                resolved_credentials.account_id == expected_output['accountId']
            )


@requires_crt()
async def test_login_provider_feature_ids_in_context(client_context):
    profile_name = 'test-profile'
    mock_token_cache = mock.Mock()
    mock_client_creator = mock.Mock()
    mock_load_config = mock.Mock()

    mock_load_config.return_value = {
        'profiles': {
            profile_name: {
                'login_session': 'my-session',
                'region': 'us-east-1',
            }
        }
    }

    with (
        mock.patch('botocore.credentials.LoginTokenLoader'),
        mock.patch(
            'aiobotocore.credentials.AioLoginCredentialFetcher'
        ) as mock_fetcher_class,
    ):
        mock_fetcher = mock.Mock()
        date_in_future = datetime.utcnow() + timedelta(hours=1)
        expiry_time = date_in_future.isoformat() + 'Z'
        expected_creds = {
            'access_key': 'test-access-key',
            'secret_key': 'test-secret-key',
            'token': 'test-token',
            'expiry_time': expiry_time,
            'account_id': '123456789012',
        }
        mock_fetcher.load_cached_credentials.return_value = expected_creds
        mock_fetcher_class.return_value = mock_fetcher

        provider = AioLoginProvider(
            load_config=mock_load_config,
            client_creator=mock_client_creator,
            profile_name=profile_name,
            token_cache=mock_token_cache,
        )

        result = await provider.load()
        result = await result.get_frozen_credentials()

        assert result is not None
        assert result.access_key == expected_creds['access_key']
        assert result.secret_key == expected_creds['secret_key']

        mock_fetcher.load_cached_credentials.assert_called_once()

        assert 'AC' in client_context.features
        assert 'AD' in client_context.features


@requires_crt()
@pytest.mark.parametrize(
    'error_type,expected_exception',
    [
        ('TOKEN_EXPIRED', botocore.exceptions.LoginRefreshRequired),
        (
            'USER_CREDENTIALS_CHANGED',
            botocore.exceptions.LoginRefreshRequired,
        ),
        (
            'INSUFFICIENT_PERMISSIONS',
            botocore.exceptions.LoginInsufficientPermissions,
        ),
        ('UNKNOWN_ERROR', botocore.exceptions.LoginError),
    ],
)
async def test_login_credential_fetcher_access_denied_errors(
    error_type, expected_exception
):
    token_loader = mock.Mock()
    client_creator = mock.Mock()

    base_token = {
        'clientId': 'test-client',
        'refreshToken': 'test-refresh-token',
        'dpopKey': SAMPLE_SIGN_IN_DPOP_PEM,
        'accessToken': {'expiresAt': '2020-01-01T00:00:00Z'},
    }
    token_loader.load_token.return_value = base_token

    client = mock.AsyncMock()
    client.__aenter__.return_value = client
    # client.meta is sync: AsyncMock makes register() an unawaited coro.
    client.meta = mock.MagicMock()
    client.exceptions.AccessDeniedException = ClientError
    client.create_oauth2_token.side_effect = ClientError(
        {'Error': {'Code': 'AccessDeniedException'}, 'error': error_type},
        'CreateOAuth2Token',
    )
    client_creator.return_value = client

    fetcher = credentials.AioLoginCredentialFetcher(
        session_name='test-session',
        token_loader=token_loader,
        client_creator=client_creator,
    )

    with pytest.raises(expected_exception):
        await fetcher.refresh_credentials()


def _make_expired_login_token(**extra):
    token = {
        'clientId': 'test-client',
        'refreshToken': 'test-refresh-token',
        'dpopKey': SAMPLE_SIGN_IN_DPOP_PEM,
        'accessToken': {
            'accessKeyId': 'old-akid',
            'secretAccessKey': 'old-secret',
            'sessionToken': 'old-session-token',
            'accountId': '123456789012',
            'expiresAt': '2020-01-01T00:00:00Z',
        },
    }
    token.update(extra)
    return token


def _make_login_refresh_client():
    client = mock.AsyncMock()
    client.__aenter__.return_value = client
    client.meta = mock.MagicMock()
    client.exceptions.AccessDeniedException = ClientError
    client.create_oauth2_token.return_value = {
        'tokenOutput': {
            'accessToken': {
                'accessKeyId': 'new-akid',
                'secretAccessKey': 'new-secret',
                'sessionToken': 'new-session-token',
            },
            'refreshToken': 'new-refresh-token',
            'expiresIn': 900,
        }
    }
    return client


@requires_crt()
async def test_login_credential_fetcher_uses_sign_in_region():
    token_loader = mock.Mock()
    token_loader.load_token.return_value = _make_expired_login_token(
        signInRegion='eu-west-2'
    )
    client_creator = mock.Mock(return_value=_make_login_refresh_client())

    fetcher = credentials.AioLoginCredentialFetcher(
        session_name='test-session',
        token_loader=token_loader,
        client_creator=client_creator,
    )
    creds = await fetcher.refresh_credentials()

    assert creds['access_key'] == 'new-akid'
    client_creator.assert_called_once_with(
        'signin', config=mock.ANY, region_name='eu-west-2'
    )
    saved_token = token_loader.save_token.call_args[0][1]
    assert saved_token['signInRegion'] == 'eu-west-2'


@requires_crt()
@pytest.mark.parametrize(
    'extra',
    [{}, {'signInRegion': ''}],
    ids=['missing', 'empty'],
)
async def test_login_credential_fetcher_without_sign_in_region(extra):
    token_loader = mock.Mock()
    token_loader.load_token.return_value = _make_expired_login_token(**extra)
    client_creator = mock.Mock(return_value=_make_login_refresh_client())

    fetcher = credentials.AioLoginCredentialFetcher(
        session_name='test-session',
        token_loader=token_loader,
        client_creator=client_creator,
    )
    await fetcher.refresh_credentials()

    client_creator.assert_called_once_with('signin', config=mock.ANY)
    assert 'region_name' not in client_creator.call_args.kwargs
    saved_token = token_loader.save_token.call_args[0][1]
    if extra:
        assert saved_token['signInRegion'] == ''
    else:
        assert 'signInRegion' not in saved_token


class _CapturedLoginRefresh(Exception):
    pass


@requires_crt()
async def test_login_refresh_request_targets_sign_in_region(tmp_path):
    from botocore.utils import JSONFileCache, LoginTokenLoader

    session_name = 'arn:aws:iam::123456789012:user/tester'
    cache_dir = tmp_path / 'login-cache'
    cache_dir.mkdir()
    config_file = tmp_path / 'config'
    config_file.write_text(
        f'[default]\nregion = us-east-1\nlogin_session = {session_name}\n'
    )
    LoginTokenLoader(JSONFileCache(str(cache_dir))).save_token(
        session_name, _make_expired_login_token(signInRegion='eu-west-2')
    )

    captured = {}

    def before_send(request, **kwargs):
        captured['url'] = request.url
        captured['dpop'] = request.headers['DPoP']
        raise _CapturedLoginRefresh()

    environ = {
        'AWS_CONFIG_FILE': str(config_file),
        'AWS_SHARED_CREDENTIALS_FILE': str(tmp_path / 'credentials'),
        'AWS_LOGIN_CACHE_DIRECTORY': str(cache_dir),
        'AWS_DEFAULT_REGION': 'us-east-1',
        'AWS_EC2_METADATA_DISABLED': 'true',
    }
    with mock.patch.dict(os.environ, environ):
        for var in list(os.environ):
            if var.startswith('AWS_') and var not in environ:
                del os.environ[var]  # pragma: no cover
        session = AioSession()
        session.register('before-send.signin.CreateOAuth2Token', before_send)
        creds = await session.get_credentials()
        assert creds.method == 'login'
        with pytest.raises(_CapturedLoginRefresh):
            await creds.get_frozen_credentials()

    url = captured['url']
    host = urlsplit(url).hostname
    assert 'eu-west-2' in host
    assert 'us-east-1' not in host
    if isinstance(captured['dpop'], bytes):
        captured['dpop'] = captured['dpop'].decode()
    payload = json.loads(
        base64.urlsafe_b64decode(captured['dpop'].split('.')[1] + '==')
    )
    assert payload['htu'] == url


@skip_if_crt()
async def test_login_throws_exception_with_no_crt():
    profile_name = 'test-profile'
    mock_load_config = mock.Mock()
    mock_load_config.return_value = {
        'profiles': {
            profile_name: {
                'login_session': 'my-session',
                'region': 'us-east-1',
            }
        }
    }

    provider = AioLoginProvider(
        load_config=mock_load_config,
        client_creator=mock.Mock(),
        profile_name=profile_name,
        token_cache=mock.Mock(),
    )

    with pytest.raises(MissingDependencyException):
        await provider.load()
