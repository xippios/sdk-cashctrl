"""``GET /api/v1/sequencenumber/list.json``: every sequence number of an organisation.

Reference: ``docs/upstream/common.md``, "List sequence numbers" ("Returns a list of all
sequence numbers."). The operation documents no parameters.
"""

from xippios.core import Answer

from xippios.cashctrl._client import client_for
from xippios.cashctrl.api._params import present
from xippios.cashctrl.models import ListResponse, SequenceNumber

__all__ = ["sequencenumber_list"]


async def sequencenumber_list(
    org: str, *, lang: str | None = None
) -> Answer[ListResponse[SequenceNumber]]:
    """Call ``sequencenumber/list.json`` for organisation ``org``.

    Args:
        org: A declared organisation, e.g. ``"demo"``.
        lang: ``lang``, the request's language, e.g. ``"de"``; not sent when ``None``.
    """
    return await client_for(org).get_answer(
        "/sequencenumber/list.json",
        params=present({"lang": lang}),
        parse=ListResponse[SequenceNumber],
        endpoint="sequencenumber/list.json",
    )
