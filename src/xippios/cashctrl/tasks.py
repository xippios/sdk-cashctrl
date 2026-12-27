"""Task functions, the public API: the adapters serve ``__all__`` (conventions §2).

``/add-endpoint`` adds them.

``org: str`` is the first, required parameter of every task: the name of a declared
organisation (``demo``, ``acme``), handed to the endpoint wrappers, which reach CashCtrl
through ``client_for(org)``. No task spans organisations. ``tests/test_tasks.py`` checks
every name in ``__all__``. The one exception is ``list_organisations``, the package's
tenant list (core's ``list_task``, sdk-core ADR-0042, decision 1): no argument, the declared
organisations' names only, so an agent can form valid calls.

``meta.endpoint`` is the upstream path after ``/api/v1/`` (``account/list.json``),
``meta.tenant`` the organisation the data came from, by name (sdk-core ADR-0036, decision 5), and
``meta.request`` holds ``org`` plus the query parameters sent, under upstream's names.
CashCtrl publishes no release time or identifier, so ``published_at`` and ``vintage``
stay empty. Every list task sets ``meta.total`` to upstream's ``total``, its count of the
records matching the request (sdk-core ADR-0034); it is never computed from ``len(data)``.

The persons a task returns are projections without the personal identifiers ``ssn`` and
``iban`` (sdk-core ADR-0017, ``_person`` and its neighbours), the locations, the
organisation's bank accounts and an order's document projections without their bank account
numbers (``_location``, ``_org_bank_account``, ``_order_document``), an order's detail
without its ``hash`` (``_order_detail``), and the rows of a report, kept as upstream sends
them, lose every key named ``ssn`` or ending in ``iban`` in any letter case and at any
depth (``_report``); the endpoint wrappers' read models keep them. ``get_report_data``
refuses payroll and people reports by their type, read from ``report/tree.json`` before each
report (``_report_type``), as the report files read it (``_tree_now``).

The journal, person, order, history and article lists page by offset (``start``, ``limit``),
resolved once in ``_offset_pages`` (conventions §4). With ``limit`` the task sends one
request, ``start`` (default 0) and ``limit``, and returns that page; ``meta.total`` tells
the caller how many there are in all. Without ``limit`` it collects every page from
``start`` on through core's one walk, ``fetch_pages``, ``PAGE_SIZE`` (100, upstream's
documented default for ``limit``, sent explicitly) at a time, and stops after a short
page or, without a further request, once the next offset reaches the ``total``
upstream reported; ``meta.total`` is the ``total`` of the last page fetched. The walk's
bound is ``WALK_PAGES``, 24 pages, for Python and MCP alike: where upstream counts more
records from ``start`` than 24 pages hold, the task is refused after its first request
and returns nothing (``InvalidRequestError``). ``meta.request`` holds the parameters as
the first request sent them; when every page is collected it leaves out ``limit``, the
page size, so the same arguments collect the same records again.

``meta.retrieved_at`` is the client's time of the answer (``get_answer``), the oldest
where a walk assembles several, and a file's time when it was complete.

The file tasks, ``download_order_document``, the list files
``download_journal_entries``, ``download_accounts``, ``download_persons`` and
``download_orders`` (upstream's exports of the lists, each beside the ``list_`` task
whose filters it takes) and the report files ``download_report``,
``download_report_collection`` and ``download_annual_report``, are named in
``BULK_TASKS``: Python only, no tool and no route (sdk-core ADR-0040, decision 4). Each
streams one file to ``dest``, the path its caller gives by keyword, the package's own
argument, and returns core's ``Downloaded``; ``meta.endpoint`` is the file's operation
(``journal/list.csv``) and ``meta.retrieved_at`` the time the file was complete. A
refusal sent as HTTP 200 is raised, never written (``api/_download.py``). A file may
hold what a projection leaves out, at its caller's request or as upstream renders it:
the person file holds the columns its caller names, ``ssn`` or ``iban`` among them
deliberately, or else upstream's default columns, which name neither, and an invoice's
QR-bill may carry the organisation's IBAN or QR-IBAN (sdk-core ADR-0017). A report file is
refused by ``get_report_data``'s type rule on the tree read right before its download
(``_tree_now``), but no key is dropped from a file. A task without ``fiscal_period_id``
says so in ``meta.notes`` (``NO_PERIOD_NOTE``, ``NO_PERIOD_ASSUMED_NOTE``), and so does
``get_fiscal_period`` without ``id``, whose period is the current one
(``CURRENT_PERIOD_NOTE``); a list file
says nothing of ``limit``, since upstream's files held more records than the ``limit``
sent (``docs/upstream/OBSERVED.md``).

A task given a fiscal period, ``fiscal_period_id`` or a report's ``fiscal_period``, looks
it up in the fiscal periods before its own request and refuses one they lack
(``_check_fiscal_period``).

Every read task that sends a request takes ``lang``, the parameter of every request
(``docs/upstream/language.md``), checked before anything is sent (``_check_lang``). It goes
with the task's own request, a walk's every page, and ``meta.request`` records it. The fiscal
periods and the report tree that a task reads first are read without it, as the file tasks
read them. The docstrings of ``get_account`` and ``get_report_data`` say what it changes in
their answers, as two recordings in German show (``docs/upstream/OBSERVED.md``); every other
read's docstring says that it is sent and promises no effect.
"""

import os
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from datetime import date, datetime
from typing import Any, TypeGuard, get_args

from pydantic import JsonValue, ValidationError
from pydantic_core import ErrorDetails
from xippios.core import (
    Answer,
    Downloaded,
    InvalidRequestError,
    Result,
    ResultCap,
    ResultMeta,
    check_dest,
    fetch_pages,
    list_task,
    sync,
)

from xippios.cashctrl import api
from xippios.cashctrl._client import SOURCE, TENANTS, refused
from xippios.cashctrl.models import (
    Account,
    AccountCategory,
    AccountDetail,
    Article,
    CertificateTemplate,
    Comparison,
    CostCenter,
    CostCenterCategory,
    Currency,
    CustomField,
    CustomFieldType,
    Direction,
    ExportFormat,
    Filter,
    FiscalPeriod,
    HistoryEntry,
    InsuranceType,
    JournalEntry,
    JournalEntryDetail,
    JournalEntryDetailProjection,
    Lang,
    ListResponse,
    Location,
    LocationProjection,
    Order,
    OrderBookEntry,
    OrderCategory,
    OrderDetail,
    OrderDetailProjection,
    OrderDocument,
    OrderDocumentFormat,
    OrderDocumentProjection,
    OrderType,
    OrgBankAccount,
    OrgBankAccountProjection,
    Person,
    PersonCategory,
    PersonDetail,
    PersonDetailProjection,
    PersonExportFormat,
    PersonProjection,
    PersonTitle,
    ReportCollectionFormat,
    ReportData,
    ReportFormat,
    ReportTreeNode,
    Rounding,
    SequenceNumber,
    TaxCode,
    Unit,
    is_identifier_key,
)

__all__ = [
    "download_accounts",
    "download_annual_report",
    "download_journal_entries",
    "download_order_document",
    "download_orders",
    "download_persons",
    "download_report",
    "download_report_collection",
    "get_account",
    "get_fiscal_period",
    "get_journal_entry",
    "get_order",
    "get_order_document",
    "get_person",
    "get_report_data",
    "get_report_tree",
    "list_account_categories",
    "list_accounts",
    "list_articles",
    "list_bank_accounts",
    "list_certificate_templates",
    "list_cost_center_categories",
    "list_cost_centers",
    "list_currencies",
    "list_custom_fields",
    "list_fiscal_periods",
    "list_history",
    "list_insurance_types",
    "list_journal_entries",
    "list_locations",
    "list_order_book_entries",
    "list_order_categories",
    "list_orders",
    "list_organisations",
    "list_person_categories",
    "list_person_titles",
    "list_persons",
    "list_roundings",
    "list_sequence_numbers",
    "list_tax_codes",
    "list_units",
]

# A task named here is Python-only: no tool, no route; the adapters skip it (sdk-core ADR-0040,
# decision 4).
BULK_TASKS: frozenset[str] = frozenset(
    {
        "download_accounts",
        "download_annual_report",
        "download_journal_entries",
        "download_order_document",
        "download_orders",
        "download_persons",
        "download_report",
        "download_report_collection",
    }
)
"""The file tasks: each streams a file to ``dest``, the path its caller gives by keyword, and
returns ``Result[Downloaded]``, so no tool or route serves it (sdk-core ADR-0040, decision 4)."""

MCP_CAPS: Mapping[str, ResultCap] = {
    "get_report_data": ResultCap(
        max_bytes=131_072,
        note=(
            "narrow the period (fiscal_period, or start_date and end_date) or read a "
            "smaller report of get_report_tree to see the rest"
        ),
    ),
    "list_accounts": ResultCap(
        max_rows=400,
        max_bytes=393_216,
        note="narrow the chart with query, filter, category_id or only_active to see the rest",
    ),
    "list_articles": ResultCap(
        note=(
            "narrow the list with query, filter, category_id, only_active or only_restock, "
            "or page it with limit"
        )
    ),
    "list_bank_accounts": ResultCap(
        note="narrow the list with query, filter, only_active or only_notes to see the rest"
    ),
    "list_cost_centers": ResultCap(
        note="narrow the list with query, filter, category_id or only_active to see the rest"
    ),
    "list_custom_fields": ResultCap(
        max_rows=500,
        max_bytes=131_072,
        note="the list is every custom field of the type and cannot be narrowed further",
    ),
    "list_history": ResultCap(
        note=(
            "narrow the history with order_id, person_id, statement_id, query or filter, "
            "or page it with limit"
        )
    ),
}
"""Per-tool MCP result caps (sdk-core ADR-0038, decision 5), which core's
``ToolSet.from_tasks`` reads from this module when ``mcp.build()`` builds the tool set.

Every other tool keeps the family default, 200 rows or 64 KB. ``list_custom_fields`` has
no filter or paging beyond its ``type`` and a write needs a type's custom fields whole
(``customField<id>``), so its bound is raised to 500 rows or 128 KB. ``list_accounts`` is
the one place that gives an account's id, which every write names, and an agent that read
part of the chart took it for the whole, so its bound is raised to a chart of 300 accounts
(https://github.com/xippios/sdk-cashctrl/issues/202): a recorded account is 900 to 1,100
bytes as the tool sends it, the largest, its name in four languages, 1,092, so 384 KB holds
300 of the largest with a fifth to spare, and 400 rows leave the bytes to decide for accounts
of that size; a larger chart is cut, and the note names the list's filters. A report is read
whole: ``get_report_data``'s result is a model whose one list is its top-level rows, so
the cap cuts those rows of one over its bound, keeps ``total`` and ``properties`` whole
and adds the note. The demo organisation's balance sheet of 2025, 25 rows with
its totals, is about 17 KB, some 650 bytes a row, so 64 KB holds a report of about 100
rows and 128 KB one of about 200; the note names the period parameters (a raised bound
for a tool that is no reference list). ``list_bank_accounts`` and ``list_cost_centers``
keep the default bound and name their filters, and so do ``list_history`` and
``list_articles``, whose whole answer may hold far more than the bound: a cut is resumed at
``start`` (sdk-core ADR-0038, decision 3), or the list narrowed, the history to one record's.
"""

MCP_INSTRUCTIONS = (
    "CashCtrl via xippios. "
    "Tools are read-only. cashctrl_list_organisations lists the configured organisations; "
    "every other tool takes org, the name of one of them, and an unknown name is answered "
    "with the declared ones. "
    "Call the list tools (cashctrl_list_*) first to find valid ids, then query."
)
"""The read server's instructions, which core's ``ToolSet.from_tasks`` reads (conventions §8)."""
MCP_BOUND_INSTRUCTIONS = (
    "CashCtrl via xippios. "
    "Tools are read-only. "
    "Call the list tools (cashctrl_list_*) first to find valid ids, then query."
)
"""The text of a read server ``--org`` binds, whose tools take no ``org``: core's sentence
that names the organisation ends it."""

DIRECTIONS: tuple[str, ...] = get_args(Direction)
"""The values of ``dir`` on every list that documents it: ``ASC``, ``DESC``."""
COMPARISONS: tuple[str, ...] = get_args(Comparison)
"""The values of ``comparison`` in a ``filter`` item: ``eq``, ``like``, ``gt``, ``lt``."""
ORDER_TYPES: tuple[str, ...] = get_args(OrderType)
"""The values of ``type`` on ``order/list.json`` and ``order/category/list.json``."""
CUSTOM_FIELD_TYPES: tuple[str, ...] = get_args(CustomFieldType)
"""The values of ``type`` on ``customfield/list.json``, the modules: ``JOURNAL``, ``PERSON``, ..."""
EXPORT_FORMATS: tuple[str, ...] = get_args(ExportFormat)
"""The values of ``format`` on the list exports, their extensions: ``csv``, ``xlsx``, ``pdf``."""
PERSON_EXPORT_FORMATS: tuple[str, ...] = get_args(PersonExportFormat)
"""The values of ``format`` on the person export: ``EXPORT_FORMATS`` and ``vcf``."""
REPORT_FORMATS: tuple[str, ...] = get_args(ReportFormat)
"""The values of ``format`` on a report's file: ``pdf``, ``xlsx``, ``csv``, ``xml``."""
REPORT_COLLECTION_FORMATS: tuple[str, ...] = get_args(ReportCollectionFormat)
"""The values of ``format`` on a collection's file: ``pdf``, ``xlsx``, ``csv``."""
ORDER_DOCUMENT_FORMATS: tuple[str, ...] = get_args(OrderDocumentFormat)
"""The values of ``format`` on the order documents' file: ``pdf``, ``zip``."""
LANGS: tuple[str, ...] = get_args(Lang)
"""The values of ``lang``, the language upstream answers in: ``de``, ``fr``, ``it``, ``en``."""
PERSON_COLUMNS: tuple[str, ...] = tuple(
    field.validation_alias if isinstance(field.validation_alias, str) else name
    for name, field in PersonProjection.model_fields.items()
)
"""``PersonProjection``'s fields, for a caller who wants them as the person file's columns.

What ``list_persons`` returns, under upstream's names (``firstName``), in its order,
without the personal identifiers ``ssn`` and ``iban`` (sdk-core ADR-0017):
``download_persons(org, "csv", dest=path, columns=list(PERSON_COLUMNS))``.
"""
# THE ONE PLACE IN THE CODE where the person file's default is decided
# (https://github.com/xippios/sdk-cashctrl/issues/135, part 2): one request,
# ``person/list.csv`` with ``limit=1`` and no ``columns``, read upstream's default header:
# it names neither ``ssn`` nor a field ending in ``iban`` (``docs/upstream/OBSERVED.md``),
# so the default is upstream's own: ``None``, no ``columns`` sent. Had it named one, the
# package's list, ``PERSON_COLUMNS``, would have stayed.
PERSON_DEFAULT_COLUMNS: tuple[str, ...] | None = None
"""The ``columns`` ``download_persons`` sends when its caller names none; ``None`` sends none."""
PAGE_SIZE = 100
"""Records per request when a list task collects every page.

Upstream's documented default for ``limit`` on the journal, person, order, history and
article lists ("Defaults to 100."), sent explicitly so the page size never depends on that
default.
"""
WALK_PAGES = 24
"""The most pages, so the most requests, that one call of a walking list task sends.

One bound for Python and MCP alike (https://github.com/xippios/sdk-cashctrl/issues/135,
part 4): 2,400 records for at most 24 requests, 96 with the client's four attempts each.
"""


NO_PERIOD_NOTE = (
    "No fiscal_period_id was sent, so upstream answered for the API user's current fiscal "
    "period, which get_fiscal_period (over MCP, the tool cashctrl_get_fiscal_period) names "
    "when called without an id."
)
"""The note of a task that takes ``fiscal_period_id`` and was called without it.

Upstream then answers for the API user's current period, server-side state that
``fiscalperiod/switch.json`` changes and ``meta.request`` does not show; the note names it
without a second request (https://github.com/xippios/sdk-cashctrl/issues/82). It reaches the
tools' answers, so it names the MCP tool of the task it points to, as a refusal does
(https://github.com/xippios/sdk-cashctrl/issues/189).
"""
NO_PERIOD_ASSUMED_NOTE = (
    "Upstream documents no default fiscal period for this list, so the answer is assumed to "
    "be for the API user's current one, which get_fiscal_period (over MCP, the tool "
    "cashctrl_get_fiscal_period) names when called without an id."
)
"""``NO_PERIOD_NOTE`` for ``list_cost_centers`` and ``list_bank_accounts``, whose default period
upstream documents nowhere.

One sentence for its one fact, the assumed period; that no period was sent stands in
``meta.request`` (https://github.com/xippios/sdk-cashctrl/issues/191).
``docs/upstream/OBSERVED.md`` holds the current period for the journal, order and account
lists, and ``docs/upstream/order.md`` for the order categories.
"""


CURRENT_PERIOD_NOTE = (
    "No id was sent, so this is the API user's current fiscal period, the one the tasks "
    "answer for when given no fiscal_period_id, though the read sends its is_current as false."
)
"""The note of ``get_fiscal_period`` called without ``id``.

Upstream then reads the API user's current period and sends its ``is_current`` as false
(``docs/upstream/OBSERVED.md``), which stays as sent: the task knows the period is the current
one, and the note says so beside it without a second request
(https://github.com/xippios/sdk-cashctrl/issues/203).
"""


def _period_notes(fiscal_period_id: int | None, note: str = NO_PERIOD_NOTE) -> list[str]:
    """``note`` when no ``fiscal_period_id`` was given, else no note."""
    return [note] if fiscal_period_id is None else []


def _meta(
    org: str,
    endpoint: str,
    params: Mapping[str, Any],
    *,
    retrieved_at: datetime | None,
    total: int | None = None,
    notes: Sequence[str] = (),
) -> ResultMeta:
    """``meta`` of a task's result: ``org`` as the tenant and first in ``request``.

    ``retrieved_at`` is the client's time of the answer (``Answer.retrieved_at``), the
    oldest of a walk's, or a file's when it was complete (conventions §4). ``None`` is now:
    for a write's answer, which core's ``post_json`` gives without a time, and for the
    preview of a write that read nothing. ``notes`` are the sentences the task says about
    its answer, such as ``NO_PERIOD_NOTE``.
    """
    when = {} if retrieved_at is None else {"retrieved_at": retrieved_at}
    return ResultMeta(
        source=SOURCE,
        endpoint=endpoint,
        request={"org": org, **params},
        total=total,
        tenant=org,
        notes=list(notes),
        **when,
    )


def _person(person: Person) -> PersonProjection:
    """A ``person/list.json`` entry without ``ssn`` and ``iban`` (sdk-core ADR-0017)."""
    return PersonProjection.project(person)


def _person_detail(person: PersonDetail) -> PersonDetailProjection:
    """A ``person/read.json`` record without ``ssn`` and its bank accounts' ``iban``.

    The personal identifiers stay out of what a task returns (sdk-core ADR-0017).

    The projection drops each ``iban`` itself (its bank accounts' type has no field for
    it), so nothing is overridden.
    """
    return PersonDetailProjection.project(person)


def _journal_entry_detail(entry: JournalEntryDetail) -> JournalEntryDetailProjection:
    """A ``journal/read.json`` record whose ``associates`` are projected (sdk-core ADR-0017)."""
    associates = [_person_detail(person) for person in entry.associates]
    return JournalEntryDetailProjection.project(entry, associates=associates)


async def _offset_pages[T](
    fetch_page: Callable[[int, int], Awaitable[Answer[ListResponse[T]]]],
    *,
    start: int,
    limit: int | None,
) -> tuple[list[T], int | None, datetime]:
    """One page, or every page from ``start`` on, with upstream's ``total`` (sdk-core ADR-0034).

    Args:
        fetch_page: Fetches the page at an offset with a page size, e.g. a wrapper call
            with ``start`` and ``limit``.
        start: The offset of the first record, ``0`` for the first.
        limit: ``None`` collects every page through core's ``fetch_pages``, ``PAGE_SIZE``
            records a request and at most ``WALK_PAGES`` requests; a number fetches that
            one page.

    Pages are cut by offset at request time: if the list changes while every page is
    collected, a record added or removed before the next offset shifts it by one, and a
    record is repeated or skipped. Upstream offers no cursor.

    Returns:
        The records, the ``total`` upstream reported on the last page fetched, and the
        oldest page's ``retrieved_at``.

    Raises:
        InvalidRequestError: Without ``limit``, upstream counts more records from
            ``start`` than ``WALK_PAGES`` pages hold; raised after the first request.
    """
    if limit is not None:
        answer = await fetch_page(start, limit)
        return answer.payload.data, answer.payload.total, answer.retrieved_at
    times: list[datetime] = []

    async def fetch(offset: int) -> tuple[list[T], int]:
        answer = await fetch_page(offset, PAGE_SIZE)
        times.append(answer.retrieved_at)
        return answer.payload.data, answer.payload.total

    records, total = await fetch_pages(
        fetch,
        page_size=PAGE_SIZE,
        most=WALK_PAGES,
        paging="start with limit",
        start=start,
        source=SOURCE,
    )
    return records, total, min(times)


def _wrong_comparison(where: str, value: object) -> str:
    return f"{where}.comparison must be one of eq, like, gt, lt, not {value!r}"


def _problem(where: str, detail: ErrorDetails) -> str:
    """One validation error of a ``filter`` item, in the words of the other refusals."""
    if detail["loc"] == ("comparison",):
        return _wrong_comparison(where, detail["input"])
    field = ".".join(str(part) for part in detail["loc"])
    return f"{where}.{field}: {detail['msg']}"


def _filter_item(where: str, item: object) -> Filter:
    """One ``filter`` item as a ``Filter``; refused, by its first error, when it is none."""
    if isinstance(item, Mapping):
        try:
            item = Filter.model_validate(dict(item))
        except ValidationError as error:
            raise refused(_problem(where, error.errors()[0])) from None
    if not isinstance(item, Filter):
        raise refused(f"{where} must be a Filter or a mapping, not {type(item).__name__}")
    if item.comparison not in COMPARISONS:  # a Filter built without validation
        raise refused(_wrong_comparison(where, item.comparison))
    return item


def _whole(value: object) -> TypeGuard[int]:
    """An ``int`` that is not a ``bool``: a count or an offset."""
    return isinstance(value, int) and not isinstance(value, bool)


def _check_lang(lang: object) -> None:
    """Refuse a ``lang`` outside ``LANGS`` before anything is sent; ``None`` is not sent.

    The type says the same, so the MCP adapter refuses it before the task runs; this check
    is for Python callers.
    """
    if lang is not None and lang not in LANGS:
        raise refused(f"lang must be one of {', '.join(LANGS)}, not {lang!r}")


def _check_period_id(value: object, name: str = "fiscal_period_id") -> None:
    """Refuse a fiscal period's id that is no whole number, before anything is sent.

    ``name`` is the argument as the task takes it. A text such as ``"2"`` would otherwise
    be looked up in the fiscal periods and refused as an id no period has
    (``_check_fiscal_period``), which names the wrong problem. The type says the same, so
    the MCP and HTTP adapters refuse it before the task runs; this check is for Python
    callers.
    """
    if value is not None and not _whole(value):
        raise refused(f"{name} must be a whole number, not {value!r}")


def _check_columns(columns: object) -> None:
    """Refuse ``columns`` unless it is the list of names, comma-free, that a list file takes."""
    if isinstance(columns, str | bytes) or not isinstance(columns, Sequence):
        raise refused(
            'columns takes a list of column names such as ["nr", "name"], '
            f"not {type(columns).__name__}"
        )
    if not columns:
        raise refused("columns names at least one column; leave it out for the default columns")
    for index, name in enumerate(columns):
        if not isinstance(name, str) or not name.strip() or "," in name:
            raise refused(f"columns[{index}] must be a column name without a comma, not {name!r}")


def _check_list_arguments(
    *,
    dir: object = None,
    filter: object = None,
    texts: dict[str, object] | None = None,
    choices: dict[str, tuple[object, tuple[str, ...]]] | None = None,
    start: object = 0,
    limit: object = None,
    columns: object = None,
) -> list[Filter] | None:
    """Refuse what upstream would silently ignore, before anything is sent (sdk-core ADR-0007).

    Only what the documentation fixes is checked: ``dir`` is ``ASC`` or ``DESC``, every
    ``filter`` item is a ``Filter``, or a mapping that validates as one, whose
    ``comparison`` is ``eq``, ``like``, ``gt`` or ``lt``, the text parameters
    (``query``, ``sort``) are strings, and a documented value set (``choices``, such as
    the orders' ``type`` or a list file's ``format``) holds the value given. Paging is
    the task's own: ``start`` is a whole number of at least 0, ``limit`` one of at least
    1. A list file's ``columns`` is a list of at least one name, none holding the comma
    that separates them. The names in ``sort``, ``Filter.field`` and ``columns`` are the
    fields of the list's own ``list.json``, which the documentation does not list, so they
    are not checked: upstream answers a filter or a sort by a name it does not know as if
    it were not given, and leaves the name out of a file (``docs/upstream/OBSERVED.md``).
    The parameter types say
    the same, so the MCP and HTTP adapters refuse a wrong value before the task runs;
    this check is for Python callers, whose arguments nothing else validates. The checks
    run in that order, and the first problem found is refused.

    Returns:
        ``filter`` as ``Filter`` objects, or ``None`` when it was not given.

    Raises:
        InvalidRequestError: Naming the first problem found; nothing was sent.
    """
    if dir is not None and dir not in DIRECTIONS:
        raise refused(f"dir must be ASC or DESC, not {dir!r}")
    filters: list[Filter] | None = None
    if filter is not None:
        if isinstance(filter, str | bytes) or not isinstance(filter, Sequence):
            raise refused(
                "filter takes a list of filters such as "
                '[{"comparison": "eq", "field": "number", "value": "1020"}], '
                f"not {type(filter).__name__}"
            )
        filters = [_filter_item(f"filter[{index}]", item) for index, item in enumerate(filter)]
    for name, value in (texts or {}).items():
        if value is not None and not isinstance(value, str):
            raise refused(f"{name} must be a string, not {type(value).__name__}")
    for name, (value, allowed) in (choices or {}).items():
        if value is not None and value not in allowed:
            raise refused(f"{name} must be {' or '.join(allowed)}, not {value!r}")
    if not _whole(start) or start < 0:
        raise refused(f"start must be a whole number of at least 0, not {start!r}")
    if limit is not None and (not _whole(limit) or limit < 1):
        raise refused(f"limit must be a whole number of at least 1, not {limit!r}")
    if columns is not None:
        _check_columns(columns)
    return filters


async def _unfiltered_list[T](
    org: str,
    endpoint: str,
    fetch: Callable[..., Awaitable[Answer[ListResponse[T]]]],
    lang: Lang | None,
) -> Result[list[T]]:
    """The result of a task that takes ``org`` and ``lang`` alone: every record, in one request.

    ``fetch`` is the wrapper of ``endpoint``, called with both. A task that leaves a field
    out of its records projects what comes back, as ``list_locations`` does.
    """
    _check_lang(lang)
    answer = await fetch(org, lang=lang)
    response = answer.payload
    meta = _meta(
        org, endpoint, {"lang": lang}, total=response.total, retrieved_at=answer.retrieved_at
    )
    return Result(data=response.data, meta=meta)


async def list_fiscal_periods_async(
    org: str, *, lang: Lang | None = None
) -> Result[list[FiscalPeriod]]:
    """List an organisation's fiscal periods, with their dates and which one is current.

    Every fiscal period comes back in upstream's order, with ``start`` and ``end`` as
    dates, whether it is closed, the months still open or closed
    (``open_month_ids``, ``closed_month_ids``, as ``YYYY-MM``), and ``is_current`` for the
    period upstream uses by default, e.g. for account balances. Use an ``id`` from here as
    ``fiscal_period_id`` in ``list_accounts``.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        lang: The language asked of upstream, ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``;
            not sent when left out.
    """
    return await _unfiltered_list(org, "fiscalperiod/list.json", api.fiscalperiod_list, lang)


async def get_fiscal_period_async(
    org: str, id: int | None = None, *, lang: Lang | None = None
) -> Result[FiscalPeriod]:
    """Read one fiscal period of an organisation by its id, or the current one.

    The period comes back with its ``name``, ``start`` and ``end`` with the time upstream
    sends (``2026-12-31T23:59:59``, no zone), whether it is
    closed and the months still open or closed (``open_month_ids``, ``closed_month_ids``,
    as ``YYYY-MM``). Without ``id`` upstream reads the API user's current fiscal period,
    the one the lists and balances answer for when given no ``fiscal_period_id``: its
    ``id`` names it, and ``meta.notes`` says that it is the current one. The read itself
    sends ``is_current`` false and no ``last_entry_date``, the current period's too;
    ``list_fiscal_periods`` has both. An id no fiscal period has raises
    ``NotFoundError``.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        id: The fiscal period's ``id`` as ``list_fiscal_periods`` gives it, e.g. ``2``;
            left out, the current fiscal period.
        lang: The language asked of upstream, ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``;
            not sent when left out.
    """
    _check_lang(lang)
    answer = await api.fiscalperiod_read(org, id, lang=lang)
    period = answer.payload
    notes = [CURRENT_PERIOD_NOTE] if id is None else []
    return Result(
        data=period,
        meta=_meta(
            org,
            "fiscalperiod/read.json",
            {"id": id, "lang": lang},
            retrieved_at=answer.retrieved_at,
            notes=notes,
        ),
    )


async def list_currencies_async(org: str, *, lang: Lang | None = None) -> Result[list[Currency]]:
    """List an organisation's currencies with their exchange rates into the default currency.

    Every currency comes back with its three-letter ``code`` (``CHF``, ``EUR``), its
    ``rate`` into the organisation's default currency (``1`` for the default currency
    itself, marked ``is_default``) and its ``description``, which may hold localised text
    as ``<values><de>...</de></values>``. Use an ``id`` from here where a call asks for a
    ``currency_id``.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        lang: The language asked of upstream, ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``;
            not sent when left out.
    """
    return await _unfiltered_list(org, "currency/list.json", api.currency_list, lang)


async def list_tax_codes_async(org: str, *, lang: Lang | None = None) -> Result[list[TaxCode]]:
    """List an organisation's tax codes with their rates and the accounts they book to.

    Every tax code comes back with its short ``code`` (``UN1``), its ``rates`` (each a
    ``percentage`` such as ``8.1``, valid from ``date_valid``; the rate without a date is
    the fallback), ``current_percentage``, and its ``components``: the ``account_id`` the
    tax is collected on, ``calc_type`` (``NET`` or ``GROSS``) and ``apply_rule``.
    ``is_inactive`` marks codes no longer suggested. Use an ``id`` from here where a call
    asks for a ``tax_id``.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        lang: The language asked of upstream, ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``;
            not sent when left out.
    """
    return await _unfiltered_list(org, "tax/list.json", api.tax_list, lang)


async def list_accounts_async(
    org: str,
    *,
    query: str | None = None,
    filter: list[Filter] | None = None,
    category_id: int | None = None,
    fiscal_period_id: int | None = None,
    only_active: bool = False,
    only_cost_centers: bool = False,
    only_notes: bool = False,
    sort: str | None = None,
    dir: Direction | None = None,
    lang: Lang | None = None,
) -> Result[list[Account]]:
    """List an organisation's accounts, its chart of accounts, with their balances.

    Every matching account comes back with its ``number`` (``"1020"``), ``name``,
    ``category_id``, ``currency_code``, ``is_inactive`` and its balances for one fiscal
    period: ``opening_amount`` and ``end_amount`` in the account's currency,
    ``default_currency_opening_amount`` and ``default_currency_end_amount`` in the default
    currency. Without parameters every account is listed; narrow a large chart of
    accounts with ``query``, ``filter`` or ``only_active``. Over MCP a chart of up to 400
    accounts or 384 KB comes back whole, 300 accounts with names in four languages, and a
    larger one is cut with a note that names these filters.
    Upstream ignores values it does not understand, so ``dir`` and the filters'
    ``comparison`` are checked first and a wrong one is refused. A ``fiscal_period_id``
    reads the fiscal periods first: two requests, eight with the client's retries.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        query: Full-text search, e.g. ``"Finanz"``.
        filter: Filters that must all match, each with ``comparison`` (``eq``, ``like``,
            ``gt`` or ``lt``; ``like`` when left out), ``field`` (a field of
            ``account/list.json`` as upstream spells it, e.g. ``number``; upstream ignores
            one it does not know) and ``value`` (a text, or a list of texts of which any
            may match), e.g. ``[{"comparison": "eq", "field": "number", "value": "1020"}]``.
            From Python, these mappings or ``Filter`` objects, e.g.
            ``[Filter(comparison="eq", field="number", value="1020")]``.
        category_id: Only the accounts of one account category, e.g. ``1``.
        fiscal_period_id: The fiscal period whose balances are returned, an ``id`` from
            ``list_fiscal_periods``, e.g. ``2``; the current fiscal period when left out, as
            ``meta.notes`` then says. The fiscal periods are read first, and an id they lack
            is refused with ``InvalidRequestError``.
        only_active: ``true`` to leave out inactive accounts.
        only_cost_centers: ``true`` to list only accounts with cost centers.
        only_notes: ``true`` to list only accounts with notes.
        sort: The field to sort by, as the list's ``list.json`` spells it, e.g.
            ``number`` (upstream's default) or ``name``; upstream ignores one it does not know.
        dir: ``ASC`` (upstream's default) or ``DESC``.
        lang: The language asked of upstream, ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``;
            not sent when left out. Sent with the list alone: the fiscal periods are read
            without it.
    """
    filters = _check_list_arguments(dir=dir, filter=filter, texts={"query": query, "sort": sort})
    _check_lang(lang)
    _check_period_id(fiscal_period_id)
    await _check_fiscal_period(org, fiscal_period_id)
    arguments: dict[str, Any] = {
        "category_id": category_id,
        "dir": dir,
        "filter": filters,
        "fiscal_period_id": fiscal_period_id,
        "lang": lang,
        "only_active": only_active or None,
        "only_cost_centers": only_cost_centers or None,
        "only_notes": only_notes or None,
        "query": query,
        "sort": sort,
    }
    sent = api.account_list_params(**arguments)
    answer = await api.account_list(org, **arguments)
    response = answer.payload
    meta = _meta(
        org,
        "account/list.json",
        sent,
        total=response.total,
        retrieved_at=answer.retrieved_at,
        notes=_period_notes(fiscal_period_id),
    )
    return Result(data=response.data, meta=meta)


async def get_account_async(
    org: str, id: int, *, lang: Lang | None = None
) -> Result[AccountDetail]:
    """Read one account of an organisation by its id.

    The account comes back as upstream's read returns it: ``number``, ``name``,
    ``category_id``, ``currency_id`` and ``currency_code``, ``tax_id``, ``is_inactive``,
    ``notes``, the custom fields in ``custom``, ``attachments`` and ``allocations``. It
    carries no balances; ``list_accounts`` has them. An id no account has raises
    ``NotFoundError``.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        id: The account's ``id`` as ``list_accounts`` gives it, e.g. ``100``; not the
            account number.
        lang: The language asked of upstream, ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``;
            not sent when left out. An unknown id is refused in German with ``de`` and in
            English without ``lang``; the other languages, and an account read with
            ``lang``, were not tried.
    """
    _check_lang(lang)
    answer = await api.account_read(org, id, lang=lang)
    account = answer.payload
    return Result(
        data=account,
        meta=_meta(
            org, "account/read.json", {"id": id, "lang": lang}, retrieved_at=answer.retrieved_at
        ),
    )


async def list_journal_entries_async(
    org: str,
    *,
    fiscal_period_id: int | None = None,
    account_id: int | None = None,
    associate_id: int | None = None,
    query: str | None = None,
    filter: list[Filter] | None = None,
    only_collective: bool = False,
    only_cost_centers: bool = False,
    only_imported: bool = False,
    only_manual: bool = False,
    only_notes: bool = False,
    only_purchase: bool = False,
    only_salary: bool = False,
    only_sales: bool = False,
    only_untaxed: bool = False,
    sort: str | None = None,
    dir: Direction | None = None,
    start: int = 0,
    limit: int | None = None,
    lang: Lang | None = None,
) -> Result[list[JournalEntry]]:
    """List an organisation's journal entries, newest first: every page, or one.

    Every entry comes back with its date ``date_added``, ``title``, ``reference``, ``amount``,
    the accounts it books (``debit_id``, ``credit_id`` and their names), the partner
    (``associate_id``, ``associate_name``), the tax code and its ``type`` (``MANUAL``,
    ``COLLECTIVE``, or ``ORDER`` with ``order_id`` for one an order booked). A collective entry
    has ``items_count`` lines, which ``get_journal_entry`` returns.

    With ``limit``, one page of at most ``limit`` entries from ``start``, one request; without
    it, every matching entry from ``start`` on, at most 24 pages of 100: 24 requests, 96 with
    the client's retries, and where upstream counts more the call is refused after its first
    request. A ``fiscal_period_id``, for a reproducible answer, reads the fiscal periods first:
    25 requests, 100 with the client's retries. ``meta.total`` is upstream's count of all
    matching entries. MCP agents should pass ``limit`` (about 20).

    Args:
        org: A declared organisation name, e.g. ``demo``.
        fiscal_period_id: The fiscal period, an ``id`` from ``list_fiscal_periods``,
            e.g. ``2``. When left out, upstream uses the API user's current period,
            server-side state that ``fiscalperiod/switch.json`` changes, which
            ``meta.request`` does not show and ``meta.notes`` says. Upstream answers an id
            no fiscal period has for that period too, so the fiscal periods are read first
            and such an id is refused with ``InvalidRequestError``.
        account_id: Only the entries that book to one account, an ``id`` from
            ``list_accounts`` (not the account number), e.g. ``3``; an id no account has
            is refused, ``RequestRejected``.
        associate_id: Only the entries that name one person, an ``id`` from
            ``list_persons``, e.g. ``8``; an id no person has answers no entry.
        query: Full-text search, e.g. ``"Miete"``.
        filter: Filters that must all match, each with ``comparison`` (``eq``, ``like``,
            ``gt`` or ``lt``; ``like`` when left out), ``field`` (a field of
            ``journal/list.json`` as upstream spells it, e.g. ``reference``; upstream
            ignores one it does not know) and ``value`` (a text, or a list of texts of which
            any may match), e.g.
            ``[{"comparison": "eq", "field": "reference", "value": "RE-2025-003"}]``.
            Each ``comparison`` is checked first, since upstream ignores one it does not know.
        only_collective: ``true`` for collective entries only.
        only_cost_centers: ``true`` for entries with cost centers only.
        only_imported: ``true`` for imported entries only.
        only_manual: ``true`` for manual entries only.
        only_notes: ``true`` for entries with notes only.
        only_purchase: ``true`` for entries booked by purchase orders only.
        only_salary: ``true`` for salary entries only.
        only_sales: ``true`` for entries booked by sales orders only.
        only_untaxed: ``true`` for untaxed entries only.
        sort: The field to sort by, as the list's ``list.json`` spells it, e.g.
            ``dateAdded`` (upstream's default); upstream ignores one it does not know.
        dir: ``DESC`` (upstream's default) or ``ASC``, checked first, since upstream
            ignores a value it does not know.
        start: The offset of the first entry, ``0`` (the default) for the first page;
            for the next, ``start`` plus the number of entries received, e.g. ``20``,
            which can be fewer than ``limit``: never advance by ``limit``. Offset pages
            over a list that changes meanwhile can repeat or skip entries.
        limit: One page of at most this many entries, e.g. ``20``; every entry when
            left out, at most 24 pages, about 1 s per 100 entries.
        lang: The language asked of upstream, ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``;
            not sent when left out. Sent with the list alone: the fiscal periods are read
            without it.
    """
    filters = _check_list_arguments(
        dir=dir, filter=filter, texts={"query": query, "sort": sort}, start=start, limit=limit
    )
    _check_lang(lang)
    _check_period_id(fiscal_period_id)
    await _check_fiscal_period(org, fiscal_period_id)
    arguments: dict[str, Any] = {
        "account_id": account_id,
        "associate_id": associate_id,
        "dir": dir,
        "filter": filters,
        "fiscal_period_id": fiscal_period_id,
        "lang": lang,
        "only_collective": only_collective or None,
        "only_cost_centers": only_cost_centers or None,
        "only_imported": only_imported or None,
        "only_manual": only_manual or None,
        "only_notes": only_notes or None,
        "only_purchase": only_purchase or None,
        "only_salary": only_salary or None,
        "only_sales": only_sales or None,
        "only_untaxed": only_untaxed or None,
        "query": query,
        "sort": sort,
    }

    async def page(offset: int, size: int) -> Answer[ListResponse[JournalEntry]]:
        return await api.journal_list(org, **arguments, start=offset, limit=size)

    entries, total, retrieved_at = await _offset_pages(page, start=start, limit=limit)
    sent = api.journal_list_params(**arguments, start=start, limit=limit)
    meta = _meta(
        org,
        "journal/list.json",
        sent,
        total=total,
        retrieved_at=retrieved_at,
        notes=_period_notes(fiscal_period_id),
    )
    return Result(data=entries, meta=meta)


async def get_journal_entry_async(
    org: str, id: int, *, lang: Lang | None = None
) -> Result[JournalEntryDetailProjection]:
    """Read one journal entry by its id, with its lines, bookings and partners.

    The entry comes back as upstream's read returns it: ``date_added``, ``title``,
    ``reference``, ``amount``, ``debit_id``, ``credit_id``, the tax code, and three
    lists: ``items``, the lines of a collective entry (each with ``account_id``,
    ``debit`` or ``credit``, ``description`` and ``associate_id``; empty for a simple
    entry), ``rows``, the bookings per account with tax rows apart (``is_tax``), and
    ``associates``, the records of the persons the entry names, as ``get_person`` returns
    them, without ``ssn`` and ``iban``. An id no entry has raises ``NotFoundError``.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        id: The entry's ``id`` as ``list_journal_entries`` gives it, e.g. ``11``.
        lang: The language asked of upstream, ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``;
            not sent when left out.
    """
    _check_lang(lang)
    answer = await api.journal_read(org, id, lang=lang)
    entry = _journal_entry_detail(answer.payload)
    return Result(
        data=entry,
        meta=_meta(
            org, "journal/read.json", {"id": id, "lang": lang}, retrieved_at=answer.retrieved_at
        ),
    )


async def list_persons_async(
    org: str,
    *,
    query: str | None = None,
    filter: list[Filter] | None = None,
    category_id: int | None = None,
    only_active: bool = False,
    only_customers: bool = False,
    only_vendors: bool = False,
    only_employees: bool = False,
    only_insurances: bool = False,
    only_families: bool = False,
    only_notes: bool = False,
    only_with_images: bool = False,
    only_without_category: bool = False,
    only_without_role: bool = False,
    sort: str | None = None,
    dir: Direction | None = None,
    start: int = 0,
    limit: int | None = None,
    lang: Lang | None = None,
) -> Result[list[PersonProjection]]:
    """List an organisation's persons, its customers, vendors and other contacts, by name.

    Every person comes back with its ``name``, ``nr`` (e.g. ``P-00001``), ``company``,
    ``first_name`` and ``last_name``, its roles (``is_customer``, ``is_vendor``,
    ``is_employee``, ``is_insurance``, ``is_family``), ``category_id`` and ``category_name``,
    ``is_inactive``, the main address flattened (``address``, ``zip``, ``city``, ``country``)
    and ``email_work``. Addresses and contacts in full come from ``get_person``. The personal
    identifiers ``ssn`` and ``iban`` are left out.

    With ``limit``, one page of at most ``limit`` persons from ``start``, one request; without
    it, every matching person from ``start`` on, at most 24 pages of 100: 24 requests, 96 with
    the client's retries, and where upstream counts more the call is refused after its first
    request. ``meta.total`` is upstream's count of all matching persons. MCP agents should pass
    ``limit`` (about 20).

    Args:
        org: A declared organisation name, e.g. ``demo``.
        query: Full-text search, e.g. ``"Muster"``.
        filter: Filters that must all match, each with ``comparison`` (``eq``, ``like``,
            ``gt`` or ``lt``; ``like`` when left out), ``field`` (a field of
            ``person/list.json`` as upstream spells it, e.g. ``city``; upstream ignores one
            it does not know) and ``value`` (a text, or a list of texts of which any may
            match), e.g. ``[{"comparison": "eq", "field": "city", "value": "Basel"}]``.
            Each ``comparison`` is checked first, since upstream ignores one it does not know.
        category_id: Only the persons of one person category, e.g. ``1``.
        only_active: ``true`` to leave out inactive persons.
        only_customers: ``true`` for customers only.
        only_vendors: ``true`` for vendors only.
        only_employees: ``true`` for employees only.
        only_insurances: ``true`` for insurances only, among them the insurance records
            CashCtrl creates of its own.
        only_families: ``true`` for families only.
        only_notes: ``true`` for persons with notes only.
        only_with_images: ``true`` for persons with images only.
        only_without_category: ``true`` for persons without a category only.
        only_without_role: ``true`` for persons without a role only.
        sort: The field to sort by, as the list's ``list.json`` spells it, e.g.
            ``name`` (upstream's default) or ``nr``; upstream ignores one it does not know.
        dir: ``ASC`` (upstream's default) or ``DESC``, checked first, since upstream
            ignores a value it does not know.
        start: The offset of the first person, ``0`` (the default) for the first page;
            for the next, ``start`` plus the number of persons received, e.g. ``20``,
            which can be fewer than ``limit``: never advance by ``limit``. Offset pages
            over a list that changes meanwhile can repeat or skip persons.
        limit: One page of at most this many persons, e.g. ``20``; every person when
            left out, at most 24 pages, about 1 s per 100 persons.
        lang: The language asked of upstream, ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``;
            not sent when left out.
    """
    filters = _check_list_arguments(
        dir=dir, filter=filter, texts={"query": query, "sort": sort}, start=start, limit=limit
    )
    _check_lang(lang)
    arguments: dict[str, Any] = {
        "category_id": category_id,
        "dir": dir,
        "filter": filters,
        "lang": lang,
        "only_active": only_active or None,
        "only_customers": only_customers or None,
        "only_employees": only_employees or None,
        "only_families": only_families or None,
        "only_insurances": only_insurances or None,
        "only_notes": only_notes or None,
        "only_vendors": only_vendors or None,
        "only_with_images": only_with_images or None,
        "only_without_category": only_without_category or None,
        "only_without_role": only_without_role or None,
        "query": query,
        "sort": sort,
    }

    async def page(offset: int, size: int) -> Answer[ListResponse[Person]]:
        return await api.person_list(org, **arguments, start=offset, limit=size)

    persons, total, retrieved_at = await _offset_pages(page, start=start, limit=limit)
    sent = api.person_list_params(**arguments, start=start, limit=limit)
    meta = _meta(org, "person/list.json", sent, total=total, retrieved_at=retrieved_at)
    return Result(data=[_person(person) for person in persons], meta=meta)


async def get_person_async(
    org: str, id: int, *, lang: Lang | None = None
) -> Result[PersonDetailProjection]:
    """Read one person by its id, with its addresses and contacts.

    The person comes back as upstream's read returns it: ``name``, ``nr``, ``company``,
    ``first_name``, ``last_name``, the roles (``is_customer``, ``is_vendor``, ...),
    ``category_id`` and ``category_name``, ``language``, and the lists ``addresses``
    (each with ``type`` such as ``MAIN``, ``address``, ``zip``, ``city``, ``country``)
    and ``contacts`` (each with ``type`` such as ``EMAIL_WORK`` and ``address``, the
    e-mail address, phone number or URL itself). Fields without a value are left out by
    upstream and come back empty. The personal identifiers ``ssn`` and each bank
    account's ``iban`` are left out. An id no person has raises ``NotFoundError``.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        id: The person's ``id`` as ``list_persons`` gives it, e.g. ``3``; not its
            number ``nr``.
        lang: The language asked of upstream, ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``;
            not sent when left out.
    """
    _check_lang(lang)
    answer = await api.person_read(org, id, lang=lang)
    person = _person_detail(answer.payload)
    return Result(
        data=person,
        meta=_meta(
            org, "person/read.json", {"id": id, "lang": lang}, retrieved_at=answer.retrieved_at
        ),
    )


async def list_orders_async(
    org: str,
    *,
    type: OrderType | None = None,
    fiscal_period_id: int | None = None,
    query: str | None = None,
    filter: list[Filter] | None = None,
    category_id: int | None = None,
    status_id: int | None = None,
    person_id: int | None = None,
    group_id: int | None = None,
    only_open: bool = False,
    only_overdue: bool = False,
    only_cost_centers: bool = False,
    only_notes: bool = False,
    sort: str | None = None,
    dir: Direction | None = None,
    start: int = 0,
    limit: int | None = None,
    lang: Lang | None = None,
) -> Result[list[Order]]:
    """List an organisation's orders (offers, invoices and the like), newest first.

    Every order comes back with its ``type`` (``SALES`` or ``PURCHASE``), ``nr`` (e.g.
    ``RE-2026-101``), ``date``, the partner (``associate_id``, ``associate_name``),
    ``description``, the amounts ``sub_total`` (net), ``tax`` and ``total`` (gross), ``open``
    (still to be paid), ``status_id`` and ``status_name``, and ``is_book`` (whether its status
    books it to the journal). The items come from ``get_order``.

    With ``limit``, one page of at most ``limit`` orders from ``start``, one request; without
    it, every matching order from ``start`` on, at most 24 pages of 100: 24 requests, 96 with
    the client's retries, and where upstream counts more the call is refused after its first
    request. A ``fiscal_period_id``, for a reproducible answer, reads the fiscal periods first:
    25 requests, 100 with the client's retries. ``meta.total`` is upstream's count of all
    matching orders. MCP agents should pass ``limit`` (about 20).

    Args:
        org: A declared organisation name, e.g. ``demo``.
        type: ``SALES`` or ``PURCHASE``; both when left out. Checked first, since
            upstream ignores a value it does not know.
        fiscal_period_id: The fiscal period, an ``id`` from ``list_fiscal_periods``, e.g. ``1``.
            When left out, upstream uses the API user's current period, server-side state that
            ``fiscalperiod/switch.json`` changes, which ``meta.request`` does not show and
            ``meta.notes`` says. The fiscal periods are read first, and an id they lack is
            refused with ``InvalidRequestError``.
        query: Full-text search, e.g. ``"Büromöbel"``.
        filter: Filters that must all match, each with ``comparison`` (``eq``, ``like``,
            ``gt`` or ``lt``; ``like`` when left out), ``field`` (a field of
            ``order/list.json`` as upstream spells it, e.g. ``nr``; upstream ignores one it
            does not know) and ``value`` (a text, or a list of texts of which any may
            match), e.g. ``[{"comparison": "eq", "field": "nr", "value": "RE-2026-101"}]``.
            Each ``comparison`` is checked first, since upstream ignores one it does not know.
        category_id: Only the orders of one order category, e.g. ``4``.
        status_id: Only the orders in one status, e.g. ``12``.
        person_id: Only the orders of one person, an ``id`` from ``list_persons``,
            e.g. ``10``.
        group_id: Only the orders of one order group (dossier), the ``group_id`` of an
            order listed here, e.g. ``3``, since upstream documents no list of groups. An
            id that no category, status, person or group has answers no order, ``total`` 0.
        only_open: ``true`` for open orders only (a status like Open, not Paid).
        only_overdue: ``true`` for orders past their due date only.
        only_cost_centers: ``true`` for orders with cost centers only.
        only_notes: ``true`` for orders with notes only.
        sort: The field to sort by, as the list's ``list.json`` spells it, e.g.
            ``date`` (upstream's default) or ``nr``; upstream ignores one it does not know.
        dir: ``DESC`` (upstream's default) or ``ASC``, checked first, since upstream
            ignores a value it does not know.
        start: The offset of the first order, ``0`` (the default) for the first page;
            for the next, ``start`` plus the number of orders received, e.g. ``20``,
            which can be fewer than ``limit``: never advance by ``limit``. Offset pages
            over a list that changes meanwhile can repeat or skip orders.
        limit: One page of at most this many orders, e.g. ``20``; every order when
            left out, at most 24 pages, about 1 s per 100 orders.
        lang: The language asked of upstream, ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``;
            not sent when left out. Sent with the list alone: the fiscal periods are read
            without it.
    """
    filters = _check_list_arguments(
        dir=dir,
        filter=filter,
        texts={"query": query, "sort": sort},
        choices={"type": (type, ORDER_TYPES)},
        start=start,
        limit=limit,
    )
    _check_lang(lang)
    _check_period_id(fiscal_period_id)
    await _check_fiscal_period(org, fiscal_period_id)
    arguments: dict[str, Any] = {
        "category_id": category_id,
        "dir": dir,
        "filter": filters,
        "fiscal_period_id": fiscal_period_id,
        "group_id": group_id,
        "lang": lang,
        "only_cost_centers": only_cost_centers or None,
        "only_notes": only_notes or None,
        "only_open": only_open or None,
        "only_overdue": only_overdue or None,
        "person_id": person_id,
        "query": query,
        "sort": sort,
        "status_id": status_id,
        "type": type,
    }

    async def page(offset: int, size: int) -> Answer[ListResponse[Order]]:
        return await api.order_list(org, **arguments, start=offset, limit=size)

    orders, total, retrieved_at = await _offset_pages(page, start=start, limit=limit)
    sent = api.order_list_params(**arguments, start=start, limit=limit)
    meta = _meta(
        org,
        "order/list.json",
        sent,
        total=total,
        retrieved_at=retrieved_at,
        notes=_period_notes(fiscal_period_id),
    )
    return Result(data=orders, meta=meta)


def _order_detail(order: OrderDetail) -> OrderDetailProjection:
    """An order's read without ``hash``, which the recorder treats as a token."""
    return OrderDetailProjection.project(order)


async def get_order_async(
    org: str, id: int, *, lang: Lang | None = None
) -> Result[OrderDetailProjection]:
    """Read one order by its id, with its items.

    The order comes back as upstream's read returns it: ``type``, ``nr``, ``date``,
    ``associate_id`` and ``associate_name``, ``description``, ``status_name``, the
    amounts ``sub_total``, ``tax``, ``total``, ``total_to_pay`` and ``paid``, and its
    ``items``, each with ``name``, ``description``, ``quantity``, ``unit_price``,
    ``account_id``, ``tax_code``, and the computed ``net_total``, ``tax_total`` and
    ``gross_total``. The read sends ``currency_code`` as null; ``list_orders`` names the
    order's currency code. The read's undocumented ``hash``, which may be the token of a
    public link to the order's document, is left out. An id no order has raises
    ``NotFoundError``.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        id: The order's ``id`` as ``list_orders`` gives it, e.g. ``3``; not its number
            ``nr``.
        lang: The language asked of upstream, ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``;
            not sent when left out.
    """
    _check_lang(lang)
    answer = await api.order_read(org, id, lang=lang)
    order = _order_detail(answer.payload)
    return Result(
        data=order,
        meta=_meta(
            org, "order/read.json", {"id": id, "lang": lang}, retrieved_at=answer.retrieved_at
        ),
    )


def _order_document(document: OrderDocument) -> OrderDocumentProjection:
    """An order's document without ``org_iban``, ``org_qr_iban`` and ``recipient_iban``."""
    return OrderDocumentProjection.project(document)


async def get_order_document_async(
    org: str, id: int, *, lang: Lang | None = None
) -> Result[OrderDocumentProjection]:
    """Read the document of one order: how it is printed and sent, sender and recipient.

    The document is not the order itself (``get_order`` has its items and amounts) but how it
    goes out: ``nr`` and ``name_singular`` (the kind, e.g. ``Rechnung``), the layout and
    ``language``, the sender (``org_location_id``, ``org_address`` as printed), the recipient
    (``associate_id``, ``recipient_address`` as printed), the ``header`` and ``footer`` texts,
    the payment references a QR-bill carries and what mailing it would use (``mail_to``,
    ``mail_subject``, ``mail_text``). The bank account numbers of the organisation and the
    recipient are left out. The PDF comes from ``download_order_document``, from Python only. An
    id no order has raises ``NotFoundError``, as for ``get_order``.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        id: The order's ``id`` as ``list_orders`` gives it, e.g. ``3``; not its number
            ``nr``.
        lang: The language asked of upstream, ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``;
            not sent when left out.
    """
    _check_lang(lang)
    answer = await api.order_document_read(org, id, lang=lang)
    document = _order_document(answer.payload)
    return Result(
        data=document,
        meta=_meta(
            org,
            "order/document/read.json",
            {"id": id, "lang": lang},
            retrieved_at=answer.retrieved_at,
        ),
    )


async def list_order_book_entries_async(
    org: str, id: int, *, lang: Lang | None = None
) -> Result[list[OrderBookEntry]]:
    """List the book entries of one order: the journal entries it booked, and its payments.

    These are "all the journal book entries that are created for an order (e.g. an
    invoice or a credit note), either automatically from items or manually by the user,
    like payments for example". Every entry comes back with its ``type`` (``GENERATED``
    for one booked from the items), ``date``, ``description``, ``reference``, ``amount``
    (gross) with ``net_amount`` and ``tax_amount``, the accounts it books
    (``debit_id`` and ``debit_name``, ``credit_id`` and ``credit_name``), ``tax_id``,
    and ``rows``, the bookings per account with the tax rows apart (``is_tax``), as
    ``get_journal_entry`` returns them. An order in a status that books nothing (a
    draft) has none; ``is_book`` in ``get_order`` says whether its status books.
    ``meta.total`` is upstream's count. An id no order has raises ``NotFoundError``, as
    for ``get_order``.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        id: The order's ``id`` as ``list_orders`` gives it, e.g. ``5``; not its number
            ``nr``.
        lang: The language asked of upstream, ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``;
            not sent when left out.
    """
    _check_lang(lang)
    answer = await api.order_bookentry_list(org, id, lang=lang)
    response = answer.payload
    meta = _meta(
        org,
        "order/bookentry/list.json",
        {"id": id, "lang": lang},
        total=response.total,
        retrieved_at=answer.retrieved_at,
    )
    return Result(data=response.data, meta=meta)


async def list_history_async(
    org: str,
    *,
    order_id: int | None = None,
    person_id: int | None = None,
    statement_id: int | None = None,
    query: str | None = None,
    filter: list[Filter] | None = None,
    dir: Direction | None = None,
    start: int = 0,
    limit: int | None = None,
    lang: Lang | None = None,
) -> Result[list[HistoryEntry]]:
    """List an organisation's history, the audit log of its changes, newest first.

    Every entry comes back with ``created`` (when the change was made), ``created_by`` (a user's
    name or ``SYSTEM``; an API user shows as ``API:REDACTED``), ``type`` (the module, e.g.
    ``ORDER``), ``change_type`` (``CREATE``, ``STATUS``, ``UPDATE``), the record it concerns
    (``order_id``, ``person_id``, ``statement_id``) and ``message``, upstream's text of the
    change, which names records and may name persons. No ``ssn`` or ``iban`` field comes back.
    The history of an order that was deleted is not listed.

    With ``limit``, one page of at most ``limit`` entries from ``start``, one request; without
    it, every matching entry from ``start`` on, at most 24 pages of 100: 24 requests, 96 with
    the client's retries, and where upstream counts more the call is refused after its first
    request. ``meta.total`` is upstream's count of all matching entries. Pass ``limit`` (about
    20), or one record's id.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        order_id: Only the history of one order, an ``id`` from ``list_orders``,
            e.g. ``5``; the whole organisation's history is long.
        person_id: Only the history of one person, an ``id`` from ``list_persons``,
            e.g. ``3``.
        statement_id: Only the history of one salary statement, its id, e.g. ``4``. No
            task lists the statements, which are payroll records.
        query: Full-text search, e.g. ``"EK-2026-001"``.
        filter: Filters that must all match, each with ``comparison`` (``eq``, ``like``,
            ``gt`` or ``lt``; ``like`` when left out), ``field`` (a field of
            ``history/list.json`` as upstream spells it, e.g. ``changeType``; upstream
            ignores one it does not know) and ``value`` (a text, or a list of texts of which
            any may match), e.g.
            ``[{"comparison": "eq", "field": "changeType", "value": "CREATE"}]``.
            Each ``comparison`` is checked first, since upstream ignores one it does not know.
        dir: ``DESC`` (upstream's default, newest first) or ``ASC``, checked first,
            since upstream ignores a value it does not know.
        start: The offset of the first entry, ``0`` (the default) for the first page;
            for the next, ``start`` plus the number of entries received, e.g. ``20``,
            which can be fewer than ``limit``: never advance by ``limit``. Offset pages
            over a log that grows meanwhile can repeat entries.
        limit: One page of at most this many entries, e.g. ``20``; every entry when
            left out, at most 24 pages, about 1 s per 100 entries.
        lang: The language asked of upstream, ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``;
            not sent when left out.
    """
    filters = _check_list_arguments(
        dir=dir, filter=filter, texts={"query": query}, start=start, limit=limit
    )
    _check_lang(lang)
    arguments: dict[str, Any] = {
        "dir": dir,
        "filter": filters,
        "lang": lang,
        "order_id": order_id,
        "person_id": person_id,
        "query": query,
        "statement_id": statement_id,
    }

    async def page(offset: int, size: int) -> Answer[ListResponse[HistoryEntry]]:
        return await api.history_list(org, **arguments, start=offset, limit=size)

    entries, total, retrieved_at = await _offset_pages(page, start=start, limit=limit)
    sent = api.history_list_params(**arguments, start=start, limit=limit)
    meta = _meta(org, "history/list.json", sent, total=total, retrieved_at=retrieved_at)
    return Result(data=entries, meta=meta)


async def list_order_categories_async(
    org: str,
    *,
    type: OrderType | None = None,
    fiscal_period_id: int | None = None,
    lang: Lang | None = None,
) -> Result[list[OrderCategory]]:
    """List an organisation's order categories of one type, with their statuses.

    An order category is a kind of document (offer, order confirmation, delivery note,
    invoice, reminder, credit note, purchase order) with its own statuses and settings.
    Every category comes back with its ``id`` (the ``category_id`` of ``create_order``),
    ``name_singular`` and ``name_plural`` (localised, ``<values><de>Rechnung</de>
    <en>Invoice</en>...</values>``), ``type``, ``account_id`` (the debtors or creditors
    account its orders book to), ``sequence_nr_id`` (the sequence that numbers its
    orders; without one, ``create_order`` needs ``nr``), ``due_days``, ``is_inactive``,
    and ``status``: each status's ``id`` (the ``status_id`` of ``create_order``),
    ``name`` (Draft, Open, Paid, ...), ``is_book`` (whether orders in it book journal
    entries) and ``is_closed``. Upstream lists ``SALES`` when ``type`` is left out. A
    ``fiscal_period_id`` reads the fiscal periods first: two requests, eight with the client's
    retries.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        type: ``SALES`` (upstream's default) or ``PURCHASE``.
        fiscal_period_id: The fiscal period upstream counts the orders in, an ``id`` from
            ``list_fiscal_periods``, e.g. ``1``; the current period when left out, as ``meta.notes``
            then says. The fiscal periods are read first, and an id they lack is refused with
            ``InvalidRequestError``.
        lang: The language asked of upstream, ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``;
            not sent when left out. Sent with the list alone: the fiscal periods are read
            without it.
    """
    _check_list_arguments(choices={"type": (type, ORDER_TYPES)})
    _check_lang(lang)
    _check_period_id(fiscal_period_id)
    await _check_fiscal_period(org, fiscal_period_id)
    arguments: dict[str, Any] = {"fiscal_period_id": fiscal_period_id, "lang": lang, "type": type}
    sent = api.order_category_list_params(**arguments)
    answer = await api.order_category_list(org, **arguments)
    response = answer.payload
    meta = _meta(
        org,
        "order/category/list.json",
        sent,
        total=response.total,
        retrieved_at=answer.retrieved_at,
        notes=_period_notes(fiscal_period_id),
    )
    return Result(data=response.data, meta=meta)


async def list_custom_fields_async(
    org: str, type: CustomFieldType, *, lang: Lang | None = None
) -> Result[list[CustomField]]:
    """List an organisation's custom fields of one module, the fields it added to its records.

    Every custom field of ``type`` comes back with its ``id``, ``field_id`` (the key a
    write tool's ``custom`` takes, ``customField<id>``), its ``data_type`` (``TEXT``,
    ``TEXTAREA``, ``CHECKBOX``, ``DATE``, ``COMBOBOX``, ``NUMBER``, ``ACCOUNT`` or
    ``PERSON``), the labels it is shown with (``row_label``, ``field_label``, localised
    as ``<values><de>...</de></values>``), ``is_inactive``, ``is_multi`` and, for a
    ``COMBOBOX``, the ``values`` to choose from. A write tool sets a custom field as
    ``customField<id>`` in its ``custom`` mapping, e.g. ``{"customField3": "Projekt
    A"}``: ``JOURNAL`` for ``create_journal_entry``, ``PERSON`` for ``create_person``,
    ``ORDER`` for ``create_order``. ``meta.total`` is upstream's count. ``type`` is
    checked first, and a value outside the documented set is refused.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        type: The module whose custom fields to list: ``JOURNAL``, ``ACCOUNT``,
            ``INVENTORY_ARTICLE``, ``INVENTORY_ASSET``, ``ORDER``, ``PERSON``, ``FILE`` or
            ``SALARY_STATEMENT``, e.g. ``PERSON``.
        lang: The language asked of upstream, ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``;
            not sent when left out.
    """
    if type not in CUSTOM_FIELD_TYPES:
        raise refused(f"type must be one of {', '.join(CUSTOM_FIELD_TYPES)}, not {type!r}")
    _check_lang(lang)
    answer = await api.customfield_list(org, type, lang=lang)
    response = answer.payload
    sent = api.customfield_list_params(type, lang=lang)
    meta = _meta(
        org, "customfield/list.json", sent, total=response.total, retrieved_at=answer.retrieved_at
    )
    return Result(data=response.data, meta=meta)


async def list_person_categories_async(
    org: str, *, lang: Lang | None = None
) -> Result[list[PersonCategory]]:
    """List an organisation's person categories, the groups its persons are filed in.

    Every category comes back with its ``id`` (the ``category_id`` of ``list_persons``,
    ``create_person`` and ``update_person``), its ``name`` (localised,
    ``<values><de>Kunden</de><en>Customers</en>...</values>``), ``parent_id`` (``None``
    at the top level), ``sequence_nr_id`` (the sequence that numbers its persons) and
    ``discount_percentage``. CashCtrl creates four in a new organisation: customers,
    vendors, employees and insurances.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        lang: The language asked of upstream, ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``;
            not sent when left out.
    """
    return await _unfiltered_list(org, "person/category/list.json", api.person_category_list, lang)


async def list_person_titles_async(
    org: str, *, lang: Lang | None = None
) -> Result[list[PersonTitle]]:
    """List an organisation's titles, the forms of address a person can be given.

    Every title comes back with its ``id`` (the ``title_id`` of ``create_person`` and
    ``update_person``), its ``name`` (localised, ``<values><de>Herr</de><en>Mr.</en>
    ...</values>``), ``gender`` (``MALE``, ``FEMALE`` or empty) and ``sentence``, the
    letter salutation (``<values><de>Sehr geehrter Herr</de>...</values>``).

    Args:
        org: A declared organisation name, e.g. ``demo``.
        lang: The language asked of upstream, ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``;
            not sent when left out.
    """
    return await _unfiltered_list(org, "person/title/list.json", api.person_title_list, lang)


async def list_account_categories_async(
    org: str, *, lang: Lang | None = None
) -> Result[list[AccountCategory]]:
    """List an organisation's account categories, the groups of its chart of accounts.

    Every category comes back flat, with its ``id`` (the ``category_id`` an account
    carries and ``list_accounts`` takes), ``number`` (``"1"``, ``"10"``, ``"100"``, as
    text), ``name`` (localised as ``<values><de>...</de></values>``, plain for the five
    top-level categories), ``full_name`` (number and name), ``account_class``
    (``ASSET``, ``LIABILITY``, ``EXPENSE``, ``REVENUE`` or ``BALANCE``) and
    ``parent_id``, the category it belongs to: ``None`` for the five top-level ones,
    which are ``is_system``. The ``parent_id`` links are the hierarchy.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        lang: The language asked of upstream, ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``;
            not sent when left out.
    """
    return await _unfiltered_list(
        org, "account/category/list.json", api.account_category_list, lang
    )


async def list_cost_centers_async(
    org: str,
    *,
    query: str | None = None,
    filter: list[Filter] | None = None,
    category_id: int | None = None,
    fiscal_period_id: int | None = None,
    only_active: bool = False,
    only_notes: bool = False,
    sort: str | None = None,
    dir: Direction | None = None,
    lang: Lang | None = None,
) -> Result[list[CostCenter]]:
    """List an organisation's cost centers, the units amounts can be allocated to.

    Every matching cost center comes back with its ``id`` (the ``to_cost_center_id`` of
    an allocation in ``create_journal_entry``, ``update_journal_entry`` and the items of
    ``create_order``), ``number`` (as text, ``"100"``), ``name`` (localised),
    ``category_id``, ``is_inactive``, ``notes``, its targets ``target_min`` and
    ``target_max``, and its balances ``opening_amount`` and ``end_amount`` for one
    fiscal period: ``fiscal_period_id``, which ``meta.request`` names, or the API user's
    current fiscal period when it is left out (assumed: upstream documents no default;
    ``get_fiscal_period`` without an id names that period). ``meta.total`` is
    upstream's count. Upstream ignores
    values it does not understand, so ``dir`` and the filters' ``comparison`` are checked
    first and a wrong one is refused. A ``fiscal_period_id`` reads the fiscal periods first:
    two requests, eight with the client's retries.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        query: Full-text search, e.g. ``"Projekt"``.
        filter: Filters that must all match, each with ``comparison`` (``eq``, ``like``,
            ``gt`` or ``lt``; ``like`` when left out), ``field`` (a field of
            ``account/costcenter/list.json`` as upstream spells it, e.g. ``number``;
            upstream ignores one it does not know) and ``value`` (a text, or a list of texts
            of which any may match), e.g.
            ``[{"comparison": "eq", "field": "number", "value": "100"}]``.
        category_id: Only the cost centers of one cost center category, an ``id`` from
            ``list_cost_center_categories``, e.g. ``1``.
        fiscal_period_id: The fiscal period whose balances are returned, an ``id`` from
            ``list_fiscal_periods``, e.g. ``2``; the current fiscal period, assumed, when left out,
            as ``meta.notes`` then says. The fiscal periods are read first, and an id they lack
            is refused with ``InvalidRequestError``.
        only_active: ``true`` to leave out inactive cost centers.
        only_notes: ``true`` to list only cost centers with notes.
        sort: The field to sort by, as the list's ``list.json`` spells it, e.g.
            ``number`` (upstream's default) or ``name``; upstream ignores one it does not know.
        dir: ``ASC`` (upstream's default) or ``DESC``.
        lang: The language asked of upstream, ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``;
            not sent when left out. Sent with the list alone: the fiscal periods are read
            without it.
    """
    filters = _check_list_arguments(dir=dir, filter=filter, texts={"query": query, "sort": sort})
    _check_lang(lang)
    _check_period_id(fiscal_period_id)
    await _check_fiscal_period(org, fiscal_period_id)
    arguments: dict[str, Any] = {
        "category_id": category_id,
        "dir": dir,
        "filter": filters,
        "fiscal_period_id": fiscal_period_id,
        "lang": lang,
        "only_active": only_active or None,
        "only_notes": only_notes or None,
        "query": query,
        "sort": sort,
    }
    sent = api.account_costcenter_list_params(**arguments)
    answer = await api.account_costcenter_list(org, **arguments)
    response = answer.payload
    meta = _meta(
        org,
        "account/costcenter/list.json",
        sent,
        total=response.total,
        retrieved_at=answer.retrieved_at,
        notes=_period_notes(fiscal_period_id, NO_PERIOD_ASSUMED_NOTE),
    )
    return Result(data=response.data, meta=meta)


async def list_cost_center_categories_async(
    org: str, *, lang: Lang | None = None
) -> Result[list[CostCenterCategory]]:
    """List an organisation's cost center categories, the groups its cost centers are filed in.

    Every category comes back with its ``id`` (the ``category_id`` a cost center carries and
    ``list_cost_centers`` takes), ``name`` (localised as ``<values><de>...</de></values>``),
    ``number`` (as text, used for sorting) and ``parent_id``, the category it belongs to. An
    organisation without categories answers an empty list. No category was observed: the fields
    are those upstream documents for creating one, each empty where the answer lacks it.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        lang: The language asked of upstream, ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``;
            not sent when left out.
    """
    return await _unfiltered_list(
        org, "account/costcenter/category/list.json", api.account_costcenter_category_list, lang
    )


def _org_bank_account(account: OrgBankAccount) -> OrgBankAccountProjection:
    """An ``account/bank/list.json`` entry without ``iban`` and ``qr_iban`` (sdk-core ADR-0017)."""
    return OrgBankAccountProjection.project(account)


async def list_bank_accounts_async(
    org: str,
    *,
    query: str | None = None,
    filter: list[Filter] | None = None,
    fiscal_period_id: int | None = None,
    only_active: bool = False,
    only_notes: bool = False,
    sort: str | None = None,
    dir: Direction | None = None,
    lang: Lang | None = None,
) -> Result[list[OrgBankAccountProjection]]:
    """List an organisation's own bank accounts, not those of its persons.

    Every matching bank account comes back with its ``id`` (the ``bank_account_id`` of a
    location and the ``org_bank_account_id`` of an order's document), ``name`` (localised),
    ``type`` (``DEFAULT``, ``ORDER``, ``SALARY``, ``HISTORICAL`` or ``OTHER``), ``bic``,
    ``account_id`` (its account in the chart, whose balance ``list_accounts`` has),
    ``currency_id``, ``url``, ``notes`` and ``is_inactive``. ``iban`` and ``qr_iban`` are left
    out. No bank account was observed: the fields are those upstream documents for creating
    one, each empty where the answer lacks it. ``meta.total`` is upstream's count. ``dir`` and
    the filters' ``comparison`` are checked first and a wrong one is refused. A
    ``fiscal_period_id`` reads the fiscal periods first: two requests, eight with the client's
    retries.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        query: Full-text search, e.g. ``"Kontokorrent"``.
        filter: Filters that must all match, each with ``comparison`` (``eq``, ``like``,
            ``gt`` or ``lt``; ``like`` when left out), ``field`` (a field of
            ``account/bank/list.json`` as upstream spells it, e.g. ``type``) and ``value`` (a
            text, or a list of texts of which any may match), e.g.
            ``[{"comparison": "eq", "field": "type", "value": "ORDER"}]``.
        fiscal_period_id: The fiscal period of the balances, an ``id`` from
            ``list_fiscal_periods``, e.g. ``2``; the current fiscal period, assumed, when left out,
            as ``meta.notes`` then says. The fiscal periods are read first, and an id they lack
            is refused with ``InvalidRequestError``.
        only_active: ``true`` to leave out inactive bank accounts.
        only_notes: ``true`` to list only bank accounts with notes.
        sort: The field to sort by, as the list's ``list.json`` spells it, e.g. ``name``
            (upstream's default).
        dir: ``ASC`` (upstream's default) or ``DESC``.
        lang: The language asked of upstream, ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``;
            not sent when left out. Sent with the list alone: the fiscal periods are read
            without it.
    """
    filters = _check_list_arguments(dir=dir, filter=filter, texts={"query": query, "sort": sort})
    _check_lang(lang)
    _check_period_id(fiscal_period_id)
    await _check_fiscal_period(org, fiscal_period_id)
    arguments: dict[str, Any] = {
        "dir": dir,
        "filter": filters,
        "fiscal_period_id": fiscal_period_id,
        "lang": lang,
        "only_active": only_active or None,
        "only_notes": only_notes or None,
        "query": query,
        "sort": sort,
    }
    sent = api.account_bank_list_params(**arguments)
    answer = await api.account_bank_list(org, **arguments)
    response = answer.payload
    meta = _meta(
        org,
        "account/bank/list.json",
        sent,
        total=response.total,
        retrieved_at=answer.retrieved_at,
        notes=_period_notes(fiscal_period_id, NO_PERIOD_ASSUMED_NOTE),
    )
    return Result(data=[_org_bank_account(account) for account in response.data], meta=meta)


async def list_roundings_async(org: str, *, lang: Lang | None = None) -> Result[list[Rounding]]:
    """List an organisation's roundings, the ways an order's grand total can be rounded.

    Every rounding comes back with its ``id`` (the ``rounding_id`` of ``create_order`` and
    ``update_order``), its ``name`` (localised, ``<values><de>Auf 0.05 runden</de><en>Round to
    0.05</en></values>``), ``rounding`` (the amount rounded to, ``0.05`` for five cents),
    ``mode`` (``HALF_UP``, ``UP``, ``DOWN``, ...) and ``account_id``, the account that the
    rounding amount is booked to. CashCtrl creates two in a new organisation, to 0.05 and to 1.00.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        lang: The language asked of upstream, ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``;
            not sent when left out.
    """
    return await _unfiltered_list(org, "rounding/list.json", api.rounding_list, lang)


async def list_sequence_numbers_async(
    org: str, *, lang: Lang | None = None
) -> Result[list[SequenceNumber]]:
    """List an organisation's sequence numbers, the sequences that number its records.

    Every sequence comes back with its ``id`` (the ``sequence_number_id`` of the write tasks and
    the ``sequence_nr_id`` of an order category), its ``name`` (localised, what it numbers:
    ``<values><de>Rechnungen</de><en>Invoices</en></values>``), its ``pattern``
    (``RE-$y$m$d$nd``: ``$y``, ``$m`` and ``$d`` the date, ``$nd``, ``$nm`` and ``$ny`` a number
    that starts again each day, month or year, ``$nn`` one that never does), ``current_value``,
    the pattern filled in for the day of the request (``RE-2612261``), the
    ``current_*_number`` of each counter, the digits each part is written with,
    ``last_increment`` and ``is_skip_existing``, whether a number already in use is skipped.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        lang: The language asked of upstream, ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``;
            not sent when left out.
    """
    return await _unfiltered_list(org, "sequencenumber/list.json", api.sequencenumber_list, lang)


async def list_units_async(org: str, *, lang: Lang | None = None) -> Result[list[Unit]]:
    """List an organisation's units, what its articles and order items are counted in.

    Every unit comes back with its ``id`` (the ``unit_id`` of an order's item and of an article)
    and its ``name``, localised as ``<values><de>Std.</de><en>hrs.</en>...</values>``. CashCtrl
    creates five in a new organisation: minutes, hours, days, pieces and years.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        lang: The language asked of upstream, ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``;
            not sent when left out.
    """
    return await _unfiltered_list(org, "inventory/unit/list.json", api.inventory_unit_list, lang)


async def list_articles_async(
    org: str,
    *,
    query: str | None = None,
    filter: list[Filter] | None = None,
    category_id: int | None = None,
    only_active: bool = False,
    only_cost_centers: bool = False,
    only_notes: bool = False,
    only_restock: bool = False,
    only_with_images: bool = False,
    only_without_category: bool = False,
    sort: str | None = None,
    dir: Direction | None = None,
    start: int = 0,
    limit: int | None = None,
    lang: Lang | None = None,
) -> Result[list[Article]]:
    """List an organisation's articles, the products and services it buys and sells.

    Every article comes back with its ``id`` (the ``inventory_id`` of an order's item), ``nr``,
    ``name`` (localised), ``category_id``, ``unit_id`` (from ``list_units``), ``sales_price``,
    ``last_purchase_price``, ``is_stock_article`` with its ``stock``, and ``is_inactive``. No
    article was observed: the fields are those upstream documents for creating one, each empty
    where the answer lacks it.

    With ``limit``, one page of at most ``limit`` articles from ``start``, one request; without
    it, every matching article from ``start`` on, at most 24 pages of 100: 24 requests, 96 with
    the client's retries, and where upstream counts more the call is refused after its first
    request. ``meta.total`` is upstream's count of all matching articles. MCP agents should pass
    ``limit`` (about 20).

    Args:
        org: A declared organisation name, e.g. ``demo``.
        query: Full-text search, e.g. ``"Schraube"``.
        filter: Filters that must all match, each with ``comparison`` (``eq``, ``like``,
            ``gt`` or ``lt``; ``like`` when left out), ``field`` (a field of
            ``inventory/article/list.json`` as upstream spells it, e.g. ``salesPrice``) and
            ``value`` (a text, or a list of texts of which any may match), e.g.
            ``[{"comparison": "gt", "field": "salesPrice", "value": "100"}]``. Each
            ``comparison`` is checked first and a wrong one is refused.
        category_id: Only the articles of one article category, the ``category_id`` of an
            article, e.g. ``1``. No task lists the article categories.
        only_active: ``true`` to leave out inactive articles.
        only_cost_centers: ``true`` to list only articles with cost centers.
        only_notes: ``true`` to list only articles with notes.
        only_restock: ``true`` to list only articles that need to be restocked.
        only_with_images: ``true`` to list only articles with images.
        only_without_category: ``true`` to list only articles without a category.
        sort: The field to sort by, as the list's ``list.json`` spells it, e.g. ``nr``
            (upstream's default).
        dir: ``ASC`` (upstream's default) or ``DESC``, checked first and a wrong one refused.
        start: The offset of the first article, ``0`` (the default) for the first page;
            for the next, ``start`` plus the number of articles received, e.g. ``20``,
            which can be fewer than ``limit``: never advance by ``limit``. Offset pages
            over a list that changes meanwhile can repeat or skip articles.
        limit: One page of at most this many articles, e.g. ``20``; every article when
            left out, at most 24 pages, about 1 s per 100 articles.
        lang: The language asked of upstream, ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``;
            not sent when left out.
    """
    filters = _check_list_arguments(
        dir=dir, filter=filter, texts={"query": query, "sort": sort}, start=start, limit=limit
    )
    _check_lang(lang)
    arguments: dict[str, Any] = {
        "category_id": category_id,
        "dir": dir,
        "filter": filters,
        "lang": lang,
        "only_active": only_active or None,
        "only_cost_centers": only_cost_centers or None,
        "only_notes": only_notes or None,
        "only_restock": only_restock or None,
        "only_with_images": only_with_images or None,
        "only_without_category": only_without_category or None,
        "query": query,
        "sort": sort,
    }

    async def page(offset: int, size: int) -> Answer[ListResponse[Article]]:
        return await api.inventory_article_list(org, **arguments, start=offset, limit=size)

    articles, total, retrieved_at = await _offset_pages(page, start=start, limit=limit)
    sent = api.inventory_article_list_params(**arguments, start=start, limit=limit)
    meta = _meta(org, "inventory/article/list.json", sent, total=total, retrieved_at=retrieved_at)
    return Result(data=articles, meta=meta)


async def list_certificate_templates_async(
    org: str, *, lang: Lang | None = None
) -> Result[list[CertificateTemplate]]:
    """List an organisation's salary certificate templates, how the form is filled in.

    A setting, no employee's certificate. Every template comes back with its ``id`` (the
    ``certificate_template_id`` of ``create_person`` and ``update_person``), ``name``,
    ``parent_id`` (the template it inherits its form and elements from), ``is_default``,
    ``is_inactive``, ``mail_subject`` and its own ``elements``, ``element_count`` of them: each a
    text or an amount printed on the form, with its ``code`` (``1``, ``13.1.1``), its
    ``description`` (localised), its position ``x`` and ``y`` in centimetres, and ``calculation``
    or ``text``, where a variable such as ``$grossSalarySum`` stands for an employee's value.
    CashCtrl creates five in a new organisation: Form 11 of Switzerland and four that inherit
    from it, one per place of the window and set of languages.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        lang: The language asked of upstream, ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``;
            not sent when left out.
    """
    return await _unfiltered_list(
        org, "salary/certificate/template/list.json", api.salary_certificate_template_list, lang
    )


async def list_insurance_types_async(
    org: str, *, lang: Lang | None = None
) -> Result[list[InsuranceType]]:
    """List an organisation's insurance types, the kinds of insurance on its salaries.

    A setting, no person's insurance. Every type comes back with its ``id`` (the ``type_id`` of an
    insurance contract of ``create_person`` and ``update_person``), its ``name`` and
    ``description``, localised as ``<values><de>BVG</de><en>OPP</en>...</values>``, and its
    ``codes``, each with a ``name`` (``A1``) and a ``description``, none for most types;
    ``codes_csv`` holds their names (``A1, A2, B1``). CashCtrl creates seven in a new
    organisation, AHV and BVG among them.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        lang: The language asked of upstream, ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``;
            not sent when left out.
    """
    return await _unfiltered_list(
        org, "salary/insurance/type/list.json", api.salary_insurance_type_list, lang
    )


def _location(location: Location) -> LocationProjection:
    """A ``location/list.json`` entry without ``iban`` and ``qr_iban`` (sdk-core ADR-0017)."""
    return LocationProjection.project(location)


async def list_locations_async(
    org: str, *, lang: Lang | None = None
) -> Result[list[LocationProjection]]:
    """List an organisation's locations: its headquarters, branches and other sites.

    Every location comes back with its ``id`` (the ``location_id`` of ``create_person``
    and ``update_person``, an employee's workplace), ``name``, ``type`` (``MAIN`` for
    the headquarters, ``BRANCH``, ``STORAGE`` or ``OTHER``), the company name
    ``org_name``, the address (``address``, ``zip``, ``city``, ``canton``, ``country``,
    and ``full_address`` as printed), the contacts (``email``, ``phone_main``, ``url``),
    ``vat_uid``, ``bur_nr``, ``bank_account_id`` (an ``id`` of ``list_bank_accounts``) and
    ``is_inactive``. The bank account numbers ``iban`` and ``qr_iban`` are left out.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        lang: The language asked of upstream, ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``;
            not sent when left out.
    """
    locations = await _unfiltered_list(org, "location/list.json", api.location_list, lang)
    return Result(data=[_location(entry) for entry in locations.data], meta=locations.meta)


async def get_report_tree_async(
    org: str, *, lang: Lang | None = None
) -> Result[list[ReportTreeNode]]:
    """Get an organisation's report tree: its report collections and the reports in them.

    Every top-level node comes back with its children in ``data``. A collection
    (``Jahresbericht``, ``Mehrwertsteuer``, ...) holds report elements; an element, a
    ``leaf``, is one report: its ``element_id`` is the ``element_id`` of
    ``get_report_data``, its ``type`` the kind of report (``BALANCE`` for the balance
    sheet, ``PLS`` for profit and loss, ``OPEN_DEBTORS``, ``VAT_SETTLEMENT``, ...) and
    its ``text`` its name. ``id`` is the tree's own key (``element-1``), not an id other
    tools take. ``meta.total`` is upstream's count of the top-level nodes, not of every
    report. ``get_report_data`` refuses the payroll and people reports among the elements
    (``SALARY_LIST``, ``SETTLEMENT``, ``REVENUE_BY_PERSON``, ...).

    Args:
        org: A declared organisation name, e.g. ``demo``.
        lang: The language asked of upstream, ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``;
            not sent when left out.
    """
    return await _unfiltered_list(org, "report/tree.json", api.report_tree, lang)


_SALARY_PREFIX = "SALARY_"
_REFUSED_TYPES = frozenset({"SETTLEMENT", "WITHHOLDING_TAX_SETTLEMENT", "PEOPLE", "ORG_CHART"})
_PERSON_PART = "PERSON"
_REFUSED_REPORT_RULE = (
    "payroll and people reports, every type that starts with SALARY_ or contains PERSON, "
    "and SETTLEMENT, WITHHOLDING_TAX_SETTLEMENT, PEOPLE and ORG_CHART"
)
"""What ``get_report_data`` refuses, as its refusal states it (sdk-core ADR-0017)."""


def _is_refused_report_type(report_type: str) -> bool:
    """Whether ``get_report_data`` refuses a report of ``report_type``, in any letter case.

    By pattern, so that the documented types the demo tree does not show are refused
    as well: a type that starts with ``SALARY_`` or contains ``PERSON``, or is ``SETTLEMENT``,
    ``WITHHOLDING_TAX_SETTLEMENT``, ``PEOPLE`` or ``ORG_CHART``. Of the 41 types
    ``report/element/create.json`` documents that is 15; ``WITHHOLDING_TAX_RATES``, rates
    and no persons, passes.
    """
    name = report_type.upper()
    return name.startswith(_SALARY_PREFIX) or name in _REFUSED_TYPES or _PERSON_PART in name


def _element_types(nodes: Sequence[ReportTreeNode]) -> dict[int, str | None]:
    """Every element of a report tree, at any depth: its ``element_id`` to its ``type``."""
    types: dict[int, str | None] = {}
    for node in nodes:
        if node.element_id is not None:
            types[node.element_id] = node.type
        types.update(_element_types(node.data))
    return types


async def _report_type(org: str, element_id: int) -> str | None:
    """The type of report element ``element_id`` as the report tree lists it now.

    ``None`` when the tree does not list the element, or lists it without a type: such a
    report is asked of upstream as given, the identifier drop its guard.
    """
    return _element_types(await _tree_now(org)).get(element_id)


async def _tree_now(org: str) -> list[ReportTreeNode]:
    """The organisation's report tree as upstream lists it now, one request.

    An element's ``update.json`` takes ``type`` (``docs/upstream/report.md``), so a report
    can be retyped, and a collection's create or update changes the reports in it; so
    ``get_report_data`` reads the tree before each report and each report file before its
    download, and no tree is kept (https://github.com/xippios/sdk-cashctrl/issues/83).
    """
    answer = await api.report_tree(org)
    return answer.payload.data


def _collections(nodes: Sequence[ReportTreeNode]) -> Iterator[ReportTreeNode]:
    """Every collection of a report tree, at any depth: each node that is no element."""
    for node in nodes:
        if node.element_id is None:
            yield node
        yield from _collections(node.data)


def _refused_types(nodes: Sequence[ReportTreeNode]) -> str:
    """The refused report types among ``nodes`` and their elements, sorted, each once."""
    kinds = {kind for kind in _element_types(nodes).values() if kind is not None}
    return ", ".join(sorted(kind for kind in kinds if _is_refused_report_type(kind)))


def _without_identifiers(value: JsonValue) -> JsonValue:
    """``value`` without a key ``models.is_identifier_key`` names, at any depth.

    ``ssn`` and every name ending in ``iban``, in any letter case (sdk-core ADR-0017), the rule the
    fixture recorder applies.
    """
    if isinstance(value, dict):
        return {
            key: _without_identifiers(item)
            for key, item in value.items()
            if not is_identifier_key(key)
        }
    if isinstance(value, list):
        return [_without_identifiers(item) for item in value]
    return value


def _report(report: ReportData) -> ReportData:
    """``report`` without the identifier keys in its rows, ``summary`` and ``properties``.

    The rows stay upstream's JSON (``JsonValue``); dropping a nested identifier is the
    projection rule's parsing only (sdk-core ADR-0017; ADR-0028, decision 1).
    """
    return ReportData.project(
        report,
        data=[_without_identifiers(row) for row in report.data],
        summary=_without_identifiers(report.summary),
        properties=_without_identifiers(report.properties),
    )


def _check_report_ids(ids: Mapping[str, object]) -> None:
    """Refuse a report's id that is no whole number, before anything is sent.

    ``ids`` names the report, ``{"element_id": 1}`` or ``{"collection_id": 1}``.
    """
    for name, value in ids.items():
        if not _whole(value):
            raise refused(f"{name} must be a whole number, not {value!r}")


def _check_report_period(
    *,
    fiscal_period: object,
    start_date: object,
    end_date: object,
    language: object,
    sort: object,
) -> None:
    """Refuse what a report's call gets wrong, or what upstream would answer for another period.

    A bad argument is refused before anything is sent (sdk-core ADR-0007), the first one
    found.

    ``docs/upstream/report.md``, "Read JSON data": ``fiscalPeriod`` "overrides the
    ``startDate`` and ``endDate`` parameter, as these are derived from the fiscal
    period", so upstream would silently ignore dates given with it: the two forms are
    refused together. The rest is for Python callers, whose arguments nothing else
    validates (the MCP and HTTP adapters refuse a wrong type before the task runs): the
    ids are whole numbers, the dates ``date`` objects (not a ``datetime``, whose text
    would carry a time), ``language`` and ``sort`` strings. One date without the other is
    refused too: upstream answers it for that one day, the opening and the closing balance
    both on it, where the call names a period open at one end; the same date twice asks
    for that day. A start after the end is sent as given, since upstream answers it for
    the dates as sent, the opening balance on the start and the closing balance on the end
    (``docs/upstream/OBSERVED.md``). The same parameters, and so the same checks, are
    those of a report's PDF and Excel file.
    """
    if fiscal_period is not None and not _whole(fiscal_period):
        raise refused(f"fiscal_period must be a whole number, not {fiscal_period!r}")
    for name, value in (("start_date", start_date), ("end_date", end_date)):
        if value is not None and (not isinstance(value, date) or isinstance(value, datetime)):
            raise refused(f"{name} must be a date (YYYY-MM-DD), not {type(value).__name__}")
    for name, value in (("language", language), ("sort", sort)):
        if value is not None and not isinstance(value, str):
            raise refused(f"{name} must be a string, not {type(value).__name__}")
    if fiscal_period is not None and (start_date is not None or end_date is not None):
        raise refused(
            "give fiscal_period or start_date and end_date, not both: upstream derives "
            "the dates from the fiscal period and would ignore the ones given"
        )
    if (start_date is None) != (end_date is None):
        raise refused(
            "give start_date and end_date together, the same date twice for one day: "
            "upstream answers one date alone for that day only"
        )


_TREE_READ = "Only the report tree was read."
"""What a refusal by the report tree says was sent: every report's task reads it first."""
_PERIODS_AND_TREE_READ = "Only the fiscal periods and the report tree were read."
"""The same, for a report's data or file given a fiscal period, which it looks up first."""


def _report_refusal(subject: str, task: str, *, periods_read: bool = False) -> InvalidRequestError:
    """The refusal of a payroll or people report by ``task``: ``subject``, then the rule.

    The report tree is the request such a refusal follows: each report's task reads it
    right before the report (``_tree_now``). ``periods_read`` says that the fiscal periods
    were read before it, as ``get_report_data`` and the report files read them when given a
    fiscal period (``_check_fiscal_period``).
    """
    rule = f"{task} refuses {_REFUSED_REPORT_RULE} (personal data, sdk-core ADR-0017)"
    sent = _PERIODS_AND_TREE_READ if periods_read else _TREE_READ
    return refused(f"{subject}: {rule}", sent=sent)


async def get_report_data_async(
    org: str,
    element_id: int,
    *,
    fiscal_period: int | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    language: str | None = None,
    sort: str | None = None,
    lang: Lang | None = None,
) -> Result[ReportData]:
    """Read one report's data for a period, such as a balance sheet or a profit and loss.

    The report is ``element_id`` of ``get_report_tree``, for ``fiscal_period`` or for
    ``start_date`` to ``end_date``, never both; without either upstream answers for the API
    user's current fiscal period. The data comes back as upstream sends it, since the rows
    differ by report type: ``data``, the rows with their child rows in ``data``, under
    upstream's camelCase names; ``summary``, a totals row some reports send beside them;
    ``properties``, the ``columns`` the report shows among them; and ``total``, the count of
    the top-level rows, which ``meta.total`` repeats. Payroll and people reports are refused,
    and from every other report each key named ``ssn`` or ending in ``iban`` is dropped at any
    depth. One call sends two requests, the report tree and the data, eight with the client's
    retries, and three with ``fiscal_period``, the fiscal periods first, twelve; a refused
    report never its data.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        element_id: The report, an ``element_id`` from ``get_report_tree``, e.g. ``1``.
            A payroll or people report is refused before its data is requested: its
            ``type`` starts with ``SALARY_`` or contains ``PERSON``, or is ``SETTLEMENT``,
            ``WITHHOLDING_TAX_SETTLEMENT``, ``PEOPLE`` or ``ORG_CHART``, as the report tree
            shows it, which each call reads first. The debtor and creditor reports are
            read.
        fiscal_period: The fiscal period, an ``id`` from ``list_fiscal_periods``, e.g.
            ``2``; together with ``start_date`` or ``end_date`` it is refused before
            anything is sent, since upstream derives the dates from the period. The fiscal
            periods are read first, and an id they lack is refused with
            ``InvalidRequestError``.
        start_date: The first day of the report period, ``YYYY-MM-DD``, e.g.
            ``2025-01-01``; given without ``end_date`` it is refused before anything is
            sent, since upstream answers one date alone for that day only.
        end_date: The last day of the report period, ``YYYY-MM-DD``, e.g.
            ``2025-12-31``; the same as ``start_date`` for one day. A start after the end
            is answered for the dates as sent.
        language: The language of the report, e.g. ``en``; upstream lists no values,
            and the language codes ``de``, ``fr``, ``it`` and ``en`` are assumed.
        sort: The column to sort the rows by, a ``dataIndex`` of
            ``properties.columns``, e.g. ``text``.
        lang: The language asked of upstream, ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``;
            not sent when left out. The balance sheet's row texts, its account names among
            them, and its column titles come in German with ``de`` and in English without
            ``lang``, its amounts the same; other languages and reports were not tried, nor
            the report's ``language`` beside it. Sent with the data alone: the fiscal
            periods and the report tree are read without it.
    """
    _check_report_ids({"element_id": element_id})
    _check_report_period(
        fiscal_period=fiscal_period,
        start_date=start_date,
        end_date=end_date,
        language=language,
        sort=sort,
    )
    _check_lang(lang)
    arguments: dict[str, Any] = {
        "end_date": end_date,
        "fiscal_period": fiscal_period,
        "lang": lang,
        "language": language,
        "sort": sort,
        "start_date": start_date,
    }
    await _check_fiscal_period(org, fiscal_period, name="fiscal_period")
    report_type = await _report_type(org, element_id)
    if report_type is not None and _is_refused_report_type(report_type):
        subject = f"report element {element_id} is of type {report_type}"
        raise _report_refusal(subject, "get_report_data", periods_read=fiscal_period is not None)
    sent = api.report_element_data_params(element_id, **arguments)
    answer = await api.report_element_data(org, element_id, **arguments)
    report = _report(answer.payload)
    meta = _meta(
        org, "report/element/data.json", sent, total=report.total, retrieved_at=answer.retrieved_at
    )
    return Result(data=report, meta=meta)


# The file tasks (sdk-core ADR-0040, decision 4), named in BULK_TASKS:
# Python only. Each streams one file to the path its caller gives, through a file wrapper
# and api/_download.py, and returns core's Downloaded; nothing is read into a result.

FileWrapper = Callable[
    [str, Mapping[str, str | int], str | os.PathLike[str]], Awaitable[Downloaded]
]
"""A list export's wrapper: ``org``, the query, ``dest``; the file written."""

_JOURNAL_EXPORTS: Mapping[str, FileWrapper] = {
    "csv": api.journal_list_csv,
    "xlsx": api.journal_list_xlsx,
    "pdf": api.journal_list_pdf,
}
_ACCOUNT_EXPORTS: Mapping[str, FileWrapper] = {
    "csv": api.account_list_csv,
    "xlsx": api.account_list_xlsx,
    "pdf": api.account_list_pdf,
}
_PERSON_EXPORTS: Mapping[str, FileWrapper] = {
    "csv": api.person_list_csv,
    "xlsx": api.person_list_xlsx,
    "pdf": api.person_list_pdf,
    "vcf": api.person_list_vcf,
}
_ORDER_EXPORTS: Mapping[str, FileWrapper] = {
    "csv": api.order_list_csv,
    "xlsx": api.order_list_xlsx,
    "pdf": api.order_list_pdf,
}


async def _export(
    org: str,
    format: str,
    dest: str | os.PathLike[str],
    params: Mapping[str, str | int],
    *,
    path: str,
    wrappers: Mapping[str, FileWrapper],
    notes: Sequence[str],
) -> Result[Downloaded]:
    """One list export: ``format``'s wrapper writes ``dest``; ``meta`` names ``<path>.<format>``."""
    downloaded = await wrappers[format](org, params, dest)
    meta = _meta(org, f"{path}.{format}", params, retrieved_at=downloaded.retrieved_at, notes=notes)
    return Result(data=downloaded, meta=meta)


def _check_ids(ids: object) -> None:
    """``ids`` is a list of at least one order id, each a whole number."""
    if isinstance(ids, str | bytes) or not isinstance(ids, Sequence) or not ids:
        raise refused(f"ids takes a list of at least one order id such as [3], not {ids!r}")
    for item in ids:
        if not _whole(item):
            raise refused(f"ids must be whole numbers, the orders' ids, not {item!r}")


_ORDER_DOCUMENTS: Mapping[str, Callable[..., Awaitable[Downloaded]]] = {
    "pdf": api.order_document_read_pdf,
    "zip": api.order_document_read_zip,
}


async def download_order_document_async(
    org: str,
    ids: list[int],
    *,
    format: OrderDocumentFormat = "pdf",
    dest: str | os.PathLike[str],
    lang: Lang | None = None,
) -> Result[Downloaded]:
    """Download the documents of one or more orders as one PDF, or as a ZIP, at ``dest``.

    The PDF is upstream's order document (``order/document/read.pdf``) as the order's
    recipient gets it: sender and recipient, items and totals, and on an invoice the
    Swiss QR-bill, which may carry the organisation's IBAN or QR-IBAN and the
    recipient's name and address. Several ids give one PDF that holds each order's
    document, or with ``format`` ``zip`` one ZIP file of one PDF each
    (``order/document/read.zip``). The file is streamed to ``dest``, the path the caller
    gives, and is never read into a result, kept in memory or cached; no MCP tool or HTTP
    route serves it (``BULK_TASKS``), so where it goes is the caller's choice. ``data``
    describes it: ``path``, ``bytes``, ``content_type``, ``filename`` and
    ``retrieved_at``. In the PDF an id no order has raises ``NotFoundError`` (upstream
    answers it with HTTP 404), but in the ZIP it does not: upstream answers it with a ZIP at
    HTTP 200 like any other, which is written, so look the ids up in ``list_orders`` first.
    A refusal raises ``RequestRejected``; then nothing is written, and a file already at
    ``dest`` stays as it was.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        ids: The orders' ``id`` as ``list_orders`` gives them, at least one, e.g. ``[3]``
            or ``[3, 4]``; not their numbers ``nr``. Sent comma-separated, as upstream
            takes ``ids``.
        format: ``pdf`` (the default), the documents in one PDF, or ``zip``, one PDF for
            each order in one ZIP file.
        dest: The file to write, e.g. ``"RE-2026-103.pdf"``, in a directory that exists;
            a file there is replaced once the download is complete.
        lang: The language of the documents' texts that upstream writes: ``de``, ``fr``,
            ``it`` or ``en``, e.g. ``de``; upstream's default when left out.
    """
    _check_ids(ids)
    if format not in ORDER_DOCUMENT_FORMATS:
        raise refused(f"format must be {' or '.join(ORDER_DOCUMENT_FORMATS)}, not {format!r}")
    _check_lang(lang)
    params = api.order_document_read_pdf_params(ids, lang)
    downloaded = await _ORDER_DOCUMENTS[format](org, ids, dest, lang=lang)
    endpoint = f"order/document/read.{format}"
    meta = _meta(org, endpoint, params, retrieved_at=downloaded.retrieved_at)
    return Result(data=downloaded, meta=meta)


async def download_journal_entries_async(
    org: str,
    format: ExportFormat,
    *,
    dest: str | os.PathLike[str],
    fiscal_period_id: int | None = None,
    account_id: int | None = None,
    associate_id: int | None = None,
    query: str | None = None,
    filter: list[Filter] | None = None,
    columns: list[str] | None = None,
    only_collective: bool = False,
    only_cost_centers: bool = False,
    only_imported: bool = False,
    only_manual: bool = False,
    only_notes: bool = False,
    only_purchase: bool = False,
    only_salary: bool = False,
    only_sales: bool = False,
    only_untaxed: bool = False,
    sort: str | None = None,
    dir: Direction | None = None,
    start: int | None = None,
    limit: int | None = None,
    lang: Lang | None = None,
) -> Result[Downloaded]:
    """Download an organisation's journal entries as a CSV, Excel or PDF file at ``dest``.

    The file is upstream's export of the journal list (``journal/list.csv``,
    ``list.xlsx`` or ``list.pdf``) with the filters of ``list_journal_entries``, in the
    columns upstream chooses or those ``columns`` names. It is streamed to ``dest``, the
    path the caller gives, and is never read into a result, kept in memory or cached;
    no MCP tool or HTTP route serves it (``BULK_TASKS``). ``data`` describes the file:
    ``path``, ``bytes``, ``content_type``, ``filename`` and ``retrieved_at``.

    ``limit`` is sent as given, but upstream's CSV file held every entry of 2025 with
    ``limit`` 5 sent (``docs/upstream/OBSERVED.md``), so neither ``limit`` nor its absence
    is known to bound the file, and ``meta.notes`` says nothing of it
    (https://github.com/xippios/sdk-cashctrl/issues/183). Pass ``fiscal_period_id`` for a
    reproducible file; without it upstream uses the API user's current period, as
    ``meta.notes`` says.
    A refusal (HTTP 200 with
    ``success: false``) raises ``RequestRejected`` and writes nothing, and a file
    already at ``dest`` stays as it was. Arguments upstream would ignore are refused
    before anything is sent, as by ``list_journal_entries``. One call sends one request,
    four with the client's retries, and two with ``fiscal_period_id``, the fiscal periods
    first, eight.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        format: The file: ``csv``, ``xlsx`` (Excel) or ``pdf``.
        dest: The file to write, e.g. ``"journal-2025.csv"``, in a directory that exists;
            a file there is replaced once the export is complete.
        fiscal_period_id: The fiscal period, an ``id`` from ``list_fiscal_periods``, e.g. ``2``; the
            API user's current period when left out. The fiscal periods are read first, and an
            id they lack is refused with ``InvalidRequestError``.
        account_id: Only the entries that book to one account, an ``id`` from
            ``list_accounts`` (not the account number), e.g. ``3``.
        associate_id: Only the entries that name one person, an ``id`` from
            ``list_persons``, e.g. ``8``.
        query: Full-text search, e.g. ``"Miete"``.
        filter: Filters that must all match, as ``list_journal_entries`` takes them, e.g.
            ``[{"comparison": "eq", "field": "reference", "value": "RE-2025-003"}]``.
        columns: The columns of the file, field names of ``journal/list.json`` as upstream
            spells them, e.g. ``["dateAdded", "title", "amount"]``; upstream's own when
            left out, and a name it does not know left out of the file.
        only_collective: ``True`` for collective entries only.
        only_cost_centers: ``True`` for entries with cost centers only.
        only_imported: ``True`` for imported entries only.
        only_manual: ``True`` for manual entries only.
        only_notes: ``True`` for entries with notes only.
        only_purchase: ``True`` for entries booked by purchase orders only.
        only_salary: ``True`` for salary entries only.
        only_sales: ``True`` for entries booked by sales orders only.
        only_untaxed: ``True`` for untaxed entries only.
        sort: The field to sort by, as the list's ``list.json`` spells it, e.g.
            ``dateAdded`` (upstream's default); upstream ignores one it does not know.
        dir: ``DESC`` (upstream's default) or ``ASC``.
        start: The offset of the first entry, e.g. ``100``; upstream's default is 0.
        limit: Sent as ``limit``, e.g. ``500``, "the number of entries to retrieve" by
            upstream's documentation, default 100, which the CSV file did not keep to.
        lang: The language of the file's labels and texts that upstream writes: ``de``,
            ``fr``, ``it`` or ``en``, e.g. ``de``; upstream's default when left out.
    """
    filters = _check_list_arguments(
        dir=dir,
        filter=filter,
        texts={"query": query, "sort": sort},
        choices={"format": (format, EXPORT_FORMATS)},
        start=0 if start is None else start,
        limit=limit,
        columns=columns,
    )
    _check_lang(lang)
    _check_period_id(fiscal_period_id)
    check_dest(dest, source=SOURCE)
    await _check_fiscal_period(org, fiscal_period_id)
    params = api.journal_list_params(
        account_id=account_id,
        associate_id=associate_id,
        dir=dir,
        filter=filters,
        fiscal_period_id=fiscal_period_id,
        only_collective=only_collective or None,
        only_cost_centers=only_cost_centers or None,
        only_imported=only_imported or None,
        only_manual=only_manual or None,
        only_notes=only_notes or None,
        only_purchase=only_purchase or None,
        only_salary=only_salary or None,
        only_sales=only_sales or None,
        only_untaxed=only_untaxed or None,
        query=query,
        sort=sort,
        start=start,
        limit=limit,
    )
    query_sent = api.export_params(params, columns, lang)
    return await _export(
        org,
        format,
        dest,
        query_sent,
        path="journal/list",
        wrappers=_JOURNAL_EXPORTS,
        notes=_period_notes(fiscal_period_id),
    )


async def download_accounts_async(
    org: str,
    format: ExportFormat,
    *,
    dest: str | os.PathLike[str],
    query: str | None = None,
    filter: list[Filter] | None = None,
    columns: list[str] | None = None,
    category_id: int | None = None,
    fiscal_period_id: int | None = None,
    only_active: bool = False,
    only_cost_centers: bool = False,
    only_notes: bool = False,
    sort: str | None = None,
    dir: Direction | None = None,
    lang: Lang | None = None,
) -> Result[Downloaded]:
    """Download an organisation's accounts, its chart of accounts, as a CSV, Excel or PDF.

    The file is upstream's export of the account list (``account/list.csv``,
    ``list.xlsx`` or ``list.pdf``) with the filters of ``list_accounts``, balances
    included, in the columns upstream chooses or those ``columns`` names; every matching
    account is in it, since the export, like the list, documents no ``limit``. It is
    streamed to ``dest``, the path the caller gives, and is never read into a result,
    kept in memory or cached; no MCP tool or HTTP route serves it (``BULK_TASKS``).
    ``data`` describes the file: ``path``, ``bytes``, ``content_type``, ``filename`` and
    ``retrieved_at``. A refusal (HTTP 200 with ``success: false``) raises
    ``RequestRejected`` and writes nothing, and a file already at ``dest`` stays as it
    was. Arguments upstream would ignore are refused before anything is sent, as by
    ``list_accounts``. One call sends one request, four with the client's retries, and two
    with ``fiscal_period_id``, the fiscal periods first, eight.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        format: The file: ``csv``, ``xlsx`` (Excel) or ``pdf``.
        dest: The file to write, e.g. ``"accounts-2025.xlsx"``, in a directory that
            exists; a file there is replaced once the export is complete.
        query: Full-text search, e.g. ``"Finanz"``.
        filter: Filters that must all match, as ``list_accounts`` takes them, e.g.
            ``[{"comparison": "eq", "field": "number", "value": "1020"}]``.
        columns: The columns of the file, field names of ``account/list.json`` as upstream
            spells them, e.g. ``["number", "name", "endAmount"]``; upstream's own when
            left out, and a name it does not know left out of the file.
        category_id: Only the accounts of one account category, e.g. ``1``.
        fiscal_period_id: The fiscal period whose balances the file shows, an ``id`` from
            ``list_fiscal_periods``, e.g. ``2``; the current one when left out, as ``meta.notes``
            then says. The fiscal periods are read first, and an id they lack is refused with
            ``InvalidRequestError``.
        only_active: ``True`` to leave out inactive accounts.
        only_cost_centers: ``True`` to export only accounts with cost centers.
        only_notes: ``True`` to export only accounts with notes.
        sort: The field to sort by, as the list's ``list.json`` spells it, e.g.
            ``number`` (upstream's default) or ``name``; upstream ignores one it does not know.
        dir: ``ASC`` (upstream's default) or ``DESC``.
        lang: The language of the file's labels and texts that upstream writes: ``de``,
            ``fr``, ``it`` or ``en``, e.g. ``de``; upstream's default when left out.
    """
    filters = _check_list_arguments(
        dir=dir,
        filter=filter,
        texts={"query": query, "sort": sort},
        choices={"format": (format, EXPORT_FORMATS)},
        columns=columns,
    )
    _check_lang(lang)
    _check_period_id(fiscal_period_id)
    check_dest(dest, source=SOURCE)
    await _check_fiscal_period(org, fiscal_period_id)
    params = api.account_list_params(
        category_id=category_id,
        dir=dir,
        filter=filters,
        fiscal_period_id=fiscal_period_id,
        only_active=only_active or None,
        only_cost_centers=only_cost_centers or None,
        only_notes=only_notes or None,
        query=query,
        sort=sort,
    )
    query_sent = api.export_params(params, columns, lang)
    return await _export(
        org,
        format,
        dest,
        query_sent,
        path="account/list",
        wrappers=_ACCOUNT_EXPORTS,
        notes=_period_notes(fiscal_period_id),
    )


async def download_persons_async(
    org: str,
    format: PersonExportFormat,
    *,
    dest: str | os.PathLike[str],
    query: str | None = None,
    filter: list[Filter] | None = None,
    columns: list[str] | None = None,
    category_id: int | None = None,
    only_active: bool = False,
    only_customers: bool = False,
    only_vendors: bool = False,
    only_employees: bool = False,
    only_insurances: bool = False,
    only_families: bool = False,
    only_notes: bool = False,
    only_with_images: bool = False,
    only_without_category: bool = False,
    only_without_role: bool = False,
    sort: str | None = None,
    dir: Direction | None = None,
    start: int | None = None,
    limit: int | None = None,
    lang: Lang | None = None,
) -> Result[Downloaded]:
    """Download an organisation's persons, its customers, vendors and contacts, as a file.

    The file is upstream's export of the people list (``person/list.csv``, ``list.xlsx``,
    ``list.pdf``, or the vCard file ``list.vcf``) with the filters of ``list_persons``.
    A vCard is served whatever it holds: a card carries the IBAN of a person's bank account,
    as ``X-CASHCTRL-IBAN``, which no ``columns`` keeps out, though not the AHV number
    (``docs/upstream/OBSERVED.md``), so where it goes is the caller's choice (sdk-core
    ADR-0017). Without ``columns`` it sends
    none, and the file holds upstream's default columns: ten, named by labels in the
    organisation's language (``No.``, ``Name``, ``E-Mail Work``, ``Phone Work``,
    ``Address``, ``Zip``, ``Location``, ``Country``, ``Attachments``, ``Notes``), none
    of them ``ssn`` or an ``iban``, as ``docs/upstream/OBSERVED.md`` records. For the
    fields ``list_persons`` returns, pass ``columns=list(PERSON_COLUMNS)``. A column
    ``columns`` names
    is exported as named: a caller that names ``ssn``, ``iban`` or ``qrIban`` fetches
    them deliberately and gets them in the file (sdk-core ADR-0017). The file is streamed to
    ``dest``, the path the caller gives, and is never read into a result, kept in memory
    or cached; no MCP tool or HTTP route serves it (``BULK_TASKS``). ``data`` describes
    it: ``path``, ``bytes``, ``content_type``, ``filename`` and ``retrieved_at``.

    ``limit`` is sent as given, but upstream's Excel file and vCards held twelve persons
    with ``limit`` 2 sent (``docs/upstream/OBSERVED.md``), so neither ``limit`` nor its
    absence is known to bound the file, and ``meta.notes`` says nothing of it
    (https://github.com/xippios/sdk-cashctrl/issues/183). A refusal (HTTP 200 with
    ``success: false``) raises ``RequestRejected`` and writes nothing, and a file already
    at ``dest`` stays as it was. Arguments upstream would ignore are refused before
    anything is sent, as by ``list_persons``.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        format: The file: ``csv``, ``xlsx`` (Excel), ``pdf`` or ``vcf`` (vCard, which
            carries the IBAN of a person's bank account).
        dest: The file to write, e.g. ``"customers.csv"``, in a directory that exists; a
            file there is replaced once the export is complete.
        query: Full-text search, e.g. ``"Muster"``.
        filter: Filters that must all match, as ``list_persons`` takes them, e.g.
            ``[{"comparison": "eq", "field": "city", "value": "Basel"}]``.
        columns: The columns of the file, field names of ``person/list.json`` as upstream
            spells them, e.g. ``["nr", "name", "city"]``; upstream's default columns
            when left out, without ``ssn`` and ``iban``, and a name it does not know left
            out of the file.
        category_id: Only the persons of one person category, e.g. ``1``.
        only_active: ``True`` to leave out inactive persons.
        only_customers: ``True`` for customers only.
        only_vendors: ``True`` for vendors only.
        only_employees: ``True`` for employees only.
        only_insurances: ``True`` for insurances only.
        only_families: ``True`` for families only.
        only_notes: ``True`` for persons with notes only.
        only_with_images: ``True`` for persons with images only.
        only_without_category: ``True`` for persons without a category only.
        only_without_role: ``True`` for persons without a role only.
        sort: The field to sort by, as the list's ``list.json`` spells it, e.g.
            ``name`` (upstream's default) or ``nr``; upstream ignores one it does not know.
        dir: ``ASC`` (upstream's default) or ``DESC``.
        start: The offset of the first person, e.g. ``100``; upstream's default is 0.
        limit: Sent as ``limit``, e.g. ``500``, "the number of entries to retrieve" by
            upstream's documentation, which the files did not keep to.
        lang: The language of the file's labels and texts that upstream writes: ``de``,
            ``fr``, ``it`` or ``en``, e.g. ``de``; upstream's default when left out.
    """
    filters = _check_list_arguments(
        dir=dir,
        filter=filter,
        texts={"query": query, "sort": sort},
        choices={"format": (format, PERSON_EXPORT_FORMATS)},
        start=0 if start is None else start,
        limit=limit,
        columns=columns,
    )
    _check_lang(lang)
    params = api.person_list_params(
        category_id=category_id,
        dir=dir,
        filter=filters,
        only_active=only_active or None,
        only_customers=only_customers or None,
        only_employees=only_employees or None,
        only_families=only_families or None,
        only_insurances=only_insurances or None,
        only_notes=only_notes or None,
        only_vendors=only_vendors or None,
        only_with_images=only_with_images or None,
        only_without_category=only_without_category or None,
        only_without_role=only_without_role or None,
        query=query,
        sort=sort,
        start=start,
        limit=limit,
    )
    default = PERSON_DEFAULT_COLUMNS if columns is None else columns
    query_sent = api.export_params(params, default, lang)
    return await _export(
        org,
        format,
        dest,
        query_sent,
        path="person/list",
        wrappers=_PERSON_EXPORTS,
        notes=[],
    )


async def download_orders_async(
    org: str,
    format: ExportFormat,
    *,
    dest: str | os.PathLike[str],
    type: OrderType | None = None,
    fiscal_period_id: int | None = None,
    query: str | None = None,
    filter: list[Filter] | None = None,
    columns: list[str] | None = None,
    category_id: int | None = None,
    status_id: int | None = None,
    person_id: int | None = None,
    group_id: int | None = None,
    only_open: bool = False,
    only_overdue: bool = False,
    only_cost_centers: bool = False,
    only_notes: bool = False,
    sort: str | None = None,
    dir: Direction | None = None,
    start: int | None = None,
    limit: int | None = None,
    lang: Lang | None = None,
) -> Result[Downloaded]:
    """Download an organisation's orders (offers, invoices and the like) as a file.

    The file is upstream's export of the order list (``order/list.csv``, ``list.xlsx``
    or ``list.pdf``) with the filters of ``list_orders``, in the columns upstream
    chooses or those ``columns`` names; without ``type`` it holds both types, as the
    list does. It is streamed to ``dest``, the path the caller gives, and is never read
    into a result, kept in memory or cached; no MCP tool or HTTP route serves it
    (``BULK_TASKS``). ``data`` describes the file: ``path``, ``bytes``,
    ``content_type``, ``filename`` and ``retrieved_at``.

    ``limit`` is sent as given, but upstream's CSV and Excel file held six orders with
    ``limit`` 2 sent (``docs/upstream/OBSERVED.md``), so neither ``limit`` nor its absence
    is known to bound the file, and ``meta.notes`` says nothing of it
    (https://github.com/xippios/sdk-cashctrl/issues/183). Pass ``fiscal_period_id`` for a
    reproducible file; without it upstream uses the API user's current period, as
    ``meta.notes`` says. A refusal (HTTP 200 with ``success: false``) raises
    ``RequestRejected`` and writes nothing, and a file already at ``dest`` stays as it was.
    Arguments upstream would ignore are refused before anything is sent, as by
    ``list_orders``. One call sends one request, four with the client's retries, and two
    with ``fiscal_period_id``, the fiscal periods first, eight.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        format: The file: ``csv``, ``xlsx`` (Excel) or ``pdf``.
        dest: The file to write, e.g. ``"invoices-2026.pdf"``, in a directory that
            exists; a file there is replaced once the export is complete.
        type: ``SALES`` or ``PURCHASE``; both when left out.
        fiscal_period_id: The fiscal period, an ``id`` from ``list_fiscal_periods``, e.g. ``1``; the
            API user's current period when left out. The fiscal periods are read first, and an
            id they lack is refused with ``InvalidRequestError``.
        query: Full-text search, e.g. ``"Büromöbel"``.
        filter: Filters that must all match, as ``list_orders`` takes them, e.g.
            ``[{"comparison": "eq", "field": "nr", "value": "RE-2026-101"}]``.
        columns: The columns of the file, field names of ``order/list.json`` as upstream
            spells them, e.g. ``["nr", "date", "total"]``; upstream's own when left out,
            and a name it does not know left out of the file.
        category_id: Only the orders of one order category, e.g. ``4``.
        status_id: Only the orders in one status, e.g. ``12``.
        person_id: Only the orders of one person, an ``id`` from ``list_persons``,
            e.g. ``10``.
        group_id: Only the orders of one order group (dossier), the ``group_id`` of an
            order from ``list_orders``, e.g. ``3``, since upstream documents no list of
            groups.
        only_open: ``True`` for open orders only (a status like Open, not Paid).
        only_overdue: ``True`` for orders past their due date only.
        only_cost_centers: ``True`` for orders with cost centers only.
        only_notes: ``True`` for orders with notes only.
        sort: The field to sort by, as the list's ``list.json`` spells it, e.g.
            ``date`` (upstream's default) or ``nr``; upstream ignores one it does not know.
        dir: ``DESC`` (upstream's default) or ``ASC``.
        start: The offset of the first order, e.g. ``100``; upstream's default is 0.
        limit: Sent as ``limit``, e.g. ``500``, "the number of entries to retrieve" by
            upstream's documentation, which the files did not keep to.
        lang: The language of the file's labels and texts that upstream writes: ``de``,
            ``fr``, ``it`` or ``en``, e.g. ``de``; upstream's default when left out.
    """
    filters = _check_list_arguments(
        dir=dir,
        filter=filter,
        texts={"query": query, "sort": sort},
        choices={"type": (type, ORDER_TYPES), "format": (format, EXPORT_FORMATS)},
        start=0 if start is None else start,
        limit=limit,
        columns=columns,
    )
    _check_lang(lang)
    _check_period_id(fiscal_period_id)
    check_dest(dest, source=SOURCE)
    await _check_fiscal_period(org, fiscal_period_id)
    params = api.order_list_params(
        category_id=category_id,
        dir=dir,
        filter=filters,
        fiscal_period_id=fiscal_period_id,
        group_id=group_id,
        only_cost_centers=only_cost_centers or None,
        only_notes=only_notes or None,
        only_open=only_open or None,
        only_overdue=only_overdue or None,
        person_id=person_id,
        query=query,
        sort=sort,
        status_id=status_id,
        type=type,
        start=start,
        limit=limit,
    )
    query_sent = api.export_params(params, columns, lang)
    return await _export(
        org,
        format,
        dest,
        query_sent,
        path="order/list",
        wrappers=_ORDER_EXPORTS,
        notes=_period_notes(fiscal_period_id),
    )


ReportFileWrapper = Callable[..., Awaitable[Downloaded]]
"""A report file's wrapper: ``org``, the report's id, ``dest``, then the period by name."""

_ELEMENT_FILES: Mapping[str, ReportFileWrapper] = {
    "pdf": api.report_element_download_pdf,
    "xlsx": api.report_element_download_xlsx,
    "csv": api.report_element_download_csv,
    "xml": api.report_element_download_xml,
}
_COLLECTION_FILES: Mapping[str, ReportFileWrapper] = {
    "pdf": api.report_collection_download_pdf,
    "xlsx": api.report_collection_download_xlsx,
    "csv": api.report_collection_download_csv,
}
_SYSTEM_UNMARKED = (
    "the report tree marks no collection as the system collection the annual report "
    "prints, so its reports cannot be checked"
)
"""Why ``download_annual_report`` refuses a tree without its collection: it fails closed."""


def _check_report_file(
    format: object,
    ids: Mapping[str, object],
    period: Mapping[str, Any],
    formats: tuple[str, ...] = REPORT_FORMATS,
) -> None:
    """Refuse a report file's ``ids``, its ``format`` or its ``period`` before anything is sent.

    In the order of the arguments, the first problem found; ``format`` is one of
    ``formats``, an element's or a collection's. ``period`` holds ``fiscal_period``,
    ``start_date``, ``end_date``, ``language`` and ``sort``, the parameters
    ``get_report_data`` takes and checks.
    """
    _check_report_ids(ids)
    if format not in formats:
        raise refused(f"format must be {', '.join(formats[:-1])} or {formats[-1]}, not {format!r}")
    _check_report_period(**period)


async def download_report_async(
    org: str,
    element_id: int,
    format: ReportFormat,
    *,
    dest: str | os.PathLike[str],
    fiscal_period: int | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    language: str | None = None,
    sort: str | None = None,
) -> Result[Downloaded]:
    """Download one report, such as a balance sheet, as a PDF, Excel, CSV or XML file.

    The file is upstream's ``report/element/download.pdf``, ``download.xlsx``,
    ``download.csv`` or ``download.xml`` of the element ``element_id`` of
    ``get_report_tree``, for the fiscal period
    ``fiscal_period`` or for ``start_date`` to ``end_date``, as ``get_report_data`` takes
    them. It is streamed to ``dest``, the path the caller gives, and is never read into
    a result, kept in memory or cached; no MCP tool or HTTP route serves it
    (``BULK_TASKS``). ``data`` describes the file: ``path``, ``bytes``,
    ``content_type``, ``filename`` (upstream's, e.g. ``Balance 2025.pdf``) and
    ``retrieved_at``.

    It refuses payroll and people reports as ``get_report_data`` does, by the type the
    report tree shows, read right before the download, in every format. The file is
    upstream's rendering, and no key is dropped from a file: the identifier drop of
    ``get_report_data`` cannot reach into a PDF, a workbook or a CSV file. Upstream offers
    the XML "only where an XML representation exists (e.g. the VAT settlement report)" and
    validates it, so ``xml`` may raise ``RequestRejected`` with its validation errors;
    upstream answered the demo organisation's VAT settlement with a server error instead,
    ``UpstreamError`` after the client's retries (``docs/upstream/OBSERVED.md``). An
    element the tree does not list is asked of upstream as given: an id no report has raises
    ``NotFoundError`` (HTTP 404), a refusal ``RequestRejected``;
    either way nothing is written, and a file already at ``dest`` stays as it was.

    One call sends two requests, the report tree and the file, eight with the client's retries,
    and three with ``fiscal_period``, the fiscal periods first, twelve.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        element_id: The report, an ``element_id`` from ``get_report_tree``, e.g. ``1``.
        format: The file: ``pdf``, ``xlsx`` (Excel), ``csv`` or ``xml``, which only a
            report such as the VAT settlement has.
        dest: The file to write, e.g. ``"balance-2025.pdf"``, in a directory that exists;
            a file there is replaced once the download is complete.
        fiscal_period: The fiscal period, an ``id`` from ``list_fiscal_periods``, e.g.
            ``2``; not together with ``start_date`` or ``end_date``. The fiscal periods are
            read first, and an id they lack is refused with ``InvalidRequestError``.
        start_date: The first day of the report period, e.g. ``2025-01-01``; without
            ``end_date`` it is refused before anything is sent, as by ``get_report_data``.
        end_date: The last day of the report period, e.g. ``2025-12-31``; the same as
            ``start_date`` for one day.
        language: The language of the report, e.g. ``en``; upstream lists no values.
        sort: The column to sort the rows by, e.g. ``text``.
    """
    period: dict[str, Any] = {
        "end_date": end_date,
        "fiscal_period": fiscal_period,
        "language": language,
        "sort": sort,
        "start_date": start_date,
    }
    _check_report_file(format, {"element_id": element_id}, period)
    check_dest(dest, source=SOURCE)
    await _check_fiscal_period(org, fiscal_period, name="fiscal_period")
    report_type = await _report_type(org, element_id)
    if report_type is not None and _is_refused_report_type(report_type):
        subject = f"report element {element_id} is of type {report_type}"
        raise _report_refusal(subject, "download_report", periods_read=fiscal_period is not None)
    downloaded = await _ELEMENT_FILES[format](org, element_id, dest, **period)
    sent = api.report_element_data_params(element_id, **period)
    endpoint = f"report/element/download.{format}"
    meta = _meta(org, endpoint, sent, retrieved_at=downloaded.retrieved_at)
    return Result(data=downloaded, meta=meta)


async def download_report_collection_async(
    org: str,
    collection_id: int,
    format: ReportCollectionFormat,
    *,
    dest: str | os.PathLike[str],
    fiscal_period: int | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    language: str | None = None,
    sort: str | None = None,
) -> Result[Downloaded]:
    """Download a report collection, its reports in one PDF, Excel or ZIP file, at ``dest``.

    A collection of ``get_report_tree``, such as ``Jahresbericht`` (the balance sheet and
    the profit and loss), is one document of the reports in it: upstream's
    ``report/collection/download.pdf``, ``download.xlsx`` with a worksheet for each
    report, or ``download.csv``, a ZIP file of one CSV file for each report, for the fiscal
    period ``fiscal_period`` or for ``start_date`` to
    ``end_date``. It is streamed to ``dest``, the path the caller gives, and is never
    read into a result, kept in memory or cached; no MCP tool or HTTP route serves it
    (``BULK_TASKS``). ``data`` describes the file: ``path``, ``bytes``,
    ``content_type``, ``filename`` and ``retrieved_at``.

    It refuses payroll and people reports as ``get_report_data`` does: a collection that
    holds one, by the types the report tree shows, read right before the download, is
    refused whole. The file is upstream's rendering, and no key is dropped from a file.
    A collection the tree does not list is asked of upstream as given: an id no
    collection has raises ``NotFoundError`` (HTTP 404), a
    refusal ``RequestRejected``; either way nothing is written, and a file already at
    ``dest`` stays as it was.

    One call sends two requests, the report tree and the file, eight with the client's retries,
    and three with ``fiscal_period``, the fiscal periods first, twelve.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        collection_id: The collection, the ``collection_id`` of a node of
            ``get_report_tree`` that has no ``element_id``, e.g. ``1``.
        format: The file: ``pdf``, ``xlsx`` (Excel) or ``csv``, a ZIP of CSV files.
        dest: The file to write, e.g. ``"annual-2025.pdf"``, in a directory that exists;
            a file there is replaced once the download is complete.
        fiscal_period: The fiscal period, an ``id`` from ``list_fiscal_periods``, e.g.
            ``2``; not together with ``start_date`` or ``end_date``. The fiscal periods are
            read first, and an id they lack is refused with ``InvalidRequestError``.
        start_date: The first day of the report period, e.g. ``2025-01-01``; without
            ``end_date`` it is refused before anything is sent, as by ``get_report_data``.
        end_date: The last day of the report period, e.g. ``2025-12-31``; the same as
            ``start_date`` for one day.
        language: The language of the reports, e.g. ``en``; upstream lists no values.
        sort: The column to sort the rows by, e.g. ``text``.
    """
    period: dict[str, Any] = {
        "end_date": end_date,
        "fiscal_period": fiscal_period,
        "language": language,
        "sort": sort,
        "start_date": start_date,
    }
    _check_report_file(format, {"collection_id": collection_id}, period, REPORT_COLLECTION_FORMATS)
    check_dest(dest, source=SOURCE)
    await _check_fiscal_period(org, fiscal_period, name="fiscal_period")
    tree = await _tree_now(org)
    held = [node for node in _collections(tree) if node.collection_id == collection_id]
    kinds = _refused_types(held)
    if kinds:
        subject = f"report collection {collection_id} holds reports of the types {kinds}"
        raise _report_refusal(
            subject, "download_report_collection", periods_read=fiscal_period is not None
        )
    downloaded = await _COLLECTION_FILES[format](org, collection_id, dest, **period)
    sent = api.report_collection_params(collection_id, **period)
    endpoint = f"report/collection/download.{format}"
    meta = _meta(org, endpoint, sent, retrieved_at=downloaded.retrieved_at)
    return Result(data=downloaded, meta=meta)


async def download_annual_report_async(
    org: str,
    *,
    dest: str | os.PathLike[str],
    fiscal_period_id: int | None = None,
    lang: Lang | None = None,
) -> Result[Downloaded]:
    """Download the annual report of a fiscal period as a PDF file at ``dest``.

    The file is upstream's ``report/collection/download_annualreport.pdf``, by default
    the balance sheet and the profit and loss: the PDF of the collection the report tree
    marks ``is_system`` (``Jahresbericht``), the same file but for its creation time. It is
    streamed to ``dest``, the path the caller gives,
    and is never read into a result, kept in memory or cached; no MCP tool or HTTP route
    serves it (``BULK_TASKS``). ``data`` describes the file: ``path``, ``bytes``,
    ``content_type``, ``filename`` and ``retrieved_at``.

    It refuses payroll and people reports as ``get_report_data`` does: when that
    collection holds one, by the types the report tree shows, read right before the
    download, or when the tree marks no collection system, so that what the report
    holds cannot be checked. The file is upstream's rendering, and no key is dropped
    from a file. Upstream answers an id no fiscal period has with the API user's current
    period's report, so a ``fiscal_period_id`` that ``list_fiscal_periods`` lacks is
    refused before the download, with ``InvalidRequestError``; without one, upstream
    answers for the current period, as ``meta.notes`` then says. Upstream's refusal raises
    ``RequestRejected``; nothing is written then, and a
    file already at ``dest`` stays as it was.

    One call sends two requests, the report tree and the file, eight with the client's
    retries, and three with ``fiscal_period_id``, the fiscal periods between them, twelve.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        dest: The PDF to write, e.g. ``"annual-report-2025.pdf"``, in a directory that
            exists; a file there is replaced once the download is complete.
        fiscal_period_id: The fiscal period, an ``id`` from ``list_fiscal_periods``,
            e.g. ``2``; the API user's current period when left out.
        lang: The language of the report's titles and labels that upstream writes:
            ``de``, ``fr``, ``it`` or ``en``, e.g. ``de``; upstream's default when left
            out. Sent with the file alone: the report tree and the fiscal periods are read
            without it.
    """
    _check_period_id(fiscal_period_id)
    _check_lang(lang)
    check_dest(dest, source=SOURCE)
    system = [node for node in _collections(await _tree_now(org)) if node.is_system]
    if not system:
        raise _report_refusal(_SYSTEM_UNMARKED, "download_annual_report")
    kinds = _refused_types(system)
    if kinds:
        names = ", ".join(str(node.collection_id) for node in system)
        subject = f"the annual report, report collection {names}, holds reports of the types"
        raise _report_refusal(f"{subject} {kinds}", "download_annual_report")
    await _check_fiscal_period(org, fiscal_period_id, sent=_TREE_AND_PERIODS_READ)
    downloaded = await api.report_collection_download_annualreport(
        org, dest, fiscal_period_id=fiscal_period_id, lang=lang
    )
    named = {"fiscalPeriodId": fiscal_period_id, "lang": lang}
    sent = {name: value for name, value in named.items() if value is not None}
    endpoint = "report/collection/download_annualreport.pdf"
    meta = _meta(
        org,
        endpoint,
        sent,
        retrieved_at=downloaded.retrieved_at,
        notes=_period_notes(fiscal_period_id),
    )
    return Result(data=downloaded, meta=meta)


_TREE_AND_PERIODS_READ = "Only the report tree and the fiscal periods were read."
_PERIODS_READ = "Only the fiscal periods were read."
LISTED = 20
"""The most ids of one list a refusal names before how many more (conventions §5)."""


async def _check_fiscal_period(
    org: str,
    fiscal_period_id: int | None,
    *,
    name: str = "fiscal_period_id",
    sent: str = _PERIODS_READ,
) -> None:
    """Refuse a fiscal period's id that ``fiscalperiod/list.json`` lacks, one request.

    Without an id nothing is read. Every task that takes a fiscal period looks a given one
    up here before its own request (https://github.com/xippios/sdk-cashctrl/issues/185,
    https://github.com/xippios/sdk-cashctrl/issues/204): each operation sent an id that no
    fiscal period has answers it under HTTP 200, not with a refusal, the lists and a report's
    data as they answer no period, for the current one, and a report's files with a file
    (``docs/upstream/OBSERVED.md``, https://github.com/xippios/sdk-cashctrl/issues/82,
    https://github.com/xippios/sdk-cashctrl/issues/148); the list files, whose own answer no
    probe showed, are checked as their lists are. ``name`` is the argument as the
    task takes it, ``fiscal_period`` for a report's data and files, which read the periods
    before the report tree, so that an unknown one is refused after one request. ``sent``
    says what was read before the refusal: the annual report reads the tree first, to find
    its system collection. The refusal names the list task's MCP tool and at most
    ``LISTED`` ids, then how many more, since an organisation's periods are not the
    package's to count (https://github.com/xippios/sdk-cashctrl/issues/189,
    https://github.com/xippios/sdk-cashctrl/issues/190).
    """
    if fiscal_period_id is None:
        return
    answer = await api.fiscalperiod_list(org)
    ids = sorted(period.id for period in answer.payload.data)
    if fiscal_period_id not in ids:
        listed = ", ".join(str(known) for known in ids[:LISTED]) or "none"
        if len(ids) > LISTED:
            listed = f"{listed} and {len(ids) - LISTED} more"
        raise refused(
            f"{name} {fiscal_period_id} names no fiscal period: list_fiscal_periods "
            f"(over MCP, the tool cashctrl_list_fiscal_periods) lists {listed}",
            sent=sent,
        )


LIST_ORGANISATIONS_DOC = """List the organisations this server can reach, by name.

On a server that serves every declared organisation, every other tool takes one of these
names as ``org`` to choose the organisation it works on, e.g. ``demo`` or ``acme``; on a
server started with ``--org`` the tools act on that one organisation and this list shows
it alone. Only names come back, never a subdomain, a key or another value; an empty list
means that no organisation is declared where the server runs.
"""

list_organisations = list_task(TENANTS, name="list_organisations", doc=LIST_ORGANISATIONS_DOC)
"""The declared organisations' names (sdk-core ADR-0036, decision 6); ``meta.tenant`` is
``None``."""

list_fiscal_periods = sync(list_fiscal_periods_async)
list_currencies = sync(list_currencies_async)
list_tax_codes = sync(list_tax_codes_async)
list_accounts = sync(list_accounts_async)
get_account = sync(get_account_async)
get_fiscal_period = sync(get_fiscal_period_async)
list_journal_entries = sync(list_journal_entries_async)
get_journal_entry = sync(get_journal_entry_async)
list_persons = sync(list_persons_async)
get_person = sync(get_person_async)
list_orders = sync(list_orders_async)
get_order = sync(get_order_async)
get_order_document = sync(get_order_document_async)
list_order_book_entries = sync(list_order_book_entries_async)
list_history = sync(list_history_async)
list_order_categories = sync(list_order_categories_async)
list_custom_fields = sync(list_custom_fields_async)
list_person_categories = sync(list_person_categories_async)
list_person_titles = sync(list_person_titles_async)
list_account_categories = sync(list_account_categories_async)
list_cost_centers = sync(list_cost_centers_async)
list_cost_center_categories = sync(list_cost_center_categories_async)
list_bank_accounts = sync(list_bank_accounts_async)
list_roundings = sync(list_roundings_async)
list_sequence_numbers = sync(list_sequence_numbers_async)
list_units = sync(list_units_async)
list_articles = sync(list_articles_async)
list_certificate_templates = sync(list_certificate_templates_async)
list_insurance_types = sync(list_insurance_types_async)
list_locations = sync(list_locations_async)
get_report_tree = sync(get_report_tree_async)
get_report_data = sync(get_report_data_async)
download_order_document = sync(download_order_document_async)
download_journal_entries = sync(download_journal_entries_async)
download_accounts = sync(download_accounts_async)
download_persons = sync(download_persons_async)
download_orders = sync(download_orders_async)
download_report = sync(download_report_async)
download_report_collection = sync(download_report_collection_async)
download_annual_report = sync(download_annual_report_async)
