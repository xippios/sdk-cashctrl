"""``GET /api/v1/fiscalperiod/list.json``: every fiscal period of an organisation.

Reference: ``docs/upstream/meta.md``, "List fiscal periods" ("Returns a list of all
fiscal periods."). The operation documents no parameters.
"""

from xippios.core import Answer

from xippios.cashctrl._client import client_for
from xippios.cashctrl.api._params import present
from xippios.cashctrl.models import FiscalPeriod, ListResponse

__all__ = ["fiscalperiod_list"]


async def fiscalperiod_list(
    org: str, *, lang: str | None = None
) -> Answer[ListResponse[FiscalPeriod]]:
    """Call ``fiscalperiod/list.json`` for organisation ``org``.

    Args:
        org: A declared organisation, e.g. ``"demo"``.
        lang: ``lang``, the request's language, e.g. ``"de"``; not sent when ``None``.
    """
    return await client_for(org).get_answer(
        "/fiscalperiod/list.json",
        params=present({"lang": lang}),
        parse=ListResponse[FiscalPeriod],
        endpoint="fiscalperiod/list.json",
    )
