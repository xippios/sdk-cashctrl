"""``GET /api/v1/inventory/article/list.json``: articles, one page at a time.

Reference: ``docs/upstream/inventory.md``, "List articles" ("Returns a list of articles.").
Its documented parameters, all optional: ``categoryId``, ``dir`` (default ``ASC``),
``filter``, ``limit`` ("The number of entries to retrieve. Defaults to 100."),
``onlyActive``, ``onlyCostCenters``, ``onlyNotes``, ``onlyRestock``, ``onlyWithImages``,
``onlyWithoutCategory``, ``query``, ``sort`` (default ``nr``) and ``start`` ("The starting
entry. Defaults to 0."). Pages are the task's business.
"""

from collections.abc import Sequence

from xippios.core import Answer

from xippios.cashctrl._client import client_for
from xippios.cashctrl.api._filter import encode_filter
from xippios.cashctrl.api._params import flag, present
from xippios.cashctrl.models import Article, Direction, Filter, ListResponse

__all__ = ["inventory_article_list", "inventory_article_list_params"]


def inventory_article_list_params(
    *,
    category_id: int | None = None,
    dir: Direction | None = None,
    filter: Sequence[Filter] | None = None,
    lang: str | None = None,
    limit: int | None = None,
    only_active: bool | None = None,
    only_cost_centers: bool | None = None,
    only_notes: bool | None = None,
    only_restock: bool | None = None,
    only_with_images: bool | None = None,
    only_without_category: bool | None = None,
    query: str | None = None,
    sort: str | None = None,
    start: int | None = None,
) -> dict[str, str | int]:
    """The query parameters of ``inventory/article/list.json``, under upstream's names.

    A parameter left at ``None`` is not sent, so upstream applies its own default; an
    empty ``filter`` is not sent either. Booleans are sent as ``true``/``false`` and
    ``filter`` as its JSON array.
    """
    return present(
        {
            "categoryId": category_id,
            "dir": dir,
            "filter": encode_filter(filter) if filter else None,
            "onlyActive": flag(only_active),
            "onlyCostCenters": flag(only_cost_centers),
            "onlyNotes": flag(only_notes),
            "onlyRestock": flag(only_restock),
            "onlyWithImages": flag(only_with_images),
            "onlyWithoutCategory": flag(only_without_category),
            "query": query,
            "sort": sort,
            "start": start,
            "limit": limit,
            "lang": lang,
        }
    )


async def inventory_article_list(
    org: str,
    *,
    category_id: int | None = None,
    dir: Direction | None = None,
    filter: Sequence[Filter] | None = None,
    lang: str | None = None,
    limit: int | None = None,
    only_active: bool | None = None,
    only_cost_centers: bool | None = None,
    only_notes: bool | None = None,
    only_restock: bool | None = None,
    only_with_images: bool | None = None,
    only_without_category: bool | None = None,
    query: str | None = None,
    sort: str | None = None,
    start: int | None = None,
) -> Answer[ListResponse[Article]]:
    """Call ``inventory/article/list.json`` for organisation ``org``: one page and upstream's total.

    Args:
        org: A declared organisation, e.g. ``"demo"``.
        category_id: ``categoryId``, an article category.
        dir: ``dir``, ``ASC`` or ``DESC``; upstream's default is ``ASC``.
        filter: ``filter``, sent as a JSON array; all filters must match.
        lang: ``lang``, the request's language, e.g. ``"de"``; not sent when ``None``.
        limit: ``limit``, the number of entries; upstream's default is 100.
        only_active: ``onlyActive``; upstream's default is false.
        only_cost_centers: ``onlyCostCenters``, articles with cost centers; upstream's
            default is false.
        only_notes: ``onlyNotes``; upstream's default is false.
        only_restock: ``onlyRestock``, articles that need to be restocked; upstream's
            default is false.
        only_with_images: ``onlyWithImages``; upstream's default is false.
        only_without_category: ``onlyWithoutCategory``; upstream's default is false.
        query: ``query``, a full-text search.
        sort: ``sort``, the column to sort by; upstream's default is ``nr``.
        start: ``start``, the offset of the first entry; upstream's default is 0.
    """
    params = inventory_article_list_params(
        category_id=category_id,
        dir=dir,
        filter=filter,
        lang=lang,
        limit=limit,
        only_active=only_active,
        only_cost_centers=only_cost_centers,
        only_notes=only_notes,
        only_restock=only_restock,
        only_with_images=only_with_images,
        only_without_category=only_without_category,
        query=query,
        sort=sort,
        start=start,
    )
    return await client_for(org).get_answer(
        "/inventory/article/list.json",
        params=params,
        parse=ListResponse[Article],
        endpoint="inventory/article/list.json",
    )
