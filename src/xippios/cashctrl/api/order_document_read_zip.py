"""``GET /api/v1/order/document/read.zip``: order documents as one ZIP file, streamed to ``dest``.

Reference: ``docs/upstream/order.md``, "Download ZIP" ("Downloads one or multiple order
documents in a ZIP file (one PDF for each document)."), one parameter, ``ids`` (mandatory,
CSV, "The IDs of one or multiple orders, comma-separated."), as ``read.pdf`` takes it, so
``order_document_read_pdf_params`` encodes both. Each document is the order as upstream
renders it for its recipient; an invoice's carries the QR-bill, with the organisation's IBAN
or QR-IBAN and the recipient's address. The file is written by ``_download.download``, which
raises a refusal sent as HTTP 200 instead of writing it. Its answer to an id no order has
is a ZIP at HTTP 200, where ``read.pdf`` answers HTTP 404: no status tells it apart, so it is
written like any other (``docs/upstream/OBSERVED.md``).
"""

import os
from collections.abc import Sequence

from xippios.core import Downloaded

from xippios.cashctrl.api._download import download
from xippios.cashctrl.api.order_document_read_pdf import order_document_read_pdf_params

__all__ = ["order_document_read_zip"]


async def order_document_read_zip(
    org: str, ids: Sequence[int], dest: str | os.PathLike[str], *, lang: str | None = None
) -> Downloaded:
    """Call ``order/document/read.zip`` for organisation ``org`` and write the ZIP to ``dest``.

    Args:
        org: A declared organisation, e.g. ``"demo"``.
        ids: ``ids``, the orders' ids (not their numbers ``nr``), sent comma-separated.
        dest: The file to write, in a directory that exists.
        lang: ``lang``, the language of the documents, e.g. ``"de"``; not sent when ``None``.

    Raises:
        RequestRejected: Upstream refused the download; ``dest`` is left as it was.
    """
    params = order_document_read_pdf_params(ids, lang)
    return await download(org, params, dest, endpoint="order/document/read.zip")
