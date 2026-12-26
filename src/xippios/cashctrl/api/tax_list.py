"""``GET /api/v1/tax/list.json``: every tax code of an organisation.

Reference: ``docs/upstream/common.md``, "List tax codes" ("Returns a list of all tax
codes."). The operation documents no parameters.
"""

from xippios.core import Answer

from xippios.cashctrl._client import client_for
from xippios.cashctrl.api._params import present
from xippios.cashctrl.models import ListResponse, TaxCode

__all__ = ["tax_list"]


async def tax_list(org: str, *, lang: str | None = None) -> Answer[ListResponse[TaxCode]]:
    """Call ``tax/list.json`` for organisation ``org``.

    Args:
        org: A declared organisation, e.g. ``"demo"``.
        lang: ``lang``, the request's language, e.g. ``"de"``; not sent when ``None``.
    """
    return await client_for(org).get_answer(
        "/tax/list.json",
        params=present({"lang": lang}),
        parse=ListResponse[TaxCode],
        endpoint="tax/list.json",
    )
