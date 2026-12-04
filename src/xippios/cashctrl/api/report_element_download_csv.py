"""``GET /api/v1/report/element/download.csv``: one report as a CSV file, streamed to ``dest``.

Reference: ``docs/upstream/report.md``, "Download CSV" in "Element" ("Downloads the CSV
file for a single element by ID and time period."). Its documented parameters are those
of ``report/element/data.json``, which ``report_element_data_params`` encodes:
``elementId`` (mandatory), and, optional, ``endDate``, ``fiscalPeriod``, ``language``,
``sort`` and ``startDate``. The file is written by ``_download.download``, which raises a
refusal sent as HTTP 200 instead of writing it. An ``elementId`` no report has was answered
with HTTP 404, as the PDF's and the Excel file's were, which ``_client.classify`` raises as
``NotFoundError`` (``docs/upstream/OBSERVED.md``,
``tests/fixtures/report_element_download_csv/unknown_id.json``).
"""

import os
from datetime import date

from xippios.core import Downloaded

from xippios.cashctrl.api._download import download
from xippios.cashctrl.api.report_element_data import report_element_data_params

__all__ = ["report_element_download_csv"]


async def report_element_download_csv(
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
    """Call ``report/element/download.csv`` for organisation ``org`` and write it to ``dest``.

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
    """
    params = report_element_data_params(
        element_id,
        end_date=end_date,
        fiscal_period=fiscal_period,
        language=language,
        sort=sort,
        start_date=start_date,
    )
    return await download(org, params, dest, endpoint="report/element/download.csv")
