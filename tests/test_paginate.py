import inspect
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager

import aioitertools
import jmespath
import pytest

from aiobotocore.paginate import (
    AioPageIterator,
    AioPaginator,
    AnyioPageIterator,
)


def _make_list_items(fail_on_page=None):
    calls = 0

    async def list_items(**kwargs):
        nonlocal calls
        page = int(kwargs.get('NextToken') or 0)
        calls += 1
        if fail_on_page is not None and page == fail_on_page:
            raise RuntimeError('boom')
        return {
            'Items': [page],
            'NextToken': str(page + 1) if page < 2 else None,
        }

    return list_items, lambda: calls


def _make_page_iterator(cls=AioPageIterator, fail_on_page=None):
    list_items, get_calls = _make_list_items(fail_on_page=fail_on_page)
    pages = cls(
        list_items,
        ['NextToken'],
        [jmespath.compile('NextToken')],
        None,
        [jmespath.compile('Items')],
        [],
        None,
        None,
        None,
        None,
        {},
    )
    return pages, get_calls


async def test_page_iterator_async_iterator_protocol():
    pages, get_calls = _make_page_iterator()

    assert isinstance(pages, AsyncIterator)
    assert isinstance(pages, AbstractAsyncContextManager)
    assert aiter(pages) is pages
    assert aiter(pages) is aiter(pages)

    step = pages.__anext__()
    assert inspect.isawaitable(step)
    assert await step == {'Items': [0], 'NextToken': '1'}
    assert await anext(pages) == {'Items': [1], 'NextToken': '2'}
    assert await anext(pages) == {'Items': [2], 'NextToken': None}

    with pytest.raises(StopAsyncIteration):
        await anext(pages)

    assert get_calls() == 3


async def test_page_iterator_async_for_exhaustion():
    pages, get_calls = _make_page_iterator()

    collected = [page async for page in pages]
    assert [p['Items'][0] for p in collected] == [0, 1, 2]
    assert get_calls() == 3

    with pytest.raises(StopAsyncIteration):
        await anext(pages)


async def test_page_iterator_aclose_stops_early():
    pages, get_calls = _make_page_iterator()

    first = await anext(pages)
    assert first == {'Items': [0], 'NextToken': '1'}
    assert get_calls() == 1

    await pages.aclose()
    await pages.aclose()

    with pytest.raises(StopAsyncIteration):
        await anext(pages)
    assert get_calls() == 1


async def test_page_iterator_aclose_before_start():
    pages, get_calls = _make_page_iterator()

    await pages.aclose()

    collected = [page async for page in pages]
    assert collected == []
    with pytest.raises(StopAsyncIteration):
        await anext(pages)
    assert get_calls() == 0


async def test_page_iterator_async_context_manager_closes_on_break():
    pages, get_calls = _make_page_iterator()

    seen = []
    async with pages as it:
        assert it is pages
        async for page in it:
            seen.append(page['Items'][0])
            break

    assert seen == [0]
    assert get_calls() == 1
    with pytest.raises(StopAsyncIteration):
        await anext(pages)
    assert get_calls() == 1


async def test_page_iterator_async_context_manager_propagates_error():
    pages, get_calls = _make_page_iterator()

    with pytest.raises(ValueError, match='stop early'):
        async with pages as it:
            await anext(it)
            raise ValueError('stop early')

    assert get_calls() == 1
    with pytest.raises(StopAsyncIteration):
        await anext(pages)


async def test_page_iterator_error_does_not_restart():
    pages, get_calls = _make_page_iterator(fail_on_page=1)

    assert await anext(pages) == {'Items': [0], 'NextToken': '1'}
    with pytest.raises(RuntimeError, match='boom'):
        await anext(pages)

    with pytest.raises(StopAsyncIteration):
        await anext(pages)
    assert get_calls() == 2


async def test_page_iterator_search_build_full_result_and_result_key_iters():
    pages_search, _ = _make_page_iterator()
    assert [item async for item in pages_search.search('Items')] == [0, 1, 2]

    pages_full, _ = _make_page_iterator()
    assert await pages_full.build_full_result() == {'Items': [0, 1, 2]}

    pages_aio, _ = _make_page_iterator(cls=AioPageIterator)
    (rk_aio,) = pages_aio.result_key_iters()
    assert [
        item async for (item,) in aioitertools.zip_longest(rk_aio.__aiter__())
    ] == [0, 1, 2]

    pages_anyio, _ = _make_page_iterator(cls=AnyioPageIterator)
    (rk_anyio,) = pages_anyio.result_key_iters()
    assert [item async for item in rk_anyio] == [0, 1, 2]


async def test_paginator_paginate_async_with_early_break():
    list_items, get_calls = _make_list_items()
    paginator = AioPaginator(
        list_items,
        {
            'input_token': 'NextToken',
            'output_token': 'NextToken',
            'result_key': 'Items',
        },
        model=None,
    )

    pages = paginator.paginate()
    async with pages as it:
        first = await anext(it)
    assert first == {'Items': [0], 'NextToken': '1'}
    assert get_calls() == 1
    with pytest.raises(StopAsyncIteration):
        await anext(pages)
