"""The file tasks: an order's document, the list exports and the reports, on synthetic bytes.

The order document and the list exports of https://github.com/xippios/sdk-cashctrl/pull/20,
and the reports' PDF and Excel files of https://github.com/xippios/sdk-cashctrl/issues/45,
each refused by type on the recorded report tree before its download. The recorder keeps no
file, only the refusals of its file paths, so each test mounts a small made-up body with
respx under the media type upstream was seen sending (``BODIES``,
``docs/upstream/OBSERVED.md``), as core's own download tests do, and checks the request's
path and query (``sent_query``), the bytes at ``dest``, the ``Downloaded`` fields and
``meta``. A JSON answer, a refusal sent as HTTP 200, is raised and leaves no file, as the
same pull request decided.
"""

import inspect
import json
import re
import typing
from collections.abc import Callable, Iterator, Mapping
from datetime import date
from pathlib import Path

import httpx
import pytest
import respx
from xippios.core import (
    AuthError,
    Downloaded,
    InvalidRequestError,
    NotFoundError,
    UpstreamError,
    ValidationError,
)
from xippios.core.testing import (
    ReplayFixture,
    fixture_path,
    load_fixture,
    response_from_fixture,
    sent_query,
    sent_urls,
)

from xippios.cashctrl import api, models, tasks
from xippios.cashctrl._client import DEMO, SOURCE
from xippios.cashctrl.errors import FieldError, RequestRejected
from xippios.cashctrl.mcp import server
from xippios.cashctrl.mcp_write import server as write_server
from xippios.cashctrl.models import (
    Filter,
    Person,
    PersonProjection,
    ReportCollectionFormat,
    ReportFormat,
)

BASE = "https://demo.cashctrl.com/api/v1"
"""The placeholder host every offline test replays against (``tests/conftest.py``)."""
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
BODIES: dict[str, tuple[bytes, str]] = {
    "csv": ("﻿Datum;Titel;Betrag\n2025-01-15;Miete;1500.00\n".encode(), "text/csv"),
    "xlsx": (b"PK\x03\x04 synthetic, no workbook", XLSX),
    "pdf": (b"%PDF-1.4\n% synthetic, no document\n%%EOF\n", "application/pdf"),
}
"""A made-up body per format, under the media type upstream was seen sending
(``docs/upstream/OBSERVED.md``)."""
MORE_BODIES: dict[str, tuple[bytes, str]] = {
    "vcf": (
        b"BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Synthetic\r\nEND:VCARD\r\n",
        "text/vcard;charset=UTF-8",
    ),
    "xml": (b'<?xml version="1.0" encoding="UTF-8"?><synthetic/>', "application/xml"),
    "zip": (b"PK\x05\x06" + bytes(18), "application/zip;charset=UTF-8"),
}
"""A made-up body of each format the first three leave out, the persons' vCard, a report's
XML and a ZIP: the vCards' and the order ZIP's content types as upstream was seen sending
them (``docs/upstream/OBSERVED.md``), the XML's assumed, since the one XML asked answered a
server error (https://github.com/xippios/sdk-cashctrl/issues/75)."""
FILE_BODIES = {**BODIES, **MORE_BODIES}
JSON_UTF8 = "application/json;charset=utf-8"
"""The content type of every ``.json`` answer recorded (``docs/upstream/OBSERVED.md``)."""

EXPORTS: dict[str, tuple[Callable[..., typing.Any], Callable[..., typing.Any], str]] = {
    "download_journal_entries": (
        tasks.download_journal_entries,
        tasks.list_journal_entries,
        "journal",
    ),
    "download_accounts": (tasks.download_accounts, tasks.list_accounts, "account"),
    "download_persons": (tasks.download_persons, tasks.list_persons, "person"),
    "download_orders": (tasks.download_orders, tasks.list_orders, "order"),
}
"""Each export, the list task it mirrors and their module."""
REPORT_TASKS = ("download_report", "download_report_collection", "download_annual_report")
"""The report module's file tasks (https://github.com/xippios/sdk-cashctrl/issues/45)."""
FILE_TASKS = frozenset({"download_order_document", *EXPORTS, *REPORT_TASKS})
NUMBER_1020 = Filter(comparison="eq", field="number", value="1020")


def mount(
    router: respx.MockRouter, endpoint: str, body: bytes, content_type: str | None
) -> respx.Route:
    """Answer ``GET <endpoint>``, any query, with ``body`` under ``content_type``.

    NOT RECORDED: one of ``BODIES``, made up, of no shape upstream sends, which the file
    tasks leave to core's ``download`` (conventions §10, kind 5), unless the test says what
    else it serves.
    """
    headers = {} if content_type is None else {"Content-Type": content_type}
    return router.get(f"{BASE}/{endpoint}").respond(200, content=body, headers=headers)


def files(directory: Path) -> list[str]:
    """Every file in ``directory``, a temporary one (``.<name>.*``) included."""
    return sorted(path.name for path in directory.iterdir())


def test_the_file_tasks_are_the_bulk_tasks() -> None:
    assert tasks.BULK_TASKS == FILE_TASKS
    assert set(tasks.__all__) >= tasks.BULK_TASKS


def test_a_list_file_takes_the_verb_download_and_no_alias_stays() -> None:
    """The four list files read, so their verb is ``download_``, beside their ``list_`` task.

    https://github.com/xippios/sdk-cashctrl/issues/135, part 1: the verb alone changes.
    """
    import xippios.cashctrl

    for name, (_, listing, _) in EXPORTS.items():
        assert name == listing.__name__.replace("list_", "download_", 1)
        assert name in xippios.cashctrl.__all__
    for module in (tasks, xippios.cashctrl):
        assert not [name for name in dir(module) if name.startswith("export_")]


FIRST_ARGUMENTS: dict[str, tuple[typing.Any, ...]] = {
    "download_order_document": ([3],),
    "download_journal_entries": ("csv",),
    "download_accounts": ("csv",),
    "download_persons": ("csv",),
    "download_orders": ("csv",),
    "download_report": (1, "pdf"),
    "download_report_collection": (1, "pdf"),
    "download_annual_report": (),
}
"""What each file task takes by position after ``org``: the record and the format."""


@pytest.mark.parametrize("name", sorted(FILE_TASKS))
def test_dest_is_keyword_only(respx_mock: respx.MockRouter, tmp_path: Path, name: str) -> None:
    """``dest`` is the package's own argument, so it is keyword-only.

    The arguments that identify a record are positional and every argument of the
    package's own is keyword-only (https://github.com/xippios/sdk-usda-esr/issues/60,
    part 1).
    """
    task = getattr(tasks, name)
    parameter = inspect.signature(task).parameters["dest"]
    assert (parameter.kind, parameter.default) == (parameter.KEYWORD_ONLY, parameter.empty)
    with pytest.raises(TypeError):
        task(DEMO, *FIRST_ARGUMENTS[name], tmp_path / "file")
    assert not respx_mock.calls
    assert files(tmp_path) == []


@pytest.mark.anyio
async def test_the_file_tasks_are_no_tools_and_no_routes() -> None:
    """Core's adapters skip ``BULK_TASKS``: no tool hands out a path.

    A file task is Python only (sdk-core ADR-0040, decision 4).
    """
    from fastapi.routing import APIRoute

    from xippios.cashctrl.http import router

    read_tools = {tool.name for tool in await server.list_tools()}
    write_tools = {tool.name for tool in await write_server.list_tools()}
    routes = {route.path for route in router.routes if isinstance(route, APIRoute)}
    for name in FILE_TASKS:
        assert f"{SOURCE}_{name}" not in read_tools | write_tools
        assert f"/{SOURCE}/{name}" not in routes
    assert len(read_tools) == len(tasks.__all__) - len(FILE_TASKS)


FILE_WRAPPERS = {
    name: getattr(api, name)
    for name in api.__all__
    if re.fullmatch(
        r"[a-z]+_list_(csv|xlsx|pdf|vcf)|order_document_read_(pdf|zip)"
        r"|report_[a-z]+_download_[a-z_]+",
        name,
    )
}
REPORT_WRAPPERS = {
    "report_element_download_pdf",
    "report_element_download_xlsx",
    "report_element_download_csv",
    "report_element_download_xml",
    "report_collection_download_pdf",
    "report_collection_download_xlsx",
    "report_collection_download_csv",
    "report_collection_download_annualreport",
}
"""The files of ``docs/upstream/report.md``: an element's PDF, Excel, CSV and XML file, a
collection's PDF, Excel and CSV file and the annual report's PDF."""

DOCUMENTED_PATHS = frozenset(
    re.findall(
        r"(?:GET|POST) /api/v1/(\S+?)(?=[\s`]|$)",
        "".join(
            page.read_text(encoding="utf-8")
            for page in sorted((Path(__file__).parent.parent / "docs" / "upstream").glob("*.md"))
        ),
    )
)
"""Every path the snapshot documents, each with its file suffix."""


@pytest.mark.parametrize("wrapper", FILE_WRAPPERS.values(), ids=FILE_WRAPPERS.keys())
def test_a_file_wrapper_is_named_after_its_path(wrapper: Callable[..., typing.Any]) -> None:
    """Conventions §2: the suffix last, and only where it tells operations on one path apart.

    ``order/document/read.pdf`` keeps ``_pdf`` beside ``read.json`` and ``read.zip``;
    ``report/collection/download_annualreport.pdf``, the one format of its path, drops it.
    The verbatim path opens the module's docstring.
    """
    module = inspect.getmodule(wrapper)
    assert module is not None
    match = re.match(r"``GET /api/v1/(\S+)``", module.__doc__ or "")
    assert match, "the verbatim path opens the module's docstring"
    path = match.group(1)
    stem = path.rpartition(".")[0]
    formats = {other for other in DOCUMENTED_PATHS if other.rpartition(".")[0] == stem}
    assert path in formats, "the path is one the snapshot documents"
    named = path if len(formats) > 1 else stem
    assert wrapper.__name__ == named.replace("/", "_").replace(".", "_")
    assert module.__name__.rsplit(".", 1)[-1] == wrapper.__name__
    assert f'endpoint="{path}"' in inspect.getsource(wrapper)


def test_there_is_a_wrapper_for_every_format_of_every_export() -> None:
    expected = {f"{module}_list_{ext}" for *_, module in EXPORTS.values() for ext in BODIES}
    documents = {"order_document_read_pdf", "order_document_read_zip"}
    assert set(FILE_WRAPPERS) == expected | {"person_list_vcf"} | documents | REPORT_WRAPPERS


# The order document: ids, one PDF a call (https://github.com/xippios/sdk-cashctrl/pull/20).


def test_download_order_document_writes_the_pdf_where_the_caller_says(
    respx_mock: respx.MockRouter, tmp_path: Path
) -> None:
    """NOT RECORDED: ``BODIES``' made-up PDF, of no shape upstream sends, which the task
    leaves to core's ``download`` (conventions §10, kind 5)."""
    body, content_type = BODIES["pdf"]
    route = respx_mock.get(f"{BASE}/order/document/read.pdf").respond(
        200,
        content=body,
        headers={
            "Content-Type": content_type,
            "Content-Disposition": 'attachment; filename="RE-2026-103.pdf"',
        },
    )
    dest = tmp_path / "invoice.pdf"
    result = tasks.download_order_document(DEMO, [3], dest=dest)
    assert sent_query(route) == {"ids": "3"}
    assert httpx.URL(sent_urls(route)[-1]).path == "/api/v1/order/document/read.pdf"
    assert dest.read_bytes() == body
    assert result.data == Downloaded(
        path=dest,
        bytes=len(body),
        content_type="application/pdf",
        filename="RE-2026-103.pdf",
        etag=None,
        last_modified=None,
        retrieved_at=result.data.retrieved_at,
    )
    assert result.meta.endpoint == "order/document/read.pdf"
    assert result.meta.request == {"org": DEMO, "ids": "3"}
    assert (result.meta.tenant, result.meta.total) == (DEMO, None)
    assert result.meta.retrieved_at == result.data.retrieved_at, "when the file was complete"
    assert files(tmp_path) == ["invoice.pdf"], "no temporary file left"


def test_several_ids_are_one_pdf_sent_comma_separated(
    respx_mock: respx.MockRouter, tmp_path: Path
) -> None:
    route = mount(respx_mock, "order/document/read.pdf", *BODIES["pdf"])
    result = tasks.download_order_document(DEMO, [3, 5, 4], dest=str(tmp_path / "three.pdf"))
    assert sent_query(route) == {"ids": "3,5,4"}, "upstream's CSV, in the order given"
    assert result.meta.request == {"org": DEMO, "ids": "3,5,4"}
    assert result.data.path == tmp_path / "three.pdf"


@pytest.mark.parametrize(
    ("ids", "message"),
    [
        ([], "ids takes a list of at least one order id such as [3], not []"),
        ("3", "ids takes a list of at least one order id such as [3], not '3'"),
        (3, "ids takes a list of at least one order id such as [3], not 3"),
        ([3, "5"], "ids must be whole numbers, the orders' ids, not '5'"),
        ([True], "ids must be whole numbers, the orders' ids, not True"),
    ],
)
def test_download_order_document_refuses_ids_before_anything_is_sent(
    respx_mock: respx.MockRouter, tmp_path: Path, ids: object, message: str
) -> None:
    arguments: dict[str, typing.Any] = {"ids": ids}
    with pytest.raises(InvalidRequestError, match=re.escape(message)):
        tasks.download_order_document(DEMO, dest=tmp_path / "x.pdf", **arguments)
    assert not respx_mock.calls
    assert files(tmp_path) == []


# The list exports (https://github.com/xippios/sdk-cashctrl/pull/20).


@pytest.mark.parametrize("format", BODIES)
@pytest.mark.parametrize(("name", "case"), EXPORTS.items(), ids=EXPORTS.keys())
def test_an_export_streams_upstreams_file_to_dest(
    respx_mock: respx.MockRouter,
    tmp_path: Path,
    name: str,
    case: tuple[Callable[..., typing.Any], Callable[..., typing.Any], str],
    format: str,
) -> None:
    export, _, module = case
    body, content_type = BODIES[format]
    route = mount(respx_mock, f"{module}/list.{format}", body, content_type)
    dest = tmp_path / f"{module}.{format}"
    result = export(DEMO, format, dest=dest)
    assert httpx.URL(sent_urls(route)[-1]).path == f"/api/v1/{module}/list.{format}"
    person_default = {} if PERSON_DEFAULT is None else {"columns": ",".join(PERSON_DEFAULT)}
    assert sent_query(route) == (person_default if name == "download_persons" else {})
    assert dest.read_bytes() == body
    assert isinstance(result.data, Downloaded)
    assert (result.data.path, result.data.bytes) == (dest, len(body))
    assert result.data.content_type == content_type
    assert result.meta.endpoint == f"{module}/list.{format}"
    assert result.meta.request == {"org": DEMO, **sent_query(route)}
    assert (result.meta.tenant, result.meta.total) == (DEMO, None)
    assert result.meta.retrieved_at == result.data.retrieved_at
    assert files(tmp_path) == [dest.name], "no temporary file left"


EVERY_FILTER: dict[str, dict[str, typing.Any]] = {
    "download_journal_entries": {
        "fiscal_period_id": 2,
        "account_id": 3,
        "associate_id": 8,
        "query": "Miete",
        "filter": [Filter(comparison="eq", field="reference", value="RE-2025-003")],
        **{
            f"only_{flag}": True
            for flag in [
                "collective",
                "cost_centers",
                "imported",
                "manual",
                "notes",
                "purchase",
                "salary",
                "sales",
                "untaxed",
            ]
        },
        "sort": "title",
        "dir": "ASC",
        "start": 20,
        "limit": 500,
    },
    "download_accounts": {
        "query": "Finanz",
        "filter": [NUMBER_1020],
        "category_id": 1,
        "fiscal_period_id": 2,
        "only_active": True,
        "only_cost_centers": True,
        "only_notes": True,
        "sort": "name",
        "dir": "DESC",
    },
    "download_persons": {
        "query": "Muster",
        "filter": [Filter(comparison="eq", field="city", value="Basel")],
        "category_id": 1,
        **{
            f"only_{flag}": True
            for flag in [
                "active",
                "customers",
                "vendors",
                "employees",
                "insurances",
                "families",
                "notes",
                "with_images",
                "without_category",
                "without_role",
            ]
        },
        "sort": "nr",
        "dir": "DESC",
        "start": 20,
        "limit": 500,
    },
    "download_orders": {
        "type": "SALES",
        "fiscal_period_id": 1,
        "query": "Büromöbel",
        "filter": [Filter(comparison="eq", field="nr", value="RE-2026-101")],
        "category_id": 4,
        "status_id": 12,
        "person_id": 10,
        "group_id": 3,
        "only_open": True,
        "only_overdue": True,
        "only_cost_centers": True,
        "only_notes": True,
        "sort": "nr",
        "dir": "ASC",
        "start": 20,
        "limit": 500,
    },
}
"""Every filter each export takes, given: the parameters its list takes, ``columns`` aside."""


@pytest.mark.parametrize(("name", "case"), EXPORTS.items(), ids=EXPORTS.keys())
def test_an_export_takes_its_lists_parameters_and_columns(
    name: str, case: tuple[Callable[..., typing.Any], Callable[..., typing.Any], str]
) -> None:
    """The snapshot documents each export as its ``list.json`` plus ``columns``."""
    export, listing, _ = case
    exported = set(inspect.signature(export).parameters) - {"format", "dest", "columns"}
    assert exported == set(inspect.signature(listing).parameters)
    assert set(EVERY_FILTER[name]) == exported - {"org", "lang"}


@pytest.mark.parametrize(("name", "case"), EXPORTS.items(), ids=EXPORTS.keys())
def test_an_export_sends_every_filter_as_its_list_does(
    respx_mock: respx.MockRouter,
    replay_fixture: ReplayFixture,
    tmp_path: Path,
    name: str,
    case: tuple[Callable[..., typing.Any], Callable[..., typing.Any], str],
) -> None:
    """NOT RECORDED: the list answers an empty list, composed in the shape the lists were
    recorded (conventions §10, kind 2): a recorded page that counts more records than it
    holds would page on and change what the test compares, the requests sent.

    The recorded fiscal periods answer the read that a ``fiscal_period_id`` sends first, by
    the list and by its file alike.
    """
    export, listing, module = case
    arguments = EVERY_FILTER[name]
    given = "fiscal_period_id" in arguments
    periods = replay_fixture("fiscalperiod_list", "default") if given else None
    listed = respx_mock.get(f"{BASE}/{module}/list.json").respond(
        200, json={"total": 0, "data": []}
    )
    listing(DEMO, **arguments)
    exported = mount(respx_mock, f"{module}/list.xlsx", *BODIES["xlsx"])
    result = export(DEMO, "xlsx", dest=tmp_path / "all.xlsx", columns=["nr", "name"], **arguments)
    assert sent_query(exported) == {**sent_query(listed), "columns": "nr,name"}
    assert len(sent_query(exported)) == len(arguments) + 1, "every filter sent"
    assert result.meta.request["columns"] == "nr,name"
    if periods is not None:
        assert periods.call_count == 2, "read first by the list and by its file"


@pytest.mark.parametrize(
    ("name", "seen"),
    [
        ("download_journal_entries", "held every entry of 2025 with ``limit`` 5 sent"),
        ("download_persons", "held twelve persons with ``limit`` 2 sent"),
        ("download_orders", "held six orders with ``limit`` 2 sent"),
    ],
)
def test_limit_is_passed_through_and_bounds_no_file_the_docstring_says(
    respx_mock: respx.MockRouter, tmp_path: Path, name: str, seen: str
) -> None:
    """No export is cut by the task: ``limit`` goes as given, or not at all.

    Each file's docstring says what upstream's files held with a ``limit`` sent, more
    records than it, and promises no bound, 100 or another
    (``docs/upstream/OBSERVED.md``, https://github.com/xippios/sdk-cashctrl/issues/183).
    """
    export, _, module = EXPORTS[name]
    route = mount(respx_mock, f"{module}/list.csv", *BODIES["csv"])
    export(DEMO, "csv", dest=tmp_path / "default.csv")
    assert "limit" not in sent_query(route)
    assert "start" not in sent_query(route)
    result = export(DEMO, "csv", dest=tmp_path / "all.csv", limit=1000)
    assert sent_query(route)["limit"] == "1000"
    assert result.meta.request["limit"] == 1000
    doc = " ".join((inspect.getdoc(export) or "").split())
    assert seen in doc
    assert "neither ``limit`` nor its absence is known to bound the file" in doc
    assert not re.search(r"100 when|default is 100|cut at 100|at most 100", doc), "no bound"


def test_the_account_export_takes_no_limit_as_upstream_documents_none() -> None:
    assert {"start", "limit"}.isdisjoint(inspect.signature(tasks.download_accounts).parameters)


NO_PERIOD = (
    "No fiscal_period_id was sent, so upstream answered for the API user's current fiscal "
    "period, which get_fiscal_period (over MCP, the tool cashctrl_get_fiscal_period) names "
    "when called without an id."
)
"""The note of a file sent without ``fiscal_period_id``.

https://github.com/xippios/sdk-cashctrl/issues/82
"""


@pytest.mark.parametrize(("name", "case"), EXPORTS.items(), ids=EXPORTS.keys())
def test_a_list_file_says_in_its_notes_what_it_sent_no_value_for(
    respx_mock: respx.MockRouter,
    replay_fixture: ReplayFixture,
    tmp_path: Path,
    name: str,
    case: tuple[Callable[..., typing.Any], Callable[..., typing.Any], str],
) -> None:
    """Without ``fiscal_period_id`` each says so; with it, nothing.

    The person file takes no period, and gets no note it cannot need. No file gets a note on
    ``limit``: upstream's files held more records than the ``limit`` sent, in every format
    counted (``docs/upstream/OBSERVED.md``, https://github.com/xippios/sdk-cashctrl/issues/183).
    Given a period, each reads the recorded fiscal periods first, to refuse one that no
    period has.
    """
    export, _, module = case
    route = mount(respx_mock, f"{module}/list.csv", *BODIES["csv"])
    parameters = inspect.signature(export).parameters
    period = {"fiscal_period_id": 2} if "fiscal_period_id" in parameters else {}
    periods = replay_fixture("fiscalperiod_list", "default") if period else None
    limit = {"limit": 1000} if "limit" in parameters else {}
    bare = export(DEMO, "csv", dest=tmp_path / "bare.csv")
    assert bare.meta.notes == ([NO_PERIOD] if period else [])
    given = export(DEMO, "csv", dest=tmp_path / "given.csv", **period, **limit)
    assert given.meta.notes == []
    assert route.call_count == 2, "the notes cost no request"
    if periods is not None:
        assert periods.call_count == 1, "read for the period given, not for the note"
    takes = {"period": bool(period), "limit": bool(limit)}
    assert (
        takes
        == {
            "download_journal_entries": {"period": True, "limit": True},
            "download_accounts": {"period": True, "limit": False},
            "download_persons": {"period": False, "limit": True},
            "download_orders": {"period": True, "limit": True},
        }[name]
    )


# THE ONE PLACE IN THE TESTS where the person file's default is decided
# (https://github.com/xippios/sdk-cashctrl/issues/135, part 2). One request,
# ``person/list.csv`` with ``limit=1`` and no ``columns``, read upstream's default header:
# it names neither ``ssn`` nor a field ending in ``iban`` (``docs/upstream/OBSERVED.md``),
# so the default is upstream's own: ``None``, no ``columns`` sent. Had it named one, the
# package's list, ``tasks.PERSON_COLUMNS``, would have stayed.
PERSON_DEFAULT: tuple[str, ...] | None = None
"""What ``download_persons`` sends as ``columns`` when its caller names none."""


def test_the_person_files_default_is_the_one_decided() -> None:
    assert tasks.PERSON_DEFAULT_COLUMNS == PERSON_DEFAULT
    doc = " ".join((inspect.getdoc(tasks.download_persons) or "").split())
    assert "Without ``columns`` it sends none" in doc
    assert "upstream's default columns" in doc


@pytest.mark.parametrize("default", [None, tasks.PERSON_COLUMNS], ids=["upstreams", "packages"])
def test_either_default_of_the_person_file_is_sent_as_it_stands(
    respx_mock: respx.MockRouter,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    default: tuple[str, ...] | None,
) -> None:
    """Both outcomes of the probe: no ``columns`` at all, or the package's list."""
    monkeypatch.setattr(tasks, "PERSON_DEFAULT_COLUMNS", default)
    route = mount(respx_mock, "person/list.csv", *BODIES["csv"])
    result = tasks.download_persons(DEMO, "csv", dest=tmp_path / "persons.csv")
    expected = {} if default is None else {"columns": ",".join(default)}
    assert sent_query(route) == expected
    assert result.meta.request == {"org": DEMO, **expected}
    named = tasks.download_persons(DEMO, "csv", dest=tmp_path / "named.csv", columns=["nr"])
    assert named.meta.request == {"org": DEMO, "columns": "nr"}, "named, sent as named"


def test_the_packages_person_columns_are_the_projections_without_identifiers() -> None:
    """``PersonProjection``'s fields under upstream's names, as ``PERSON_COLUMNS``."""
    columns = list(tasks.PERSON_COLUMNS)
    assert len(columns) == len(PersonProjection.model_fields) == len(set(columns))
    assert {"firstName", "lastName", "emailWork", "isCustomer"} <= set(columns)
    assert not {name.lower() for name in columns} & {"ssn", "iban", "qriban"}
    assert set(Person.model_fields) - set(PersonProjection.model_fields) == {"ssn", "iban"}


def test_a_caller_who_names_the_identifiers_gets_them(
    respx_mock: respx.MockRouter, tmp_path: Path
) -> None:
    """sdk-core ADR-0017: a task that fetches them deliberately may, and its docstring says so."""
    route = mount(respx_mock, "person/list.csv", *BODIES["csv"])
    tasks.download_persons(DEMO, "csv", dest=tmp_path / "bank.csv", columns=["nr", "ssn", "iban"])
    assert sent_query(route)["columns"] == "nr,ssn,iban"
    doc = " ".join((inspect.getdoc(tasks.download_persons) or "").split())
    assert "fetches them deliberately and gets them in the file (sdk-core ADR-0017)" in doc


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"format": "xls"}, "format must be csv or xlsx or pdf, not 'xls'"),
        ({"format": "CSV"}, "format must be csv or xlsx or pdf, not 'CSV'"),
        ({"dir": "up"}, "dir must be ASC or DESC, not 'up'"),
        ({"filter": [{"comparison": "equals", "field": "nr", "value": "1"}]}, "not 'equals'"),
        ({"columns": "nr,name"}, 'columns takes a list of column names such as ["nr", "name"]'),
        ({"columns": []}, "columns names at least one column"),
        ({"columns": ["nr", "name,city"]}, "columns[1] must be a column name without a comma"),
        ({"columns": [" "]}, "columns[0] must be a column name without a comma, not ' '"),
        ({"columns": [7]}, "columns[0] must be a column name without a comma, not 7"),
        ({"start": -1}, "start must be a whole number of at least 0, not -1"),
        ({"limit": 0}, "limit must be a whole number of at least 1, not 0"),
        ({"type": "sales"}, "type must be SALES or PURCHASE, not 'sales'"),
    ],
)
def test_an_export_refuses_what_upstream_would_ignore(
    respx_mock: respx.MockRouter, tmp_path: Path, arguments: dict[str, typing.Any], message: str
) -> None:
    call: dict[str, typing.Any] = {"format": "csv", **arguments}
    with pytest.raises(InvalidRequestError, match=re.escape(message)):
        tasks.download_orders(DEMO, dest=tmp_path / "x.csv", **call)
    assert not respx_mock.calls
    assert files(tmp_path) == []


@pytest.mark.parametrize("name", EXPORTS)
def test_every_export_checks_format_and_columns(
    respx_mock: respx.MockRouter, tmp_path: Path, name: str
) -> None:
    """One refusal names the first problem: the format, then the columns."""
    export = EXPORTS[name][0]
    arguments: dict[str, typing.Any] = {"format": "docx", "columns": []}
    with pytest.raises(InvalidRequestError) as info:
        export(DEMO, dest=tmp_path / "x", **arguments)
    formats = "csv or xlsx or pdf or vcf" if name == "download_persons" else "csv or xlsx or pdf"
    assert str(info.value) == f"format must be {formats}, not 'docx'. Nothing was sent."
    arguments["format"] = "csv"
    with pytest.raises(InvalidRequestError) as info:
        export(DEMO, dest=tmp_path / "x", **arguments)
    assert str(info.value) == (
        "columns names at least one column; leave it out for the default columns. Nothing was sent."
    )
    assert not respx_mock.calls


# A refusal sent as HTTP 200 (https://github.com/xippios/sdk-cashctrl/pull/20): core writes
# a 2xx body unread, so the file task reads the answer's content type before the file
# becomes dest.


def test_an_unknown_order_is_not_found_and_nothing_is_written(
    respx_mock: respx.MockRouter, tmp_path: Path
) -> None:
    """NOT RECORDED: a documented refusal, composed in the shape ``account_read/unknown_id``
    recorded (conventions §10, kind 2), for ``read.pdf``, whose unknown id was recorded as
    a 404 (the next test): it reaches the file task's branch for a JSON answer."""
    refusal = {"success": False, "errorMessage": "This order does not exist.", "data": None}
    body = json.dumps(refusal).encode()
    mount(respx_mock, "order/document/read.pdf", body, JSON_UTF8)
    dest = tmp_path / "invoice.pdf"
    dest.write_bytes(b"the caller's earlier file")
    with pytest.raises(NotFoundError) as info:
        tasks.download_order_document(DEMO, [999999], dest=dest)
    assert str(info.value) == (
        "CashCtrl: This order does not exist. (GET /api/v1/order/document/read.pdf)"
    )
    assert dest.read_bytes() == b"the caller's earlier file", "dest is left as it was"
    assert files(tmp_path) == ["invoice.pdf"], "the refusal is removed"


def test_an_unknown_orders_404_is_not_found_and_dest_stays(
    replay_fixture: ReplayFixture, tmp_path: Path
) -> None:
    """The recorded 404 of an id no order has (docs/upstream/OBSERVED.md), replayed."""
    route = replay_fixture("order_document_read_pdf", "unknown_id", match_params=["ids"])
    dest = tmp_path / "invoice.pdf"
    dest.write_bytes(b"the caller's earlier file")
    with pytest.raises(NotFoundError) as info:
        tasks.download_order_document(DEMO, [999999999], dest=dest)
    assert route.call_count == 1
    assert str(info.value).endswith("(GET /api/v1/order/document/read.pdf)")
    assert dest.read_bytes() == b"the caller's earlier file"
    assert files(tmp_path) == ["invoice.pdf"]


@pytest.mark.parametrize(
    "content_type", [JSON_UTF8, "application/json", "Application/JSON ; charset=UTF-8"]
)
def test_an_exports_refusal_is_raised_and_removed(
    respx_mock: respx.MockRouter, tmp_path: Path, content_type: str
) -> None:
    """NOT RECORDED: a documented refusal, a field list as ``error-handling.md``'s example
    gives it, composed (conventions §10, kind 2), under a JSON content type in any spelling,
    each a form no recording holds."""
    refusal = {"success": False, "errors": [{"field": "columns", "message": "Invalid."}]}
    mount(respx_mock, "journal/list.csv", json.dumps(refusal).encode(), content_type)
    with pytest.raises(RequestRejected) as info:
        tasks.download_journal_entries(DEMO, "csv", dest=tmp_path / "journal.csv", columns=["x"])
    assert info.value.errors == [FieldError(field="columns", message="Invalid.")]
    assert files(tmp_path) == []


def test_a_refusal_with_a_message_on_an_export_is_no_absence(
    respx_mock: respx.MockRouter, tmp_path: Path
) -> None:
    """An export reads no record by id: a refusal with a message is ``RequestRejected``.

    NOT RECORDED: composed in the shape ``account_read/missing_id`` recorded (conventions
    §10, kind 2).
    """
    body = b'{"success":false,"errorMessage":"Not allowed.","data":null}'
    mount(respx_mock, "person/list.xlsx", body, JSON_UTF8)
    with pytest.raises(RequestRejected) as info:
        tasks.download_persons(DEMO, "xlsx", dest=tmp_path / "persons.xlsx")
    assert info.value.upstream_message == "Not allowed."
    assert (
        str(info.value)
        == "CashCtrl rejected the request: Not allowed. (GET /api/v1/person/list.xlsx)"
    )
    assert files(tmp_path) == []


MISSING_ID = load_fixture(Path(__file__).parent / "fixtures" / "account_read" / "missing_id.json")
"""``account_read/missing_id``, the refusal at HTTP 200 two tests change in memory."""


@pytest.mark.parametrize(
    "body",
    [
        b'{"success":true,"data":[]}',
        MISSING_ID.response.body.encode()[:16],
        b"[" + b"1," * 9000 + b"1]",
    ],
)
def test_json_that_is_no_refusal_is_raised_too(
    respx_mock: respx.MockRouter, tmp_path: Path, body: bytes
) -> None:
    """Whatever JSON stands in for a file, it is never kept as one.

    The error names the request as core's ``request_description`` gives it (conventions §5).
    NOT RECORDED: a read's answer composed in its recorded shape (conventions §10, kind 2),
    ``account_read/missing_id`` cut short in memory (kind 4), and an array of no shape
    upstream sends, too long to quote, whose error core's ``request_description`` words
    without quoting it (kind 5).
    """
    mount(respx_mock, "account/list.pdf", body, JSON_UTF8)
    with pytest.raises(ValidationError, match="neither a file nor a refusal") as info:
        tasks.download_accounts(DEMO, "pdf", dest=tmp_path / "accounts.pdf")
    assert str(info.value) == (
        "CashCtrl: the answer is JSON that is neither a file nor a refusal; nothing was written "
        "(GET /api/v1/account/list.pdf)"
    )
    assert files(tmp_path) == []


@pytest.mark.parametrize(
    "content_type", ["text/csv", "text/plain", "application/octet-stream", "text/html", None]
)
def test_any_other_content_type_is_kept_as_the_file(
    respx_mock: respx.MockRouter, tmp_path: Path, content_type: str | None
) -> None:
    """The content type decides: even a refusal's text under another type is the file.

    NOT RECORDED: ``account_read/missing_id``'s refusal served under another content type,
    a header replaced in memory (conventions §10, kind 4).
    """
    body = MISSING_ID.response.body.encode()
    mount(respx_mock, "order/list.csv", body, content_type)
    result = tasks.download_orders(DEMO, "csv", dest=tmp_path / "orders.csv")
    assert (tmp_path / "orders.csv").read_bytes() == body
    assert result.data.content_type == content_type


@pytest.mark.parametrize(("status", "error"), [(401, AuthError), (404, UpstreamError)])
def test_a_status_error_writes_nothing(
    respx_mock: respx.MockRouter,
    fixtures_dir: Path,
    tmp_path: Path,
    status: int,
    error: type[Exception],
) -> None:
    """``classify`` maps the status as for a read: a 404 is an unknown endpoint.

    NOT RECORDED: the 401 is ``account_list/wrong_key``'s, served at an export, a state
    upstream answers alike behind one gateway (conventions §10, kind 3); the documented 404
    of ``error-handling.md`` is composed as CashCtrl's status pages were recorded (kind 2).
    """
    wrong_key = load_fixture(fixture_path(fixtures_dir, "account_list", "wrong_key")).response
    text = wrong_key.body if status == 401 else "CashCtrl - 404 Not Found"
    route = respx_mock.get(f"{BASE}/journal/list.pdf").respond(
        status, text=text, headers={"content-type": "text/plain;charset=utf-8"}
    )
    with pytest.raises(error):
        tasks.download_journal_entries(DEMO, "pdf", dest=tmp_path / "journal.pdf")
    assert route.call_count == 1
    assert files(tmp_path) == []


def test_dest_names_a_file_in_a_directory_that_exists(
    respx_mock: respx.MockRouter, tmp_path: Path
) -> None:
    with pytest.raises(InvalidRequestError) as info:
        tasks.download_accounts(DEMO, "csv", dest=tmp_path)
    assert str(info.value) == "dest is a directory; name the file to write. Nothing was sent."
    with pytest.raises(InvalidRequestError, match="dest's directory does not exist"):
        tasks.download_order_document(DEMO, [3], dest=tmp_path / "missing" / "x.pdf")
    assert not respx_mock.calls
    assert files(tmp_path) == []


@pytest.mark.anyio
async def test_the_async_twins_are_the_tasks(respx_mock: respx.MockRouter, tmp_path: Path) -> None:
    route = mount(respx_mock, "order/list.pdf", *BODIES["pdf"])
    result = await tasks.download_orders_async(
        DEMO, "pdf", dest=tmp_path / "o.pdf", type="PURCHASE"
    )
    assert sent_query(route) == {"type": "PURCHASE"}
    assert result.data.bytes == len(BODIES["pdf"][0])


# The report files (https://github.com/xippios/sdk-cashctrl/issues/45): an element's or a
# collection's PDF or Excel file and the annual report's PDF, each refused by the type rule
# of get_report_data on the tree upstream lists right before the download.

FP2025 = 2
"""The demo organisation's fiscal period 2025."""
REPORT_MEDIA = {
    "pdf": "application/pdf;charset=UTF-8",
    "xlsx": f"{XLSX};charset=UTF-8",
    "csv": "text/csv;charset=UTF-8",
    "xml": "application/xml;charset=UTF-8",
}
"""The content types of a report's PDF and Excel file and the media type of its CSV file as
upstream was seen sending them (``docs/upstream/OBSERVED.md``), the CSV's charset as the
PDF's, and the XML's content type assumed, since the one XML asked answered a server error."""
ZIP_MEDIA = "application/zip"
"""The media type a collection's CSV files, a ZIP, came as (``docs/upstream/OBSERVED.md``)."""
TREE = f"{BASE}/report/tree.json"
RULE = (
    "payroll and people reports, every type that starts with SALARY_ or contains PERSON, "
    "and SETTLEMENT, WITHHOLDING_TAX_SETTLEMENT, PEOPLE and ORG_CHART "
    "(personal data, sdk-core ADR-0017). Only the report tree was read."
)
RULE_GIVEN_A_PERIOD = RULE.replace(
    "Only the report tree was read.", "Only the fiscal periods and the report tree were read."
)
"""The rule's refusal of a report's or a collection's file given a ``fiscal_period``, which
reads the fiscal periods first."""
PAYROLL_TYPES = (
    "SALARY_BOOK_ENTRIES, SALARY_LIST, SALARY_TYPES, SALARY_TYPE_RECAP, SETTLEMENT, "
    "WITHHOLDING_TAX_SETTLEMENT"
)
"""The refused types of the recorded tree's collection 8, ``Lohnbericht``, sorted."""


def tree_nodes(nodes: list[dict[str, typing.Any]]) -> Iterator[dict[str, typing.Any]]:
    """Every node of a tree body, depth first."""
    for node in nodes:
        yield node
        yield from tree_nodes(node.get("data") or [])


def tree_body(
    fixtures_dir: Path, changes: Mapping[str, Mapping[str, typing.Any]] | None = None
) -> dict[str, typing.Any]:
    """``report_tree/default``'s body, the nodes ``changes`` names by tree key changed.

    Recorded on 2026-10-27: collection 1, ``Jahresbericht``, the one marked system, holds
    the balance sheet (element 1) and the profit and loss (2); collection 3 the revenue
    and expense by person; collection 8, ``Lohnbericht``, the payroll reports.
    """
    fixture = load_fixture(fixture_path(fixtures_dir, "report_tree", "default"))
    body: dict[str, typing.Any] = json.loads(fixture.response.body)
    for node in tree_nodes(body["data"]):
        node.update((changes or {}).get(node["id"], {}))
    return body


def mount_tree(
    router: respx.MockRouter,
    fixtures_dir: Path,
    changes: Mapping[str, Mapping[str, typing.Any]] | None = None,
) -> respx.Route:
    """Answer ``report/tree.json`` with the recorded tree, replayed as recorded, or with the
    nodes ``changes`` names changed in memory by ``tree_body`` (conventions §10, kind 4)."""
    if changes is None:
        recorded = load_fixture(fixture_path(fixtures_dir, "report_tree", "default"))
        return router.get(TREE).mock(side_effect=lambda _: response_from_fixture(recorded))
    return router.get(TREE).respond(200, json=tree_body(fixtures_dir, changes))


@pytest.fixture
def periods(replay_fixture: ReplayFixture) -> respx.Route:
    """The recorded fiscal periods, 2025 and 2026, which every file task given a fiscal period
    reads first, to refuse one that no period has."""
    return replay_fixture("fiscalperiod_list", "default")


def sent_paths(router: respx.MockRouter) -> list[str]:
    """The path of every request sent, in the order sent."""
    return [request.url.path for request, _ in router.calls]


def mount_report(
    router: respx.MockRouter, endpoint: str, format: str, filename: str | None = None
) -> respx.Route:
    """Answer ``GET <endpoint>`` with ``format``'s synthetic body under upstream's type.

    A collection's ``download.csv`` is answered with the ZIP of ``MORE_BODIES``.

    NOT RECORDED: the body of ``FILE_BODIES``, made up, of no shape upstream sends, which the
    file tasks leave to core's ``download`` (conventions §10, kind 5).
    """
    zipped = endpoint.endswith("collection/download.csv")
    media = ZIP_MEDIA if zipped else REPORT_MEDIA[format]
    headers = {"Content-Type": media}
    if filename is not None:
        headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    body = FILE_BODIES["zip" if zipped else format][0]
    return router.get(f"{BASE}/{endpoint}").respond(200, content=body, headers=headers)


def test_the_report_files_take_every_format_upstream_documents() -> None:
    """An element's PDF, Excel, CSV and XML; a collection's PDF, Excel and CSV (a ZIP)."""
    assert tasks.REPORT_FORMATS == ("pdf", "xlsx", "csv", "xml")
    assert tasks.REPORT_COLLECTION_FORMATS == ("pdf", "xlsx", "csv")


@pytest.mark.parametrize("format", ["pdf", "xlsx", "csv", "xml"])
@pytest.mark.usefixtures("periods")
def test_download_report_writes_the_file_where_the_caller_says(
    respx_mock: respx.MockRouter, fixtures_dir: Path, tmp_path: Path, format: ReportFormat
) -> None:
    """The fiscal periods first, for the period given, then the tree, then the file."""
    mount_tree(respx_mock, fixtures_dir)
    endpoint = f"report/element/download.{format}"
    route = mount_report(respx_mock, endpoint, format, f"Balance 2025.{format}")
    dest = tmp_path / f"balance.{format}"
    result = tasks.download_report(DEMO, 1, format, dest=dest, fiscal_period=FP2025)
    assert sent_paths(respx_mock) == [
        "/api/v1/fiscalperiod/list.json",
        "/api/v1/report/tree.json",
        f"/api/v1/{endpoint}",
    ]
    assert sent_query(route) == {"elementId": "1", "fiscalPeriod": str(FP2025)}
    assert dest.read_bytes() == FILE_BODIES[format][0]
    assert result.data.path == dest
    assert result.data.bytes == len(FILE_BODIES[format][0])
    assert result.data.filename == f"Balance 2025.{format}", "upstream's name, not dest's"
    assert result.data.content_type == REPORT_MEDIA[format]
    assert result.meta.endpoint == endpoint
    assert result.meta.request == {"org": DEMO, "elementId": 1, "fiscalPeriod": FP2025}
    assert (result.meta.tenant, result.meta.total) == (DEMO, None)
    assert result.meta.retrieved_at == result.data.retrieved_at
    assert files(tmp_path) == [dest.name], "no temporary file left"


def test_a_report_file_takes_and_sends_the_parameters_of_get_report_data(
    respx_mock: respx.MockRouter,
    replay_fixture: ReplayFixture,
    fixtures_dir: Path,
    tmp_path: Path,
) -> None:
    """``download.pdf`` and ``download.xlsx`` document the parameters of ``data.json``.

    A report file takes ``language`` alone, where the report's data takes ``lang`` as well.
    The report is the recorded balance sheet, served for a request with other parameters in
    a test that asserts only what was sent (conventions §10, kind 3).
    """
    arguments: dict[str, typing.Any] = {
        "start_date": date(2025, 1, 1),
        "end_date": date(2025, 6, 30),
        "language": "de",
        "sort": "text",
    }
    mount_tree(respx_mock, fixtures_dir)
    data = replay_fixture("report_element_data", "balance_fp2025")
    tasks.get_report_data(DEMO, 1, **arguments)
    route = mount_report(respx_mock, "report/element/download.xlsx", "xlsx")
    result = tasks.download_report(DEMO, 1, "xlsx", dest=tmp_path / "half.xlsx", **arguments)
    assert sent_query(route) == sent_query(data)
    assert result.meta.request["startDate"] == "2025-01-01"
    downloaded = set(inspect.signature(tasks.download_report).parameters) - {"format", "dest"}
    assert downloaded == set(inspect.signature(tasks.get_report_data).parameters) - {"lang"}
    collection = set(inspect.signature(tasks.download_report_collection).parameters)
    assert collection == downloaded - {"element_id"} | {"collection_id", "format", "dest"}


@pytest.mark.parametrize("format", ["pdf", "xlsx", "csv"])
@pytest.mark.usefixtures("periods")
def test_download_report_collection_writes_the_file_where_the_caller_says(
    respx_mock: respx.MockRouter,
    fixtures_dir: Path,
    tmp_path: Path,
    format: ReportCollectionFormat,
) -> None:
    """Collection 1 holds the balance sheet and the profit and loss: both pass.

    Its ``csv`` is a ZIP of one CSV file for each report, as upstream documents it. The
    fiscal periods are read first, for the period given, then the tree.
    """
    mount_tree(respx_mock, fixtures_dir)
    endpoint = f"report/collection/download.{format}"
    route = mount_report(respx_mock, endpoint, format, f"Annual report 2025.{format}")
    dest = tmp_path / f"annual.{format}"
    result = tasks.download_report_collection(DEMO, 1, format, dest=dest, fiscal_period=FP2025)
    assert sent_paths(respx_mock) == [
        "/api/v1/fiscalperiod/list.json",
        "/api/v1/report/tree.json",
        f"/api/v1/{endpoint}",
    ]
    assert sent_query(route) == {"collectionId": "1", "fiscalPeriod": str(FP2025)}
    assert dest.read_bytes() == FILE_BODIES["zip" if format == "csv" else format][0]
    assert result.data.filename == f"Annual report 2025.{format}"
    assert result.meta.endpoint == endpoint
    assert result.meta.request == {"org": DEMO, "collectionId": 1, "fiscalPeriod": FP2025}
    assert result.meta.retrieved_at == result.data.retrieved_at
    assert files(tmp_path) == [dest.name]


@pytest.mark.parametrize("fiscal_period_id", [FP2025, None])
def test_download_annual_report_writes_the_pdf_where_the_caller_says(
    respx_mock: respx.MockRouter,
    fixtures_dir: Path,
    replay_fixture: ReplayFixture,
    tmp_path: Path,
    fiscal_period_id: int | None,
) -> None:
    """A period given is looked up in the recorded list first; none given is said in a note."""
    tree = mount_tree(respx_mock, fixtures_dir)
    periods = replay_fixture("fiscalperiod_list", "default")
    endpoint = "report/collection/download_annualreport.pdf"
    route = mount_report(respx_mock, endpoint, "pdf", "Annual report 2025.pdf")
    dest = tmp_path / "annual.pdf"
    result = tasks.download_annual_report(DEMO, dest=dest, fiscal_period_id=fiscal_period_id)
    looked_up = 0 if fiscal_period_id is None else 1
    assert (tree.call_count, periods.call_count, route.call_count) == (1, looked_up, 1)
    sent = {} if fiscal_period_id is None else {"fiscalPeriodId": fiscal_period_id}
    assert sent_query(route) == {name: str(value) for name, value in sent.items()}
    assert dest.read_bytes() == BODIES["pdf"][0]
    assert result.meta.endpoint == endpoint
    assert result.meta.request == {"org": DEMO, **sent}
    assert result.meta.notes == ([NO_PERIOD] if fiscal_period_id is None else [])
    assert files(tmp_path) == [dest.name]


def test_the_annual_report_refuses_a_period_that_list_fiscal_periods_lacks(
    respx_mock: respx.MockRouter, fixtures_dir: Path, replay_fixture: ReplayFixture, tmp_path: Path
) -> None:
    """Upstream answers an unknown id with the current period's report under HTTP 200.

    So the id is looked up in ``fiscalperiod/list.json`` first, the recorded list of 2026
    and 2025, after the tree, and an id it lacks is refused before the download
    (https://github.com/xippios/sdk-cashctrl/issues/82). A file already at ``dest`` stays.
    """
    tree = mount_tree(respx_mock, fixtures_dir)
    periods = replay_fixture("fiscalperiod_list", "default")
    route = mount_report(respx_mock, "report/collection/download_annualreport.pdf", "pdf")
    dest = tmp_path / "annual.pdf"
    dest.write_bytes(b"earlier")
    with pytest.raises(InvalidRequestError) as refused:
        tasks.download_annual_report(DEMO, dest=dest, fiscal_period_id=999999)
    assert refused.value.message == (
        "fiscal_period_id 999999 names no fiscal period: list_fiscal_periods (over MCP, the "
        "tool cashctrl_list_fiscal_periods) lists 1, 2. Only the report tree and the fiscal "
        "periods were read."
    )
    assert (tree.call_count, periods.call_count, route.call_count) == (1, 1, 0)
    assert dest.read_bytes() == b"earlier"
    assert files(tmp_path) == [dest.name]


UNKNOWN_PERIOD_ID = 999999999
"""An id that no fiscal period has, the one ``journal_list/unknown_fiscal_period_id`` sent."""
PERIOD_FILES: dict[str, tuple[str, tuple[typing.Any, ...]]] = {
    "download_journal_entries": ("fiscal_period_id", ("csv",)),
    "download_accounts": ("fiscal_period_id", ("csv",)),
    "download_orders": ("fiscal_period_id", ("csv",)),
    "download_report": ("fiscal_period", (1, "pdf")),
    "download_report_collection": ("fiscal_period", (1, "pdf")),
}
"""The files given a period that read the fiscal periods first: the parameter and the task's
first arguments. The annual report reads them after the tree, tested above."""


@pytest.mark.parametrize(("name", "case"), PERIOD_FILES.items(), ids=PERIOD_FILES)
def test_a_file_refuses_a_period_that_list_fiscal_periods_lacks_after_that_read_alone(
    respx_mock: respx.MockRouter,
    periods: respx.Route,
    tmp_path: Path,
    name: str,
    case: tuple[str, tuple[typing.Any, ...]],
) -> None:
    """The recorded fiscal periods, 2026 and 2025, are read first, and an id they lack is
    refused before the tree or the file is asked: a file already at ``dest`` stays
    (https://github.com/xippios/sdk-cashctrl/issues/185,
    https://github.com/xippios/sdk-cashctrl/issues/204)."""
    parameter, first = case
    dest = tmp_path / "earlier.file"
    dest.write_bytes(b"earlier")
    with pytest.raises(InvalidRequestError) as refused:
        getattr(tasks, name)(DEMO, *first, dest=dest, **{parameter: UNKNOWN_PERIOD_ID})
    assert refused.value.message == (
        f"{parameter} {UNKNOWN_PERIOD_ID} names no fiscal period: list_fiscal_periods (over "
        "MCP, the tool cashctrl_list_fiscal_periods) lists 1, 2. Only the fiscal periods were "
        "read."
    )
    assert sent_paths(respx_mock) == ["/api/v1/fiscalperiod/list.json"]
    assert periods.call_count == 1
    assert dest.read_bytes() == b"earlier"
    assert files(tmp_path) == [dest.name]


@pytest.mark.parametrize("value", ["2", 2.0, True], ids=["str", "float", "bool"])
@pytest.mark.parametrize("name", [name for name in PERIOD_FILES if name in EXPORTS])
def test_a_list_file_refuses_a_period_that_is_no_whole_number_before_anything_is_sent(
    respx_mock: respx.MockRouter, tmp_path: Path, name: str, value: object
) -> None:
    with pytest.raises(InvalidRequestError) as refused:
        getattr(tasks, name)(DEMO, "csv", dest=tmp_path / "x.csv", fiscal_period_id=value)
    assert str(refused.value) == (
        f"fiscal_period_id must be a whole number, not {value!r}. Nothing was sent."
    )
    assert not respx_mock.calls
    assert files(tmp_path) == []


@pytest.mark.parametrize(
    ("element_id", "report_type"),
    [
        (24, "SALARY_LIST"),
        (28, "SETTLEMENT"),
        (35, "WITHHOLDING_TAX_SETTLEMENT"),
        (5, "REVENUE_BY_PERSON"),
        (6, "EXPENSE_BY_PERSON_CHART"),
    ],
)
@pytest.mark.parametrize("format", ["pdf", "xlsx", "csv", "xml"])
def test_a_payroll_or_people_report_is_refused_before_its_download(
    respx_mock: respx.MockRouter,
    fixtures_dir: Path,
    periods: respx.Route,
    tmp_path: Path,
    element_id: int,
    report_type: str,
    format: ReportFormat,
) -> None:
    """The period given is read first from the recorded fiscal periods, then the tree."""
    tree = mount_tree(respx_mock, fixtures_dir)
    route = mount_report(respx_mock, f"report/element/download.{format}", format)
    with pytest.raises(InvalidRequestError) as refused:
        tasks.download_report(DEMO, element_id, format, dest=tmp_path / "x", fiscal_period=FP2025)
    assert refused.value.message == (
        f"report element {element_id} is of type {report_type}: download_report refuses "
        f"{RULE_GIVEN_A_PERIOD}"
    )
    assert (periods.call_count, tree.call_count, route.call_count) == (1, 1, 0)
    assert files(tmp_path) == []


def test_a_report_file_without_a_period_reads_the_tree_alone_before_its_refusal(
    respx_mock: respx.MockRouter, fixtures_dir: Path, tmp_path: Path
) -> None:
    """No period given, none read: the refusal says that the tree alone was read."""
    tree = mount_tree(respx_mock, fixtures_dir)
    route = mount_report(respx_mock, "report/element/download.pdf", "pdf")
    with pytest.raises(InvalidRequestError) as refused:
        tasks.download_report(DEMO, 24, "pdf", dest=tmp_path / "x")
    assert refused.value.message == (
        f"report element 24 is of type SALARY_LIST: download_report refuses {RULE}"
    )
    assert sent_paths(respx_mock) == ["/api/v1/report/tree.json"]
    assert (tree.call_count, route.call_count) == (1, 0)


@pytest.mark.usefixtures("periods")
def test_the_debtor_report_passes_as_get_report_data_reads_it(
    respx_mock: respx.MockRouter, fixtures_dir: Path, tmp_path: Path
) -> None:
    """``OPEN_DEBTORS`` names business partners as ``list_persons`` does, so it is read.

    https://github.com/xippios/sdk-cashctrl/pull/19 passed the debtor and creditor reports,
    with the drop of every identifier key as their guard.
    """
    mount_tree(respx_mock, fixtures_dir)
    route = mount_report(respx_mock, "report/element/download.pdf", "pdf")
    tasks.download_report(DEMO, 12, "pdf", dest=tmp_path / "debtors.pdf", fiscal_period=FP2025)
    assert route.call_count == 1


@pytest.mark.parametrize(
    ("collection_id", "types"),
    [
        (8, PAYROLL_TYPES),
        (
            3,
            "EXPENSE_BY_PERSON, EXPENSE_BY_PERSON_CHART, REVENUE_BY_PERSON, "
            "REVENUE_BY_PERSON_CHART",
        ),
    ],
)
@pytest.mark.parametrize("format", ["pdf", "xlsx", "csv"])
def test_a_collection_that_holds_a_refused_report_is_refused_before_its_download(
    respx_mock: respx.MockRouter,
    fixtures_dir: Path,
    tmp_path: Path,
    collection_id: int,
    types: str,
    format: ReportCollectionFormat,
) -> None:
    """Its file holds every report in it, so one refused report refuses the collection."""
    tree = mount_tree(respx_mock, fixtures_dir)
    route = mount_report(respx_mock, f"report/collection/download.{format}", format)
    with pytest.raises(InvalidRequestError) as refused:
        tasks.download_report_collection(DEMO, collection_id, format, dest=tmp_path / "x")
    assert refused.value.message == (
        f"report collection {collection_id} holds reports of the types {types}: "
        f"download_report_collection refuses {RULE}"
    )
    assert (tree.call_count, route.call_count) == (1, 0)
    assert files(tmp_path) == []


@pytest.mark.usefixtures("periods")
def test_every_download_reads_the_tree_as_upstream_lists_it_then(
    respx_mock: respx.MockRouter, fixtures_dir: Path, tmp_path: Path
) -> None:
    """A collection gains a payroll report between two downloads: the second is refused.

    ``get_report_data`` reads the tree as the downloads do, before its report, and refuses
    the changed element after that read. The first tree is the recorded one, the second and
    the third the recorded one changed in memory (conventions §10, kind 4).
    """
    retyped = tree_body(fixtures_dir, {"element-2": {"type": "SALARY_LIST"}})
    tree = respx_mock.get(TREE).mock(
        side_effect=[
            httpx.Response(200, json=tree_body(fixtures_dir)),
            httpx.Response(200, json=retyped),
            httpx.Response(200, json=retyped),
        ]
    )
    route = mount_report(respx_mock, "report/collection/download.pdf", "pdf")
    tasks.download_report_collection(
        DEMO, 1, "pdf", dest=tmp_path / "first.pdf", fiscal_period=FP2025
    )
    with pytest.raises(
        InvalidRequestError, match="report collection 1 holds reports of the types SALARY_LIST: "
    ):
        tasks.download_report_collection(
            DEMO, 1, "pdf", dest=tmp_path / "second.pdf", fiscal_period=FP2025
        )
    assert (tree.call_count, route.call_count) == (2, 1)
    with pytest.raises(
        InvalidRequestError, match="report element 2 is of type SALARY_LIST: get_report_data"
    ):
        tasks.get_report_data(DEMO, 2, fiscal_period=FP2025)
    assert tree.call_count == 3
    assert files(tmp_path) == ["first.pdf"]


def test_the_annual_report_is_refused_when_its_collection_holds_a_refused_report(
    respx_mock: respx.MockRouter, fixtures_dir: Path, tmp_path: Path
) -> None:
    """The annual report is the system collection's PDF (``docs/upstream/OBSERVED.md``)."""
    tree = mount_tree(respx_mock, fixtures_dir, {"element-2": {"type": "SALARY_LIST"}})
    route = mount_report(respx_mock, "report/collection/download_annualreport.pdf", "pdf")
    with pytest.raises(InvalidRequestError) as refused:
        tasks.download_annual_report(DEMO, dest=tmp_path / "annual.pdf", fiscal_period_id=FP2025)
    assert refused.value.message == (
        "the annual report, report collection 1, holds reports of the types SALARY_LIST: "
        f"download_annual_report refuses {RULE}"
    )
    assert (tree.call_count, route.call_count) == (1, 0)
    assert files(tmp_path) == []


def test_the_annual_report_is_refused_when_no_collection_is_marked_system(
    respx_mock: respx.MockRouter, fixtures_dir: Path, tmp_path: Path
) -> None:
    """Fail closed: without its collection, what the annual report holds cannot be checked."""
    unmarked = {"collection-1": {"system": False, "isSystem": False}}
    tree = mount_tree(respx_mock, fixtures_dir, unmarked)
    route = mount_report(respx_mock, "report/collection/download_annualreport.pdf", "pdf")
    with pytest.raises(InvalidRequestError) as refused:
        tasks.download_annual_report(DEMO, dest=tmp_path / "annual.pdf")
    assert refused.value.message == (
        "the report tree marks no collection as the system collection the annual report "
        f"prints, so its reports cannot be checked: download_annual_report refuses {RULE}"
    )
    assert (tree.call_count, route.call_count) == (1, 0)


@pytest.mark.parametrize(
    ("task", "endpoint", "fmt"),
    [
        ("download_report", "report/element/download.pdf", "pdf"),
        ("download_report", "report/element/download.xlsx", "xlsx"),
        ("download_report_collection", "report/collection/download.pdf", "pdf"),
        ("download_report_collection", "report/collection/download.xlsx", "xlsx"),
    ],
)
@pytest.mark.usefixtures("periods")
def test_a_report_the_tree_does_not_list_is_not_found_and_dest_stays(
    respx_mock: respx.MockRouter,
    fixtures_dir: Path,
    replay_fixture: ReplayFixture,
    tmp_path: Path,
    task: str,
    endpoint: str,
    fmt: ReportFormat,
) -> None:
    """Asked of upstream as given, as by ``get_report_data``: the recorded 404, replayed.

    Recorded for the id alone and served here for the id with a fiscal period, a request
    of the same operation that upstream answers alike (conventions §10, kind 3).
    """
    tree = mount_tree(respx_mock, fixtures_dir)
    route = replay_fixture(endpoint.replace("/", "_").replace(".", "_"), "unknown_id")
    dest = tmp_path / f"missing.{fmt}"
    dest.write_bytes(b"the caller's earlier file")
    with pytest.raises(NotFoundError) as info:
        getattr(tasks, task)(DEMO, 999999999, fmt, dest=dest, fiscal_period=FP2025)
    assert (
        str(info.value) == f"CashCtrl: no record has an id asked, HTTP 404 (GET /api/v1/{endpoint})"
    )
    assert (tree.call_count, route.call_count) == (1, 1)
    assert dest.read_bytes() == b"the caller's earlier file"
    assert files(tmp_path) == [f"missing.{fmt}"]


def test_a_report_files_refusal_sent_as_http_200_is_raised_and_removed(
    respx_mock: respx.MockRouter, fixtures_dir: Path, tmp_path: Path
) -> None:
    """NOT RECORDED: a refusal composed in the shape ``account_read/missing_id`` recorded
    (conventions §10, kind 2)."""
    mount_tree(respx_mock, fixtures_dir)
    body = b'{"success":false,"errorMessage":"Not allowed.","data":null}'
    mount(respx_mock, "report/collection/download.xlsx", body, JSON_UTF8)
    with pytest.raises(RequestRejected) as info:
        tasks.download_report_collection(DEMO, 1, "xlsx", dest=tmp_path / "annual.xlsx")
    assert info.value.upstream_message == "Not allowed."
    assert files(tmp_path) == []


@pytest.mark.parametrize(
    ("task", "arguments", "message"),
    [
        ("download_report", {"format": "zip"}, "format must be pdf, xlsx, csv or xml, not 'zip'"),
        ("download_report", {"format": "PDF"}, "format must be pdf, xlsx, csv or xml, not 'PDF'"),
        ("download_report", {"element_id": "1"}, "element_id must be a whole number, not '1'"),
        (
            "download_report",
            {"fiscal_period": FP2025, "start_date": date(2025, 1, 1)},
            "give fiscal_period or start_date and end_date, not both",
        ),
        (
            "download_report",
            {"start_date": "2025-01-01"},
            "start_date must be a date (YYYY-MM-DD), not str",
        ),
        ("download_report", {"sort": 3}, "sort must be a string, not int"),
        (
            "download_report",
            {"start_date": date(2025, 7, 1)},
            "give start_date and end_date together, the same date twice for one day",
        ),
        (
            "download_report_collection",
            {"end_date": date(2025, 6, 30)},
            "give start_date and end_date together, the same date twice for one day",
        ),
        (
            "download_report_collection",
            {"collection_id": True},
            "collection_id must be a whole number, not True",
        ),
        (
            "download_report_collection",
            {"format": "xls"},
            "format must be pdf, xlsx or csv, not 'xls'",
        ),
        (
            "download_report_collection",
            {"format": "xml"},
            "format must be pdf, xlsx or csv, not 'xml'",
        ),
        ("download_annual_report", {"lang": "es"}, "lang must be one of de, fr, it, en, not 'es'"),
        ("download_annual_report", {"lang": "DE"}, "lang must be one of de, fr, it, en, not 'DE'"),
        (
            "download_annual_report",
            {"fiscal_period_id": "2"},
            "fiscal_period_id must be a whole number, not '2'",
        ),
    ],
)
def test_a_report_file_refuses_its_arguments_before_anything_is_sent(
    respx_mock: respx.MockRouter,
    tmp_path: Path,
    task: str,
    arguments: dict[str, typing.Any],
    message: str,
) -> None:
    ids = {
        "download_report": {"element_id": 1, "format": "pdf"},
        "download_report_collection": {"collection_id": 1, "format": "pdf"},
        "download_annual_report": {},
    }[task]
    with pytest.raises(InvalidRequestError, match=re.escape(message)):
        getattr(tasks, task)(DEMO, dest=tmp_path / "x", **{**ids, **arguments})
    assert not respx_mock.calls, "not even the tree"
    assert files(tmp_path) == []


def test_a_report_file_names_the_first_problem_alone(
    respx_mock: respx.MockRouter, tmp_path: Path
) -> None:
    """In the order of the arguments: the report, its format, then its period."""
    arguments: dict[str, typing.Any] = {"element_id": 1.5, "format": "docx", "language": 2}
    with pytest.raises(InvalidRequestError) as info:
        tasks.download_report(DEMO, dest=tmp_path / "x", **arguments)
    assert str(info.value) == "element_id must be a whole number, not 1.5. Nothing was sent."
    arguments["element_id"] = 1
    with pytest.raises(InvalidRequestError) as info:
        tasks.download_report(DEMO, dest=tmp_path / "x", **arguments)
    assert str(info.value) == "format must be pdf, xlsx, csv or xml, not 'docx'. Nothing was sent."
    assert not respx_mock.calls


@pytest.mark.parametrize("task", REPORT_TASKS)
def test_a_report_files_dest_is_checked_before_the_tree_is_read(
    respx_mock: respx.MockRouter, tmp_path: Path, task: str
) -> None:
    ids = {} if task == "download_annual_report" else {"format": "pdf"}
    first = [] if task == "download_annual_report" else [1]
    with pytest.raises(InvalidRequestError, match="dest is a directory"):
        getattr(tasks, task)(DEMO, *first, dest=tmp_path, **ids)
    with pytest.raises(InvalidRequestError, match="dest's directory does not exist"):
        getattr(tasks, task)(DEMO, *first, dest=tmp_path / "missing" / "x.pdf", **ids)
    assert not respx_mock.calls
    assert files(tmp_path) == []


@pytest.mark.parametrize("task", REPORT_TASKS)
def test_a_report_files_docstring_states_the_refusal_and_what_the_file_holds(task: str) -> None:
    doc = " ".join((inspect.getdoc(getattr(tasks, task)) or "").split())
    assert "payroll and people reports" in doc
    assert "no key is dropped from a file" in doc
    assert "(``BULK_TASKS``)" in doc


@pytest.mark.anyio
async def test_the_report_files_async_twins_are_the_tasks(
    respx_mock: respx.MockRouter, fixtures_dir: Path, replay_fixture: ReplayFixture, tmp_path: Path
) -> None:
    mount_tree(respx_mock, fixtures_dir)
    replay_fixture("fiscalperiod_list", "default")
    element = mount_report(respx_mock, "report/element/download.pdf", "pdf")
    collection = mount_report(respx_mock, "report/collection/download.xlsx", "xlsx")
    annual = mount_report(respx_mock, "report/collection/download_annualreport.pdf", "pdf")
    await tasks.download_report_async(DEMO, 1, "pdf", dest=tmp_path / "e.pdf")
    await tasks.download_report_collection_async(DEMO, 1, "xlsx", dest=tmp_path / "c.xlsx")
    await tasks.download_annual_report_async(DEMO, dest=tmp_path / "a.pdf", fiscal_period_id=FP2025)
    assert (element.call_count, collection.call_count, annual.call_count) == (1, 1, 1)
    assert sent_query(annual) == {"fiscalPeriodId": str(FP2025)}


# The formats upstream documents beside the first ones
# (https://github.com/xippios/sdk-cashctrl/issues/75).


def test_the_person_file_takes_the_vcard(respx_mock: respx.MockRouter, tmp_path: Path) -> None:
    """``person/list.vcf`` takes the person list's query, as the other three files do.

    NOT RECORDED: ``MORE_BODIES``' made-up card, of no shape upstream sends, which the task
    leaves to core's ``download`` (conventions §10, kind 5).
    """
    body, content_type = MORE_BODIES["vcf"]
    route = mount(respx_mock, "person/list.vcf", body, content_type)
    dest = tmp_path / "persons.vcf"
    result = tasks.download_persons(DEMO, "vcf", dest=dest, only_customers=True, limit=5)
    assert httpx.URL(sent_urls(route)[-1]).path == "/api/v1/person/list.vcf"
    assert sent_query(route) == {"onlyCustomers": "true", "limit": "5"}
    assert dest.read_bytes() == body
    assert result.data.content_type == content_type
    assert result.meta.endpoint == "person/list.vcf"
    assert result.meta.request == {"org": DEMO, "onlyCustomers": "true", "limit": 5}
    assert files(tmp_path) == [dest.name]


@pytest.mark.parametrize("name", sorted(set(EXPORTS) - {"download_persons"}))
def test_only_the_person_file_takes_the_vcard(
    respx_mock: respx.MockRouter, tmp_path: Path, name: str
) -> None:
    with pytest.raises(InvalidRequestError) as info:
        EXPORTS[name][0](DEMO, "vcf", dest=tmp_path / "x.vcf")
    assert str(info.value) == "format must be csv or xlsx or pdf, not 'vcf'. Nothing was sent."
    assert not respx_mock.calls


def test_the_vcard_is_served_with_a_warning_of_what_a_card_carries() -> None:
    """Served whatever the card holds, as the maintainer decided on 2026-12-04: the task's
    docstring and the README say that a card carries the IBAN of a person's bank account and
    not the AHV number (``docs/upstream/OBSERVED.md``)."""
    doc = " ".join((inspect.getdoc(tasks.download_persons) or "").split())
    assert "A vCard is served whatever it holds" in doc
    assert "a card carries the IBAN of a person's bank account, as ``X-CASHCTRL-IBAN``" in doc
    assert "though not the AHV number" in doc
    readme = " ".join(
        (Path(__file__).parent.parent / "README.md").read_text(encoding="utf-8").split()
    )
    assert "a vCard carries the IBAN of a person's bank account, as `X-CASHCTRL-IBAN`" in readme
    assert "may carry a person's bank account numbers and social security number" not in readme


def test_download_order_document_writes_the_zip_where_the_caller_says(
    respx_mock: respx.MockRouter, tmp_path: Path
) -> None:
    """``format="zip"``: one PDF for each order in one ZIP, the same ``ids`` sent.

    NOT RECORDED: ``MORE_BODIES``' made-up ZIP, of no shape upstream sends, which the task
    leaves to core's ``download`` (conventions §10, kind 5).
    """
    body, content_type = MORE_BODIES["zip"]
    route = mount(respx_mock, "order/document/read.zip", body, content_type)
    dest = tmp_path / "invoices.zip"
    result = tasks.download_order_document(DEMO, [3, 5], format="zip", dest=dest)
    assert httpx.URL(sent_urls(route)[-1]).path == "/api/v1/order/document/read.zip"
    assert sent_query(route) == {"ids": "3,5"}
    assert dest.read_bytes() == body
    assert result.meta.endpoint == "order/document/read.zip"
    assert result.meta.request == {"org": DEMO, "ids": "3,5"}
    assert files(tmp_path) == [dest.name]


def test_the_order_documents_format_is_pdf_unless_zip_is_asked(
    respx_mock: respx.MockRouter, tmp_path: Path
) -> None:
    """``pdf`` by default, so a call without ``format`` sends what it sent before.

    ``format`` is the package's own argument, so it is keyword-only, as conventions §2 has
    the package's other own arguments (https://github.com/xippios/sdk-cashctrl/issues/192).
    """
    assert tasks.ORDER_DOCUMENT_FORMATS == ("pdf", "zip")
    for task in (tasks.download_order_document, tasks.download_order_document_async):
        parameter = inspect.signature(task).parameters["format"]
        assert (parameter.kind, parameter.default) == (parameter.KEYWORD_ONLY, "pdf")
    with pytest.raises(InvalidRequestError) as info:
        tasks.download_order_document(DEMO, [3], format="PDF", dest=tmp_path / "x.pdf")  # type: ignore[arg-type]
    assert str(info.value) == "format must be pdf or zip, not 'PDF'. Nothing was sent."
    assert not respx_mock.calls


@pytest.mark.parametrize(
    ("task", "wrapper", "fmt"),
    [
        ("download_report", "report_element_download_csv", "csv"),
        ("download_report", "report_element_download_xml", "xml"),
        ("download_report_collection", "report_collection_download_csv", "csv"),
    ],
)
@pytest.mark.usefixtures("periods")
def test_an_unknown_report_in_a_new_format_is_not_found_and_dest_stays(
    replay_fixture: ReplayFixture,
    respx_mock: respx.MockRouter,
    fixtures_dir: Path,
    tmp_path: Path,
    task: str,
    wrapper: str,
    fmt: str,
) -> None:
    """The recorded 404 of an id no report has, asked without a period, answers the request
    that sends one, a state upstream answers alike (conventions §10, kind 3)."""
    tree = mount_tree(respx_mock, fixtures_dir)
    route = replay_fixture(wrapper, "unknown_id")
    endpoint = load_fixture(fixture_path(fixtures_dir, wrapper, "unknown_id")).request.url
    path = httpx.URL(endpoint).path
    dest = tmp_path / f"missing.{fmt}"
    dest.write_bytes(b"the caller's earlier file")
    with pytest.raises(NotFoundError) as info:
        getattr(tasks, task)(DEMO, 999999999, fmt, dest=dest, fiscal_period=FP2025)
    assert str(info.value) == f"CashCtrl: no record has an id asked, HTTP 404 (GET {path})"
    assert (tree.call_count, route.call_count) == (1, 1)
    assert dest.read_bytes() == b"the caller's earlier file"
    assert files(tmp_path) == [dest.name]


def test_an_unknown_orders_zip_is_written_as_upstream_serves_it(
    respx_mock: respx.MockRouter, tmp_path: Path
) -> None:
    """Upstream answers ``ids`` that name no order with a ZIP at HTTP 200, not with the 404 of
    ``read.pdf`` (``docs/upstream/OBSERVED.md``): no status tells it apart, so it is written.

    NOT RECORDED: ``MORE_BODIES``' made-up ZIP, of no shape upstream sends, under the status
    and the content type the request was seen answering; the recorder keeps no file
    (conventions §10, kind 5).
    """
    body, content_type = MORE_BODIES["zip"]
    route = mount(respx_mock, "order/document/read.zip", body, content_type)
    dest = tmp_path / "invoices.zip"
    result = tasks.download_order_document(DEMO, [999999999], format="zip", dest=dest)
    assert sent_query(route) == {"ids": "999999999"}
    assert dest.read_bytes() == body
    assert result.data.content_type == "application/zip;charset=UTF-8"
    assert files(tmp_path) == [dest.name]


@pytest.mark.usefixtures("periods")
def test_the_vat_settlements_xml_answered_a_server_error_and_nothing_is_written(
    replay_fixture: ReplayFixture,
    respx_mock: respx.MockRouter,
    fixtures_dir: Path,
    tmp_path: Path,
) -> None:
    """The recorded HTTP 500 of the VAT settlement's XML of 2025 (``docs/upstream/OBSERVED.md``):
    ``UpstreamError``, after the client's four attempts of a read, and no file."""
    tree = mount_tree(respx_mock, fixtures_dir)
    route = replay_fixture("report_element_download_xml", "vat_settlement_2025")
    dest = tmp_path / "vat.xml"
    dest.write_bytes(b"the caller's earlier file")
    with pytest.raises(UpstreamError) as info:
        tasks.download_report(DEMO, 37, "xml", dest=dest, fiscal_period=FP2025)
    assert info.value.status == 500
    assert not isinstance(info.value, NotFoundError)
    assert str(info.value).startswith("500 from GET /api/v1/report/element/download.xml")
    assert sent_query(route) == {"elementId": "37", "fiscalPeriod": str(FP2025)}
    assert (tree.call_count, route.call_count) == (1, 4)
    assert dest.read_bytes() == b"the caller's earlier file"
    assert files(tmp_path) == [dest.name]


# The caller's language (https://github.com/xippios/sdk-cashctrl/issues/74).


LANG_TASKS = (*EXPORTS, "download_order_document", "download_annual_report")
"""The file tasks that take ``lang``; the report and the collection take ``language``."""


@pytest.mark.parametrize("name", sorted(FILE_TASKS))
def test_the_list_files_the_documents_and_the_annual_report_take_lang(name: str) -> None:
    """``lang``, keyword-only and ``None`` by default, typed as upstream's four languages.

    The report and the collection keep upstream's own ``language`` and take no ``lang``.
    """
    parameters = inspect.signature(getattr(tasks, name)).parameters
    if name not in LANG_TASKS:
        assert "lang" not in parameters
        return
    lang = parameters["lang"]
    assert (lang.kind, lang.default) == (lang.KEYWORD_ONLY, None)
    hint = typing.get_type_hints(getattr(tasks, name))["lang"]
    assert set(typing.get_args(hint)) == {models.Lang, type(None)}
    assert typing.get_args(models.Lang) == ("de", "fr", "it", "en")


@pytest.mark.parametrize(("name", "case"), EXPORTS.items(), ids=EXPORTS.keys())
def test_a_list_file_sends_lang_last_and_nothing_without_it(
    respx_mock: respx.MockRouter,
    tmp_path: Path,
    name: str,
    case: tuple[Callable[..., typing.Any], Callable[..., typing.Any], str],
) -> None:
    export, _, module = case
    route = mount(respx_mock, f"{module}/list.csv", *BODIES["csv"])
    result = export(DEMO, "csv", dest=tmp_path / "de.csv", columns=["nr"], lang="de")
    assert list(sent_query(route).items())[-2:] == [("columns", "nr"), ("lang", "de")]
    assert result.meta.request["lang"] == "de"
    result = export(DEMO, "csv", dest=tmp_path / "default.csv", columns=["nr"])
    assert "lang" not in sent_query(route)
    assert "lang" not in result.meta.request


@pytest.mark.parametrize("format", ["pdf", "zip"])
def test_the_order_documents_send_lang(
    respx_mock: respx.MockRouter, tmp_path: Path, format: str
) -> None:
    route = mount(respx_mock, f"order/document/read.{format}", *FILE_BODIES[format])
    result = tasks.download_order_document(
        DEMO,
        [3],
        format=format,  # type: ignore[arg-type]
        dest=tmp_path / "x",
        lang="fr",
    )
    assert sent_query(route) == {"ids": "3", "lang": "fr"}
    assert result.meta.request == {"org": DEMO, "ids": "3", "lang": "fr"}


def test_the_annual_report_sends_lang_with_the_file_alone(
    respx_mock: respx.MockRouter, fixtures_dir: Path, replay_fixture: ReplayFixture, tmp_path: Path
) -> None:
    """``docs/upstream/language.md``'s own example: the annual report's PDF in German.

    The tree and the fiscal periods are read as the recordings were, without ``lang``.
    """
    tree = mount_tree(respx_mock, fixtures_dir)
    periods = replay_fixture("fiscalperiod_list", "default")
    route = mount_report(respx_mock, "report/collection/download_annualreport.pdf", "pdf")
    result = tasks.download_annual_report(
        DEMO, dest=tmp_path / "annual.pdf", fiscal_period_id=FP2025, lang="de"
    )
    assert sent_query(route) == {"fiscalPeriodId": str(FP2025), "lang": "de"}
    assert "lang" not in sent_query(tree)
    assert "lang" not in sent_query(periods)
    assert result.meta.request == {"org": DEMO, "fiscalPeriodId": FP2025, "lang": "de"}


@pytest.mark.parametrize("name", LANG_TASKS)
@pytest.mark.parametrize("lang", ["es", "DE", "", 1])
def test_a_file_task_refuses_a_lang_upstream_does_not_list(
    respx_mock: respx.MockRouter, tmp_path: Path, name: str, lang: object
) -> None:
    first = FIRST_ARGUMENTS[name]
    with pytest.raises(InvalidRequestError) as info:
        getattr(tasks, name)(DEMO, *first, dest=tmp_path / "x", lang=lang)
    assert str(info.value) == f"lang must be one of de, fr, it, en, not {lang!r}. Nothing was sent."
    assert not respx_mock.calls
    assert files(tmp_path) == []


def test_export_params_adds_columns_then_lang() -> None:
    """``export_params`` is the one place a list file's query gains ``columns`` and ``lang``.

    ``{"limit": 5}`` and the column names are inputs of the test, not an answer from CashCtrl.
    """
    assert api.export_params({"limit": 5}, ["dateAdded", "title"], "de") == {
        "limit": 5,
        "columns": "dateAdded,title",
        "lang": "de",
    }
    assert api.export_params({"limit": 5}, None) == {"limit": 5}
