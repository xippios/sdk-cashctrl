"""``GET /api/v1/inventory/unit/list.json``: every unit of an organisation.

Reference: ``docs/upstream/inventory.md``, "List units" ("Returns a list of all units.").
The operation documents no parameters.
"""

from xippios.core import Answer

from xippios.cashctrl._client import client_for
from xippios.cashctrl.api._params import present
from xippios.cashctrl.models import ListResponse, Unit

__all__ = ["inventory_unit_list"]


async def inventory_unit_list(org: str, *, lang: str | None = None) -> Answer[ListResponse[Unit]]:
    """Call ``inventory/unit/list.json`` for organisation ``org``.

    Args:
        org: A declared organisation, e.g. ``"demo"``.
        lang: ``lang``, the request's language, e.g. ``"de"``; not sent when ``None``.
    """
    return await client_for(org).get_answer(
        "/inventory/unit/list.json",
        params=present({"lang": lang}),
        parse=ListResponse[Unit],
        endpoint="inventory/unit/list.json",
    )
