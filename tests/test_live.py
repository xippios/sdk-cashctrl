"""Live smoke tests: skipped unless XIPPIOS_LIVE_TESTS=1 (conventions §10).

Every task function gets a live smoke test here.
Every live test takes the ``demo_org`` fixture: live runs reach the demo organisation
only, whose books are synthetic (``scripts/seed_demo.py``).
Each read test makes one call, but the reads, which first look an id up in a list
(account 1020 by number, the first journal entry, person and sales order),
``list_order_book_entries``, which first lists the purchase orders for one that books,
``get_report_data``, which first reads the report tree for the balance sheet's
element id, then reads the balance sheet, three requests, since every report given a period
reads the fiscal periods and the tree before it, and refuses a payroll report of it after
two, the fiscal periods and the tree again
(https://github.com/xippios/sdk-cashctrl/issues/83), and ``get_fiscal_period``, which reads
the 2026 period by id and the current one without.
``fiscal_periods`` looks the fiscal periods up once for the module: the API user's
current period is 2025, and the orders are in 2026.

The write tools are tested live per resource, one test that calls each of its write
tools once with ``confirm=True`` (create, update, delete), so that every record a test
creates is deleted by the same test, as decision 5 of
https://github.com/xippios/sdk-cashctrl/pull/8 has it:

- every record carries the marker ``xippios-live`` (``MARK``) in its title, company or
  description, and ``nr`` where it has one, so that no sequence number advances;
- before it writes, a test sweeps the leftovers of an earlier run: it lists its
  resource with ``query=xippios-live`` (the journal and the orders in 2026, where the
  tests write) and deletes every record whose marked field holds the marker or whose
  ``nr`` is the marker;
- an update is previewed first (its ``before`` is the record as stored), confirmed,
  and the record read back: the changed field holds the new value and every other
  field the update derives is unchanged, the end-to-end proof that an update sends the
  whole record; an order's items, sent back unchanged when no ``items`` are given, come
  back as they were but for their ids, and ``items`` given replace them;
- it deletes what it created by id with the delete tool, and a ``finally`` deletes it
  through the endpoint wrapper should an assertion fail first. A confirmed journal
  delete reads the entry first and refuses one an order or a salary run booked;
- the person holds a bank account with a published example IBAN (``EXAMPLE_IBAN``), and
  the journal entry and the order's first item an allocation to the cost centre that
  ``seed_demo.py --discovery`` made (``cost_center``), so that each update shows it
  sends the stored list back (https://github.com/xippios/sdk-cashctrl/issues/77): the
  person is read once more through the endpoint wrapper, whose model alone carries the
  ``iban``, compared and never shown.

That refusal is checked live once, read-only: a delete without ``confirm`` of an entry a
seeded purchase order booked, found with GET calls, is refused before any preview.

``update_order_status`` and ``create_order_payment`` are tested on one marked purchase
order of a seeded vendor (https://github.com/xippios/sdk-cashctrl/pull/21): created, its
status set to another status of its category (the purchase categories listed live),
read back, its payment created, the order deleted. Upstream documents no payment
delete, so a payment of a deleted order is the accepted residue (no book entry, no
amount moved, the order gone): the test then checks that no journal entry of the order
is left and probes ``order/payment/download`` once with the payment's parameters, a
binary answer never recorded, asserting only that upstream answered and recording
which, ``file`` or ``refusal``, as the property ``payment_download`` (``--junitxml``).
Upstream serves no file for the payment of a deleted order, a refusal
(``docs/upstream/OBSERVED.md``); whether it keeps the payment itself cannot be seen, as the
API has no payment read or list.

``create_order_book_entry``, ``update_order_book_entry`` and ``delete_order_book_entry``
are tested on one marked purchase invoice of a seeded vendor
(https://github.com/xippios/sdk-cashctrl/issues/43 and
https://github.com/xippios/sdk-cashctrl/issues/44): created in its category's first
status, which books its items, an entry of 50.00 booked on it from the bank, the delete
tool's refusal of the entry the items booked, the entry's amount updated and read back,
the entry deleted with the delete tool, then the order. An order's delete takes its
manual entries (``docs/upstream/OBSERVED.md``), so the sweep of marked orders leaves
no entry behind, and the ``finally`` deletes the
order alone.

The file tasks tested live write into pytest's temporary directory and assert the file's
size, content type and first bytes only: one seeded sales order's document, its id from the list, as
PDF and as a ZIP in German, the journal of 2025 as CSV in English and in German with
``limit=5`` sent, though upstream's file holds every entry of 2025 with it
(https://github.com/xippios/sdk-cashctrl/issues/183), and the persons as CSV with
upstream's default columns, since ``download_persons`` sends no ``columns`` unless its
caller names them. Each of the four list files runs in its three formats besides
(https://github.com/xippios/sdk-cashctrl/issues/78), ``limit=2`` sent where the list takes
it, and the persons' vCards once, the file removed after its cards are counted: each test
records its media type and its rows, counted but never read, as properties of
``--junitxml``.
One more asks for the document of an order that does not exist and expects
``NotFoundError`` and no file: CashCtrl answers it with HTTP 404, which ``classify``
maps to ``NotFoundError`` on a ``read.pdf`` by ``ids``
(``docs/upstream/OBSERVED.md``).

The report files (https://github.com/xippios/sdk-cashctrl/issues/45), their ids from the
tree ``report_tree`` reads once: the balance sheet of 2025 and the system collection
(``Jahresbericht`` in the seed) each as PDF, as Excel and as CSV, the VAT settlement's XML,
a file or upstream's refusal of it, and the annual report of 2025 in English,
each download reading the tree first, the annual report then the fiscal periods, which its
``fiscal_period_id`` must be one of, three requests
(https://github.com/xippios/sdk-cashctrl/issues/82); the payroll collection is refused after
the tree's read alone, and an element no report has is ``NotFoundError``
(``docs/upstream/OBSERVED.md``).

Every task given a fiscal period reads the fiscal periods first and refuses an id they lack
(https://github.com/xippios/sdk-cashctrl/issues/185,
https://github.com/xippios/sdk-cashctrl/issues/204):
``test_a_list_refuses_an_unknown_fiscal_period`` and
``test_a_report_refuses_an_unknown_fiscal_period`` call each of the ten tasks that sent one
unchecked before, the four lists and their three files that take one, ``get_report_data``
and the report's and the collection's file, once with an id that no period has, one request
each, the reports' ids from ``report_tree``'s one read: ten requests. The read before every
other call given a period adds twenty-six: one each in ``test_list_orders``,
``test_get_order``, ``test_list_order_book_entries``, ``test_get_order_document``,
``test_download_order_document``, ``test_list_cost_centers``,
``test_download_the_vat_settlement_as_xml`` and the sweeps of
``test_order_status_payment_delete`` and ``test_order_book_entry_create_update_delete``, two
each in ``test_download_journal_entries``, ``test_get_report_data`` and
``test_order_create_update_delete``, its sweep and its search, three each in
``test_download_report`` and ``test_download_report_collection``, and five in
``test_download_a_list_file``, the journal's two files and the orders' three.

Core's testing plugin prints the run's requests as ``requests sent by the live run: <n>``,
the count in the log of ``live.yml`` that ``/release-prep`` cites. A leftover that a sweep
deletes costs one request more, two for a journal entry. The run of 2026-12-04 sent 106;
0.7.0's reads of the tree before each report and of the fiscal periods before the annual
report add three: two in ``test_get_report_data``, one in ``test_download_annual_report``.
``test_every_report_the_guard_passes_reads_as_report_data`` adds twenty: each of the 20
reports of 2025 the guard passes, read through the wrapper, the tree being ``report_tree``'s
one read (https://github.com/xippios/sdk-cashctrl/issues/79). ``list_journal_entries`` reads
the fiscal periods before the list when it is given a ``fiscal_period_id``, which adds five:
one in ``test_list_journal_entries``, two in ``test_journal_entry_create_update_delete``, its
sweep and its search, and one each in
``test_delete_journal_entry_refuses_an_entry_an_order_booked`` and
``test_order_status_payment_delete``, which list the booked purchase entries
(https://github.com/xippios/sdk-cashctrl/issues/148). The lists the write tests store add
two: ``cost_center``'s one read and the person test's read through the wrapper
(https://github.com/xippios/sdk-cashctrl/issues/77). The files in every format add
nineteen (https://github.com/xippios/sdk-cashctrl/issues/78): the ten list files of
``test_download_a_list_file``, the journal's CSV in a second language, the balance sheet's
and the system collection's CSV, two requests each with the tree read before, the VAT
settlement's XML, two likewise, the persons' vCards and the order's ZIP; twenty-two while
upstream answers the VAT settlement's XML with the server error it answered before
(``docs/upstream/OBSERVED.md``), which the client tries four times. The order test lists its
marked order once more after the create, created with ``due_days``, for the due date its row
holds, which adds one (https://github.com/xippios/sdk-cashctrl/issues/201), and
``test_get_account_refuses_an_unknown_id_asked_in_german``, a read with ``lang``, adds one
(https://github.com/xippios/sdk-cashctrl/issues/188). The lists of cost center categories,
roundings, sequence numbers and bank accounts, the last without a fiscal period, add four, one
request each, and those of units, articles, certificate templates and insurance types, the
articles one page of at most five, four more, one request each
(https://github.com/xippios/sdk-cashctrl/issues/81).
"""

import csv
import io
import json
import zipfile
from collections.abc import Callable, Sequence
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from xippios.core import InvalidRequestError, NotFoundError, UpstreamError
from xippios.core.testing import send_once

from xippios.cashctrl import api, tasks, tasks_write
from xippios.cashctrl._client import DEMO, TENANTS, client_for
from xippios.cashctrl.errors import RequestRejected
from xippios.cashctrl.models import (
    ExportFormat,
    Filter,
    JournalEntryDetail,
    JournalEntryDetailProjection,
    OrderBookEntry,
    OrderCategory,
    OrderDetailProjection,
    PaymentType,
    PersonDetail,
    PersonDetailProjection,
    ReportCollectionFormat,
    ReportData,
    ReportFormat,
    ReportTreeNode,
    WritePreview,
    WriteResult,
)

MARK = "xippios-live"
"""The marker every record a live test creates carries, and the query its sweep lists.

``scripts/record_fixture.py`` holds the same word as its own ``MARK``, since neither a test
file nor a script is a module that the other can import by name: a change of one is made in
the other.
"""
DAY = date(2026, 10, 24)
"""The date of every record a live test creates: in 2026, a fiscal period the seed holds."""
DUE_DAYS = 30
"""The days to payment of the order the live test creates, whose list row then holds its due
date (https://github.com/xippios/sdk-cashctrl/issues/201)."""
EXAMPLE_IBAN = "CH9300762011623852957"
"""The IBAN the person test stores: the example for Switzerland that SWIFT's IBAN Registry
publishes, no account's, and an input of the test, not an answer from CashCtrl."""

pytestmark = [pytest.mark.live, pytest.mark.anyio]


@pytest.fixture(scope="module")
def fiscal_periods() -> dict[str, int]:
    """The demo organisation's fiscal period ids by name (``2025``, ``2026``), read once."""
    names = TENANTS.names()
    assert names == (DEMO,), "live tests run against the demo organisation and nothing else"
    return {
        period.name: period.id
        for period in tasks.list_fiscal_periods(DEMO).data
        if period.name is not None
    }


def test_list_organisations(demo_org: str) -> None:
    """Names only, and no request: the live environment declares the demo organisation alone."""
    result = tasks.list_organisations()
    assert result.data == [demo_org] == ["demo"]
    assert result.meta.tenant is None


async def test_list_fiscal_periods(demo_org: str) -> None:
    result = await tasks.list_fiscal_periods_async(demo_org)
    assert result.data
    assert all(isinstance(period.start, date) for period in result.data)
    assert result.meta.request == {"org": demo_org}
    assert result.meta.tenant == demo_org


async def test_get_fiscal_period(demo_org: str, fiscal_periods: dict[str, int]) -> None:
    period = fiscal_periods["2026"]
    by_id = await tasks.get_fiscal_period_async(demo_org, period)
    assert (by_id.data.id, by_id.data.name, by_id.meta.request) == (
        period,
        "2026",
        {"org": demo_org, "id": period},
    )
    assert by_id.meta.notes == []
    current = await tasks.get_fiscal_period_async(demo_org)
    assert (current.data.id, current.meta.request) == (fiscal_periods["2025"], {"org": demo_org})
    assert current.meta.notes == [tasks.CURRENT_PERIOD_NOTE]


async def test_list_currencies(demo_org: str) -> None:
    result = await tasks.list_currencies_async(demo_org)
    assert result.data
    assert sum(currency.is_default for currency in result.data) == 1


async def test_list_tax_codes(demo_org: str) -> None:
    result = await tasks.list_tax_codes_async(demo_org)
    assert result.data
    assert all(tax.rates for tax in result.data)


async def test_list_accounts(demo_org: str) -> None:
    # Narrowed as the recorded fixture is: the default chart of 139 accounts is too much.
    result = await tasks.list_accounts_async(demo_org, only_active=True, query="Finanz")
    assert result.meta.request == {"org": demo_org, "onlyActive": "true", "query": "Finanz"}
    assert result.data
    assert all(isinstance(account.end_amount, Decimal | None) for account in result.data)


async def test_get_account(demo_org: str) -> None:
    # Account 1020, the bank account of the default chart, as account_read/by_id.json
    # recorded it; its id comes from the list, never from a constant.
    number = Filter(comparison="eq", field="number", value="1020")
    (listed,) = (await tasks.list_accounts_async(demo_org, filter=[number])).data
    result = await tasks.get_account_async(demo_org, listed.id)
    assert (result.data.id, result.data.number) == (listed.id, "1020")


async def test_get_account_refuses_an_unknown_id_asked_in_german(demo_org: str) -> None:
    # One read with lang, one request: upstream's fixed text for any account, no record's data.
    with pytest.raises(NotFoundError, match="Dieses Konto existiert nicht"):
        await tasks.get_account_async(demo_org, 999999999, lang="de")


async def test_list_journal_entries(demo_org: str, fiscal_periods: dict[str, int]) -> None:
    period = fiscal_periods["2025"]
    result = await tasks.list_journal_entries_async(demo_org, fiscal_period_id=period, limit=5)
    assert result.meta.request == {
        "org": demo_org,
        "fiscalPeriodId": period,
        "start": 0,
        "limit": 5,
    }
    assert 0 < len(result.data) <= 5
    assert result.meta.total is not None
    assert result.meta.total >= len(result.data)
    assert all(isinstance(entry.amount, Decimal) for entry in result.data)
    assert all(entry.date_added.year == 2025 for entry in result.data)


async def test_get_journal_entry(demo_org: str) -> None:
    # The newest entry of the current fiscal period; its id comes from the list.
    (listed,) = (await tasks.list_journal_entries_async(demo_org, limit=1)).data
    result = await tasks.get_journal_entry_async(demo_org, listed.id)
    assert (result.data.id, result.data.amount) == (listed.id, listed.amount)
    assert result.data.rows


async def test_list_persons(demo_org: str) -> None:
    result = await tasks.list_persons_async(demo_org, only_vendors=True)
    assert result.meta.request == {"org": demo_org, "onlyVendors": "true", "start": 0}
    assert result.data
    assert result.meta.total == len(result.data)
    assert all(person.is_vendor for person in result.data)


async def test_get_person(demo_org: str) -> None:
    (listed,) = (await tasks.list_persons_async(demo_org, limit=1)).data
    result = await tasks.get_person_async(demo_org, listed.id)
    assert (result.data.id, result.data.name) == (listed.id, listed.name)


async def test_list_orders(demo_org: str, fiscal_periods: dict[str, int]) -> None:
    period = fiscal_periods["2026"]
    result = await tasks.list_orders_async(demo_org, type="SALES", fiscal_period_id=period)
    assert result.data
    assert result.meta.total == len(result.data)
    assert all(order.type == "SALES" for order in result.data)
    assert all(isinstance(order.total, Decimal) for order in result.data)


async def test_get_order(demo_org: str, fiscal_periods: dict[str, int]) -> None:
    period = fiscal_periods["2026"]
    orders = await tasks.list_orders_async(demo_org, type="SALES", fiscal_period_id=period, limit=1)
    (listed,) = orders.data
    result = await tasks.get_order_async(demo_org, listed.id)
    assert (result.data.id, result.data.nr, result.data.total) == (
        listed.id,
        listed.nr,
        listed.total,
    )
    assert result.data.items


async def test_list_order_book_entries(demo_org: str, fiscal_periods: dict[str, int]) -> None:
    # A seeded purchase order in a status that books (docs/demo-org.md: both do, each
    # booked one entry); its id comes from the list, never from a constant.
    period = fiscal_periods["2026"]
    orders = await tasks.list_orders_async(
        demo_org, type="PURCHASE", fiscal_period_id=period, limit=20
    )
    booked = [order for order in orders.data if order.is_book]
    assert booked, "no purchase order of 2026 books; the seeded two do"
    result = await tasks.list_order_book_entries_async(demo_org, booked[0].id)
    assert result.meta.request == {"org": demo_org, "id": booked[0].id}
    assert result.meta.total == len(result.data) > 0
    assert all(entry.order_id == booked[0].id for entry in result.data)
    assert all(isinstance(entry.amount, Decimal) for entry in result.data)
    assert all(entry.rows for entry in result.data)


async def test_list_history(demo_org: str) -> None:
    result = await tasks.list_history_async(demo_org, limit=5)
    assert result.meta.request == {"org": demo_org, "start": 0, "limit": 5}
    assert 0 < len(result.data) <= 5
    assert result.meta.total is not None
    assert result.meta.total >= len(result.data)
    created = [entry.created for entry in result.data if entry.created is not None]
    assert created == sorted(created, reverse=True), "newest first, upstream's default"


async def test_get_order_document(demo_org: str, fiscal_periods: dict[str, int]) -> None:
    # The document of a seeded sales order of 2026; its id comes from the list.
    period = fiscal_periods["2026"]
    orders = await tasks.list_orders_async(demo_org, type="SALES", fiscal_period_id=period, limit=1)
    (listed,) = orders.data
    result = await tasks.get_order_document_async(demo_org, listed.id)
    assert result.meta.request == {"org": demo_org, "id": listed.id}
    assert result.meta.endpoint == "order/document/read.json"


def media_type(content_type: str | None) -> str:
    """``application/pdf`` of ``application/pdf;charset=UTF-8``; empty when none was sent."""
    return (content_type or "").split(";", 1)[0].strip().lower()


async def test_download_order_document(
    demo_org: str,
    fiscal_periods: dict[str, int],
    tmp_path: Path,
    record_property: Callable[[str, object], None],
) -> None:
    # A seeded sales order of 2026; its id comes from the list, never from a constant.
    period = fiscal_periods["2026"]
    orders = await tasks.list_orders_async(demo_org, type="SALES", fiscal_period_id=period, limit=1)
    (listed,) = orders.data
    dest = tmp_path / "order.pdf"
    result = await tasks.download_order_document_async(demo_org, [listed.id], dest=dest)
    assert result.data.path == dest
    assert result.data.bytes == dest.stat().st_size > 0
    assert media_type(result.data.content_type) == "application/pdf"
    assert_first_bytes(dest, "pdf")
    assert result.meta.request == {"org": demo_org, "ids": str(listed.id)}
    zipped = tmp_path / "order.zip"
    result = await tasks.download_order_document_async(
        demo_org, [listed.id], format="zip", dest=zipped, lang="de"
    )
    assert result.data.bytes == zipped.stat().st_size > 0
    assert media_type(result.data.content_type) == "application/zip"
    assert_first_bytes(zipped, "zip")
    assert zipfile.is_zipfile(zipped)
    assert result.meta.endpoint == "order/document/read.zip"
    assert result.meta.request == {"org": demo_org, "ids": str(listed.id), "lang": "de"}
    record_property(
        "order_document_zip",
        f"{media_type(result.data.content_type)}; zip {zipfile.is_zipfile(zipped)}; "
        f"{len(zipfile.ZipFile(zipped).namelist()) if zipfile.is_zipfile(zipped) else 0} files",
    )


async def test_download_journal_entries(
    demo_org: str,
    fiscal_periods: dict[str, int],
    tmp_path: Path,
    record_property: Callable[[str, object], None],
) -> None:
    # In English and in German: lang names the language of the file's labels.
    period = fiscal_periods["2025"]
    headers = {}
    for lang in ("en", "de"):
        dest = tmp_path / f"journal-{lang}.csv"
        result = await tasks.download_journal_entries_async(
            demo_org, "csv", dest=dest, fiscal_period_id=period, limit=5, lang=lang
        )
        assert result.data.bytes == dest.stat().st_size > 0
        assert media_type(result.data.content_type) == "text/csv"
        assert_first_bytes(dest, "csv")
        assert result.meta.endpoint == "journal/list.csv"
        assert result.meta.request["lang"] == lang
        headers[lang] = csv_rows(dest)[0]
        record_property(f"journal_csv_{lang}", f"{len(csv_rows(dest)) - 1} rows, limit 5 sent")
        record_property(f"journal_csv_{lang}_header", ";".join(headers[lang]))
    record_property("journal_csv_labels_differ", headers["en"] != headers["de"])
    assert headers["en"] != headers["de"], "the labels follow lang"


async def test_download_persons_with_the_default_columns(demo_org: str, tmp_path: Path) -> None:
    # No columns: the task sends none, and the file holds upstream's default columns.
    dest = tmp_path / "persons.csv"
    result = await tasks.download_persons_async(demo_org, "csv", dest=dest)
    assert result.data.bytes == dest.stat().st_size > 0
    assert media_type(result.data.content_type) == "text/csv"
    assert_first_bytes(dest, "csv")
    default = tasks.PERSON_DEFAULT_COLUMNS
    assert result.meta.request.get("columns") == (None if default is None else ",".join(default))


LIST_FILES: list[tuple[str, ExportFormat]] = [
    *(("journal", format) for format in ("xlsx", "pdf")),
    *(("persons", format) for format in ("xlsx", "pdf")),
    *(("accounts", format) for format in ("csv", "xlsx", "pdf")),
    *(("orders", format) for format in ("csv", "xlsx", "pdf")),
]
"""The four list files in their three formats, less the journal's and the persons' CSV,
tested above (https://github.com/xippios/sdk-cashctrl/issues/78)."""


LIST_MEDIA: dict[str, str] = {
    "csv": "text/csv",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pdf": "application/pdf",
}
"""A list file's media types, charset aside (``docs/upstream/OBSERVED.md``)."""


@pytest.mark.parametrize(("export", "format"), LIST_FILES, ids=[f"{e}-{f}" for e, f in LIST_FILES])
async def test_download_a_list_file(
    demo_org: str,
    fiscal_periods: dict[str, int],
    tmp_path: Path,
    record_property: Callable[[str, object], None],
    export: str,
    format: ExportFormat,
) -> None:
    """One file per list and format, ``limit`` 2 sent where the list takes it: its rows are
    counted, never read, and recorded as the property ``<list>_<format>`` with its media
    type (https://github.com/xippios/sdk-cashctrl/issues/183)."""
    dest = tmp_path / f"{export}.{format}"
    if export == "journal":
        result = await tasks.download_journal_entries_async(
            demo_org, format, dest=dest, fiscal_period_id=fiscal_periods["2025"], limit=2
        )
    elif export == "persons":
        result = await tasks.download_persons_async(demo_org, format, dest=dest, limit=2)
    elif export == "accounts":
        result = await tasks.download_accounts_async(demo_org, format, dest=dest)
    else:
        result = await tasks.download_orders_async(
            demo_org, format, dest=dest, fiscal_period_id=fiscal_periods["2026"], limit=2
        )
    assert result.data.bytes == dest.stat().st_size > 0
    rows = file_rows(dest, format)
    record_property(
        f"{export}_{format}",
        f"{media_type(result.data.content_type)}; "
        + ("rows not counted" if rows is None else f"{rows} rows"),
    )
    assert media_type(result.data.content_type) == LIST_MEDIA[format]
    assert_first_bytes(dest, format)


BOM = b"\xef\xbb\xbf"
FIRST_BYTES: dict[str, bytes] = {
    "pdf": b"%PDF-",
    "xlsx": b"PK\x03\x04",
    "zip": b"PK\x03\x04",
    "vcf": b"BEGIN:VCARD",
}
"""The bytes a file of each format starts with, a UTF-8 byte order mark aside: a PDF's
header, a ZIP's first local file header, an Excel file being a ZIP, and a vCard's first
line (https://github.com/xippios/sdk-cashctrl/issues/78)."""


def assert_first_bytes(path: Path, format: str, *, header: bool = True) -> None:
    """``path`` starts as a file of ``format`` does. A CSV file is neither a JSON nor an
    HTML answer and, with ``header``, starts with a header row of more than one field; a
    report's CSV, whose layout no run has seen, is checked without it."""
    head = path.read_bytes()[:64].removeprefix(BOM)
    if format == "csv":
        assert not head.lstrip().startswith((b"{", b"<")), "a CSV file, not a JSON or HTML answer"
        assert not header or len(csv_rows(path)[0]) > 1, "a header row of more than one field"
        return
    assert head.startswith(FIRST_BYTES[format]), f"the first bytes of a {format} file"


def csv_rows(path: Path) -> list[list[str]]:
    """The rows of a CSV file upstream wrote, semicolons between its fields."""
    return list(csv.reader(io.StringIO(path.read_text(encoding="utf-8-sig")), delimiter=";"))


def file_rows(path: Path, format: str) -> int | None:
    """The rows of a CSV file less its header, or of an Excel file's first sheet, all of
    them; ``None`` for a PDF."""
    if format == "csv":
        return len(csv_rows(path)) - 1
    if format == "xlsx":
        with zipfile.ZipFile(path) as book:
            sheets = sorted(name for name in book.namelist() if name.startswith("xl/worksheets/"))
            return book.read(sheets[0]).count(b"<row ") if sheets else 0
    return None


async def test_the_document_of_an_unknown_order_is_not_found(demo_org: str, tmp_path: Path) -> None:
    # Upstream answers HTTP 404, NotFoundError for a read.pdf by ids (docs/upstream/OBSERVED.md);
    # anything else fails here: a file written, another error, or no error.
    dest = tmp_path / "missing.pdf"
    with pytest.raises(NotFoundError) as info:
        await tasks.download_order_document_async(demo_org, [999999], dest=dest)
    assert str(info.value).endswith("(GET /api/v1/order/document/read.pdf)")
    assert list(tmp_path.iterdir()) == [], "no file, no temporary file"


XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
REPORT_MEDIA: dict[str, str] = {"pdf": "application/pdf", "xlsx": XLSX, "csv": "text/csv"}
"""A report's media types, charset aside (``docs/upstream/OBSERVED.md``)."""
COLLECTION_MEDIA: dict[str, str] = {**REPORT_MEDIA, "csv": "application/zip"}
"""A collection's media types, its CSV files in a ZIP (``docs/upstream/OBSERVED.md``)."""
REPORT_FORMATS: tuple[ReportFormat, ...] = ("pdf", "xlsx", "csv")
COLLECTION_FORMATS: tuple[ReportCollectionFormat, ...] = ("pdf", "xlsx", "csv")


@pytest.fixture(scope="module")
def report_tree() -> list[ReportTreeNode]:
    """Every node of the demo organisation's report tree, depth first, read once."""

    def walk(nodes: Sequence[ReportTreeNode]) -> list[ReportTreeNode]:
        return [each for node in nodes for each in (node, *walk(node.data))]

    assert TENANTS.names() == (DEMO,), "live tests run against the demo organisation alone"
    return walk(tasks.get_report_tree(DEMO).data)


@pytest.mark.parametrize("format", REPORT_FORMATS)
async def test_download_report(
    demo_org: str,
    fiscal_periods: dict[str, int],
    report_tree: list[ReportTreeNode],
    tmp_path: Path,
    record_property: Callable[[str, object], None],
    format: ReportFormat,
) -> None:
    (balance, *_) = [node for node in report_tree if node.type == "BALANCE"]
    assert balance.element_id is not None
    dest = tmp_path / f"balance.{format}"
    result = await tasks.download_report_async(
        demo_org, balance.element_id, format, dest=dest, fiscal_period=fiscal_periods["2025"]
    )
    assert result.data.bytes == dest.stat().st_size > 0
    record_property(f"report_{format}", media_type(result.data.content_type))
    assert media_type(result.data.content_type) == REPORT_MEDIA[format]
    assert_first_bytes(dest, format, header=False)
    assert result.meta.endpoint == f"report/element/download.{format}"


@pytest.mark.parametrize("format", COLLECTION_FORMATS)
async def test_download_report_collection(
    demo_org: str,
    fiscal_periods: dict[str, int],
    report_tree: list[ReportTreeNode],
    tmp_path: Path,
    record_property: Callable[[str, object], None],
    format: ReportCollectionFormat,
) -> None:
    # A collection's CSV is a ZIP of one CSV file per report (docs/upstream/report.md).
    (system,) = [node for node in report_tree if not node.leaf and node.is_system]
    assert system.collection_id is not None
    dest = tmp_path / f"collection.{format}"
    result = await tasks.download_report_collection_async(
        demo_org, system.collection_id, format, dest=dest, fiscal_period=fiscal_periods["2025"]
    )
    assert result.data.bytes == dest.stat().st_size > 0
    record_property(
        f"collection_{format}",
        f"{media_type(result.data.content_type)}; zip {zipfile.is_zipfile(dest)}",
    )
    assert media_type(result.data.content_type) == COLLECTION_MEDIA[format]
    assert_first_bytes(dest, "zip" if format == "csv" else format)
    if format == "csv":
        assert zipfile.is_zipfile(dest)
    assert result.meta.request["collectionId"] == system.collection_id


async def test_download_the_vat_settlement_as_xml(
    demo_org: str,
    fiscal_periods: dict[str, int],
    report_tree: list[ReportTreeNode],
    tmp_path: Path,
    record_property: Callable[[str, object], None],
) -> None:
    """The one report upstream names for XML, which it validates before it serves it.

    A file, upstream's refusal of it, ``RequestRejected``, or the server error the demo
    organisation's VAT settlement was answered with (``docs/upstream/OBSERVED.md``), an
    ``UpstreamError`` of HTTP 5xx after the client's four attempts, recorded as the property
    ``vat_settlement_xml``; no file is left by either error.
    """
    (vat, *_) = [node for node in report_tree if node.type == "VAT_SETTLEMENT"]
    assert vat.element_id is not None
    dest = tmp_path / "vat.xml"
    try:
        result = await tasks.download_report_async(
            demo_org, vat.element_id, "xml", dest=dest, fiscal_period=fiscal_periods["2025"]
        )
    except RequestRejected as refused:
        assert list(tmp_path.iterdir()) == [], "no file, no temporary file"
        record_property(
            "vat_settlement_xml", f"refusal: {len(refused.errors)} field errors; {refused}"
        )
        return
    except UpstreamError as failed:
        status = failed.status
    else:
        assert result.data.bytes == dest.stat().st_size > 0
        record_property("vat_settlement_xml", f"file: {media_type(result.data.content_type)}")
        return
    assert status is not None
    assert status >= 500, "a server error, as the demo organisation's VAT settlement answered"
    assert list(tmp_path.iterdir()) == [], "no file, no temporary file"
    record_property("vat_settlement_xml", f"server error: HTTP {status}")


async def test_download_persons_as_vcards(
    demo_org: str, tmp_path: Path, record_property: Callable[[str, object], None]
) -> None:
    """The persons' vCards, ``limit`` 2 sent: the cards are counted, never read, and the
    file is removed, since a card carries the IBAN of a person's bank account
    (``docs/upstream/OBSERVED.md``)."""
    dest = tmp_path / "persons.vcf"
    try:
        result = await tasks.download_persons_async(demo_org, "vcf", dest=dest, limit=2)
        assert result.data.bytes == dest.stat().st_size > 0
        cards = dest.read_bytes().count(b"BEGIN:VCARD")
        record_property(
            "persons_vcf", f"{media_type(result.data.content_type)}; {cards} cards, limit 2 sent"
        )
        assert cards > 0
        assert media_type(result.data.content_type) == "text/vcard"
        assert_first_bytes(dest, "vcf")
        assert result.meta.endpoint == "person/list.vcf"
    finally:
        dest.unlink(missing_ok=True)


async def test_download_annual_report(
    demo_org: str, fiscal_periods: dict[str, int], tmp_path: Path
) -> None:
    dest = tmp_path / "annual.pdf"
    period = fiscal_periods["2025"]
    result = await tasks.download_annual_report_async(
        demo_org, dest=dest, fiscal_period_id=period, lang="en"
    )
    assert result.data.bytes == dest.stat().st_size > 0
    assert media_type(result.data.content_type) == "application/pdf"
    assert_first_bytes(dest, "pdf")
    assert result.meta.request == {"org": demo_org, "fiscalPeriodId": period, "lang": "en"}
    assert result.meta.notes == [], "2025 is a period list_fiscal_periods lists"


async def test_the_payroll_collection_is_refused_before_its_download(
    demo_org: str, report_tree: list[ReportTreeNode], tmp_path: Path
) -> None:
    (payroll,) = [
        node
        for node in report_tree
        if not node.leaf and any(child.type == "SALARY_LIST" for child in node.data)
    ]
    with pytest.raises(InvalidRequestError, match=r"holds reports of the types .*SALARY_LIST"):
        await tasks.download_report_collection_async(
            demo_org, payroll.collection_id or 0, "pdf", dest=tmp_path / "payroll.pdf"
        )
    assert list(tmp_path.iterdir()) == []


async def test_an_unknown_report_is_not_found(demo_org: str, tmp_path: Path) -> None:
    # Not in the tree, so asked of upstream as given: HTTP 404 (docs/upstream/OBSERVED.md).
    with pytest.raises(NotFoundError) as info:
        await tasks.download_report_async(demo_org, 999999, "pdf", dest=tmp_path / "missing.pdf")
    assert str(info.value).endswith("(GET /api/v1/report/element/download.pdf)")
    assert list(tmp_path.iterdir()) == []


UNKNOWN_PERIOD = 999999999
"""An id that no fiscal period of the demo organisation has."""
PERIOD_LISTS: dict[str, dict[str, Any]] = {
    "list_accounts": {},
    "list_orders": {"limit": 5},
    "list_order_categories": {},
    "list_cost_centers": {},
    "download_journal_entries": {"format": "csv"},
    "download_accounts": {"format": "csv"},
    "download_orders": {"format": "csv", "limit": 2},
}
"""The lists and their files given an unknown ``fiscal_period_id``, with their other
arguments (https://github.com/xippios/sdk-cashctrl/issues/185)."""


def assert_unknown_period(refused: InvalidRequestError, parameter: str) -> None:
    """The refusal of an unknown period, after the fiscal periods' one read."""
    assert refused.message.startswith(f"{parameter} {UNKNOWN_PERIOD} names no fiscal period: ")
    assert refused.message.endswith(" Only the fiscal periods were read.")


@pytest.mark.parametrize("name", PERIOD_LISTS)
async def test_a_list_refuses_an_unknown_fiscal_period(
    demo_org: str, tmp_path: Path, name: str
) -> None:
    """One request each, the fiscal periods, and no file."""
    arguments = dict(PERIOD_LISTS[name])
    if name.startswith("download_"):
        arguments["dest"] = tmp_path / f"unknown.{arguments['format']}"
    task = getattr(tasks, f"{name}_async")
    with pytest.raises(InvalidRequestError) as info:
        await task(demo_org, fiscal_period_id=UNKNOWN_PERIOD, **arguments)
    assert_unknown_period(info.value, "fiscal_period_id")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "name", ["get_report_data", "download_report", "download_report_collection"]
)
async def test_a_report_refuses_an_unknown_fiscal_period(
    demo_org: str, report_tree: list[ReportTreeNode], tmp_path: Path, name: str
) -> None:
    """The balance sheet and the system collection, their ids from ``report_tree``'s one read:
    one request each, the fiscal periods, read before the tree
    (https://github.com/xippios/sdk-cashctrl/issues/204)."""
    (balance, *_) = [node for node in report_tree if node.type == "BALANCE"]
    (system,) = [node for node in report_tree if not node.leaf and node.is_system]
    assert balance.element_id is not None
    assert system.collection_id is not None
    first: tuple[Any, ...] = {
        "get_report_data": (balance.element_id,),
        "download_report": (balance.element_id, "pdf"),
        "download_report_collection": (system.collection_id, "pdf"),
    }[name]
    dest = {} if name == "get_report_data" else {"dest": tmp_path / "report.pdf"}
    task = getattr(tasks, f"{name}_async")
    with pytest.raises(InvalidRequestError) as info:
        await task(demo_org, *first, fiscal_period=UNKNOWN_PERIOD, **dest)
    assert_unknown_period(info.value, "fiscal_period")
    assert list(tmp_path.iterdir()) == []


@pytest.fixture(scope="module")
def write_ids(fiscal_periods: dict[str, int]) -> dict[str, int]:
    """The ids the write tests book with, looked up once: never constants.

    Accounts 1020, 3200 and 4200 by number, the tax codes ``UN1`` and ``VN1`` by code,
    the first customer and the first vendor that no live test created (a leftover of an
    interrupted run could be one), and the 2026 fiscal period.
    """
    names = TENANTS.names()
    assert names == (DEMO,), "live tests run against the demo organisation and nothing else"
    numbers = Filter(comparison="eq", field="number", value=["1020", "3200", "4200"])
    accounts = {a.number: a.id for a in tasks.list_accounts(DEMO, filter=[numbers]).data}
    taxes = {tax.code: tax.id for tax in tasks.list_tax_codes(DEMO).data}
    customers = tasks.list_persons(DEMO, only_customers=True, limit=20).data
    customer = next(person for person in customers if not marked(person.company, person.nr))
    vendors = tasks.list_persons(DEMO, only_vendors=True, limit=20).data
    vendor = next(person for person in vendors if not marked(person.company, person.nr))
    return {
        "bank": accounts["1020"],
        "revenue": accounts["3200"],
        "purchases": accounts["4200"],
        "un1": taxes["UN1"],
        "vn1": taxes["VN1"],
        "customer": customer.id,
        "vendor": vendor.id,
        "fp2026": fiscal_periods["2026"],
    }


@pytest.fixture(scope="module")
def sales_categories() -> list[OrderCategory]:
    """``list_order_categories`` called once, live: its smoke test and the order test use it."""
    names = TENANTS.names()
    assert names == (DEMO,), "live tests run against the demo organisation and nothing else"
    result = tasks.list_order_categories(DEMO)
    assert result.meta.tenant == DEMO
    assert result.meta.total == len(result.data)
    return result.data


@pytest.fixture(scope="module")
def cost_center() -> int:
    """The id of the cost centre ``seed_demo.py --discovery`` made, number ``100``, read once.

    The journal entry and the order item of the write tests are allocated to it.
    """
    names = TENANTS.names()
    assert names == (DEMO,), "live tests run against the demo organisation and nothing else"
    (centre,) = [centre for centre in tasks.list_cost_centers(DEMO).data if centre.number == "100"]
    return centre.id


def allocated(cost_center: int) -> list[dict[str, Any]]:
    """The one allocation the write tests store, all of the amount to ``cost_center``."""
    return [{"share": 1, "to_cost_center_id": cost_center}]


def test_list_order_categories(demo_org: str, sales_categories: list[OrderCategory]) -> None:
    assert sales_categories
    assert {category.type for category in sales_categories} == {"SALES"}
    assert all(category.status for category in sales_categories if not category.is_inactive)


async def test_list_custom_fields(demo_org: str) -> None:
    result = await tasks.list_custom_fields_async(demo_org, "PERSON")
    assert result.meta.request == {"org": demo_org, "type": "PERSON"}
    assert result.meta.tenant == demo_org
    assert result.meta.total == len(result.data) > 0, "seed_demo.py --discovery made one"
    assert all(field.type == "PERSON" and field.field_id for field in result.data)


async def test_list_person_categories(demo_org: str) -> None:
    result = await tasks.list_person_categories_async(demo_org)
    assert result.data
    assert result.meta.total == len(result.data)
    ids = {category.id for category in result.data}
    assert all(category.parent_id in ids for category in result.data if category.parent_id)


async def test_list_person_titles(demo_org: str) -> None:
    result = await tasks.list_person_titles_async(demo_org)
    assert result.data
    assert result.meta.total == len(result.data)
    assert {title.gender for title in result.data} <= {"MALE", "FEMALE", None}


async def test_list_account_categories(demo_org: str) -> None:
    result = await tasks.list_account_categories_async(demo_org)
    assert result.meta.total == len(result.data) > 0
    ids = {category.id for category in result.data}
    assert all(category.parent_id in ids for category in result.data if category.parent_id)
    assert any(category.parent_id is None for category in result.data)


async def test_list_cost_centers(demo_org: str, fiscal_periods: dict[str, int]) -> None:
    # The balances of 2026, not the current period, as account_costcenter_list/fp2026 has them.
    period = fiscal_periods["2026"]
    result = await tasks.list_cost_centers_async(
        demo_org, fiscal_period_id=period, only_active=True
    )
    assert result.meta.request == {"org": demo_org, "fiscalPeriodId": period, "onlyActive": "true"}
    assert all(isinstance(centre.end_amount, Decimal | None) for centre in result.data)
    assert result.meta.total == len(result.data) > 0, "seed_demo.py --discovery made one"
    assert all(isinstance(centre.number, str) and centre.name for centre in result.data)


async def test_list_locations(demo_org: str) -> None:
    result = await tasks.list_locations_async(demo_org)
    assert result.meta.total == len(result.data) > 0
    assert "MAIN" in {location.type for location in result.data}
    assert all(not hasattr(location, "iban") for location in result.data)


async def test_list_cost_center_categories(demo_org: str) -> None:
    # The demo organisation holds none, so nothing is asserted of a record (ADR-0001).
    result = await tasks.list_cost_center_categories_async(demo_org)
    assert result.meta.request == {"org": demo_org}
    assert result.meta.tenant == demo_org
    assert result.meta.total == len(result.data)


async def test_list_roundings(demo_org: str) -> None:
    result = await tasks.list_roundings_async(demo_org)
    assert result.meta.request == {"org": demo_org}
    assert result.meta.total == len(result.data) > 0, "a new organisation holds two"
    assert all(rounding.name and rounding.rounding > 0 for rounding in result.data)


async def test_list_sequence_numbers(demo_org: str) -> None:
    result = await tasks.list_sequence_numbers_async(demo_org)
    assert result.meta.request == {"org": demo_org}
    assert result.meta.total == len(result.data) > 0, "a new organisation holds seventeen"
    assert all(sequence.pattern and sequence.current_value for sequence in result.data)


async def test_list_bank_accounts(demo_org: str) -> None:
    # The demo organisation holds none, so nothing is asserted of a record (ADR-0001). No fiscal
    # period is given, so none is read before the list: one request.
    result = await tasks.list_bank_accounts_async(demo_org)
    assert result.meta.request == {"org": demo_org}
    assert result.meta.tenant == demo_org
    assert result.meta.total == len(result.data)


async def test_list_units(demo_org: str) -> None:
    result = await tasks.list_units_async(demo_org)
    assert result.meta.request == {"org": demo_org}
    assert result.meta.tenant == demo_org
    assert result.meta.total == len(result.data) > 0, "a new organisation holds five"
    assert all(unit.name for unit in result.data)


async def test_list_articles(demo_org: str) -> None:
    # The demo organisation holds none, so nothing is asserted of a record (ADR-0001). One page:
    # a limit sends one request, whatever the list holds.
    result = await tasks.list_articles_async(demo_org, limit=5)
    assert result.meta.request == {"org": demo_org, "start": 0, "limit": 5}
    assert result.meta.tenant == demo_org
    assert len(result.data) <= 5
    assert result.meta.total is not None
    assert result.meta.total >= len(result.data)


async def test_list_certificate_templates(demo_org: str) -> None:
    result = await tasks.list_certificate_templates_async(demo_org)
    assert result.meta.request == {"org": demo_org}
    assert result.meta.tenant == demo_org
    assert result.meta.total == len(result.data) > 0, "a new organisation holds five"
    assert all(template.element_count == len(template.elements) for template in result.data)
    ids = {template.id for template in result.data}
    assert all(template.parent_id in ids for template in result.data if template.parent_id)


async def test_list_insurance_types(demo_org: str) -> None:
    result = await tasks.list_insurance_types_async(demo_org)
    assert result.meta.request == {"org": demo_org}
    assert result.meta.tenant == demo_org
    assert result.meta.total == len(result.data) > 0, "a new organisation holds seven"
    assert any(insurance.codes for insurance in result.data), "two of the seven hold codes"


async def test_get_report_tree(demo_org: str) -> None:
    result = await tasks.get_report_tree_async(demo_org)
    assert result.data
    assert result.meta.total == len(result.data), "upstream counts the top-level nodes"
    elements = [node for top in result.data for node in [top, *top.data] if node.leaf]
    assert all(node.element_id is not None for node in elements)


async def test_get_report_data(demo_org: str, fiscal_periods: dict[str, int]) -> None:
    # The balance sheet of 2025, as report_element_data/balance_fp2025.json recorded it;
    # its element id comes from the tree, never from a constant.
    tree = await tasks.get_report_tree_async(demo_org)
    (balance, *_) = [
        node for top in tree.data for node in [top, *top.data] if node.type == "BALANCE"
    ]
    assert balance.element_id is not None
    period = fiscal_periods["2025"]
    result = await tasks.get_report_data_async(demo_org, balance.element_id, fiscal_period=period)
    assert result.meta.request == {
        "org": demo_org,
        "elementId": balance.element_id,
        "fiscalPeriod": period,
    }
    assert result.meta.total == result.data.total == len(result.data.data) > 0
    assert all(isinstance(row, dict) and "text" in row for row in result.data.data)
    # A payroll report of the same tree is refused after two requests, the fiscal periods and
    # the tree read again.
    (payroll, *_) = [
        node for top in tree.data for node in [top, *top.data] if node.type == "SALARY_LIST"
    ]
    assert payroll.element_id is not None
    with pytest.raises(InvalidRequestError, match="is of type SALARY_LIST"):
        await tasks.get_report_data_async(demo_org, payroll.element_id, fiscal_period=period)


async def test_every_report_the_guard_passes_reads_as_report_data(
    demo_org: str, fiscal_periods: dict[str, int], report_tree: list[ReportTreeNode]
) -> None:
    # Each report of 2025 the guard passes, through the wrapper, one request each, the tree
    # the module's one read (https://github.com/xippios/sdk-cashctrl/issues/79).
    passed = [
        node
        for node in report_tree
        if node.element_id is not None
        and node.type is not None
        and not tasks._is_refused_report_type(node.type)
    ]
    assert len(passed) == 20
    for node in passed:
        assert node.element_id is not None
        answer = await api.report_element_data(
            demo_org, node.element_id, fiscal_period=fiscal_periods["2025"]
        )
        report = answer.payload
        assert isinstance(report, ReportData), node.type
        assert report.total == len(report.data), node.type


def marked(text: str | None, nr: str | None = None) -> bool:
    """Whether a record carries the marker in its marked field or as its ``nr``.

    ``marked_order`` in ``scripts/record_fixture.py`` is the same rule for an order's JSON, a
    copy for the reason ``MARK`` gives: a change of one is made in the other.
    """
    return MARK in (text or "") or nr == MARK


def journal_values(entry: JournalEntryDetailProjection) -> dict[str, Any]:
    """The parameters ``update_journal_entry`` derives from ``entry``, as a task returned it.

    The tasks return projections (sdk-core ADR-0017), and ``_journal_values`` takes the read
    model, so it is rebuilt from the projection: only its persons lack ``ssn`` and
    ``iban``, which no journal parameter reads.
    """
    values, _ = tasks_write._journal_values(JournalEntryDetail.model_validate(entry.model_dump()))
    return values


def person_values(person: PersonDetailProjection) -> dict[str, Any]:
    """The parameters ``update_person`` derives from ``person``, as a task returned it.

    Rebuilt as the read model from the projection, which leaves out ``ssn`` and each bank
    account's ``iban`` (sdk-core ADR-0017): the test person holds no ``ssn``, which compares as
    empty on both sides, and its bank account, without the ``iban`` its table makes mandatory,
    compares as none, so the test reads the account through the endpoint wrapper as well.
    """
    values, _, _ = tasks_write._person_values(PersonDetail.model_validate(person.model_dump()))
    return values


def order_values(order: OrderDetailProjection) -> dict[str, Any]:
    """The parameters ``update_order`` derives from ``order``, its items included."""
    values, _ = tasks_write._order_values(order)
    return values


def book_entry_values(entry: OrderBookEntry) -> dict[str, Any]:
    """The parameters ``update_order_book_entry`` derives from ``entry``."""
    values, _ = tasks_write._book_entry_values(entry)
    return values


def item_values(order: OrderDetailProjection) -> list[dict[str, Any]]:
    """The order's items as stored, every field but the id upstream gives them anew.

    Their allocations are left to ``order_values``, which takes them under the keys the
    allocations table documents, since an item stored anew may number them anew too.
    """
    return [item.model_dump(exclude={"id", "allocations"}) for item in order.items]


def derived_except(values: dict[str, Any], changed: str) -> dict[str, Any]:
    """The fields an update derives from the record, but the one the test changed."""
    return {name: value for name, value in values.items() if name != changed}


def performed(result: Any) -> WriteResult:
    """The ``WriteResult`` of a confirmed write, for the organisation the test named."""
    assert result.meta.tenant == DEMO
    assert isinstance(result.data, WriteResult)
    assert result.data.performed is True
    return result.data


async def test_journal_entry_create_update_delete(
    demo_org: str, write_ids: dict[str, int], cost_center: int
) -> None:
    period = write_ids["fp2026"]
    leftovers = await tasks.list_journal_entries_async(
        demo_org, query=MARK, fiscal_period_id=period, limit=50
    )
    for entry in leftovers.data:
        if marked(entry.title):
            performed(
                await tasks_write.delete_journal_entry_async(demo_org, entry.id, confirm=True)
            )
    arguments: dict[str, Any] = {
        "date_added": DAY,
        "amount": Decimal("100.00"),
        "debit_id": write_ids["bank"],
        "credit_id": write_ids["revenue"],
        "tax_id": write_ids["un1"],
        "title": f"{MARK} test",
        "allocations": allocated(cost_center),
    }
    preview = await tasks_write.create_journal_entry_async(demo_org, **arguments)
    assert isinstance(preview.data, WritePreview)
    created: int | None = None
    try:
        result = await tasks_write.create_journal_entry_async(demo_org, **arguments, confirm=True)
        created = performed(result).insert_id
        assert isinstance(created, int)
        assert result.meta.request == {"org": demo_org, **preview.data.payload}
        found = await tasks.list_journal_entries_async(
            demo_org, query=MARK, fiscal_period_id=period, limit=50
        )
        assert created in {entry.id for entry in found.data}, "the sweep's query finds it"
        title = f"{MARK} test updated"
        planned = await tasks_write.update_journal_entry_async(demo_org, created, title=title)
        assert isinstance(planned.data, WritePreview)
        assert isinstance(planned.data.before, JournalEntryDetailProjection)
        before = journal_values(planned.data.before)
        updated = await tasks_write.update_journal_entry_async(
            demo_org, created, title=title, confirm=True
        )
        assert performed(updated).insert_id == created
        assert updated.meta.request["debitId"] == str(write_ids["bank"]), "the whole record"
        assert json.loads(updated.meta.request["allocations"]) == [
            {"share": 1, "toCostCenterId": cost_center}
        ], "the stored allocation sent back"
        read_back = await tasks.get_journal_entry_async(demo_org, created)
        after = journal_values(read_back.data)
        assert after["title"] == title
        assert after["allocations"], "the allocation stays"
        assert derived_except(after, "title") == derived_except(before, "title")
        deleted = await tasks_write.delete_journal_entry_async(demo_org, created, confirm=True)
        assert performed(deleted).message
        created = None
    finally:
        if created is not None:
            await api.journal_delete(demo_org, [created])


async def test_delete_journal_entry_refuses_an_entry_an_order_booked(
    demo_org: str, fiscal_periods: dict[str, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The preview of a delete of an entry an order booked is refused; GET calls only.

    The journal of 2026 is listed with ``only_purchase`` ("Flag to only include purchase
    order book entries", ``docs/upstream/journal.md`` line 47): the seeded purchase
    orders booked two (``journal_list/order_booked``, ``docs/upstream/OBSERVED.md``). The first
    entry that names its order (``order_id`` or ``order_book_entry_id``, marks the delete
    refuses) is deleted without ``confirm``: the task reads it and refuses it before any
    preview. Nothing is created or deleted, and the delete wrapper is replaced by one
    that fails the test.
    """

    async def no_delete(org: str, ids: Sequence[int]) -> Any:
        raise AssertionError("a delete without confirm never deletes")

    monkeypatch.setattr(api, "journal_delete", no_delete)
    listed = await tasks.list_journal_entries_async(
        demo_org, fiscal_period_id=fiscal_periods["2026"], only_purchase=True, limit=20
    )
    booked = [
        entry
        for entry in listed.data
        if entry.order_id is not None or entry.order_book_entry_id is not None
    ]
    assert booked, "no entry a purchase order booked in 2026; journal_list/order_booked has two"
    entry = booked[0]
    with pytest.raises(
        InvalidRequestError,
        match=rf"journal entry {entry.id} was booked by an order or a salary run "
        r"\((orderId|orderBookEntryId)[^)]* set\); upstream documents that such entries "
        "cannot be deleted here",
    ):
        await tasks_write.delete_journal_entry_async(demo_org, entry.id)


async def test_person_create_update_delete(demo_org: str) -> None:
    leftovers = await tasks.list_persons_async(demo_org, query=MARK, limit=50)
    for person in leftovers.data:
        if marked(person.company, person.nr):
            performed(await tasks_write.delete_person_async(demo_org, person.id, confirm=True))
    created: int | None = None
    try:
        result = await tasks_write.create_person_async(
            demo_org,
            company=f"{MARK} Test GmbH",
            addresses=[{"type": "MAIN", "city": "Zürich", "country": "CHE"}],  # type: ignore[list-item]
            contacts=[{"type": "EMAIL_WORK", "address": "user@example.com"}],  # type: ignore[list-item]
            bank_accounts=[{"iban": EXAMPLE_IBAN, "type": "DEFAULT"}],  # type: ignore[list-item]
            is_customer=True,
            nr=MARK,
            confirm=True,
        )
        created = performed(result).insert_id
        assert isinstance(created, int)
        planned = await tasks_write.update_person_async(demo_org, created, department=MARK)
        assert isinstance(planned.data, WritePreview)
        assert isinstance(planned.data.before, PersonDetailProjection)
        before = person_values(planned.data.before)
        updated = await tasks_write.update_person_async(
            demo_org, created, department=MARK, confirm=True
        )
        assert performed(updated).insert_id == created
        assert updated.meta.request["company"] == f"{MARK} Test GmbH", "the whole record"
        (sent,) = json.loads(updated.meta.request["bankAccounts"])
        assert sent == {"iban": "REDACTED", "type": "DEFAULT"}, "the stored account sent back"
        read_back = await tasks.get_person_async(demo_org, created)
        after = person_values(read_back.data)
        assert after["department"] == MARK
        assert derived_except(after, "department") == derived_except(before, "department")
        assert [account.type for account in read_back.data.bank_accounts] == ["DEFAULT"]
        stored = (await api.person_read(demo_org, created)).payload.bank_accounts
        assert [str(account.iban).replace(" ", "").upper() for account in stored] == [
            EXAMPLE_IBAN
        ], "the iban as created, compared and never shown"
        deleted = await tasks_write.delete_person_async(demo_org, created, confirm=True)
        assert performed(deleted).message
        created = None
    finally:
        if created is not None:
            await api.person_delete(demo_org, [created])


async def test_order_create_update_delete(
    demo_org: str,
    write_ids: dict[str, int],
    sales_categories: list[OrderCategory],
    cost_center: int,
) -> None:
    (invoice,) = [
        category
        for category in sales_categories
        if "<en>Invoice</en>" in (category.name_singular or "") and not category.is_inactive
    ]
    leftovers = await tasks.list_orders_async(
        demo_org, query=MARK, fiscal_period_id=write_ids["fp2026"], limit=50
    )
    for order in leftovers.data:
        if marked(order.description, order.nr):
            performed(await tasks_write.delete_order_async(demo_org, order.id, confirm=True))
    revenue, un1 = write_ids["revenue"], write_ids["un1"]
    created: int | None = None
    try:
        result = await tasks_write.create_order_async(
            demo_org,
            associate_id=write_ids["customer"],
            category_id=invoice.id,
            date=DAY,
            nr=MARK,
            description=f"{MARK} test",
            status_id=invoice.status[0].id,
            due_days=DUE_DAYS,
            items=[
                {  # type: ignore[list-item]
                    "account_id": revenue,
                    "name": f"{MARK} item",
                    "unit_price": Decimal("100.00"),
                    "tax_id": un1,
                    "allocations": allocated(cost_center),
                },
                {  # type: ignore[list-item]
                    "account_id": revenue,
                    "name": f"{MARK} second item",
                    "description": MARK,
                    "unit_price": Decimal("45.50"),
                    "quantity": Decimal(3),
                    "tax_id": un1,
                },
            ],
            confirm=True,
        )
        created = performed(result).insert_id
        assert isinstance(created, int)
        listed = await tasks.list_orders_async(
            demo_org, query=MARK, fiscal_period_id=write_ids["fp2026"], limit=50
        )
        (due,) = [order for order in listed.data if order.id == created]
        assert due.due_days == DUE_DAYS
        assert isinstance(due.date_due, datetime), "the list reads its due date as a datetime"
        description = f"{MARK} test updated"
        planned = await tasks_write.update_order_async(demo_org, created, description=description)
        assert isinstance(planned.data, WritePreview)
        before = planned.data.before
        assert isinstance(before, OrderDetailProjection)
        assert [item.name for item in before.items] == [f"{MARK} item", f"{MARK} second item"]
        updated = await tasks_write.update_order_async(
            demo_org, created, description=description, confirm=True
        )
        assert performed(updated).insert_id == created
        assert json.loads(updated.meta.request["items"]) == json.loads(
            planned.data.payload["items"]
        ), "the stored items sent back"
        assert json.loads(updated.meta.request["items"])[0]["allocations"] == [
            {"share": 1, "toCostCenterId": cost_center}
        ], "the first item's allocation sent back"
        read_back = (await tasks.get_order_async(demo_org, created)).data
        assert read_back.description == description
        assert item_values(read_back) == item_values(before), "every item as it was, but its id"
        assert derived_except(order_values(read_back), "description") == derived_except(
            order_values(before), "description"
        )
        assert (read_back.sub_total, read_back.tax, read_back.total) == (
            before.sub_total,
            before.tax,
            before.total,
        )
        replacement = {
            "account_id": revenue,
            "name": f"{MARK} replaced",
            "unit_price": Decimal("250.00"),
            "quantity": Decimal(2),
            "tax_id": un1,
        }
        replaced = await tasks_write.update_order_async(
            demo_org,
            created,
            items=[replacement],  # type: ignore[list-item]
            confirm=True,
        )
        assert performed(replaced).insert_id == created
        after = (await tasks.get_order_async(demo_org, created)).data
        assert [
            (item.name, item.quantity, item.unit_price, item.account_id, item.tax_id)
            for item in after.items
        ] == [(f"{MARK} replaced", Decimal(2), Decimal(250), revenue, un1)]
        assert after.total == Decimal(500), "two units at 250.00, read as gross"
        assert derived_except(order_values(after), "items") == derived_except(
            order_values(read_back), "items"
        ), "the header carried back with the new items"
        deleted = await tasks_write.delete_order_async(demo_org, created, confirm=True)
        assert performed(deleted).message
        created = None
    finally:
        if created is not None:
            await api.order_delete(demo_org, [created])


PAYMENT_TYPE: PaymentType = "CASH_PDF"
"""The payment the live test creates: ``CASH_PDF``, a PDF, which demo accepts.

``PAIN``, upstream's default, refuses a date in the past and an order whose sender or
recipient holds no bank account or whose sender has no BIC, which the synthetic books do
not hold. ``CASH_PDF`` for the same order and date is accepted (``OBSERVED.md`` under
``docs/upstream/``, ``order_payment_create/pain`` and ``order_payment_create/cash_pdf``).
"""


async def test_order_status_payment_delete(
    demo_org: str,
    write_ids: dict[str, int],
    record_property: Callable[[str, object], None],
) -> None:
    """A marked purchase order: created, its status set, its payment created, deleted.

    The purchase invoice category and its statuses come from ``list_order_categories``
    (``PURCHASE``), live; the order is created in the category's first status, which
    books (upstream's default, as the seeded purchase orders show), and set to the next
    status that names no follow-up action (``action_id`` empty), an open one first. Its
    payment pays every open amount (``PAYMENT_TYPE``, ``CASH_PDF``). The payment's
    residue is accepted (https://github.com/xippios/sdk-cashctrl/pull/21): upstream
    documents no payment delete, so once the order is deleted the test checks that no
    journal entry of the order is left and probes ``order/payment/download`` once with the
    payment's parameters through the demo client, a binary answer never recorded: whether
    the payment survived its order's deletion is recorded as the property
    ``payment_download``, ``file`` or ``refusal``.

    What upstream answers each step, the status set, the ``CASH_PDF`` payment created, the
    order deleted with its payment and none of its journal entries left, and the probe's
    ``refusal``, is noted in ``docs/upstream/OBSERVED.md``, each note with the probe that
    showed it.
    """
    purchase_categories = await tasks.list_order_categories_async(demo_org, type="PURCHASE")
    (invoice,) = [
        category
        for category in purchase_categories.data
        if "<en>Invoice</en>" in (category.name_singular or "") and not category.is_inactive
    ]
    first, *others = invoice.status
    actionless = [status for status in others if not status.action_id]
    assert actionless, "the purchase invoice category has no second status without an action"
    target = min(actionless, key=lambda status: (status.is_closed, status.pos or 0))
    leftovers = await tasks.list_orders_async(
        demo_org, query=MARK, fiscal_period_id=write_ids["fp2026"], limit=50
    )
    for order in leftovers.data:
        if marked(order.description, order.nr):
            performed(await tasks_write.delete_order_async(demo_org, order.id, confirm=True))
    created: int | None = None
    try:
        result = await tasks_write.create_order_async(
            demo_org,
            associate_id=write_ids["vendor"],
            category_id=invoice.id,
            date=DAY,
            nr=MARK,
            description=f"{MARK} payment test",
            status_id=first.id,
            items=[
                {  # type: ignore[list-item]
                    "account_id": write_ids["purchases"],
                    "name": f"{MARK} item",
                    "unit_price": Decimal("100.00"),
                    "tax_id": write_ids["vn1"],
                }
            ],
            confirm=True,
        )
        created = performed(result).insert_id
        assert isinstance(created, int)
        planned = await tasks_write.update_order_status_async(demo_org, [created], target.id)
        assert isinstance(planned.data, WritePreview)
        status = await tasks_write.update_order_status_async(
            demo_org, [created], target.id, confirm=True
        )
        performed(status)
        assert status.meta.request == {"org": demo_org, **planned.data.payload}
        read_back = (await tasks.get_order_async(demo_org, created)).data
        assert read_back.status_id == target.id
        paying = await tasks_write.create_order_payment_async(
            demo_org, DAY, [created], type=PAYMENT_TYPE
        )
        assert isinstance(paying.data, WritePreview)
        payment = await tasks_write.create_order_payment_async(
            demo_org, DAY, [created], type=PAYMENT_TYPE, confirm=True
        )
        performed(payment)
        assert payment.meta.request == {"org": demo_org, **paying.data.payload}
        deleted = await tasks_write.delete_order_async(demo_org, created, confirm=True)
        assert performed(deleted).message
        gone, created = created, None
    finally:
        if created is not None:
            await api.order_delete(demo_org, [created])
    booked = await tasks.list_journal_entries_async(
        demo_org, fiscal_period_id=write_ids["fp2026"], only_purchase=True, limit=50
    )
    assert not [entry.id for entry in booked.data if entry.order_id == gone], (
        "a journal entry of the deleted order is left"
    )
    response = await send_once.async_fn(
        client_for(demo_org), "/order/payment/download", params=paying.data.payload
    )
    assert response.status_code < 500, "upstream answered"
    kind = media_type(response.headers.get("content-type"))
    outcome = "file" if response.status_code == 200 and kind != "application/json" else "refusal"
    record_property("payment_download", f"{outcome} (HTTP {response.status_code}, {kind})")


async def test_order_book_entry_create_update_delete(
    demo_org: str, write_ids: dict[str, int]
) -> None:
    """A marked purchase invoice: an entry booked on it, updated, read back, deleted.

    The purchase invoice category and its first status, which books the items, come
    from ``list_order_categories`` (``PURCHASE``), live. The entry books 50.00 from the
    bank (1020) on the order; the delete tool refuses the entry the items booked
    (``GENERATED``) after its read; the update changes the amount, and the entry read
    back holds it, every other field the update derives unchanged. The entry is deleted
    with the delete tool, then the order (https://github.com/xippios/sdk-cashctrl/issues/44);
    should an assertion fail first, the ``finally`` deletes the order through the
    wrapper, which takes its entries with it.
    """
    purchase_categories = await tasks.list_order_categories_async(demo_org, type="PURCHASE")
    (invoice,) = [
        category
        for category in purchase_categories.data
        if "<en>Invoice</en>" in (category.name_singular or "") and not category.is_inactive
    ]
    first = invoice.status[0]
    assert first.is_book, "the purchase invoice's first status books its items"
    leftovers = await tasks.list_orders_async(
        demo_org, query=MARK, fiscal_period_id=write_ids["fp2026"], limit=50
    )
    for order in leftovers.data:
        if marked(order.description, order.nr):
            performed(await tasks_write.delete_order_async(demo_org, order.id, confirm=True))
    created: int | None = None
    try:
        result = await tasks_write.create_order_async(
            demo_org,
            associate_id=write_ids["vendor"],
            category_id=invoice.id,
            date=DAY,
            nr=MARK,
            description=f"{MARK} book entry test",
            status_id=first.id,
            items=[
                {  # type: ignore[list-item]
                    "account_id": write_ids["purchases"],
                    "name": f"{MARK} item",
                    "unit_price": Decimal("100.00"),
                    "tax_id": write_ids["vn1"],
                }
            ],
            confirm=True,
        )
        created = performed(result).insert_id
        assert isinstance(created, int)
        booking = await tasks_write.create_order_book_entry_async(
            demo_org,
            write_ids["bank"],
            [created],
            amount=Decimal("50.00"),
            date=DAY,
            description=f"{MARK} payment",
            confirm=True,
        )
        entry = performed(booking).insert_id
        assert isinstance(entry, int)
        entries = (await tasks.list_order_book_entries_async(demo_org, created)).data
        types = {listed.id: listed.type for listed in entries}
        assert types[entry] == "MANUAL"
        (generated,) = [listed for listed, kind in types.items() if kind == "GENERATED"]
        with pytest.raises(InvalidRequestError, match="booked from its order's items"):
            await tasks_write.delete_order_book_entry_async(demo_org, generated, confirm=True)
        planned = await tasks_write.update_order_book_entry_async(
            demo_org, entry, amount=Decimal("60.00")
        )
        assert isinstance(planned.data, WritePreview)
        assert isinstance(planned.data.before, OrderBookEntry)
        stored = book_entry_values(planned.data.before)
        assert stored["amount"] == Decimal("50")
        updated = await tasks_write.update_order_book_entry_async(
            demo_org, entry, amount=Decimal("60.00"), confirm=True
        )
        performed(updated)
        assert updated.meta.request == {"org": demo_org, **planned.data.payload}
        read_back = book_entry_values((await api.order_bookentry_read(demo_org, entry)).payload)
        assert read_back["amount"] == Decimal("60")
        assert derived_except(read_back, "amount") == derived_except(stored, "amount")
        deleted = await tasks_write.delete_order_book_entry_async(demo_org, entry, confirm=True)
        assert performed(deleted).message
        performed(await tasks_write.delete_order_async(demo_org, created, confirm=True))
        created = None
    finally:
        if created is not None:
            await api.order_delete(demo_org, [created])
