"""``GET /api/v1/rounding/list.json``: every rounding of an organisation.

Reference: ``docs/upstream/common.md``, "List roundings" ("Returns a list of all
roundings."). The operation documents no parameters.
"""

from xippios.core import Answer

from xippios.cashctrl._client import client_for
from xippios.cashctrl.api._params import present
from xippios.cashctrl.models import ListResponse, Rounding

__all__ = ["rounding_list"]


async def rounding_list(org: str, *, lang: str | None = None) -> Answer[ListResponse[Rounding]]:
    """Call ``rounding/list.json`` for organisation ``org``.

    Args:
        org: A declared organisation, e.g. ``"demo"``.
        lang: ``lang``, the request's language, e.g. ``"de"``; not sent when ``None``.
    """
    return await client_for(org).get_answer(
        "/rounding/list.json",
        params=present({"lang": lang}),
        parse=ListResponse[Rounding],
        endpoint="rounding/list.json",
    )
