"""``GET /api/v1/account/costcenter/category/list.json``: every cost center category.

Reference: ``docs/upstream/account.md``, "List categories" in "Cost center category"
("Returns a list of all categories."). The operation documents no parameters.
"""

from xippios.core import Answer

from xippios.cashctrl._client import client_for
from xippios.cashctrl.api._params import present
from xippios.cashctrl.models import CostCenterCategory, ListResponse

__all__ = ["account_costcenter_category_list"]


async def account_costcenter_category_list(
    org: str, *, lang: str | None = None
) -> Answer[ListResponse[CostCenterCategory]]:
    """Call ``account/costcenter/category/list.json`` for organisation ``org``.

    Args:
        org: A declared organisation, e.g. ``"demo"``.
        lang: ``lang``, the request's language, e.g. ``"de"``; not sent when ``None``.
    """
    return await client_for(org).get_answer(
        "/account/costcenter/category/list.json",
        params=present({"lang": lang}),
        parse=ListResponse[CostCenterCategory],
        endpoint="account/costcenter/category/list.json",
    )
