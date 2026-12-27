Changes
-------

3.11.0 (2026-12-27)
^^^^^^^^^^^^^^^^^^^
* bump botocore dependency specification to support
  ``"botocore >= 1.44.21, < 1.44.24"`` and port the upstream behavior changes
  to the async implementations: unmodeled HTTP 429 responses are now retried
  (``ThrottlingStatusCodeChecker``) and long-polling operations back off when
  the retry quota runs out; the web-identity token is loaded once per fetch
  and used for the credential cache key; login credentials use the token's
  ``signInRegion``; ``readinto`` on streaming bodies supports typed arrays,
  0-dim memoryviews and zero-byte buffers; ``operation_name`` is forwarded to
  ``choose-signer``; and ``generate_presigned_post`` no longer mutates the
  caller's ``conditions`` (#1802, #1843)
* fix ``AIOHTTPSession`` following HTTP redirects itself, which dropped the
  ``Authorization`` header on cross-host redirects and caused S3
  ``AccessDenied`` errors on newly created buckets; 3xx responses are now
  handed back to botocore so ``S3RegionRedirectorv2`` can re-sign the request
  (#1804, see #1005)
* fix httpx-backed clients silently opening a new, never-closed connection pool
  when used after ``close()`` / leaving ``async with``; they now raise
  ``HTTPClientError``, matching the aiohttp backend (#1819)

3.10.0 (2026-10-23)
^^^^^^^^^^^^^^^^^^^
* support Python 3.15 and declare it in the package classifiers (#1780)
* bump botocore dependency specification to support
  ``"botocore >= 1.43.115, < 1.43.118"`` (#1772, #1779, #1789)
* update ``AioRefreshableCredentials`` and ``AioDeferredRefreshableCredentials``
  to match botocore's revised credential refresh logic (staged expiry time
  published together with the refreshed credentials) (#1789)
* allow ``multidict`` 7.x (dependency range widened to ``< 8.0.0``) (#1786)

3.9.2 (2026-09-30)
^^^^^^^^^^^^^^^^^^
* bump botocore dependency specification to support
  ``"botocore >= 1.43.101, < 1.43.107"`` (#1723, #1728, #1734, #1744, #1759,
  #1764)
* mirror botocore 1.43.98's ``StreamingChecksumBody`` changes: skip checksum
  validation when no checksum is expected, and expose the new ``checksum``
  property on streaming checksum bodies (#1744)
* register the ``S3_REGION_REDIRECT`` user-agent feature ID when
  ``AioS3RegionRedirectorv2`` follows a region redirect, matching botocore
  1.43.101 (#1759)
* fix ``AIOHTTPSession.close()`` raising ``AssertionError: Session was never
  entered`` when called on an already-closed session (e.g. a defensive
  ``close()`` inside an ``async with`` block), which also masked the user's own
  exception (#1745)
* remove unreachable ``return`` statements from the ``AioRefreshableCredentials``
  credential properties (#1762)

3.9.1 (2026-08-20)
^^^^^^^^^^^^^^^^^^^
* bump botocore dependency specification to support
  ``"botocore >= 1.43.66, < 1.43.76"`` (#1693, #1709)
* seed the ``amz-sdk-request`` header's ``max`` token on the initial request
  attempt (previously only appeared once a retry occurred) and honour a
  per-request ``read_timeout`` override when computing retry timing, matching
  botocore 1.43.66 and 1.43.72 (#1709)
* fix login credential refreshes calling botocore's sync-only
  ``create_o_auth2_token`` compatibility alias, which aiobotocore cannot
  resolve asynchronously, by calling the generated ``create_oauth2_token``
  method directly (closes #1697) (#1704)
* fix a concurrency-safety issue in ``HTTPSession`` session management
  (closes #1695) (#1696)

3.9.0 (2026-08-01)
^^^^^^^^^^^^^^^^^^
* bump botocore dependency specification to support
  ``"botocore >= 1.43.3, < 1.43.57"`` (#1665, #1668, #1675)
* bump aiohttp dependency specification to support
  ``"aiohttp >= 3.14.0, < 4.0.0"`` (#1667)
* run the optional ``httpx`` backend on ``trio`` in addition to ``asyncio``,
  via ``anyio`` primitives, so aiobotocore is usable from trio-based projects
  (closes #749) (#1667)
* prefer ``httpx2`` — Pydantic's maintained, API-compatible fork of ``httpx``
  — for the optional httpx backend, adding a new ``aiobotocore[httpx2]``
  extra; the existing ``aiobotocore[httpx]`` extra keeps working but now
  installs the deprecated legacy ``httpx`` package and emits a
  ``DeprecationWarning`` when used (#1669)
* fix the release-drafting workflow silently reporting success when the
  agent never ran (#1664)

3.8.0 (2026-07-17)
^^^^^^^^^^^^^^^^^^
* bump botocore dependency specification to support
  ``"botocore >= 1.43.3, < 1.43.47"`` (#1605, #1606, #1635, #1651, #1655)
* port botocore 1.43.24's long-polling no-retry signal
  (``handler_response is False``) through the async retry path so retries
  don't block the event loop with a synchronous sleep during backoff (#1606)
* fix ``AIOHTTPSession``/``HttpxSession`` blocking the event loop on the
  first request per proxy: SSL context creation (certificate loading via
  ``load_verify_locations``/``load_cert_chain``) now runs in a thread via
  ``asyncio.to_thread`` instead of directly on the loop (closes #1469)
  (#1587)
* restructure ``StreamingBody`` to subclass ``botocore.response.StreamingBody``
  (dropping the ``wrapt.ObjectProxy`` wrapper) and add full ``httpx`` API
  parity — ``read(amt)``, ``readinto()``, ``readlines()``, async iteration,
  ``iter_lines()``/``iter_chunks()``, ``tell()``, ``close()`` — where
  ``read(amt)`` previously raised ``ValueError``; note that
  ``AioStreamingBody.__aenter__`` now returns ``self`` instead of the raw
  aiohttp ``ClientResponse`` (use ``.raw_stream`` for the underlying
  response) (closes #1365) (#1539)

3.7.0 (2026-05-09)
^^^^^^^^^^^^^^^^^^
* replace per-PR ``CHANGES.rst`` / ``__init__.py`` ceremony with an AI-drafted
  release flow: contributors no longer touch version or changelog files; a
  workflow-triggered agent synthesizes merged PRs into a release PR at release
  time (closes #1167) (#1592)
* add ``AioSession.warm_up_loader_caches()`` and ``warm_up_loader_caches``
  option in ``AioConfig`` to pre-populate botocore loader caches off the event
  loop, avoiding blocking file I/O on first client/waiter/paginator use
  (closes #1199) (#1462)
* fix race condition in ``AioAssumeRoleProvider._visited_profiles`` causing
  false ``InfiniteLoopConfigError`` under concurrent async usage
  (closes #1455) (#1537)
* fall back to synchronous ``subprocess.run`` (via ``asyncio.to_thread``) for
  ``credential_process`` when the running event loop does not implement
  subprocess transports — notably ``asyncio.SelectorEventLoop`` on Windows
  (closes #1415) (#1588)

3.6.0 (2026-04-30)
^^^^^^^^^^^^^^^^^^
* relax botocore dependency specification to support ``"botocore >= 1.42.90, < 1.43.1"``
* drop support for Python 3.9 (EOL)

3.5.0 (2026-04-19)
^^^^^^^^^^^^^^^^^^
* bump botocore dependency specification to support ``"botocore >= 1.42.90, < 1.42.92"``

3.4.0 (2026-04-07)
^^^^^^^^^^^^^^^^^^
* bump botocore dependency specification to support ``"botocore >= 1.42.79, < 1.42.85"``

3.3.0 (2026-03-18)
^^^^^^^^^^^^^^^^^^
* bump botocore dependency specification to support ``"botocore >= 1.42.62, < 1.42.71"``

3.2.1 (2026-03-04)
^^^^^^^^^^^^^^^^^^
* relax botocore dependency specification to support ``"botocore >= 1.42.53, < 1.42.62"``

3.2.0 (2026-02-23)
^^^^^^^^^^^^^^^^^^
* bump botocore dependency specification to support ``"botocore >= 1.42.53, < 1.42.56"``

3.1.3 (2026-02-14)
^^^^^^^^^^^^^^^^^^
* relax botocore dependency specification to support ``"botocore >= 1.41.0, < 1.42.50"``

3.1.2 (2026-02-05)
^^^^^^^^^^^^^^^^^^
* relax botocore dependency specification to support ``"botocore >= 1.41.0, < 1.42.43"``

3.1.1 (2026-01-19)
^^^^^^^^^^^^^^^^^^
* relax botocore dependency specification

3.1.0 (2026-01-02)
^^^^^^^^^^^^^^^^^^
* support passing `socket_factory` as part of `connector_args` in `AioConfig`
* relax botocore dependency specification

3.0.0 (2025-12-09)
^^^^^^^^^^^^^^^^^^
* BREAKING: forbid creating loose ``ClientSession`` when ``AioBaseClient`` exits context
* BREAKING: remove `awscli` packaging extra. Instead of ``pip install aiobotocore[awscli]``, use ``pip install aiobotocore awscli`` or similar to install compatible versions of `aiobotocore`, `botocore` and `awscli`.
* BREAKING: remove `boto3` packaging extra. Instead of ``pip install aiobotocore[boto3]``, use ``pip install aiobotocore boto3`` or similar to install compatible versions of `aiobotocore`, `botocore` and `boto3`.
* relax botocore dependency specification

2.26.0 (2025-11-27)
^^^^^^^^^^^^^^^^^^^
* bump botocore dependency specification

2.25.2 (2025-11-10)
^^^^^^^^^^^^^^^^^^^
* relax botocore dependency specification

2.25.1 (2025-10-28)
^^^^^^^^^^^^^^^^^^^
* relax botocore dependency specification

2.25.0 (2025-10-10)
^^^^^^^^^^^^^^^^^^^
* switch async test runner from pytest-asyncio to AnyIO
* turn ``AioClientArgsCreator.get_client_args()`` and ``AioClientCreator._get_client_args()`` into asynchronous methods
* bump botocore dependency specification

2.24.3 (2025-10-06)
^^^^^^^^^^^^^^^^^^^
* bump botocore dependency specification

2.24.2 (2025-09-05)
^^^^^^^^^^^^^^^^^^^
* bump botocore dependency specification

2.24.1 (2025-08-15)
^^^^^^^^^^^^^^^^^^^
* fix endpoint circular import error

2.24.0 (2025-07-31)
^^^^^^^^^^^^^^^^^^^
* bump botocore dependency specification

2.23.2 (2025-07-24)
^^^^^^^^^^^^^^^^^^^
* bump botocore dependency specification

2.23.1 (2025-07-16)
^^^^^^^^^^^^^^^^^^^
* bump botocore dependency specification

2.23.0 (2025-06-12)
^^^^^^^^^^^^^^^^^^^
* drop support for Python 3.8 (EOL)
* bump botocore dependency specification
* add experimental support for ``httpx``. The backend can be activated when creating a new session: ``session.create_client(..., config=AioConfig(http_session_cls=aiobotocore.httpxsession.HttpxSession))``. It's not fully tested and some features from aiohttp have not been ported, but feedback on what you're missing and bug reports are very welcome.

2.22.0 (2025-04-29)
^^^^^^^^^^^^^^^^^^^
* fully patch ``ClientArgsCreator.get_client_args()``
* patch ``AioEndpoint.__init__()``
* patch ``EventStream._parse_event()``, ``ResponseParser`` and subclasses
* use SPDX license identifier for project metadata
* upstream support for the smithy-rpc-v2-cbor protocol
* bump botocore dependency specification

2.21.1 (2025-03-04)
^^^^^^^^^^^^^^^^^^^
* fix for refreshable credential account-id lookup

2.21.0 (2025-02-28)
^^^^^^^^^^^^^^^^^^^
* make `AioDeferredRefreshableCredentials` subclass of `DeferredRefreshableCredentials`
* make `AioSSOCredentialFetcher` subclass of `SSOCredentialFetcher`
* bump botocore dependency specification

2.20.1.dev0 (2025-02-24)
^^^^^^^^^^^^^^^^^^^^^^^^
* upstream http response header fixes to be more in-line with botocore

2.20.0 (2025-02-19)
^^^^^^^^^^^^^^^^^^^
* patch `AwsChunkedWrapper.read`
* bump botocore dependency specification

2.19.0 (2025-01-22)
^^^^^^^^^^^^^^^^^^^
* support custom `ttl_dns_cache` connector configuration
* relax botocore dependency specification

2.18.0 (2025-01-17)
^^^^^^^^^^^^^^^^^^^
* bump botocore dependency specification

2.17.0 (2025-01-06)
^^^^^^^^^^^^^^^^^^^
* relax botocore dependency specification
* add missing dependencies `python-dateutil`, `jmespath`, `multidict`, and `urllib3`

2.16.1 (2024-12-26)
^^^^^^^^^^^^^^^^^^^
* relax botocore dependency specification

2.16.0 (2024-12-16)
^^^^^^^^^^^^^^^^^^^
* bump botocore dependency specification

2.15.2 (2024-10-09)
^^^^^^^^^^^^^^^^^^^
* relax botocore dependency specification

2.15.1 (2024-09-19)
^^^^^^^^^^^^^^^^^^^
* relax botocore dependency specification

2.15.0 (2024-09-10)
^^^^^^^^^^^^^^^^^^^
* bump botocore dependency specification

2.14.0 (2024-08-28)
^^^^^^^^^^^^^^^^^^^
* bump botocore dependency specification

2.13.3 (2024-08-22)
^^^^^^^^^^^^^^^^^^^
* fix ``create_waiter_with_client()``
* relax botocore dependency specification

2.13.2 (2024-07-18)
^^^^^^^^^^^^^^^^^^^
* fix for #1125 due to missing patch of StreamingChecksumBody

2.13.1 (2024-06-24)
^^^^^^^^^^^^^^^^^^^
* bump botocore dependency specification

2.13.0 (2024-05-16)
^^^^^^^^^^^^^^^^^^^
* address breaking change introduced in `aiohttp==3.9.2` #882

2.12.4 (2024-05-16)
^^^^^^^^^^^^^^^^^^^
* bump botocore dependency specification

2.12.3 (2024-04-11)
^^^^^^^^^^^^^^^^^^^
* relax botocore dependency specification

2.12.2 (2024-04-01)
^^^^^^^^^^^^^^^^^^^
* expose configuration of ``http_session_cls`` in ``AioConfig``

2.12.1 (2024-03-04)
^^^^^^^^^^^^^^^^^^^
* fix use of proxies #1070

2.12.0 (2024-02-28)
^^^^^^^^^^^^^^^^^^^
* bump botocore dependency specification

2.11.2 (2024-02-02)
^^^^^^^^^^^^^^^^^^^
* bump botocore dependency specification

2.11.1 (2024-01-25)
^^^^^^^^^^^^^^^^^^^
* bump botocore dependency specification

2.11.0 (2024-01-19)
^^^^^^^^^^^^^^^^^^^
* send project-specific `User-Agent` HTTP header #853

2.10.0 (2024-01-18)
^^^^^^^^^^^^^^^^^^^
* bump botocore dependency specification

2.9.1 (2024-01-17)
^^^^^^^^^^^^^^^^^^
* fix race condition in S3 Express identity cache #1072

2.9.0 (2023-12-12)
^^^^^^^^^^^^^^^^^^
* bump botocore dependency specification

2.8.0 (2023-11-28)
^^^^^^^^^^^^^^^^^^
* add AioStubber that returns AioAWSResponse()
* remove confusing `aiobotocore.session.Session` symbol
* bump botocore dependency specification

2.7.0 (2023-10-17)
^^^^^^^^^^^^^^^^^^
* add support for Python 3.12
* drop more Python 3.7 support (EOL)
* relax botocore dependency specification

2.6.0 (2023-08-11)
^^^^^^^^^^^^^^^^^^
* bump aiohttp minimum version to 3.7.4.post0
* drop python 3.7 support (EOL)

2.5.4 (2023-08-07)
^^^^^^^^^^^^^^^^^^
* fix __aenter__ attribute error introduced in refresh bugfix (#1031)

2.5.3 (2023-08-06)
^^^^^^^^^^^^^^^^^^
* add more support for Python 3.11
* bump botocore to 1.31.17
* add waiter.wait return
* fix SSO token refresh bug #1025

2.5.2 (2023-07-06)
^^^^^^^^^^^^^^^^^^
* fix issue #1020

2.5.1 (2023-06-27)
^^^^^^^^^^^^^^^^^^
* bump botocore to 1.29.161

2.5.0 (2023-03-06)
^^^^^^^^^^^^^^^^^^
* bump botocore to 1.29.76 (thanks @jakob-keller #999)

2.4.2 (2022-12-22)
^^^^^^^^^^^^^^^^^^
* fix retries (#988)

2.4.1 (2022-11-28)
^^^^^^^^^^^^^^^^^^
* Adds support for checksums in streamed request trailers (thanks @terrycain #962)

2.4.0 (2022-08-25)
^^^^^^^^^^^^^^^^^^
* bump botocore to 1.27.59

2.3.4 (2022-06-23)
^^^^^^^^^^^^^^^^^^
* fix select_object_content

2.3.3 (2022-06-07)
^^^^^^^^^^^^^^^^^^
* fix connect timeout while getting IAM creds
* fix test files appearing in distribution package

2.3.2 (2022-05-08)
^^^^^^^^^^^^^^^^^^
* fix 3.6 testing and and actually fix 3.6 support

2.3.1 (2022-05-06)
^^^^^^^^^^^^^^^^^^
* fix 3.6 support
* AioConfig: allow keepalive_timeout to be None (thanks @dnlserrano #933)

2.3.0 (2022-05-05)
^^^^^^^^^^^^^^^^^^
* fix encoding issue by swapping to AioAWSResponse and AioAWSRequest to behave more
  like botocore
* fix exceptions mappings

2.2.0 (2022-03-16)
^^^^^^^^^^^^^^^^^^
* remove deprecated APIs
* bump to botocore 1.24.21
* re-enable retry of aiohttp.ClientPayloadError

2.1.2 (2022-03-03)
^^^^^^^^^^^^^^^^^^
* fix httpsession close call

2.1.1 (2022-02-10)
^^^^^^^^^^^^^^^^^^
* implement asynchronous non-blocking adaptive retry strategy

2.1.0 (2021-12-14)
^^^^^^^^^^^^^^^^^^
* bump to botocore 1.23.24
* fix aiohttp resolver config param #906

2.0.1 (2021-11-25)
^^^^^^^^^^^^^^^^^^
* revert accidental dupe of _register_s3_events #867 (thanks @eoghanmurray)
* Support customizing the aiohttp connector resolver class #893 (thanks @orf)
* fix timestream query #902


2.0.0 (2021-11-02)
^^^^^^^^^^^^^^^^^^
* bump to botocore 1.22.8
* turn off default ``AIOBOTOCORE_DEPRECATED_1_4_0_APIS`` env var to match botocore module.  See notes in 1.4.0.

1.4.2 (2021-09-03)
^^^^^^^^^^^^^^^^^^
* Fix missing close() method on http session (thanks `@terrycain <https://github.com/terrycain>`_)
* Fix for verify=False

1.4.1 (2021-08-24)
^^^^^^^^^^^^^^^^^^
* put backwards incompatible changes behind ``AIOBOTOCORE_DEPRECATED_1_4_0_APIS`` env var.  This means that `#876 <https://github.com/aio-libs/aiobotocore/issues/876>`_ will not work unless this env var has been set to 0.

1.4.0 (2021-08-20)
^^^^^^^^^^^^^^^^^^
* fix retries via config `#877 <https://github.com/aio-libs/aiobotocore/pull/877>`_
* remove AioSession and get_session top level names to match botocore_
* change exceptions raised to match those of botocore_, see `mappings <https://github.com/aio-libs/aiobotocore/pull/877/files#diff-b1675e1eb4276bfae81107cda919ba446e4ce1b1e228a9e878d65dd1f474bf8cR162-R181>`_

1.3.3 (2021-07-12)
^^^^^^^^^^^^^^^^^^
* fix AioJSONParser `#872 <https://github.com/aio-libs/aiobotocore/issues/872>`_

1.3.2 (2021-07-07)
^^^^^^^^^^^^^^^^^^
* Bump to botocore_ to `1.20.106 <https://github.com/boto/botocore/tree/1.20.106>`_

1.3.1 (2021-06-11)
^^^^^^^^^^^^^^^^^^
* TCPConnector: change deprecated ssl_context to ssl
* fix non awaited generate presigned url calls `#868 <https://github.com/aio-libs/aiobotocore/issues/868>`_

1.3.0 (2021-04-09)
^^^^^^^^^^^^^^^^^^
* Bump to botocore_ to `1.20.49 <https://github.com/boto/botocore/tree/1.20.49>`_ `#856 <https://github.com/aio-libs/aiobotocore/pull/856>`_

1.2.2 (2021-03-11)
^^^^^^^^^^^^^^^^^^
* Await call to async method _load_creds_via_assume_role `#858 <https://github.com/aio-libs/aiobotocore/pull/858>`_ (thanks `@puzza007 <https://github.com/puzza007>`_)

1.2.1 (2021-02-10)
^^^^^^^^^^^^^^^^^^
* verify strings are now correctly passed to aiohttp.TCPConnector `#851 <https://github.com/aio-libs/aiobotocore/pull/851>`_ (thanks `@FHTMitchell <https://github.com/FHTMitchell>`_)

1.2.0 (2021-01-11)
^^^^^^^^^^^^^^^^^^
* bump botocore to `1.19.52 <https://github.com/boto/botocore/tree/1.19.52>`_
* use passed in http_session_cls param to create_client `#797 <https://github.com/aio-libs/aiobotocore/issues/797>`_

1.1.2 (2020-10-07)
^^^^^^^^^^^^^^^^^^
* fix AioPageIterator search method #831 (thanks `@joseph-jones <https://github.com/joseph-jones>`_)

1.1.1 (2020-08-31)
^^^^^^^^^^^^^^^^^^
* fix s3 region redirect bug #825

1.1.0 (2020-08-18)
^^^^^^^^^^^^^^^^^^
* bump botocore to 1.17.44

1.0.7 (2020-06-04)
^^^^^^^^^^^^^^^^^^
* fix generate_db_auth_token via #816

1.0.6 (2020-06-04)
^^^^^^^^^^^^^^^^^^
* revert __getattr__ fix as it breaks ddtrace

1.0.5 (2020-06-03)
^^^^^^^^^^^^^^^^^^
* Fixed AioSession.get_service_data emit call #811 via #812
* Fixed async __getattr__ #789 via #803

1.0.4 (2020-04-15)
^^^^^^^^^^^^^^^^^^
* Fixed S3 Presigned Post not being async

1.0.3 (2020-04-09)
^^^^^^^^^^^^^^^^^^
* Fixes typo when using credential process

1.0.2 (2020-04-05)
^^^^^^^^^^^^^^^^^^
* Disable Client.__getattr__ emit for now #789

1.0.1 (2020-04-01)
^^^^^^^^^^^^^^^^^^
* Fixed signing requests with explicit credentials

1.0.0 (2020-03-31)
^^^^^^^^^^^^^^^^^^
* API breaking: The result of create_client is now a required async context class
* Credential refresh should now work
* generate_presigned_url is now an async call along with other credential methods
* Credentials.[access_key/secret_key/token] now raise NotImplementedError because
  they won't call refresh like botocore. Instead should use get_frozen_credentials
  async method
* Bump botocore and extras

0.12.0 (2020-02-23)
^^^^^^^^^^^^^^^^^^^
* Bump botocore and extras
* Drop support for 3.5 given we are unable to test it with moto
  and it will soon be unsupported
* Remove loop parameters for Python 3.8 compliance
* Remove deprecated AioPageIterator.next_page

0.11.1 (2020-01-03)
^^^^^^^^^^^^^^^^^^^
* Fixed event streaming API calls like S3 Select.

0.11.0 (2019-11-12)
^^^^^^^^^^^^^^^^^^^
* replace CaseInsensitiveDict with urllib3 equivalent #744
  (thanks to inspiration from @craigmccarter and @kevchentw)
* bump botocore to 1.13.14
* fix for mismatched botocore method replacements

0.10.4 (2019-10-24)
^^^^^^^^^^^^^^^^^^^
* Make AioBaseClient.close method async #724 (thanks @bsitruk)
* Bump awscli, boto3, botocore #735 (thanks @bbrendon)
* switch paginator to async_generator, add result_key_iters
  (deprecate next_page method)

0.10.3 (2019-07-17)
^^^^^^^^^^^^^^^^^^^
* Bump botocore and extras

0.10.2 (2019-02-11)
^^^^^^^^^^^^^^^^^^^
* Fix response-received emitted event #682

0.10.1 (2019-02-08)
^^^^^^^^^^^^^^^^^^^
* Make tests pass with pytest 4.1 #669 (thanks @yan12125)
* Support Python 3.7 #671 (thanks to @yan12125)
* Update RTD build config #672 (thanks @willingc)
* Bump to botocore 1.12.91 #679

0.10.0 (2018-12-09)
^^^^^^^^^^^^^^^^^^^
* Update to botocore 1.12.49 #639 (thanks @terrycain)

0.9.4 (2018-08-08)
^^^^^^^^^^^^^^^^^^
* Add ClientPayloadError as retryable exception

0.9.3 (2018-07-16)
^^^^^^^^^^^^^^^^^^
* Bring botocore up to date

0.9.2 (2018-05-05)
^^^^^^^^^^^^^^^^^^
* bump aiohttp requirement to fix read timeouts

0.9.1 (2018-05-04)
^^^^^^^^^^^^^^^^^^
* fix timeout bug introduced in last release

0.9.0 (2018-06-01)
^^^^^^^^^^^^^^^^^^
* bump aiohttp to 3.3.x
* remove unneeded set_socket_timeout

0.8.0 (2018-05-07)
^^^^^^^^^^^^^^^^^^
* Fix pagination #573 (thanks @adamrothman)
* Enabled several s3 tests via moto
* Bring botocore up to date

0.7.0 (2018-05-01)
^^^^^^^^^^^^^^^^^^
* Just version bump

0.6.1a0 (2018-05-01)
^^^^^^^^^^^^^^^^^^^^
* bump to aiohttp 3.1.x
* switch tests to Python 3.5+
* switch to native coroutines
* fix non-streaming body timeout retries

0.6.0 (2018-03-04)
^^^^^^^^^^^^^^^^^^
* Upgrade to aiohttp>=3.0.0 #536 (thanks @Gr1N)

0.5.3 (2018-02-23)
^^^^^^^^^^^^^^^^^^
* Fixed waiters #523 (thanks @dalazx)
* fix conn_timeout #485

0.5.2 (2017-12-06)
^^^^^^^^^^^^^^^^^^
* Updated awscli dependency #461

0.5.1 (2017-11-10)
^^^^^^^^^^^^^^^^^^
* Disabled compressed response #430

0.5.0 (2017-11-10)
^^^^^^^^^^^^^^^^^^
* Fix error botocore error checking #190
* Update supported botocore requirement to: >=1.7.28, <=1.7.40
* Bump aiohttp requirement to support compressed responses correctly #298

0.4.5 (2017-09-05)
^^^^^^^^^^^^^^^^^^
* Added SQS examples and tests #336
* Changed requirements.txt structure #336
* bump to botocore 1.7.4
* Added DynamoDB examples and tests #340


0.4.4 (2017-08-16)
^^^^^^^^^^^^^^^^^^
* add the supported versions of boto3 to extras require #324

0.4.3 (2017-07-05)
^^^^^^^^^^^^^^^^^^
* add the supported versions of awscli to extras require #273 (thanks @graingert)

0.4.2 (2017-07-03)
^^^^^^^^^^^^^^^^^^
* update supported aiohttp requirement to: >=2.0.4, <=2.3.0
* update supported botocore requirement to: >=1.5.71, <=1.5.78

0.4.1 (2017-06-27)
^^^^^^^^^^^^^^^^^^
* fix redirects #268

0.4.0 (2017-06-19)
^^^^^^^^^^^^^^^^^^
* update botocore requirement to: botocore>=1.5.34, <=1.5.70
* fix read_timeout due to #245
* implement set_socket_timeout

0.3.3 (2017-05-22)
^^^^^^^^^^^^^^^^^^
* switch to PEP 440 version parser to support 'dev' versions

0.3.2 (2017-05-22)
^^^^^^^^^^^^^^^^^^
* Fix botocore integration
* Provisional fix for aiohttp 2.x stream support
* update botocore requirement to: botocore>=1.5.34, <=1.5.52

0.3.1 (2017-04-18)
^^^^^^^^^^^^^^^^^^
* Fixed Waiter support

0.3.0 (2017-04-01)
^^^^^^^^^^^^^^^^^^
* Added support for aiohttp>=2.0.4 (thanks @achimnol)
* update botocore requirement to: botocore>=1.5.0, <=1.5.33

0.2.3 (2017-03-22)
^^^^^^^^^^^^^^^^^^
* update botocore requirement to: botocore>=1.5.0, <1.5.29

0.2.2 (2017-03-07)
^^^^^^^^^^^^^^^^^^
* set aiobotocore.__all__ for * imports #121 (thanks @graingert)
* fix ETag in head_object response #132

0.2.1 (2017-02-01)
^^^^^^^^^^^^^^^^^^
* Normalize headers and handle redirection by botocore #115 (thanks @Fedorof)

0.2.0 (2017-01-30)
^^^^^^^^^^^^^^^^^^
* add support for proxies (thanks @jjonek)
* remove AioConfig verify_ssl connector_arg as this is handled by the
  create_client verify param
* remove AioConfig limit connector_arg as this is now handled by
  by the Config `max_pool_connections` property (note default is 10)

0.1.1 (2017-01-16)
^^^^^^^^^^^^^^^^^^
* botocore updated to version 1.5.0

0.1.0 (2017-01-12)
^^^^^^^^^^^^^^^^^^
* Pass timeout to aiohttp.request to enforce read_timeout #86 (thanks @vharitonsky)
  (bumped up to next semantic version due to read_timeout enabling change)

0.0.6 (2016-11-19)
^^^^^^^^^^^^^^^^^^

* Added enforcement of plain response #57 (thanks @rymir)
* botocore updated to version 1.4.73 #74 (thanks @vas3k)


0.0.5 (2016-06-01)
^^^^^^^^^^^^^^^^^^

* Initial alpha release
