"""Retry tests for the standard retry mode.

Ported from botocore's tests/unit/retries/test_standard.py, which absorbed
tests/unit/retries/test_standard_retry_v2_1.py when the retry behavior that
``NEW_RETRIES_ENABLED`` gated became the default. Tests exercising
RetryHandler.needs_retry, StandardRetryConditions.is_retryable and
register_retry_handler are converted to async or retargeted at the
aiobotocore overrides. Pure-sync tests (ExponentialBackoff, RetryQuotaChecker)
are kept synchronous because the underlying classes are reused unchanged from
botocore.
"""

import unittest
import unittest.mock as mock
from collections import Counter

import pytest
from botocore import model
from botocore.awsrequest import AWSRequest, AWSResponse
from botocore.exceptions import (
    ConnectionError,
    HTTPClientError,
    ReadTimeoutError,
)
from botocore.retries import quota, standard

from aiobotocore.retries import standard as aio_standard


class TestExponentialBackoff(unittest.TestCase):
    def setUp(self):
        self.random = lambda: 1
        self.backoff = standard.ExponentialBackoff(
            max_backoff=20, random=self.random
        )

    def test_range_of_exponential_backoff(self):
        backoffs = [
            self.backoff.delay_amount(standard.RetryContext(attempt_number=i))
            for i in range(1, 12)
        ]
        # Note that we're capped at 20 which is our max backoff.
        # Cap kicks in at attempt 10
        self.assertEqual(
            backoffs, [0.05, 0.1, 0.2, 0.4, 0.8, 1.6, 3.2, 6.4, 12.8, 20, 20]
        )

    def test_exponential_backoff_with_jitter(self):
        backoff = standard.ExponentialBackoff()
        backoffs = [
            backoff.delay_amount(standard.RetryContext(attempt_number=3))
            for i in range(10)
        ]
        # For attempt number 3, we should have a max value of 0.2 (0.05 * 2 ^ 2),
        # so we can assert all the backoff values are within that range.
        # 0.05 is the default non-throttling scale
        for x in backoffs:
            self.assertTrue(0 <= x <= 0.2)

    def test_uniform_rand_dist_on_max_attempts(self):
        backoff = standard.ExponentialBackoff()
        num_datapoints = 10_000
        backoffs = [
            backoff.delay_amount(standard.RetryContext(attempt_number=10))
            for i in range(num_datapoints)
        ]
        self._assert_looks_like_uniform_distribution(backoffs)

    def _assert_looks_like_uniform_distribution(self, backoffs):
        histogram = Counter(int(el) for el in backoffs)
        expected_value = len(backoffs) / len(histogram)
        # This is an arbitrarily chosen tolerance, but we're being fairly
        # lenient here and giving a 20% tolerance.  We're only interested
        # in cases where it's obviously broken and not a uniform distribution.
        tolerance = 0.20
        low = expected_value - (expected_value * tolerance)
        high = expected_value + (expected_value * tolerance)
        out_of_range = [
            str(i) for i in histogram.values() if not low <= i <= high
        ]
        if out_of_range:
            raise AssertionError(
                "Backoff values outside of uniform distribution range "
                f"({low} - {high}): {', '.join(out_of_range)}"
            )


class TestRetryQuotaChecker(unittest.TestCase):
    def setUp(self):
        self.quota = quota.RetryQuota(500)
        self.throttling_detector = standard.ThrottlingErrorDetector(
            standard.RetryEventAdapter()
        )
        self.quota_checker = standard.RetryQuotaChecker(
            self.quota, self.throttling_detector
        )
        self.request_context = {}

    def create_context(
        self,
        is_timeout_error=False,
        status_code=200,
        is_throttling_error=False,
    ):
        caught_exception = None
        parsed_response = {}
        if is_timeout_error:
            caught_exception = ReadTimeoutError(endpoint_url='https://foo')
        if is_throttling_error:
            status_code = 400
            parsed_response = {'Error': {'Code': 'Throttling'}}
        http_response = AWSResponse(
            status_code=status_code, raw=None, headers={}, url='https://foo/'
        )
        context = standard.RetryContext(
            attempt_number=1,
            request_context=self.request_context,
            caught_exception=caught_exception,
            http_response=http_response,
            parsed_response=parsed_response,
        )
        return context

    def test_can_acquire_quota_for_throttling_error(self):
        self.assertTrue(
            self.quota_checker.acquire_retry_quota(
                self.create_context(is_throttling_error=True)
            )
        )
        self.assertEqual(self.request_context['retry_quota_capacity'], 5)

    def test_can_acquire_quota_non_timeout_error(self):
        self.assertTrue(
            self.quota_checker.acquire_retry_quota(self.create_context())
        )
        self.assertEqual(self.request_context['retry_quota_capacity'], 14)

    def test_can_acquire_quota_for_timeout_error(self):
        self.assertTrue(
            self.quota_checker.acquire_retry_quota(
                self.create_context(is_timeout_error=True)
            )
        )
        self.assertEqual(self.request_context['retry_quota_capacity'], 14)

    def test_can_release_quota_based_on_context_value_on_success(self):
        context = self.create_context()
        http_response = self.create_context(status_code=200).http_response
        self.assertTrue(self.quota_checker.acquire_retry_quota(context))
        self.assertEqual(self.quota.available_capacity, 486)
        self.quota_checker.release_retry_quota(
            context.request_context, http_response=http_response
        )
        self.assertEqual(self.quota.available_capacity, 500)

    def test_can_release_quota_when_succeed_after_throttling_error(self):
        context = self.create_context(is_throttling_error=True)
        http_response = self.create_context(status_code=200).http_response
        self.assertTrue(self.quota_checker.acquire_retry_quota(context))
        self.assertEqual(self.quota.available_capacity, 495)
        self.quota_checker.release_retry_quota(
            context.request_context, http_response=http_response
        )
        self.assertEqual(self.quota.available_capacity, 500)

    def test_dont_release_quota_if_all_retries_failed(self):
        context = self.create_context()
        http_response = self.create_context(status_code=500).http_response
        self.assertTrue(self.quota_checker.acquire_retry_quota(context))
        self.assertEqual(self.quota.available_capacity, 486)
        self.quota_checker.release_retry_quota(
            context.request_context, http_response=http_response
        )
        self.assertEqual(self.quota.available_capacity, 486)

    def test_can_release_default_quota_if_not_in_context(self):
        context = self.create_context()
        self.assertTrue(self.quota_checker.acquire_retry_quota(context))
        self.assertEqual(self.quota.available_capacity, 486)
        self.request_context.pop('retry_quota_capacity')
        self.quota_checker.release_retry_quota(
            context.request_context, context.http_response
        )
        self.assertEqual(self.quota.available_capacity, 487)

    def test_acquire_quota_fails(self):
        quota_checker = standard.RetryQuotaChecker(
            quota.RetryQuota(initial_capacity=14)
        )
        self.assertTrue(
            quota_checker.acquire_retry_quota(self.create_context())
        )
        self.request_context.pop('retry_quota_capacity')
        self.assertFalse(
            quota_checker.acquire_retry_quota(self.create_context())
        )
        self.assertNotIn('retry_quota_capacity', self.request_context)

    def test_quota_reached_adds_retry_metadata(self):
        quota_checker = standard.RetryQuotaChecker(
            quota.RetryQuota(initial_capacity=0)
        )
        context = self.create_context()
        self.assertFalse(quota_checker.acquire_retry_quota(context))
        self.assertEqual(
            context.get_retry_metadata(), {'RetryQuotaReached': True}
        )

    def test_single_failed_request_does_not_give_back_quota(self):
        context = self.create_context()
        http_response = self.create_context(status_code=400).http_response
        self.quota.acquire(50)
        self.assertEqual(self.quota.available_capacity, 450)
        self.quota_checker.release_retry_quota(
            context.request_context, http_response=http_response
        )
        self.assertEqual(self.quota.available_capacity, 450)


class TestServiceSpecificRetriesSync(unittest.TestCase):
    def _make_retry_context(self, attempt, status_code, error_code=None):
        http_response = AWSResponse(
            status_code=status_code, raw=None, headers={}, url='https://foo/'
        )
        parsed_response = {}
        if error_code:
            parsed_response = {'Error': {'Code': error_code}}
        return standard.RetryContext(
            attempt_number=attempt,
            operation_model=mock.Mock(error_shapes=[]),
            http_response=http_response,
            parsed_response=parsed_response,
            request_context={},
        )

    def test_dynamodb_base_backoff_and_increased_retries(self):
        retry_quota_bucket = quota.RetryQuota()

        throttling_detector = standard.ThrottlingErrorDetector(
            standard.RetryEventAdapter()
        )
        retry_quota = standard.RetryQuotaChecker(
            retry_quota_bucket, throttling_detector
        )
        backoff = standard.ExponentialBackoff(
            random=lambda: 1,
            service_name='dynamodb',
            throttling_detector=throttling_detector,
        )

        retry_conditions = standard.StandardRetryConditions(max_attempts=4)

        for attempt, expected_quota, expected_delay in [
            (1, 486, 0.025),
            (2, 472, 0.05),
            (3, 458, 0.1),
        ]:
            context = self._make_retry_context(
                attempt=attempt, status_code=500
            )
            self.assertTrue(retry_conditions.is_retryable(context))
            self.assertTrue(retry_quota.acquire_retry_quota(context))
            self.assertEqual(
                retry_quota_bucket.available_capacity, expected_quota
            )
            self.assertEqual(backoff.delay_amount(context), expected_delay)

        context4 = self._make_retry_context(attempt=4, status_code=500)
        self.assertFalse(retry_conditions.is_retryable(context4))
        self.assertEqual(retry_quota_bucket.available_capacity, 458)
        self.assertEqual(
            context4.get_retry_metadata(), {'MaxAttemptsReached': True}
        )


class TestAioRetryHandlerLongPolling:
    """Async port of long-polling tests against AioRetryHandler."""

    pytestmark = pytest.mark.anyio

    def _make_retry_context(self, attempt, status_code, error_code=None):
        http_response = AWSResponse(
            status_code=status_code, raw=None, headers={}, url='https://foo/'
        )
        parsed_response = {}
        if error_code:
            parsed_response = {'Error': {'Code': error_code}}
        return standard.RetryContext(
            attempt_number=attempt,
            operation_model=mock.Mock(error_shapes=[]),
            http_response=http_response,
            parsed_response=parsed_response,
            request_context={},
        )

    @pytest.mark.parametrize(
        'service_name, operation_name',
        [
            ('sqs', 'ReceiveMessage'),
            ('sfn', 'GetActivityTask'),
            ('swf', 'PollForActivityTask'),
            ('swf', 'PollForDecisionTask'),
            ('kinesis', 'ReceiveQueueRecords'),
            ('kinesis', 'ReceiveDeadLetterQueueRecords'),
        ],
    )
    async def test_long_polling_operations_backoff_when_token_empty(
        self, service_name, operation_name
    ):
        retry_policy = mock.Mock(spec=aio_standard.AioRetryPolicy)

        async def _should_retry(context):
            return True

        retry_policy.should_retry.side_effect = _should_retry
        retry_policy.compute_retry_delay.return_value = 0.05

        retry_quota = mock.Mock(spec=standard.RetryQuotaChecker)
        retry_quota.acquire_retry_quota.return_value = False

        handler = aio_standard.AioRetryHandler(
            retry_policy=retry_policy,
            retry_event_adapter=standard.RetryEventAdapter(),
            retry_quota=retry_quota,
            service_name=service_name,
        )

        context = self._make_retry_context(attempt=1, status_code=500)
        context.operation_model = mock.Mock()
        context.operation_model.name = operation_name

        with mock.patch.object(
            handler, '_sleep', new_callable=mock.AsyncMock
        ) as sleep:
            result = await handler.needs_retry(
                response=(context.http_response, {}),
                attempts=1,
                caught_exception=None,
                request_dict={'context': {}},
                operation=context.operation_model,
            )

        assert result is False
        retry_quota.acquire_retry_quota.assert_called_once()
        sleep.assert_awaited_once_with(0.05)

    async def test_non_long_polling_operation_does_not_sleep_when_quota_exhausted(
        self,
    ):
        retry_policy = mock.Mock(spec=aio_standard.AioRetryPolicy)

        async def _should_retry(context):
            return True

        retry_policy.should_retry.side_effect = _should_retry
        retry_policy.compute_retry_delay.return_value = 0.05

        retry_quota = mock.Mock(spec=standard.RetryQuotaChecker)
        retry_quota.acquire_retry_quota.return_value = False

        handler = aio_standard.AioRetryHandler(
            retry_policy=retry_policy,
            retry_event_adapter=standard.RetryEventAdapter(),
            retry_quota=retry_quota,
            service_name='sqs',
        )

        context = self._make_retry_context(attempt=1, status_code=500)
        context.operation_model = mock.Mock()
        context.operation_model.name = 'SendMessage'

        sleep_calls = []

        async def fake_sleep(delay):
            sleep_calls.append(delay)

        with mock.patch('asyncio.sleep', side_effect=fake_sleep):
            result = await handler.needs_retry(
                response=(context.http_response, {}),
                attempts=1,
                caught_exception=None,
                request_dict={'context': {}},
                operation=context.operation_model,
            )

        assert result is None
        assert sleep_calls == []


class TestRetryAfterHeaderInRetries:
    def setup_method(self):
        throttling_detector = standard.ThrottlingErrorDetector(
            standard.RetryEventAdapter()
        )
        self.retry_quota_bucket = quota.RetryQuota()
        self.retry_quota = standard.RetryQuotaChecker(
            self.retry_quota_bucket, throttling_detector
        )
        self.backoff = standard.ExponentialBackoff(
            random=lambda: 1,
            throttling_detector=throttling_detector,
        )

    def _make_retry_context(
        self, attempt, status_code, error_code=None, retry_after='0'
    ):
        http_response = AWSResponse(
            status_code=status_code,
            raw=None,
            headers={'x-amz-retry-after': retry_after},
            url='https://foo/',
        )
        parsed_response = {}
        if error_code:
            parsed_response = {'Error': {'Code': error_code}}
        return standard.RetryContext(
            attempt_number=attempt,
            operation_model=mock.Mock(error_shapes=[]),
            http_response=http_response,
            parsed_response=parsed_response,
            request_context={},
        )

    @pytest.mark.parametrize(
        'retry_after_header,'
        'expected_capacity_after_failure,'
        'expected_delay_amount,'
        'expected_capacity_after_success',
        [
            ('1500', 486, 1.5, 500),
            ('0', 486, 0.05, 500),
            ('10000', 486, 5.05, 500),
            ('invalid', 486, 0.05, 500),
            ('-100', 486, 0.05, 500),
        ],
    )
    def test_x_amz_retry_after_header_is_honored(
        self,
        retry_after_header,
        expected_capacity_after_failure,
        expected_delay_amount,
        expected_capacity_after_success,
    ):
        context = self._make_retry_context(
            attempt=1, status_code=500, retry_after=retry_after_header
        )

        assert self.retry_quota.acquire_retry_quota(context)
        assert (
            self.retry_quota_bucket.available_capacity
            == expected_capacity_after_failure
        )
        assert self.backoff.delay_amount(context) == expected_delay_amount

        http_success = AWSResponse(
            status_code=200, raw=None, headers={}, url='https://foo/'
        )
        self.retry_quota.release_retry_quota(
            context.request_context, http_response=http_success
        )
        assert (
            self.retry_quota_bucket.available_capacity
            == expected_capacity_after_success
        )


class _FakeClient:
    """Minimal client double for register_retry_handler tests."""

    def __init__(self, service_id_name):
        self.meta = mock.Mock()
        self._endpoint = mock.Mock()
        self._endpoint.http_session = object()
        service_id = mock.Mock()
        service_id.hyphenize.return_value = service_id_name
        self.meta.service_model.service_id = service_id
        self.meta.events = mock.Mock()


class TestAioRegisterRetryHandler(unittest.TestCase):
    """Tests for the aiobotocore register_retry_handler overrides."""

    def _registered_events(self, client):
        return [
            call.args[0] for call in client.meta.events.register.call_args_list
        ]

    def test_register_retry_handler_new_retries_default_service(self):
        client = _FakeClient('s3')
        handler = aio_standard.register_retry_handler(client)
        self.assertIsInstance(handler, aio_standard.AioRetryHandler)
        self.assertEqual(handler._service_name, 's3')
        self.assertIn('after-call.s3', self._registered_events(client))
        self.assertIn('needs-retry.s3', self._registered_events(client))

    def test_register_retry_handler_uses_anyio_for_httpx(self):
        client = _FakeClient('s3')
        client._endpoint.http_session = object.__new__(
            aio_standard.HttpxSession
        )

        handler = aio_standard.register_retry_handler(client)

        self.assertIsInstance(handler, aio_standard.AnyioRetryHandler)

    def test_register_retry_handler_new_retries_service_specific_max_attempts(
        self,
    ):
        client = _FakeClient('dynamodb')
        handler = aio_standard.register_retry_handler(client)
        max_attempts_checker = (
            handler._retry_policy._retry_checker._max_attempts_checker
        )
        self.assertEqual(
            max_attempts_checker._max_attempts,
            aio_standard._SERVICE_MAX_ATTEMPTS['dynamodb'],
        )

    def test_register_retry_handler_new_retries_explicit_max_attempts(self):
        client = _FakeClient('s3')
        handler = aio_standard.register_retry_handler(client, max_attempts=5)
        max_attempts_checker = (
            handler._retry_policy._retry_checker._max_attempts_checker
        )
        self.assertEqual(max_attempts_checker._max_attempts, 5)


def test_seeder_leaves_request_without_retries_context_alone():
    request = AWSRequest()
    aio_standard.MaxAttemptsSeeder(3).seed_max_attempts(request)
    assert 'retries' not in request.context


def test_seeder_adds_max_to_existing_retries_context():
    request = AWSRequest()
    request.context['retries'] = {'invocation-id': 'abc'}
    aio_standard.MaxAttemptsSeeder(3).seed_max_attempts(request)
    assert request.context['retries'] == {'invocation-id': 'abc', 'max': 3}


RETRYABLE_THROTTLED_RESPONSES = [
    # From the spec under "Throttling Errors"
    # The status codes technically don't matter here, but we're adding
    # them for completeness.
    # StatusCode, ErrorCode, Retryable?
    (400, 'Throttling', True),
    (400, 'ThrottlingException', True),
    (400, 'ThrottledException', True),
    (400, 'RequestThrottledException', True),
    (400, 'TooManyRequestsException', True),
    (400, 'ProvisionedThroughputExceededException', True),
    (400, 'TransactionInProgressException', True),
    (503, 'RequestLimitExceeded', True),
    (509, 'BandwidthLimitExceeded', True),
    (400, 'LimitExceededException', True),
    (403, 'RequestThrottled', True),
    (503, 'SlowDown', True),
    (400, 'PriorRequestNotComplete', True),
    (502, 'EC2ThrottledException', True),
    # These are some negative test cases, not in the spec but we'll use
    # to verify we can detect throttled errors correctly.
    (400, 'NotAThrottlingError', False),
    (500, 'InternalServerError', False),
    # "None" here represents no parsed response we just have a plain
    # HTTP response and a 400 status code response.
    (400, None, False),
    (500, None, False),
    (200, None, False),
    # A 429 is only retryable via its status code, not its error code.
    (429, None, False),
    (429, 'NotAThrottlingError', False),
]

RETRYABLE_THROTTLING_STATUS_CODES = [
    # StatusCode, ErrorCode, Retryable?
    # "429" is the error code botocore assigns to a 429 with no parsed
    # error code, e.g. an empty body.
    (429, '429', True),
    (429, None, True),
    (429, 'NotAThrottlingError', True),
    (429, 'ThrottlingException', True),
    # Negative cases: the status code is all that matters here.
    (400, 'Throttling', False),
    (400, None, False),
    (500, None, False),
    (503, 'SlowDown', False),
    (None, ConnectionError(error='unknown'), False),
]

RETRYABLE_TRANSIENT_ERRORS = [
    # StatusCode, Error, Retryable?
    (400, 'RequestTimeout', True),
    (400, 'RequestTimeoutException', True),
    (400, 'PriorRequestNotComplete', True),
    # "Any HTTP response with an HTTP status code of 500, 502, 503, or 504".
    (500, None, True),
    (502, None, True),
    (503, None, True),
    (504, None, True),
    # We'll also add a few errors with an explicit error code to verify
    # that the code doesn't matter.
    (500, 'InternalServiceError', True),
    (502, 'BadError', True),
    # These are botocore specific errors that correspond to
    # "Any IO (socket) level error where we are unable to read an HTTP
    # response.
    (None, ConnectionError(error='unknown'), True),
    (None, HTTPClientError(error='unknown'), True),
    # Negative cases
    (200, None, False),
    # This is a throttling error not a transient error
    (400, 'Throttling', False),
    (400, None, False),
]

INVALID_CREDENTIAL_ERRORS = [
    # From the spec's "Invalid Credential Errors" section.
    # Status codes are included for completeness but aren't used here.
    # StatusCode, Error, Retryable?
    (400, 'ExpiredToken', True),
    (401, 'ExpiredToken', True),
    (403, 'ExpiredToken', True),
    (400, 'ExpiredTokenException', True),
    (401, 'ExpiredTokenException', True),
    (403, 'ExpiredTokenException', True),
    # Negative cases to verify error codes are matched exactly.
    (400, 'InvalidToken', False),
    (403, 'InvalidToken', False),
    (400, 'InvalidTokenException', False),
    (400, 'AccessDenied', False),
    (403, 'AccessDenied', False),
]


# These tests are intended to be paired with the
# SERVICE_DESCRIPTION_WITH_RETRIES definition.
RETRYABLE_MODELED_ERRORS = [
    (400, 'ModeledThrottlingError', True),
    (400, 'ModeledRetryableError', True),
    # Note this is ErrorCodeRetryable, not ModeledRetryableErrorWithCode,
    # because the shape has a error code defined for it.
    (400, 'ErrorCodeRetryable', True),
    (400, 'NonRetryableError', False),
    (None, ConnectionError(error='unknown'), False),
]


SERVICE_DESCRIPTION_WITH_RETRIES = {
    'metadata': {},
    'operations': {
        'TestOperation': {
            'name': 'TestOperation',
            'input': {'shape': 'FakeInputOutputShape'},
            'output': {'shape': 'FakeInputOutputShape'},
            'errors': [
                {'shape': 'ModeledThrottlingError'},
                {'shape': 'ModeledRetryableError'},
                {'shape': 'ModeledRetryableErrorWithCode'},
                {'shape': 'NonRetryableError'},
            ],
        }
    },
    'shapes': {
        'FakeInputOutputShape': {
            'type': 'structure',
            'members': {},
        },
        'ModeledThrottlingError': {
            'type': 'structure',
            'members': {
                'message': {
                    'shape': 'ErrorMessage',
                }
            },
            'exception': True,
            'retryable': {'throttling': True},
        },
        'ModeledRetryableError': {
            'type': 'structure',
            'members': {
                'message': {
                    'shape': 'ErrorMessage',
                }
            },
            'exception': True,
            'retryable': {},
        },
        'ModeledRetryableErrorWithCode': {
            'type': 'structure',
            'members': {
                'message': {
                    'shape': 'ErrorMessage',
                }
            },
            'error': {
                'code': 'ErrorCodeRetryable',
            },
            'exception': True,
            'retryable': {'throttling': True},
        },
        'NonRetryableError': {
            'type': 'structure',
            'members': {
                'message': {
                    'shape': 'ErrorMessage',
                }
            },
            'exception': True,
        },
    },
}


def get_operation_model_with_retries():
    service = model.ServiceModel(
        SERVICE_DESCRIPTION_WITH_RETRIES, service_name='my-service'
    )
    return service.operation_model('TestOperation')


async def _verify_retryable(
    checker, operation_model, status_code, error, is_retryable
):
    http_response = AWSResponse(
        status_code=status_code, raw=None, headers={}, url='https://foo/'
    )
    parsed_response = None
    caught_exception = None
    if error is not None:
        if isinstance(error, Exception):
            caught_exception = error
        else:
            parsed_response = {'Error': {'Code': error, 'Message': 'Error'}}
    context = standard.RetryContext(
        attempt_number=1,
        operation_model=operation_model,
        parsed_response=parsed_response,
        http_response=http_response,
        caught_exception=caught_exception,
    )
    assert await checker.is_retryable(context) == is_retryable


@pytest.mark.parametrize(
    'error_code', ['ExpiredToken', 'ExpiredTokenException']
)
@pytest.mark.parametrize(
    'status_code, is_retryable', [(400, False), (500, True)]
)
async def test_modeled_credential_errors_do_not_override_other_retries(
    error_code, status_code, is_retryable
):
    """Adapted from botocore's
    test_modeled_credential_errors_do_not_override_other_retries, run
    against AioStandardRetryConditions."""
    service = model.ServiceModel(
        {
            'shapes': {
                'ExpiredInputToken': {
                    'type': 'structure',
                    'exception': True,
                    'error': {'code': error_code},
                }
            }
        },
        service_name='my-service',
    )
    operation_model = model.OperationModel(
        {'errors': [{'shape': 'ExpiredInputToken'}]}, service
    )
    await _verify_retryable(
        aio_standard.AioStandardRetryConditions(),
        operation_model,
        status_code,
        error_code,
        is_retryable,
    )


def test_deprecated_new_retries_enabled_is_importable_and_true():
    # Kept for code that imported the flag while the 2026 retry behavior
    # was opt-in. It must stay importable and truthy until it is removed.
    from botocore.configprovider import (
        NEW_RETRIES_ENABLED as from_configprovider,
    )
    from botocore.retries.standard import (
        NEW_RETRIES_ENABLED as from_standard,
    )

    assert from_configprovider is True
    assert from_standard is True


@pytest.mark.parametrize(
    'case',
    [
        case
        for case in RETRYABLE_TRANSIENT_ERRORS
        + RETRYABLE_THROTTLED_RESPONSES
        + INVALID_CREDENTIAL_ERRORS
        + RETRYABLE_THROTTLING_STATUS_CODES
        + RETRYABLE_MODELED_ERRORS
        if case[2]
    ],
)
async def test_standard_retry_conditions(case):
    """Adapted from botocore's test_standard_retry_conditions, run against
    AioStandardRetryConditions.

    It's possible that cases that are retryable for an individual checker
    aren't retryable for a different checker.  We need to filter out all
    the False cases (if case[2]).
    """
    standard_checker = aio_standard.AioStandardRetryConditions()
    op_model = get_operation_model_with_retries()
    await _verify_retryable(standard_checker, op_model, *case)


@pytest.mark.parametrize(
    'case',
    [
        # A modeled error without a retryable trait is not retried, even
        # when the service returns it with a 429 status code.  The model
        # takes precedence over the status code.
        (429, 'NonRetryableError', False),
        # A modeled error with a retryable trait is still retried.
        (429, 'ModeledRetryableError', True),
        (429, 'NotAModeledError', True),
    ],
)
async def test_standard_retry_conditions_with_model_on_429(case):
    """Adapted from botocore's test_standard_retry_conditions_with_model_on_429."""
    standard_checker = aio_standard.AioStandardRetryConditions()
    op_model = get_operation_model_with_retries()
    await _verify_retryable(standard_checker, op_model, *case)


def test_can_create_default_retry_handler():
    """Adapted from botocore's test_can_create_default_retry_handler."""
    mock_client = mock.Mock()
    mock_client._endpoint.http_session = object()
    mock_client.meta.service_model.service_id = model.ServiceId('my-service')
    assert isinstance(
        aio_standard.register_retry_handler(mock_client),
        aio_standard.AioRetryHandler,
    )
    call_args_list = mock_client.meta.events.register.call_args_list
    # We should have registered the max attempts seeder to request-created,
    # the retry quota to after-call, and the handler to needs-retry.
    first_call = call_args_list[0][0]
    second_call = call_args_list[1][0]
    third_call = call_args_list[2][0]
    assert first_call[0] == 'request-created.my-service'
    assert second_call[0] == 'after-call.my-service'
    assert third_call[0] == 'needs-retry.my-service'
