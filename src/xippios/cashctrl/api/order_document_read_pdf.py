"""``GET /api/v1/order/document/read.pdf``: order documents as one PDF, streamed to ``dest``.

Reference: ``docs/upstream/order.md``, "Download PDF" ("Downloads one or multiple order
documents in one PDF file."), one parameter, ``ids`` (mandatory, CSV, "The IDs of one or
multiple orders, comma-separated."). The document is the order as upstream renders it
for its recipient; an invoice's carries the QR-bill, with the organisation's IBAN or
QR-IBAN and the recipient's address. The file is written by ``_download.download``,
which raises a refusal sent as HTTP 200 instead of writing it. An id no order has is
answered with HTTP 404 (``docs/upstream/OBSERVED.md``), which ``_client.classify``
raises as ``NotFoundError`` for a ``read.pdf`` asked by ``ids``.
"""

import os
from collections.abc import Sequence

from xippios.core import Downloaded

from xippios.cashctrl.api._download import download
from xippios.cashctrl.api._form import ids_csv
from xippios.cashctrl.api._params import present

__all__ = ["order_document_read_pdf", "order_document_read_pdf_params"]


def order_document_read_pdf_params(
    ids: Sequence[int], lang: str | None = None
) -> dict[str, str | int]:
    """The query of ``order/document/read.pdf`` and ``read.zip``: ``{"ids": "3,5"}``.

    ``ids`` is the CSV upstream reads, and ``lang`` is added when given:
    ``{"ids": "3", "lang": "de"}``.
    """
    return present({"ids": ids_csv(ids), "lang": lang})


async def order_document_read_pdf(
    org: str, ids: Sequence[int], dest: str | os.PathLike[str], *, lang: str | None = None
) -> Downloaded:
    """Call ``order/document/read.pdf`` for organisation ``org`` and write the PDF to ``dest``.

    Args:
        org: A declared organisation, e.g. ``"demo"``.
        ids: ``ids``, the orders' ids (not their numbers ``nr``), sent comma-separated.
        dest: The file to write, in a directory that exists.
        lang: ``lang``, the language of the documents, e.g. ``"de"``; not sent when ``None``.

    Raises:
        NotFoundError: An id no order has (HTTP 404).
        RequestRejected: Upstream refused the download otherwise; ``dest`` is left as it
            was.
    """
    params = order_document_read_pdf_params(ids, lang)
    return await download(org, params, dest, endpoint="order/document/read.pdf")
