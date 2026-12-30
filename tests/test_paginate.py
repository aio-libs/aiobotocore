import inspect

import jmespath
import pytest

from aiobotocore.paginate import AioPageIterator


def make_page_iterator(method):
    return AioPageIterator(
        method,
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


class FakePaginatedOperation:
    def __init__(self):
        self.requested_pages = []

    async def __call__(self, **kwargs):
        page = int(kwargs.get('NextToken') or 0)
        self.requested_pages.append(page)
        return {
            'Items': [page],
            'NextToken': str(page + 1) if page < 2 else None,
        }


async def test_page_iterator_follows_async_iterator_protocol():
    operation = FakePaginatedOperation()
    pages = make_page_iterator(operation)

    assert aiter(pages) is pages
    assert inspect.iscoroutinefunction(type(pages).__anext__)
    assert hasattr(pages, 'aclose')
    assert hasattr(pages, '__aenter__')
    assert hasattr(pages, '__aexit__')

    next_page = await anext(pages)
    assert next_page['Items'] == [0]

    await pages.aclose()
    with pytest.raises(StopAsyncIteration):
        await anext(pages)
    assert operation.requested_pages == [0]


async def test_page_iterator_can_be_closed_early_with_async_with():
    operation = FakePaginatedOperation()
    pages = make_page_iterator(operation)

    async with pages as entered:
        assert entered is pages
        async for page in pages:
            assert page['Items'] == [0]
            break

    with pytest.raises(StopAsyncIteration):
        await anext(pages)
    assert operation.requested_pages == [0]


async def test_page_iterator_iterates_all_pages():
    operation = FakePaginatedOperation()
    pages = make_page_iterator(operation)

    responses = [page async for page in pages]

    assert [page['Items'] for page in responses] == [[0], [1], [2]]
    assert operation.requested_pages == [0, 1, 2]


async def test_page_iterator_search_and_build_full_result():
    pages = make_page_iterator(FakePaginatedOperation())
    assert [item async for item in pages.search('Items[]')] == [0, 1, 2]
    assert [item async for item in pages.search('Items[]')] == [0, 1, 2]
    assert await pages.build_full_result() == {'Items': [0, 1, 2]}

    [items_iter] = pages.result_key_iters()
    assert [item async for item in items_iter] == [0, 1, 2]
