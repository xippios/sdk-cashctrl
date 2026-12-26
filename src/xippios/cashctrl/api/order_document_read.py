"""``GET /api/v1/order/document/read.json``: the document of one order, by the order's id.

Reference: ``docs/upstream/order.md``, "Read document" ("Returns a single document by
order ID."), one parameter, ``id`` (mandatory, NUMBER, "The ID of the order."). The
document is the order's sender and recipient, layout and language, not the order itself
("Here you only manage the sender / recipient of the document, which layout to use, and
the document language"). An unknown id is refused as ``order/read.json`` refuses one, its
text under ``message``, which ``_client.classify`` raises as ``NotFoundError``
(``docs/upstream/OBSERVED.md``, ``tests/fixtures/order_document_read/unknown_id.json``).
"""

from xippios.core import Answer

from xippios.cashctrl._client import client_for
from xippios.cashctrl.api._params import present
from xippios.cashctrl.models import OrderDocument, ReadResponse

__all__ = ["order_document_read"]


async def order_document_read(
    org: str, id: int, *, lang: str | None = None
) -> Answer[OrderDocument]:
    """Call ``order/document/read.json`` for organisation ``org`` and return the document.

    Args:
        org: A declared organisation, e.g. ``"demo"``.
        id: ``id``, the order's id (not its number ``nr``).
        lang: ``lang``, the request's language, e.g. ``"de"``; not sent when ``None``.

    Raises:
        NotFoundError: No order has this id, refused at HTTP 200 as the recording
            ``tests/fixtures/order_document_read/unknown_id.json`` holds.
    """
    answer = await client_for(org).get_answer(
        "/order/document/read.json",
        params=present({"id": id, "lang": lang}),
        parse=ReadResponse[OrderDocument],
        endpoint="order/document/read.json",
    )
    return Answer(answer.payload.data, answer.retrieved_at)
