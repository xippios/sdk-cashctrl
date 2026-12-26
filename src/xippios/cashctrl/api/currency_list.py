"""``GET /api/v1/currency/list.json``: every currency of an organisation.

Reference: ``docs/upstream/common.md``, "List currencies" ("Returns a list of all
currencies."). The operation documents no parameters.
"""

from xippios.core import Answer

from xippios.cashctrl._client import client_for
from xippios.cashctrl.api._params import present
from xippios.cashctrl.models import Currency, ListResponse

__all__ = ["currency_list"]


async def currency_list(org: str, *, lang: str | None = None) -> Answer[ListResponse[Currency]]:
    """Call ``currency/list.json`` for organisation ``org``.

    Args:
        org: A declared organisation, e.g. ``"demo"``.
        lang: ``lang``, the request's language, e.g. ``"de"``; not sent when ``None``.
    """
    return await client_for(org).get_answer(
        "/currency/list.json",
        params=present({"lang": lang}),
        parse=ListResponse[Currency],
        endpoint="currency/list.json",
    )
