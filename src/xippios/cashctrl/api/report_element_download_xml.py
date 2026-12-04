"""``GET /api/v1/report/element/download.xml``: one report as an XML file, streamed to ``dest``.

Reference: ``docs/upstream/report.md``, "Download XML" in "Element" ("Downloads the XML file
for a single element by ID and time period. Note that this is not available for most
reports, only where an XML representation exists (e.g. the VAT settlement report). Also,
this endpoint is validated, so you might get validation errors instead of the XML report.").
Its documented parameters are those of ``report/element/data.json``, which
``report_element_data_params`` encodes: ``elementId`` (mandatory), and, optional,
``endDate``, ``fiscalPeriod``, ``language``, ``sort`` and ``startDate``. The file is written
by ``_download.download``, which raises a refusal sent as HTTP 200, a validation error among
them, instead of writing it. Its answer to the demo organisation's VAT settlement was a
server error, HTTP 500, which core raises as ``UpstreamError`` after the read's retries,
and its answer to an ``elementId`` no report has HTTP 404, which ``_client.classify``
raises as ``NotFoundError`` (``docs/upstream/OBSERVED.md``).
"""

import os
from datetime import date

from xippios.core import Downloaded

from xippios.cashctrl.api._download import download
from xippios.cashctrl.api.report_element_data import report_element_data_params

__all__ = ["report_element_download_xml"]


async def report_element_download_xml(
    org: str,
    element_id: int,
    dest: str | os.PathLike[str],
    *,
    end_date: date | None = None,
    fiscal_period: int | None = None,
    language: str | None = None,
    sort: str | None = None,
    start_date: date | None = None,
) -> Downloaded:
    """Call ``report/element/download.xml`` for organisation ``org`` and write it to ``dest``.

    Args:
        org: A declared organisation, e.g. ``"demo"``.
        element_id: ``elementId``, the report element.
        dest: The file to write, in a directory that exists.
        end_date: ``endDate``, the last day of the report period.
        fiscal_period: ``fiscalPeriod``, a fiscal period's id; upstream derives the
            start and end date from it, overriding ``startDate`` and ``endDate``.
        language: ``language``, the language of the report.
        sort: ``sort``, the column to sort the list by.
        start_date: ``startDate``, the first day of the report period.

    Raises:
        NotFoundError: An ``elementId`` no report has (HTTP 404).
        RequestRejected: Upstream refused the download otherwise; ``dest`` is left as it
            was.
        UpstreamError: Upstream answered a server error, as it did for the VAT
            settlement; ``dest`` is left as it was.
    """
    params = report_element_data_params(
        element_id,
        end_date=end_date,
        fiscal_period=fiscal_period,
        language=language,
        sort=sort,
        start_date=start_date,
    )
    return await download(org, params, dest, endpoint="report/element/download.xml")
