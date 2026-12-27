"""Structural checks every task must satisfy. Per-task tests with recorded fixtures go below."""

import dataclasses
import inspect
import json
import re
import typing
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
import respx
from pydantic import BaseModel, BeforeValidator, JsonValue, ValidationError
from xippios.core import (
    Answer,
    InvalidRequestError,
    NamedBy,
    NotFoundError,
    Result,
    UpstreamModel,
    sync,
    tool_name,
)
from xippios.core.mcp import ToolSet, build_server
from xippios.core.testing import (
    Fixture,
    ReplayFixture,
    fixture_path,
    load_fixture,
    mcp_call,
    mcp_call_text,
    recorded_query,
    response_from_fixture,
    sent_query,
    sent_urls,
)

from xippios.cashctrl import api, models, tasks, tasks_write
from xippios.cashctrl._client import DEMO, SOURCE, TENANTS, client_for
from xippios.cashctrl.errors import RequestRejected
from xippios.cashctrl.mcp import server
from xippios.cashctrl.models import (
    Account,
    Allocation,
    BankAccount,
    Filter,
    JournalEntryDetail,
    JournalEntryDetailProjection,
    JournalItem,
    OrderDetail,
    OrderItem,
    Person,
    PersonAddress,
    PersonDetail,
    PersonDetailProjection,
    PersonProjection,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"
"""The recorded fixtures, for what the module computes at import (``fixtures_dir`` in tests)."""
TENANT_LIST = "list_organisations"
"""The package's tenant list, core's ``list_task`` (sdk-core ADR-0042, decision 1).

No ``org``, no async twin.
"""
ORG_TASK_NAMES = [name for name in tasks.__all__ if name != TENANT_LIST]
TOOL_TASK_NAMES = [name for name in ORG_TASK_NAMES if name not in tasks.BULK_TASKS]
"""The tasks the adapters serve: the file tasks of ``BULK_TASKS`` are Python only."""
EVERY_TASK: dict[str, Callable[..., object]] = {
    f"{module.__name__.rsplit('.', 1)[-1]}.{name}": getattr(module, name)
    for module in (tasks, tasks_write)
    for name in module.__all__
    if (module, name) != (tasks, TENANT_LIST)
}


def org_comes_first(fn: Callable[..., object]) -> bool:
    """``org: str`` is the first parameter, positional and without a default."""
    parameters = list(inspect.signature(fn).parameters.values())
    if not parameters:
        return False
    first = parameters[0]
    return (
        first.name == "org"
        and typing.get_type_hints(fn).get("org") is str
        and first.default is inspect.Parameter.empty
        and first.kind in (first.POSITIONAL_ONLY, first.POSITIONAL_OR_KEYWORD)
    )


def test_the_org_check_tells_good_from_bad() -> None:
    def good(org: str, fiscal_period_id: int | None = None) -> None: ...
    def second(fiscal_period_id: int, org: str) -> None: ...
    def optional(org: str = "demo") -> None: ...
    def untyped(org) -> None: ...  # type: ignore[no-untyped-def]
    def keyword_only(*, org: str) -> None: ...
    def no_parameters() -> None: ...
    async def read_account_async(org: str, id: int) -> None: ...

    assert org_comes_first(good)
    assert org_comes_first(sync(read_account_async)), "tasks are sync() facades"
    for bad in (second, optional, untyped, keyword_only, no_parameters):
        assert not org_comes_first(bad), bad.__name__


@pytest.mark.parametrize("task", EVERY_TASK.values(), ids=EVERY_TASK.keys())
def test_every_task_takes_org_first(task: Callable[..., object]) -> None:
    assert org_comes_first(task), "org: str is the first, required parameter of every task"


def test_list_organisations_lists_the_declared_names_only(
    monkeypatch: pytest.MonkeyPatch, respx_mock: respx.MockRouter
) -> None:
    """Core's tenant list over ``TENANTS``: names, in declared order, demo last; no request."""
    assert tasks.list_organisations.__name__ == TENANT_LIST
    assert tool_name(SOURCE, tasks.list_organisations) == "cashctrl_list_organisations"
    assert list(inspect.signature(tasks.list_organisations).parameters) == []
    assert tasks.list_organisations().data == [DEMO]
    monkeypatch.setenv(TENANTS.list_var, "xb,xa")
    monkeypatch.setenv(TENANTS.var("xa", "SUBDOMAIN"), "xa-hidden-subdomain")
    result = tasks.list_organisations()
    assert result.data == ["xb", "xa", DEMO]
    assert (result.meta.source, result.meta.endpoint) == ("cashctrl", TENANT_LIST)
    assert (result.meta.tenant, result.meta.request) == (None, {})
    assert "hidden" not in result.model_dump_json()
    assert not respx_mock.calls


def test_list_organisations_has_an_agent_docstring() -> None:
    doc = inspect.getdoc(tasks.list_organisations) or ""
    assert doc.splitlines()[0] == "List the organisations this server can reach, by name."
    assert "org" in doc


@pytest.mark.anyio
async def test_list_organisations_as_a_tool() -> None:
    payload = await mcp_call(server, "cashctrl_list_organisations", {})
    assert payload["data"] == [DEMO]
    assert payload["meta"]["tenant"] is None


@pytest.mark.anyio
async def test_the_organisation_list_is_on_the_read_server() -> None:
    assert "cashctrl_list_organisations" in {tool.name for tool in await server.list_tools()}


def test_list_organisations_as_a_route() -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from xippios.cashctrl.http import router

    app = FastAPI()
    app.include_router(router)
    response = TestClient(app).get("/cashctrl/list_organisations")
    assert response.status_code == 200
    assert response.json()["data"] == [DEMO]
    assert response.json()["meta"]["tenant"] is None


# Per-task tests. Every fixture was recorded on 2026-10-23 from the demo organisation, whose
# books are synthetic: CashCtrl's defaults plus what scripts/seed_demo.py wrote.


def test_list_fiscal_periods_replays_the_recorded_list(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    route = replay_fixture("fiscalperiod_list", "default")
    result = tasks.list_fiscal_periods(DEMO)
    assert sent_query(route) == {}, "the operation documents no parameters"
    assert result.meta.source == "cashctrl"
    assert result.meta.endpoint == "fiscalperiod/list.json"
    assert result.meta.request == {"org": DEMO}
    assert (result.meta.published_at, result.meta.vintage) == (None, None)
    assert result.meta.total == 2, "upstream's total (sdk-core ADR-0034)"
    assert [(period.id, period.name) for period in result.data] == [(2, "2025"), (1, "2026")]
    first = result.data[0]  # created by the seeder, as the API user
    assert (first.start, first.end) == (
        datetime(2025, 1, 1),
        datetime(2025, 12, 31, 23, 59, 59),
    ), "upstream sends a time of day, kept: naive, as upstream names no zone"
    assert first.end.tzinfo is None
    assert (first.salary_start, first.salary_end) == (
        datetime(2025, 1, 1),
        datetime(2025, 12, 31, 23, 59, 59),
    )
    assert first.last_entry_date == datetime(2025, 12, 15), "undocumented: kept a datetime"
    assert first.created == datetime(2026, 10, 23, 10, 29, 24)
    assert first.created_by == "API:REDACTED", "the recorder scrubs the API user tag"
    assert (first.is_closed, first.closed_month_ids) == (False, [])
    assert first.open_month_ids[:2] == ["2025-01", "2025-02"]
    assert len(first.open_month_ids) == 12
    assert result.data[1].created_by == "SYSTEM"
    assert [period.is_current for period in result.data] == [True, False]


@pytest.mark.anyio
async def test_list_fiscal_periods_as_a_tool(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    replay_fixture("fiscalperiod_list", "default")
    payload = await mcp_call(server, "cashctrl_list_fiscal_periods", {"org": DEMO})
    last = payload["data"][-1]
    assert "is_current" in last, "results carry the snake_case names (validation_alias)"
    assert "isCurrent" not in last, "never upstream's spelling: the adapters dump by alias"
    assert (last["id"], last["start"], last["end"], last["is_current"]) == (
        1,
        "2026-01-01T00:00:00",
        "2026-12-31T23:59:59",
        False,
    ), "the time upstream sends, with no zone and no text beside it"
    assert payload["meta"]["endpoint"] == "fiscalperiod/list.json"
    assert payload["meta"]["request"] == {"org": DEMO}


TIMED_FIELDS: dict[type[UpstreamModel], tuple[str, ...]] = {
    models.FiscalPeriod: ("start", "end", "salary_start", "salary_end"),
    models.TaxRate: ("date_valid",),
    models.JournalEntry: ("date_added", "start_date", "end_date"),
    models.PersonDetail: ("date_birth",),
    models.Order: ("date", "start_date", "end_date"),
    models.OrderBookEntry: ("date",),
}
"""The thirteen fields upstream sends as ``2025-12-31 23:59:59.0``, a date with a time of day."""


@pytest.mark.parametrize("model", TIMED_FIELDS, ids=lambda model: model.__name__)
def test_a_date_upstream_sends_with_its_time_is_read_whole(model: type[UpstreamModel]) -> None:
    """A naive ``datetime``, the type that keeps everything upstream sends, with no text beside.

    https://github.com/xippios/sdk-usda-esr/issues/60, part 3: upstream names no zone.
    """
    for name in TIMED_FIELDS[model]:
        annotation = model.model_fields[name].annotation
        assert annotation in (datetime, datetime | None), (name, annotation)
        assert model.model_fields[name].metadata == [], f"{name}: no validator cuts it"
    assert "UpstreamDate" not in dir(models)


NAMED_CODES: dict[type[UpstreamModel], dict[str, str]] = {
    models.Person: {"language": "language_name", "country": "country_name"},
    models.PersonProjection: {"language": "language_name", "country": "country_name"},
    models.PersonDetail: {"language": "language_name", "language_code": "language_name"},
    models.PersonDetailProjection: {
        "language": "language_name",
        "language_code": "language_name",
    },
    models.ReportTreeNode: {"type": "type_name"},
}
"""Each code field whose name the same record carries beside it, with the field of the name."""


def codes_beside_their_names() -> dict[type[UpstreamModel], dict[str, str]]:
    """Every field ``<code>`` or ``<code>_code`` of a model with a text ``<code>_name`` beside it.

    An id is left out: it names a record of the organisation's own books, which its list
    reads, and no code. So is a code whose name field holds no text, such as a person's
    ``gender`` and an order category's ``type``, beside a name only ever seen ``null`` and
    kept as sent.
    """
    text, code = (str, str | None), (str, int, str | None, int | None)
    found: dict[type[UpstreamModel], dict[str, str]] = {}
    for name in models.__all__:
        model = getattr(models, name)
        if not (isinstance(model, type) and issubclass(model, UpstreamModel)):
            continue
        fields = model.model_fields
        for field, info in fields.items():
            label = f"{field.removesuffix('_code')}_name"
            if field.endswith("_id") or label == field or label not in fields:
                continue
            if fields[label].annotation in text and info.annotation in code:
                found.setdefault(model, {})[field] = label
    return found


def test_a_code_beside_its_name_is_named_by_it() -> None:
    """A code whose name the same record carries declares that field with core's ``NamedBy``.

    Conventions §4 and sdk-core ADR-0067, decision 6: the mark says where a code's name stands,
    so a code and its label stand side by side, and ``meta.names`` takes no entry for it, since
    the name stands on the record in upstream's words. The table holds every such field that
    the models declare, so a new model with a code beside its name fails here until it is marked.
    """
    assert codes_beside_their_names() == NAMED_CODES
    for model, codes in NAMED_CODES.items():
        for field, label in codes.items():
            marks = [
                mark for mark in model.model_fields[field].metadata if isinstance(mark, NamedBy)
            ]
            assert marks == [NamedBy(label)], f"{model.__name__}.{field}"


# fiscalperiod/read.json, recorded on 2026-11-17: by id (2026), without an id (the current
# period, 2025) and for an unknown id.


def test_get_fiscal_period_replays_the_recorded_read(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    assert recorded_query(recorded(fixtures_dir, "fiscalperiod_read", "by_id")) == {"id": "1"}
    route = replay_fixture("fiscalperiod_read", "by_id", match_params=["id"])
    result = tasks.get_fiscal_period(DEMO, FP2026)
    assert sent_query(route) == {"id": str(FP2026)}
    assert (result.meta.source, result.meta.endpoint) == ("cashctrl", "fiscalperiod/read.json")
    assert result.meta.request == {"org": DEMO, "id": FP2026}
    assert (result.meta.tenant, result.meta.total) == (DEMO, None)
    period = result.data
    assert (period.id, period.name, period.created_by) == (FP2026, "2026", "SYSTEM")
    assert (period.start, period.end) == (datetime(2026, 1, 1), datetime(2026, 12, 31, 23, 59, 59))
    assert (period.is_closed, period.closed_month_ids, len(period.open_month_ids)) == (
        False,
        [],
        12,
    )
    assert period.is_current is False
    assert period.last_entry_date is None, "the list sends 2026-09-30; the read sends none"
    assert result.meta.notes == [], "an id names its period: no note"


CURRENT_PERIOD = (
    "No id was sent, so this is the API user's current fiscal period, the one the tasks "
    "answer for when given no fiscal_period_id, though the read sends its is_current as false."
)
"""The note of ``get_fiscal_period`` without an id: one sentence for its one fact, the period
it names, beside the ``is_current`` that the read sends as upstream sends it
(https://github.com/xippios/sdk-cashctrl/issues/203)."""


def test_get_fiscal_period_without_an_id_reads_the_current_period(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    """The read names the current period by its id; its own ``is_current`` is ``False``, kept
    as upstream sends it, and ``meta.notes`` names the period as the current one."""
    assert recorded_query(recorded(fixtures_dir, "fiscalperiod_read", "current")) == {}
    route = replay_fixture("fiscalperiod_read", "current")
    result = tasks.get_fiscal_period(DEMO)
    assert sent_query(route) == {}, "no id: upstream reads the API user's current period"
    assert result.meta.request == {"org": DEMO}
    assert (result.data.id, result.data.name) == (FP2025, "2025")
    listed = {
        p["id"]: p for p in recorded_body(fixtures_dir, "fiscalperiod_list", "default")["data"]
    }
    assert listed[FP2025]["isCurrent"] is True, "the list marks it current"
    assert (result.data.is_current, result.data.current) == (False, False), "as OBSERVED.md notes"
    assert result.meta.notes == [CURRENT_PERIOD]
    assert route.call_count == 1, "the note costs no request"


def test_get_fiscal_period_raises_not_found_for_an_unknown_id(
    replay_fixture: ReplayFixture,
) -> None:
    replay_fixture("fiscalperiod_read", "unknown_id", match_params=["id"])
    with pytest.raises(NotFoundError, match="This fiscal period does not exist"):
        tasks.get_fiscal_period(DEMO, 999999999)


@pytest.mark.anyio
async def test_get_fiscal_period_as_a_tool(replay_fixture: ReplayFixture) -> None:
    replay_fixture("fiscalperiod_read", "by_id", match_params=["id"])
    payload = await mcp_call(server, "cashctrl_get_fiscal_period", {"org": DEMO, "id": FP2026})
    assert (payload["data"]["id"], payload["data"]["start"]) == (FP2026, "2026-01-01T00:00:00")
    assert payload["meta"]["request"] == {"org": DEMO, "id": FP2026}
    assert payload["meta"].get("notes", []) == [], "an id names its period: no note"


@pytest.mark.anyio
async def test_get_fiscal_period_as_a_tool_without_an_id(replay_fixture: ReplayFixture) -> None:
    replay_fixture("fiscalperiod_read", "current")
    payload = await mcp_call(server, "cashctrl_get_fiscal_period", {"org": DEMO})
    assert (payload["data"]["id"], payload["data"]["name"]) == (FP2025, "2025")
    assert payload["meta"]["request"] == {"org": DEMO}
    assert (payload["data"]["is_current"], payload["meta"]["notes"]) == (False, [CURRENT_PERIOD])


def test_list_currencies_replays_the_recorded_list(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    route = replay_fixture("currency_list", "default")
    result = tasks.list_currencies(DEMO)
    assert sent_query(route) == {}, "the operation documents no parameters"
    assert result.meta.endpoint == "currency/list.json"
    assert result.meta.request == {"org": DEMO}
    assert result.meta.total == 3
    assert [(c.id, c.code, c.is_default) for c in result.data] == [
        (1, "CHF", True),
        (2, "EUR", False),
        (3, "USD", False),
    ]
    chf, eur, usd = result.data
    assert isinstance(eur.rate, Decimal)
    assert (eur.rate, usd.rate) == (Decimal("0.920261"), Decimal("0.820845"))
    assert chf.rate == Decimal(1)
    assert chf.description == (
        "<values><de>Schweizer Franken</de><en>Swiss Franc</en>"
        "<fr>Franc suisse</fr><it>Franco svizzero</it></values>"
    ), "localised text kept verbatim"
    assert [(c.is_auto, c.value) for c in result.data] == [(False, "1"), (True, "2"), (True, "3")]
    assert chf.created == datetime(2026, 10, 23, 7, 6, 39)
    assert chf.created_by == "SYSTEM"


@pytest.mark.anyio
async def test_list_currencies_as_a_tool(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    replay_fixture("currency_list", "default")
    payload = await mcp_call(server, "cashctrl_list_currencies", {"org": DEMO})
    eur = payload["data"][1]
    assert (eur["code"], eur["rate"], eur["is_default"]) == ("EUR", 0.920261, False)
    assert payload["meta"]["endpoint"] == "currency/list.json"


def test_list_tax_codes_replays_the_recorded_list(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    route = replay_fixture("tax_list", "default")
    result = tasks.list_tax_codes(DEMO)
    assert sent_query(route) == {}, "the operation documents no parameters"
    assert result.meta.endpoint == "tax/list.json"
    assert result.meta.request == {"org": DEMO}
    assert len(result.data) == result.meta.total == 20, "CashCtrl's default tax codes"
    code = next(tax for tax in result.data if tax.code == "UN1")
    assert code.id == 9
    assert code.current_percentage == Decimal("8.1")
    assert isinstance(code.current_percentage, Decimal)
    assert code.current_percentage_flat is None
    assert (code.form_codes, code.account_display) == ("200, 303", "2200")
    assert code.is_inactive is False
    (rate,) = code.rates
    assert (rate.percentage, rate.date_valid, rate.percentage_flat) == (Decimal("8.1"), None, None)
    (component,) = code.components
    assert (component.account_id, component.calc_type, component.apply_rule) == (
        33,
        "NET",
        "REVENUE",
    )
    assert component.is_input_tax is False
    both = next(tax for tax in result.data if tax.code == "BN1")
    assert [(c.account_id, c.apply_rule, c.is_input_tax) for c in both.components] == [
        (33, "CREDIT", False),
        (34, "DEBIT", True),
    ], "up to two components"
    assert both.account_display == "2200, 1170"
    assert [tax.code for tax in result.data if tax.is_inactive] == []


@pytest.mark.anyio
async def test_list_tax_codes_as_a_tool(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    replay_fixture("tax_list", "default")
    payload = await mcp_call(server, "cashctrl_list_tax_codes", {"org": DEMO})
    code = next(tax for tax in payload["data"] if tax["code"] == "UN1")
    assert code["rates"][0]["percentage"] == 8.1
    assert code["components"][0]["account_id"] == 33
    assert payload["meta"]["endpoint"] == "tax/list.json"


NUMBER_1020 = Filter(comparison="eq", field="number", value="1020")
UNVALIDATED = Filter.model_construct(  # built without validation, so the type is bypassed
    comparison="equals",  # type: ignore[arg-type]
    field="number",
    value="1000",
)


def recorded(fixtures_dir: Path, endpoint: str, case: str) -> Fixture:
    """The recorded exchange ``<endpoint>/<case>``; core's ``recorded_query`` reads its query."""
    return load_fixture(fixture_path(fixtures_dir, endpoint, case))


def test_list_accounts_replays_a_narrowed_list(
    replay_fixture: Callable[[str, str], respx.Route], fixtures_dir: Path
) -> None:
    route = replay_fixture("account_list", "only_active_finanz")
    result = tasks.list_accounts(DEMO, only_active=True, query="Finanz")
    sent = sent_query(route)
    assert sent == {"onlyActive": "true", "query": "Finanz"}
    assert sent == recorded_query(recorded(fixtures_dir, "account_list", "only_active_finanz"))
    assert result.meta.endpoint == "account/list.json"
    assert result.meta.request == {"org": DEMO, **sent}
    assert result.meta.total == 8
    assert [account.number for account in result.data] == [
        "1400",
        "1430",
        "1440",
        "1441",
        "2120",
        "2420",
        "6900",
        "6950",
    ], "upstream's default order: by number"
    account = next(account for account in result.data if account.number == "6900")
    assert account.id == 26
    assert account.name.startswith("<values><de>Finanzaufwand</de>"), "kept verbatim"
    assert (account.category_id, account.account_class, account.currency_code) == (
        64,
        "EXPENSE",
        "CHF",
    )
    # The bank fees of 2025 (docs/demo-org.md), the period the API user has as current.
    assert isinstance(account.end_amount, Decimal)
    assert (account.opening_amount, account.end_amount) == (Decimal(0), Decimal(120))
    assert account.default_currency_end_amount == Decimal(120)
    assert (account.currency_id, account.tax_id, account.cost_center_ids) == (None, None, None)
    assert (account.is_inactive, account.is_bank_account) == (False, False)
    assert account.created == datetime(2026, 10, 23, 7, 6, 39)
    assert {a.account_class for a in result.data} == {"ASSET", "LIABILITY", "EXPENSE"}


def test_an_account_takes_currency_id_as_a_number_a_string_or_null(fixtures_dir: Path) -> None:
    """The recorded entry, its ``currencyId`` changed in memory to a number and a string, forms
    no committed entry carries: they carry ``null``. The changed entry is an input of the test,
    not an answer from CashCtrl."""
    fixture = fixture_path(fixtures_dir, "account_list", "only_active_finanz")
    entry = json.loads(load_fixture(fixture).response.body)["data"][0]
    assert entry["currencyId"] is None
    for sent, parsed in (("2", 2), (2, 2), (None, None)):
        assert Account.model_validate({**entry, "currencyId": sent}).currency_id == parsed


def test_list_accounts_sends_the_filter_as_upstream_reads_it(
    replay_fixture: Callable[[str, str], respx.Route], fixtures_dir: Path
) -> None:
    route = replay_fixture("account_list", "filter_number_eq")
    result = tasks.list_accounts(DEMO, filter=[NUMBER_1020])
    sent = sent_query(route)
    assert sent == {"filter": '[{"comparison":"eq","field":"number","value":"1020"}]'}
    assert sent == recorded_query(recorded(fixtures_dir, "account_list", "filter_number_eq"))
    assert result.meta.request == {"org": DEMO, **sent}
    (account,) = result.data
    assert (account.id, account.number, account.is_inactive) == (3, "1020", False)
    assert (account.category_id, account.account_class) == (51, "ASSET")
    # The bank account at the end of 2025 (docs/demo-org.md): share capital, invoices paid,
    # rent, a purchase, fees; 101'230.00 in the current period, 2025.
    assert (account.opening_amount, account.end_amount) == (Decimal(0), Decimal(101230))


def test_list_accounts_takes_filters_as_mappings_too(
    replay_fixture: Callable[[str, str], respx.Route], fixtures_dir: Path
) -> None:
    """The second call sends another filter and is answered by account_list/filter_number_eq
    within the one operation, in a part of the test that asserts only what was sent
    (conventions §10, kind 3)."""
    route = replay_fixture("account_list", "filter_number_eq")
    item = {"comparison": "eq", "field": "number", "value": "1020"}
    arguments: dict[str, typing.Any] = {"filter": [item]}
    result = tasks.list_accounts(DEMO, **arguments)
    sent = sent_query(route)
    assert sent == recorded_query(recorded(fixtures_dir, "account_list", "filter_number_eq"))
    assert [account.number for account in result.data] == ["1020"]
    arguments = {"filter": [{"field": "number", "value": ["1000", "1020"]}]}
    tasks.list_accounts(DEMO, **arguments)
    assert sent_query(route) == {
        "filter": '[{"comparison":"like","field":"number","value":["1000","1020"]}]'
    }, "a mapping is validated into a Filter: upstream's default comparison is sent"


def test_the_filter_encoding_keeps_lists_and_text() -> None:
    filters = [Filter(field="name", value=["Kasse", "Büro"]), NUMBER_1020]
    assert api.encode_filter(filters) == (
        '[{"comparison":"like","field":"name","value":["Kasse","Büro"]},'
        '{"comparison":"eq","field":"number","value":"1020"}]'
    )
    assert api.account_list_params(filter=[], only_active=False, dir="DESC") == {
        "onlyActive": "false",
        "dir": "DESC",
    }


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"dir": "up"}, "dir must be ASC or DESC, not 'up'"),
        ({"dir": "asc"}, "dir must be ASC or DESC, not 'asc'"),
        (
            {"filter": [{"comparison": "equals", "field": "number", "value": "1000"}]},
            "filter[0].comparison must be one of eq, like, gt, lt, not 'equals'",
        ),
        (
            {"filter": [UNVALIDATED]},
            "filter[0].comparison must be one of eq, like, gt, lt, not 'equals'",
        ),
        ({"filter": '[{"field": "number"}]'}, "filter takes a list of filters"),
        (
            {"filter": [{"field": "number", "value": "1000", "op": "eq"}]},
            "filter[0].op: Extra inputs are not permitted",
        ),
        ({"filter": [{"value": "1000"}]}, "filter[0].field: Field required"),
        ({"filter": [1000]}, "filter[0] must be a Filter or a mapping, not int"),
        ({"query": 1000}, "query must be a string, not int"),
        ({"sort": ["number"]}, "sort must be a string, not list"),
    ],
)
def test_list_accounts_refuses_what_upstream_would_ignore(
    respx_mock: respx.MockRouter, arguments: dict[str, typing.Any], message: str
) -> None:
    with pytest.raises(InvalidRequestError, match=re.escape(message)) as info:
        tasks.list_accounts(DEMO, **arguments)
    assert str(info.value).endswith(". Nothing was sent.")
    assert not respx_mock.calls


def test_a_refusal_names_the_first_problem_and_that_nothing_was_sent(
    respx_mock: respx.MockRouter,
) -> None:
    """One refusal names the first problem it finds and stops (sdk-core ADR-0061, decision 7).

    Three problems: ``dir``, and two in the second filter. The refusal names ``dir``
    alone; given a good ``dir``, it names the filter's first, its ``comparison``.
    """
    bad = {"comparison": "EQ", "field": "number", "value": 1000}
    arguments: dict[str, typing.Any] = {"dir": "down", "filter": [NUMBER_1020, bad]}
    with pytest.raises(InvalidRequestError) as info:
        tasks.list_accounts(DEMO, **arguments)
    assert str(info.value) == "dir must be ASC or DESC, not 'down'. Nothing was sent."
    arguments["dir"] = "DESC"
    with pytest.raises(InvalidRequestError) as info:
        tasks.list_accounts(DEMO, **arguments)
    assert str(info.value) == (
        "filter[1].comparison must be one of eq, like, gt, lt, not 'EQ'. Nothing was sent."
    )
    assert not respx_mock.calls


SOURCE_FILES = sorted((Path(__file__).resolve().parent.parent / "src").rglob("*.py"))
"""Every module of the package, for the checks that read its code."""


def test_no_module_gathers_problems_and_every_refusal_is_built_once() -> None:
    """No list of every problem stands in the code, and one function words a refusal.

    ``_client.refused`` builds each of the package's own refusals of the call as given,
    so each ends with what was sent (https://github.com/xippios/sdk-cashctrl/issues/138).
    """
    built = {}
    for path in SOURCE_FILES:
        code = path.read_text(encoding="utf-8")
        assert not re.search(r"\bproblems\s*(?::|=|\.append|\+=)", code), path.name
        built[path.name] = len(re.findall(r"\bInvalidRequestError\(", code))
    assert {name: count for name, count in built.items() if count} == {"_client.py": 1}


@pytest.mark.anyio
async def test_the_tool_schema_shows_the_value_sets() -> None:
    tools = {tool.name: tool for tool in await server.list_tools()}
    schema = tools["cashctrl_list_accounts"].input_schema
    assert {"enum": ["ASC", "DESC"], "type": "string"} in schema["properties"]["dir"]["anyOf"]
    comparison = schema["$defs"]["Filter"]["properties"]["comparison"]
    assert (comparison["enum"], comparison["default"]) == (["eq", "like", "gt", "lt"], "like")
    assert set(schema["$defs"]["Filter"]["required"]) == {"field", "value"}


@pytest.mark.anyio
async def test_list_accounts_as_a_tool(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    replay_fixture("account_list", "filter_number_eq")
    item = {"comparison": "eq", "field": "number", "value": "1020"}
    payload = await mcp_call(server, "cashctrl_list_accounts", {"org": DEMO, "filter": [item]})
    (account,) = payload["data"]
    assert (account["number"], account["end_amount"], account["is_inactive"]) == (
        "1020",
        101230,
        False,
    )
    assert payload["meta"]["request"]["filter"] == (
        '[{"comparison":"eq","field":"number","value":"1020"}]'
    )


ACCOUNTS_NOTE = "narrow the chart with query, filter, category_id or only_active to see the rest"
"""What a chart of accounts cut by its cap tells the agent: the filters of ``list_accounts``."""


def chart_of(fixtures_dir: Path, accounts: int) -> dict[str, typing.Any]:
    """The recorded list lengthened in memory to ``accounts`` accounts (conventions §10, kind 4).

    Each is a copy of the recorded account that the tool sends in the most bytes, its name in
    four languages, with an id and a number of its own: a chart of such accounts is the
    largest the recorded ones make.
    """
    body = recorded_body(fixtures_dir, "account_list", "only_active_finanz")
    largest = max(body["data"], key=lambda entry: len(json.dumps(entry, ensure_ascii=False)))
    body["data"] = [
        {**largest, "id": 1000 + index, "number": str(10000 + index)} for index in range(accounts)
    ]
    body["total"] = accounts
    return body


@pytest.mark.anyio
async def test_a_chart_of_300_accounts_reaches_the_tool_whole(
    respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    """https://github.com/xippios/sdk-cashctrl/issues/202: the list is the one place that gives
    an account's id, so the tool returns a chart of 300 accounts whole, without a note. The
    chart is the recorded list lengthened in memory (conventions §10, kind 4)."""
    chart = chart_of(fixtures_dir, 300)
    respx_mock.get(f"{BASE}/account/list.json").mock(return_value=answer_with(chart))
    payload = await mcp_call(server, "cashctrl_list_accounts", {"org": DEMO})
    assert len(payload["data"]) == payload["meta"]["total"] == 300
    assert "note" not in payload
    assert [row["id"] for row in payload["data"]] == list(range(1000, 1300))


@pytest.mark.anyio
async def test_a_chart_over_its_cap_names_the_filters_of_list_accounts(
    respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    """A chart of 600 of the largest recorded account passes the cap: cut, with the note. The
    chart is the recorded list lengthened in memory (conventions §10, kind 4)."""
    chart = chart_of(fixtures_dir, 600)
    respx_mock.get(f"{BASE}/account/list.json").mock(return_value=answer_with(chart))
    payload = await mcp_call(server, "cashctrl_list_accounts", {"org": DEMO})
    assert 300 < len(payload["data"]) < 600
    assert payload["meta"]["total"] == 600
    assert payload["note"].startswith(f"showing {len(payload['data'])} of 600 rows")
    assert payload["note"].endswith(ACCOUNTS_NOTE)


def test_list_accounts_is_a_post_route(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from xippios.cashctrl.http import router

    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    replay_fixture("account_list", "only_active_finanz")
    body = {"org": DEMO, "only_active": True, "query": "Finanz"}
    response = client.post("/cashctrl/list_accounts", json=body)
    assert response.status_code == 200, response.text
    row = response.json()["data"][0]
    assert ("end_amount" in row, "endAmount" in row) == (True, False), "snake_case over HTTP"
    numbers = [account["number"] for account in response.json()["data"]]
    assert (len(numbers), numbers[-2:]) == (8, ["6900", "6950"])


def account_1020_id(fixtures_dir: Path) -> int:
    """The id of account 1020 as the filtered list recorded it: the id ``by_id`` reads."""
    fixture = load_fixture(fixture_path(fixtures_dir, "account_list", "filter_number_eq"))
    (entry,) = json.loads(fixture.response.body)["data"]
    assert entry["number"] == "1020"
    return int(entry["id"])


BANK = (
    "<values><de>Bank</de><en>Bank account</en><fr>Compte courant</fr>"
    "<it>Conto corrente</it></values>"
)


def test_get_account_replays_the_recorded_read(
    replay_fixture: Callable[[str, str], respx.Route], fixtures_dir: Path
) -> None:
    account_id = account_1020_id(fixtures_dir)
    assert recorded_query(recorded(fixtures_dir, "account_read", "by_id")) == {
        "id": str(account_id)
    }
    route = replay_fixture("account_read", "by_id")
    result = tasks.get_account(DEMO, account_id)
    assert sent_query(route) == {"id": str(account_id)}
    assert result.meta.endpoint == "account/read.json"
    assert result.meta.request == {"org": DEMO, "id": account_id}
    account = result.data
    assert (account.id, account.number, account.category_id) == (account_id, "1020", 51)
    assert (account.name, account.full_name) == (BANK, f"1020 {BANK}")
    assert (account.account_class, account.is_inactive) == ("ASSET", False)
    # The read sends no currency code for an account in the default currency; the list
    # entry of the same account says CHF (account_list/filter_number_eq).
    assert (account.currency_id, account.currency_code) == (None, None)
    assert (account.is_foreign_currency, account.is_default_currency) == (False, True)
    assert (account.attachments, account.allocations) == ([], [])
    assert (account.custom, account.notes, account.tax_id) == (None, None, None)
    assert account.last_updated == datetime(2026, 10, 23, 7, 6, 39)
    assert account.last_updated_by == "SYSTEM"


def test_get_account_raises_not_found_for_an_unknown_id(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    replay_fixture("account_read", "unknown_id")
    with pytest.raises(NotFoundError, match="This account does not exist"):
        tasks.get_account(DEMO, 999999999)


@pytest.mark.anyio
async def test_get_account_as_a_tool(
    replay_fixture: Callable[[str, str], respx.Route], fixtures_dir: Path
) -> None:
    account_id = account_1020_id(fixtures_dir)
    replay_fixture("account_read", "by_id")
    payload = await mcp_call(server, "cashctrl_get_account", {"org": DEMO, "id": account_id})
    data = payload["data"]
    assert (data["number"], data["currency_id"], data["is_default_currency"]) == (
        "1020",
        None,
        True,
    )
    assert payload["meta"]["request"] == {"org": DEMO, "id": account_id}


# Journal entries, persons and orders: the offset-paged lists and their reads. The 2025
# journal holds 12 entries (docs/demo-org.md), recorded in pages of five: 5, 5 and 2, and
# the page past the end; 2026 holds 38, recorded as its first page of five.

JOURNAL_LIST_URL = "https://demo.cashctrl.com/api/v1/journal/list.json"
FP2025 = 2
FP2026 = 1
FP2025_PAGES = {
    0: "fp2025_start_0_limit_5",
    5: "fp2025_start_5_limit_5",
    10: "fp2025_start_10_limit_5",
    15: "fp2025_start_15_limit_5",
}


@pytest.fixture
def periods(replay_fixture: ReplayFixture) -> respx.Route:
    """The recorded fiscal periods, 2025 and 2026, which every task given a fiscal period
    reads first, to refuse one that no period has."""
    return replay_fixture("fiscalperiod_list", "default")


def recorded_body(fixtures_dir: Path, endpoint: str, case: str) -> dict[str, typing.Any]:
    """The decoded JSON body of a recorded answer."""
    body: dict[str, typing.Any] = json.loads(
        load_fixture(fixture_path(fixtures_dir, endpoint, case)).response.body
    )
    return body


def answer_with(body: dict[str, typing.Any]) -> httpx.Response:
    return httpx.Response(200, json=body)


@pytest.fixture
def journal_2025_pages(fixtures_dir: Path) -> dict[int, dict[str, typing.Any]]:
    """The recorded 2025 pages of five, keyed by the ``start`` they were recorded with."""
    return {
        start: recorded_body(fixtures_dir, "journal_list", case)
        for start, case in FP2025_PAGES.items()
    }


def serve_by_start(respx_mock: respx.MockRouter, fixtures_dir: Path) -> respx.Route:
    """A route answering each request with the 2025 page recorded for its ``start``.

    ``replay_fixture`` ignores query strings, so the multi-page replay dispatches on the
    ``start`` each request sends; a ``start`` nothing was recorded for fails the test.
    """

    def answer(request: httpx.Request) -> httpx.Response:
        case = FP2025_PAGES[int(request.url.params["start"])]
        return response_from_fixture(load_fixture(fixture_path(fixtures_dir, "journal_list", case)))

    return respx_mock.get(JOURNAL_LIST_URL).mock(side_effect=answer)


def starts(route: respx.Route) -> list[int]:
    return [int(call.request.url.params["start"]) for call in route.calls]


@pytest.mark.usefixtures("periods")
def test_list_journal_entries_with_limit_is_one_page_and_upstreams_total(
    replay_fixture: Callable[[str, str], respx.Route], fixtures_dir: Path
) -> None:
    route = replay_fixture("journal_list", "fp2026_start_0_limit_5")
    result = tasks.list_journal_entries(DEMO, fiscal_period_id=FP2026, limit=5)
    sent = sent_query(route)
    assert route.call_count == 1, "limit given: one request, after the fiscal periods' one"
    assert sent == {"fiscalPeriodId": "1", "start": "0", "limit": "5"}
    assert sent == recorded_query(recorded(fixtures_dir, "journal_list", "fp2026_start_0_limit_5"))
    assert result.meta.endpoint == "journal/list.json"
    assert result.meta.request == {"org": DEMO, "fiscalPeriodId": 1, "start": 0, "limit": 5}
    assert (len(result.data), result.meta.total) == (5, 38), "upstream's count, not len(data)"
    # Newest first (upstream's default: dateAdded, DESC).
    assert [entry.date_added for entry in result.data] == [
        datetime(2026, 9, 30),
        datetime(2026, 9, 22),
        datetime(2026, 9, 15),
        datetime(2026, 9, 4),
        datetime(2026, 8, 31),
    ]
    fees, collective, invoice = result.data[:3]
    assert (fees.id, fees.type, fees.amount) == (48, "MANUAL", Decimal(45))
    assert isinstance(fees.amount, Decimal)
    assert (fees.debit_id, fees.credit_id, fees.associate_id) == (26, 3, None)
    assert fees.debit_name is not None
    assert fees.debit_name.startswith("6900 <values>")
    assert (collective.id, collective.type, collective.items_count) == (47, "COLLECTIVE", 3)
    assert (collective.debit_id, collective.credit_id) == (None, 3), "lines are in the read"
    assert (invoice.reference, invoice.tax_code) == ("RE-2026-007", "UN1")
    assert invoice.tax_rate == Decimal("8.1")
    assert isinstance(invoice.tax_rate, Decimal)
    assert (invoice.associate_id, invoice.associate_name) == (7, "Muster Consulting GmbH")
    assert (invoice.currency_code, invoice.currency_rate) == ("CHF", Decimal(1))
    assert (invoice.order_id, invoice.is_recurring) == (None, False)
    assert invoice.created_by == "API:REDACTED"


@pytest.mark.usefixtures("periods")
def test_list_journal_entries_pages_from_start(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    route = replay_fixture("journal_list", "fp2025_start_10_limit_5")
    result = tasks.list_journal_entries(DEMO, fiscal_period_id=FP2025, start=10, limit=5)
    assert sent_query(route) == {
        "fiscalPeriodId": "2",
        "start": "10",
        "limit": "5",
    }
    assert [entry.id for entry in result.data] == [2, 1]
    assert result.meta.total == 12
    assert result.data[-1].amount == Decimal(100000), "the share capital, January 2025"


@pytest.mark.usefixtures("periods")
def test_a_page_past_the_end_is_empty_with_upstreams_total(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    """HTTP 200, ``data`` empty, ``total`` unchanged (``docs/upstream/OBSERVED.md``)."""
    route = replay_fixture("journal_list", "fp2025_start_15_limit_5")
    result = tasks.list_journal_entries(DEMO, fiscal_period_id=FP2025, start=15, limit=5)
    assert route.call_count == 1
    assert (result.data, result.meta.total) == ([], 12)


@pytest.mark.usefixtures("periods")
def test_list_journal_entries_without_limit_collects_every_page(
    respx_mock: respx.MockRouter, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tasks, "PAGE_SIZE", 5)  # the size the pages were recorded with
    route = serve_by_start(respx_mock, fixtures_dir)
    result = tasks.list_journal_entries(DEMO, fiscal_period_id=FP2025)
    assert [dict(call.request.url.params) for call in route.calls] == [
        {"fiscalPeriodId": "2", "start": str(start), "limit": "5"} for start in (0, 5, 10)
    ], "three requests: the third page is short"
    assert [entry.id for entry in result.data] == list(range(12, 0, -1))
    assert result.meta.total == 12
    assert result.meta.request == {"org": DEMO, "fiscalPeriodId": 2, "start": 0}, (
        "limit, the page size, is left out: the same arguments collect the same entries"
    )


@pytest.mark.usefixtures("periods")
def test_start_without_limit_collects_every_page_from_start(
    respx_mock: respx.MockRouter, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tasks, "PAGE_SIZE", 5)
    route = serve_by_start(respx_mock, fixtures_dir)
    result = tasks.list_journal_entries(DEMO, fiscal_period_id=FP2025, start=5)
    assert starts(route) == [5, 10]
    assert [entry.id for entry in result.data] == [7, 6, 5, 4, 3, 2, 1]
    assert result.meta.total == 12
    assert result.meta.request == {"org": DEMO, "fiscalPeriodId": 2, "start": 5}


@pytest.mark.usefixtures("periods")
def test_the_default_page_size_is_upstreams_100(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    """The recorded page at start 10 and limit 5 answers the request at start 0 and limit 100
    within the one operation, a state upstream answers alike: the twelve entries of 2025 make
    a page shorter than 100 there too, so one request ends the collection, and the test
    asserts what was sent (conventions §10, kind 3)."""
    assert tasks.PAGE_SIZE == 100
    route = replay_fixture("journal_list", "fp2025_start_10_limit_5")
    tasks.list_journal_entries(DEMO, fiscal_period_id=FP2025)
    assert route.call_count == 1, "a page shorter than 100 ends the collection"
    assert sent_query(route)["limit"] == "100", "sent explicitly"


@pytest.mark.usefixtures("periods")
def test_collecting_stops_at_upstreams_total_without_a_further_request(
    respx_mock: respx.MockRouter,
    journal_2025_pages: dict[int, dict[str, typing.Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pages of four end exactly at the 12 upstream counts: no fourth, empty request.

    The answers are the recorded 2025 pages changed in memory, cut by each request's
    ``start`` and ``limit`` as upstream cuts them (conventions §10, kind 4).
    """
    entries = [entry for start in (0, 5, 10) for entry in journal_2025_pages[start]["data"]]
    monkeypatch.setattr(tasks, "PAGE_SIZE", 4)

    def answer(request: httpx.Request) -> httpx.Response:
        start, limit = (int(request.url.params[name]) for name in ("start", "limit"))
        return answer_with({"total": 12, "data": entries[start : start + limit]})

    route = respx_mock.get(JOURNAL_LIST_URL).mock(side_effect=answer)
    result = tasks.list_journal_entries(DEMO, fiscal_period_id=FP2025)
    assert starts(route) == [0, 4, 8]
    assert (len(result.data), result.meta.total) == (12, 12)


@pytest.mark.usefixtures("periods")
def test_the_count_kept_is_the_last_pages_and_never_corrected(
    respx_mock: respx.MockRouter,
    journal_2025_pages: dict[int, dict[str, typing.Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Conventions §4: a mismatch with ``len(data)`` is upstream's and stays: the recorded
    pages, the last one's ``total`` changed in memory (conventions §10, kind 4)."""
    monkeypatch.setattr(tasks, "PAGE_SIZE", 5)
    pages = {**journal_2025_pages, 10: {**journal_2025_pages[10], "total": 11}}

    def answer(request: httpx.Request) -> httpx.Response:
        return answer_with(pages[int(request.url.params["start"])])

    respx_mock.get(JOURNAL_LIST_URL).mock(side_effect=answer)
    result = tasks.list_journal_entries(DEMO, fiscal_period_id=FP2025)
    assert (len(result.data), result.meta.total) == (12, 11)


def serve_counted(
    respx_mock: respx.MockRouter, entries: list[typing.Any], total: int
) -> respx.Route:
    """A route cutting ``entries`` by each request's ``start`` and ``limit``, counting ``total``.

    The answers are recorded 2025 entries with upstream's count changed in memory, as a
    longer list would answer (conventions §10, kind 4).
    """

    def answer(request: httpx.Request) -> httpx.Response:
        start, limit = (int(request.url.params[name]) for name in ("start", "limit"))
        rows = [entries[index % len(entries)] for index in range(start, min(start + limit, total))]
        return answer_with({"total": total, "data": rows})

    return respx_mock.get(JOURNAL_LIST_URL).mock(side_effect=answer)


@pytest.mark.usefixtures("periods")
def test_a_walk_fetches_at_most_24_pages(
    respx_mock: respx.MockRouter,
    journal_2025_pages: dict[int, dict[str, typing.Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """24 pages of one entry are 24 requests, the bound for Python and MCP alike."""
    assert tasks.WALK_PAGES == 24
    monkeypatch.setattr(tasks, "PAGE_SIZE", 1)
    route = serve_counted(respx_mock, journal_2025_pages[0]["data"], 24)
    result = tasks.list_journal_entries(DEMO, fiscal_period_id=FP2025)
    assert (route.call_count, len(result.data), result.meta.total) == (24, 24, 24)


def test_a_walk_with_a_period_spends_the_requests_its_description_states(
    respx_mock: respx.MockRouter,
    journal_2025_pages: dict[int, dict[str, typing.Any]],
    monkeypatch: pytest.MonkeyPatch,
    periods: respx.Route,
) -> None:
    """Conventions §8: the description states the most requests of one call, retries counted.

    24 pages and the read of the fiscal periods are 25 requests, 100 at the client's four
    attempts each.
    """
    monkeypatch.setattr(tasks, "PAGE_SIZE", 1)
    route = serve_counted(respx_mock, journal_2025_pages[0]["data"], 24)
    tasks.list_journal_entries(DEMO, fiscal_period_id=FP2025)
    assert (route.call_count, periods.call_count) == (24, 1)
    description = (inspect.getdoc(tasks.list_journal_entries) or "").split("Args:")[0]
    assert "25 requests, 100 with the client's retries" in " ".join(description.split())


WALK_REFUSAL = (
    "the walk needs more than the 24 pages that one call fetches: upstream counts 25 records "
    "on 25 pages of 1, and the walk reached page 1 of 25 after 1 request. It returns "
    "nothing; pass start with limit to fetch one page at a time"
)


@pytest.mark.usefixtures("periods")
def test_a_walk_over_24_pages_is_refused_after_its_first_request(
    respx_mock: respx.MockRouter,
    journal_2025_pages: dict[int, dict[str, typing.Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The refusal names the count, the bound, the paging arguments and the page reached."""
    monkeypatch.setattr(tasks, "PAGE_SIZE", 1)
    route = serve_counted(respx_mock, journal_2025_pages[0]["data"], 25)
    with pytest.raises(InvalidRequestError) as refused:
        tasks.list_journal_entries(DEMO, fiscal_period_id=FP2025)
    assert route.call_count == 1
    assert str(refused.value).startswith(WALK_REFUSAL)


@pytest.mark.anyio
@pytest.mark.usefixtures("periods")
async def test_a_tool_over_24_pages_is_refused_alike(
    respx_mock: respx.MockRouter,
    journal_2025_pages: dict[int, dict[str, typing.Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tasks, "PAGE_SIZE", 1)
    route = serve_counted(respx_mock, journal_2025_pages[0]["data"], 25)
    arguments = {"org": DEMO, "fiscal_period_id": FP2025}
    text = await mcp_call_text(server, "cashctrl_list_journal_entries", arguments)
    assert route.call_count == 1
    assert WALK_REFUSAL in text


@pytest.mark.usefixtures("periods")
def test_a_task_carries_its_answers_time(
    journal_2025_pages: dict[int, dict[str, typing.Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """``meta.retrieved_at`` is the client's time of the answer, the oldest of a walk's.

    The wrapper is replaced by one that answers the recorded 2025 pages, parsed, with a
    time of its own for each, so the task's choice among them shows (conventions §4). Each
    page's ``Answer`` is an input of the test, not an answer from CashCtrl.
    """
    monkeypatch.setattr(tasks, "PAGE_SIZE", 5)
    times = {0: datetime(2026, 11, 24, 9, 0, 2), 5: datetime(2026, 11, 24, 9, 0, 1)}
    times[10] = datetime(2026, 11, 24, 9, 0, 3)

    async def journal_list(
        org: str, *, start: int, limit: int, **_: object
    ) -> Answer[models.ListResponse[models.JournalEntry]]:
        page = models.ListResponse[models.JournalEntry].model_validate(journal_2025_pages[start])
        return Answer(page, times[start].replace(tzinfo=UTC))

    monkeypatch.setattr(api, "journal_list", journal_list)
    walked = tasks.list_journal_entries(DEMO, fiscal_period_id=FP2025)
    assert walked.meta.retrieved_at == times[5].replace(tzinfo=UTC), "the oldest page's"
    one = tasks.list_journal_entries(DEMO, fiscal_period_id=FP2025, start=10, limit=5)
    assert one.meta.retrieved_at == times[10].replace(tzinfo=UTC), "the one page's"


UNFILTERED_LISTS = {
    "account_category_list": "list_account_categories",
    "account_costcenter_category_list": "list_cost_center_categories",
    "currency_list": "list_currencies",
    "fiscalperiod_list": "list_fiscal_periods",
    "inventory_unit_list": "list_units",
    "location_list": "list_locations",
    "person_category_list": "list_person_categories",
    "person_title_list": "list_person_titles",
    "report_tree": "get_report_tree",
    "rounding_list": "list_roundings",
    "salary_certificate_template_list": "list_certificate_templates",
    "salary_insurance_type_list": "list_insurance_types",
    "sequencenumber_list": "list_sequence_numbers",
    "tax_list": "list_tax_codes",
}
"""The wrapper of each task that takes ``org`` and ``lang`` alone and returns every record."""


@pytest.mark.parametrize(("wrapper", "task"), UNFILTERED_LISTS.items(), ids=UNFILTERED_LISTS)
def test_a_list_without_a_filter_carries_its_answers_time(
    wrapper: str, task: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``meta.retrieved_at`` is the client's time of the one answer (conventions §4).

    The wrapper is replaced by one that answers an empty list with a time of its own, an
    input of the test, not an answer from CashCtrl.
    """
    answered = datetime(2026, 11, 24, 9, 0, 2, tzinfo=UTC)

    async def fetch(org: str, **_: object) -> Answer[models.ListResponse[JsonValue]]:
        return Answer(models.ListResponse[JsonValue](total=0, data=[]), answered)

    monkeypatch.setattr(api, wrapper, fetch)
    assert getattr(tasks, task)(DEMO).meta.retrieved_at == answered


@pytest.mark.anyio
@pytest.mark.usefixtures("periods")
async def test_list_journal_entries_as_a_tool(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    replay_fixture("journal_list", "fp2026_start_0_limit_5")
    arguments = {"org": DEMO, "fiscal_period_id": FP2026, "limit": 5}
    payload = await mcp_call(server, "cashctrl_list_journal_entries", arguments)
    assert payload["meta"]["total"] == 38
    assert payload["meta"]["request"] == {
        "org": DEMO,
        "fiscalPeriodId": 1,
        "start": 0,
        "limit": 5,
    }
    first = payload["data"][0]
    assert (first["id"], first["date_added"], first["amount"]) == (48, "2026-09-30T00:00:00", 45)


def collective_line_associates(fixtures_dir: Path) -> list[object]:
    """``associateId`` of each line as recorded: text, though the entry's own is a number."""
    body = recorded_body(fixtures_dir, "journal_read", "collective")
    return [item["associateId"] for item in body["data"]["items"]]


def test_get_journal_entry_replays_a_taxed_entry(
    replay_fixture: Callable[[str, str], respx.Route], fixtures_dir: Path
) -> None:
    assert recorded_query(recorded(fixtures_dir, "journal_read", "by_id")) == {"id": "11"}
    route = replay_fixture("journal_read", "by_id")
    result = tasks.get_journal_entry(DEMO, 11)
    assert sent_query(route) == {"id": "11"}
    assert result.meta.endpoint == "journal/read.json"
    assert result.meta.request == {"org": DEMO, "id": 11}
    assert result.meta.total is None, "a read reports no count"
    entry = result.data
    assert (entry.id, entry.type, entry.date_added) == (11, "MANUAL", datetime(2025, 10, 20))
    assert (entry.title, entry.reference, entry.nr) == (
        "Rechnung RE-2025-003 Beispiel Logistik AG",
        "RE-2025-003",
        "RE-2025-003",
    )
    assert (entry.amount, entry.default_currency_amount) == (Decimal(3600), Decimal(3600))
    assert (entry.debit_id, entry.credit_id, entry.tax_id, entry.taxed) == (4, 42, 9, True)
    assert entry.items == [], "a simple entry has no lines"
    # The amount is gross (docs/demo-org.md): the revenue row is net, the tax row apart.
    receivable, revenue, vat = entry.rows
    assert (receivable.account_id, receivable.dc_debit) == (4, Decimal(3600))
    assert (revenue.account_id, revenue.dc_credit, revenue.is_taxed) == (
        42,
        Decimal("3330.25"),
        True,
    )
    assert (vat.account_id, vat.dc_credit, vat.is_tax) == (33, Decimal("269.75"), True)
    assert vat.tax_percentage == Decimal("8.1")
    (partner,) = entry.associates
    assert isinstance(partner, PersonDetailProjection)
    assert (partner.id, partner.company, partner.is_customer) == (8, "Beispiel Logistik AG", True)
    assert [(a.type, a.zip, a.city) for a in partner.addresses] == [("MAIN", "4051", "Basel")]
    assert [(c.type, c.address) for c in partner.contacts] == [("EMAIL_WORK", "user@example.com")]
    assert entry.account_ids == '["33","4","42"]', "kept as sent"


def test_get_journal_entry_replays_a_collective_entry(
    replay_fixture: Callable[[str, str], respx.Route], fixtures_dir: Path
) -> None:
    replay_fixture("journal_read", "collective")
    entry = tasks.get_journal_entry(DEMO, 47).data
    assert (entry.type, entry.amount, entry.debit_id, entry.credit_id) == (
        "COLLECTIVE",
        Decimal(2580),
        None,
        3,
    )
    assert all(isinstance(item, JournalItem) for item in entry.items)
    assert [(i.account_id, i.debit, i.credit, i.associate_id) for i in entry.items] == [
        (9, Decimal(2400), None, 3),
        (22, Decimal(180), None, 4),
        (3, None, Decimal(2580), None),
    ]
    assert collective_line_associates(fixtures_dir) == ["3", "4", None], "sent as text"
    assert [item.description for item in entry.items] == [
        "Zahlung ER-2026-003",
        "Telefon und Internet September 2026",
        "Zahlungsausgang",
    ]
    assert [item.associate_name for item in entry.items][:2] == [
        "Muster Büro AG",
        "Beispiel Telecom AG",
    ]
    assert sum(row.dc_debit for row in entry.rows) == sum(row.dc_credit for row in entry.rows)
    assert [person.id for person in entry.associates] == [3, 4]


@pytest.mark.usefixtures("periods")
def test_list_journal_entries_parses_the_entries_an_order_booked(
    replay_fixture: Callable[[str, str], respx.Route], fixtures_dir: Path
) -> None:
    """Recorded on 2026-10-26: an entry an order booked sends ``attachmentCount`` ``null``.

    The 2026 journal with ``onlyPurchase``: the two entries the seeded purchase orders
    booked, ``type`` ``ORDER`` with ``orderId`` set. Their ``attachmentCount`` failed the
    whole list before it was typed ``int | None``.
    """
    route = replay_fixture("journal_list", "order_booked")
    result = tasks.list_journal_entries(DEMO, fiscal_period_id=FP2026, only_purchase=True, limit=20)
    recorded = load_fixture(fixture_path(fixtures_dir, "journal_list", "order_booked"))
    assert sent_urls(route) == [recorded.request.url]
    assert result.meta.total == 2
    assert [(entry.id, entry.type, entry.order_id) for entry in result.data] == [
        (50, "ORDER", 6),
        (49, "ORDER", 5),
    ]
    assert all(entry.attachment_count is None for entry in result.data)
    assert all(entry.order_type == "PURCHASE" for entry in result.data)


def test_get_journal_entry_parses_an_entry_an_order_booked(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    """Recorded on 2026-10-26: the read of entry 50 sends ``attachmentCount`` ``null`` too."""
    route = replay_fixture("journal_read", "order_booked")
    entry = tasks.get_journal_entry(DEMO, 50).data
    assert sent_urls(route) == ["https://demo.cashctrl.com/api/v1/journal/read.json?id=50"]
    assert isinstance(entry, JournalEntryDetailProjection)
    assert (entry.id, entry.type, entry.order_id) == (50, "ORDER", 6)
    assert (entry.attachment_count, entry.order_book_entry_id) == (None, None)
    assert entry.rows


def test_get_journal_entry_raises_not_found_for_an_unknown_id(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    replay_fixture("journal_read", "unknown_id")
    with pytest.raises(NotFoundError, match="This book entry does not exist"):
        tasks.get_journal_entry(DEMO, 999999999)


@pytest.mark.anyio
async def test_get_journal_entry_as_a_tool(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    replay_fixture("journal_read", "collective")
    payload = await mcp_call(server, "cashctrl_get_journal_entry", {"org": DEMO, "id": 47})
    first = payload["data"]["items"][0]
    assert (first["account_id"], first["debit"], first["associate_id"]) == (9, 2400, 3)
    assert payload["meta"]["request"] == {"org": DEMO, "id": 47}


def test_list_persons_replays_every_person(
    replay_fixture: Callable[[str, str], respx.Route], fixtures_dir: Path
) -> None:
    route = replay_fixture("person_list", "default")
    result = tasks.list_persons(DEMO)
    sent = sent_query(route)
    assert sent == {"start": "0", "limit": "100"}, "every page: 100 a request, from 0"
    assert sent == recorded_query(recorded(fixtures_dir, "person_list", "default"))
    assert route.call_count == 1, "12 < 100: the first page is the last"
    assert result.meta.endpoint == "person/list.json"
    assert result.meta.request == {"org": DEMO, "start": 0}
    assert len(result.data) == result.meta.total == 12, "ten seeded and two system insurances"
    assert [person.name for person in result.data][:3] == [
        "Beispiel Logistik AG",
        "Beispiel Telecom AG",
        "Demo Bau AG",
    ], "upstream's default order: by name"
    insurances = [person for person in result.data if person.is_insurance]
    assert [(p.nr, p.created_by) for p in insurances] == [
        ("INAHV01", "SYSTEM"),
        ("INBVG01", "SYSTEM"),
    ]
    buero = next(person for person in result.data if person.nr == "P-00001")
    assert (buero.company, buero.is_vendor, buero.is_customer) == ("Muster Büro AG", True, False)
    assert (buero.zip, buero.city, buero.canton, buero.country) == (
        "9000",
        "St. Gallen",
        "SG",
        "CHE",
    )
    assert (buero.email_work, buero.language, buero.first_name) == ("user@example.com", "DE", None)
    assert buero.created == datetime(2026, 10, 23, 10, 29, 12)
    assert (buero.discount_percentage, buero.date_birth) == (None, None)
    assert isinstance(buero, PersonProjection)
    assert not hasattr(buero, "iban"), "sdk-core ADR-0017: no personal identifier in a projection"
    assert not hasattr(buero, "ssn")


def test_list_persons_only_vendors(
    replay_fixture: Callable[[str, str], respx.Route], fixtures_dir: Path
) -> None:
    route = replay_fixture("person_list", "only_vendors")
    result = tasks.list_persons(DEMO, only_vendors=True)
    sent = sent_query(route)
    assert sent == {"onlyVendors": "true", "start": "0", "limit": "100"}
    assert sent == recorded_query(recorded(fixtures_dir, "person_list", "only_vendors"))
    assert result.meta.request == {"org": DEMO, "onlyVendors": "true", "start": 0}
    assert result.meta.total == 4
    assert [person.nr for person in result.data] == ["P-00002", "P-00003", "P-00001", "P-00004"]
    assert all(person.is_vendor for person in result.data)


@pytest.mark.anyio
async def test_list_persons_as_a_tool(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    replay_fixture("person_list", "only_vendors")
    payload = await mcp_call(server, "cashctrl_list_persons", {"org": DEMO, "only_vendors": True})
    assert (payload["meta"]["total"], len(payload["data"])) == (4, 4)
    assert payload["data"][0]["is_vendor"] is True


def test_get_person_replays_the_recorded_read(
    replay_fixture: Callable[[str, str], respx.Route], fixtures_dir: Path
) -> None:
    assert recorded_query(recorded(fixtures_dir, "person_read", "by_id")) == {"id": "3"}
    route = replay_fixture("person_read", "by_id")
    result = tasks.get_person(DEMO, 3)
    assert sent_query(route) == {"id": "3"}
    assert result.meta.endpoint == "person/read.json"
    assert result.meta.request == {"org": DEMO, "id": 3}
    person = result.data
    assert (person.id, person.nr, person.company) == (3, "P-00001", "Muster Büro AG"), "UTF-8"
    assert (person.is_vendor, person.category_id, person.language_code) == (True, 2, "de")
    assert person.category_name is not None
    assert "<en>Vendors</en>" in person.category_name
    (address,) = person.addresses
    assert isinstance(address, PersonAddress)
    assert (address.type, address.street_name, address.street_number) == (
        "MAIN",
        "Beispielring",
        "9",
    )
    assert (address.zip, address.city, address.country_code2) == ("9000", "St. Gallen", "CH")
    assert (address.company_for_address, address.is_hide_company) == ("Muster Büro AG", False)
    (contact,) = person.contacts
    assert (contact.type, contact.address, contact.pos) == ("EMAIL_WORK", "user@example.com", 0)
    assert (person.bank_accounts, person.children, person.attachments) == ([], [], [])
    # The read leaves out null fields; they come back empty.
    assert "firstName" not in recorded_body(fixtures_dir, "person_read", "by_id")["data"]
    assert (person.first_name, person.notes, person.vat_uid) == (None, None, None)


BASE = "https://demo.cashctrl.com/api/v1"
SSN = "756.0000.0000.00"
"""A made-up social security number: tests only, never sent anywhere."""
IBAN = "CH00 TEST 0000 0000 0000 0"
"""A made-up IBAN: tests only, never sent anywhere."""


def test_the_projections_leave_out_ssn_and_iban_and_nothing_else() -> None:
    """sdk-core ADR-0017: the read models stay faithful; the projections differ by exactly these."""
    assert set(Person.model_fields) - set(PersonProjection.model_fields) == {"ssn", "iban"}
    assert set(PersonProjection.model_fields) <= set(Person.model_fields)
    assert set(PersonDetail.model_fields) - set(PersonDetailProjection.model_fields) == {
        "ssn",
        "iban",
    }
    assert set(PersonDetailProjection.model_fields) == set(PersonDetail.model_fields) - {
        "ssn",
        "iban",
    }
    assert set(JournalEntryDetailProjection.model_fields) == set(JournalEntryDetail.model_fields)
    for model in (Person, PersonDetail):
        assert {"ssn", "iban"} <= set(model.model_fields), model.__name__


@pytest.mark.anyio
async def test_the_person_list_wrapper_stays_faithful(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    """The endpoint wrapper keeps ``ssn`` and ``iban`` (``null`` in the fixture); the task not."""
    replay_fixture("person_list", "default")
    listed = (await api.person_list(DEMO, start=0, limit=100)).payload
    assert all(isinstance(person, Person) for person in listed.data)
    assert all((person.ssn, person.iban) == (None, None) for person in listed.data)
    result = await tasks.list_persons_async(DEMO)
    for person in result.model_dump()["data"]:
        assert "ssn" not in person
        assert "iban" not in person


def person_with_identifiers(fixtures_dir: Path) -> dict[str, typing.Any]:
    """The recorded person read with an ``ssn`` and a bank account, changed in memory.

    Served by a route, it is a recording changed in memory (conventions §10, kind 4); handed
    straight to a model, the changed read is an input of the test, not an answer from CashCtrl.
    """
    body = recorded_body(fixtures_dir, "person_read", "by_id")
    body["data"]["ssn"] = SSN
    body["data"]["bankAccounts"] = [{"iban": IBAN, "type": "DEFAULT", "bic": "TESTCHZZ"}]
    return body


def as_shown(accounts: Sequence[BaseModel]) -> list[dict[str, typing.Any]]:
    """Bank accounts as a result shows them, the fields upstream left empty left out."""
    return [account.model_dump(exclude_none=True) for account in accounts]


def test_the_person_projection_itself_drops_each_iban(fixtures_dir: Path) -> None:
    """sdk-core ADR-0017 enforced by the type: ``project`` alone, no task, carries no IBAN.

    The recorded person read with bank accounts, changed in memory, the key in any case:
    the projection's bank account has no ``iban`` field, and its model ignores a key it does
    not name. The changed read is an input of the test, not an answer from CashCtrl.
    """
    body = person_with_identifiers(fixtures_dir)
    body["data"]["bankAccounts"] = [
        {"iban": IBAN, "type": "DEFAULT", "bic": "TESTCHZZ"},
        {"IBAN": IBAN, "type": "SALARY"},
        {"Iban": IBAN, "type": "OTHER", "notes": "kept"},
    ]
    read = PersonDetail.model_validate(body["data"])
    assert read.bank_accounts[0].iban == IBAN, "the read model stays faithful"
    person = PersonDetailProjection.project(read)
    assert as_shown(person.bank_accounts) == [
        {"type": "DEFAULT", "bic": "TESTCHZZ"},
        {"type": "SALARY"},
        {"type": "OTHER", "notes": "kept"},
    ]
    assert all(not hasattr(account, "iban") for account in person.bank_accounts)
    assert IBAN not in person.model_dump_json()
    assert IBAN not in PersonDetailProjection.model_validate(body["data"]).model_dump_json()


def test_the_recorded_reads_type_their_bank_accounts_and_allocations(fixtures_dir: Path) -> None:
    """The reads of 2026-12-04: a person's bank account and the allocations of an entry, of a
    collective entry's line, listed under the entry as well, and of an order's item."""
    read = PersonDetail.model_validate(
        recorded_body(fixtures_dir, "person_read", "bank_account")["data"]
    )
    (account,) = read.bank_accounts
    assert isinstance(account, BankAccount)
    assert (account.id, account.person_id, account.type, account.iban) == (
        1,
        80,
        "DEFAULT",
        "REDACTED",
    )
    assert (account.currency_id, account.bic, account.notes, account.pos) == (None, None, None, 0)
    assert read.iban == "REDACTED", "the person's own iban, sent beside its bank accounts"
    shown = PersonDetailProjection.project(read)
    assert as_shown(shown.bank_accounts) == [
        {"id": 1, "person_id": 80, "type": "DEFAULT", "pos": 0}
    ]
    assert "iban" not in shown.model_dump()
    entry = JournalEntryDetail.model_validate(
        recorded_body(fixtures_dir, "journal_read", "allocations")["data"]
    )
    (allocation,) = entry.allocations
    assert isinstance(allocation, Allocation)
    assert allocation.model_dump() == {
        "id": 1,
        "share": Decimal(1),
        "to_cost_center_id": 1,
        "from_journal_id": 368,
        "from_journal_item_id": None,
        "from_order_item_id": None,
        "dimension": 1,
        "pos": 0,
        "full_name": "100 Verkauf Büromöbel",
    }
    collective = JournalEntryDetail.model_validate(
        recorded_body(fixtures_dir, "journal_read", "line_allocations")["data"]
    )
    (copy,) = collective.allocations
    (line_allocation,) = collective.items[1].allocations
    assert copy == line_allocation, "the line's allocation, listed under the entry as well"
    assert (copy.from_journal_id, copy.from_journal_item_id) == (369, collective.items[1].id)
    assert collective.items[0].allocations == []
    order = OrderDetail.model_validate(
        recorded_body(fixtures_dir, "order_read", "item_allocations")["data"]
    )
    (item_allocation,) = order.items[0].allocations
    assert (item_allocation.from_order_item_id, item_allocation.from_journal_id) == (
        order.items[0].id,
        None,
    )
    assert (item_allocation.share, item_allocation.to_cost_center_id) == (Decimal(1), 1)


@pytest.mark.anyio
async def test_get_person_leaves_out_ssn_and_each_iban(
    respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    """A recorded read changed in memory (conventions §10, kind 4): no fixture has the values.

    The wrapper keeps them (sdk-core ADR-0017); the task, its tool and its route show neither.
    """
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from xippios.cashctrl.http import router

    respx_mock.get(f"{BASE}/person/read.json").respond(
        200, json=person_with_identifiers(fixtures_dir)
    )
    read = (await api.person_read(DEMO, 3)).payload
    assert (read.ssn, as_shown(read.bank_accounts)) == (
        SSN,
        [{"iban": IBAN, "type": "DEFAULT", "bic": "TESTCHZZ"}],
    )
    person = (await tasks.get_person_async(DEMO, 3)).data
    assert isinstance(person, PersonDetailProjection)
    assert not hasattr(person, "ssn")
    assert as_shown(person.bank_accounts) == [{"type": "DEFAULT", "bic": "TESTCHZZ"}]
    payload = await mcp_call(server, "cashctrl_get_person", {"org": DEMO, "id": 3})
    app = FastAPI()
    app.include_router(router)
    answer = TestClient(app).get(f"/{SOURCE}/get_person", params={"org": DEMO, "id": 3})
    for shown in (person.model_dump_json(), json.dumps(payload), answer.text):
        assert SSN not in shown
        assert IBAN not in shown
        assert '"ssn"' not in shown
        assert '"iban"' not in shown


def test_get_journal_entry_projects_the_persons_it_names(
    respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    """A read changed in memory (conventions §10, kind 4): ``ssn`` and ``iban`` stay out.

    The personal identifiers stay out of what a task returns (sdk-core ADR-0017).
    """
    body = recorded_body(fixtures_dir, "journal_read", "collective")
    for associate in body["data"]["associates"]:
        associate["ssn"] = SSN
        associate["bankAccounts"] = [{"iban": IBAN, "type": "DEFAULT"}]
    respx_mock.get(f"{BASE}/journal/read.json").respond(200, json=body)
    entry = tasks.get_journal_entry(DEMO, 47).data
    assert isinstance(entry, JournalEntryDetailProjection)
    assert [person.id for person in entry.associates] == [3, 4]
    assert [as_shown(person.bank_accounts) for person in entry.associates] == [
        [{"type": "DEFAULT"}],
        [{"type": "DEFAULT"}],
    ]
    assert SSN not in entry.model_dump_json()
    assert IBAN not in entry.model_dump_json()


@pytest.mark.anyio
async def test_get_person_as_a_tool(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    replay_fixture("person_read", "by_id")
    payload = await mcp_call(server, "cashctrl_get_person", {"org": DEMO, "id": 3})
    assert payload["data"]["addresses"][0]["city"] == "St. Gallen"
    assert payload["data"]["contacts"][0]["type"] == "EMAIL_WORK"


@pytest.mark.usefixtures("periods")
def test_list_orders_replays_the_sales_orders(
    replay_fixture: Callable[[str, str], respx.Route], fixtures_dir: Path
) -> None:
    route = replay_fixture("order_list", "fp2026_sales")
    result = tasks.list_orders(DEMO, type="SALES", fiscal_period_id=FP2026)
    sent = sent_query(route)
    assert sent == {"fiscalPeriodId": "1", "type": "SALES", "start": "0", "limit": "100"}
    assert sent == recorded_query(recorded(fixtures_dir, "order_list", "fp2026_sales"))
    assert result.meta.endpoint == "order/list.json"
    assert result.meta.request == {"org": DEMO, "fiscalPeriodId": 1, "type": "SALES", "start": 0}
    assert len(result.data) == result.meta.total == 4
    assert [order.nr for order in result.data] == [
        "RE-2026-104",
        "RE-2026-103",
        "RE-2026-102",
        "RE-2026-101",
    ], "upstream's default order: by date, DESC"
    order = result.data[0]
    assert (order.type, order.book_type, order.date) == ("SALES", "DEBIT", datetime(2026, 9, 7))
    assert (order.associate_id, order.associate_name) == (12, "Probe Gastro GmbH")
    # 20 x 45.00 (docs/demo-org.md), the unit price read as gross, VAT 8.1 % included.
    assert (order.sub_total, order.tax, order.total) == (
        Decimal("832.56"),
        Decimal("67.44"),
        Decimal(900),
    )
    assert isinstance(order.sub_total, Decimal)
    assert (order.is_book, order.open, order.date_due) == (False, None, None)
    assert order.status_name is not None
    assert "<en>Draft</en>" in order.status_name
    assert order.date_last_booked == datetime(2026, 9, 7)


@pytest.mark.usefixtures("periods")
def test_list_orders_replays_the_purchase_orders(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    replay_fixture("order_list", "fp2026_purchase")
    result = tasks.list_orders(DEMO, type="PURCHASE", fiscal_period_id=FP2026)
    assert result.meta.total == 2
    assert [(o.nr, o.book_type, o.is_book, o.open) for o in result.data] == [
        ("EK-2026-002", "CREDIT", True, Decimal(830)),
        ("EK-2026-001", "CREDIT", True, Decimal(4650)),
    ], "their status Open books them"


@pytest.mark.anyio
@pytest.mark.usefixtures("periods")
async def test_list_orders_as_a_tool(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    replay_fixture("order_list", "fp2026_sales")
    arguments = {"org": DEMO, "type": "SALES", "fiscal_period_id": FP2026}
    payload = await mcp_call(server, "cashctrl_list_orders", arguments)
    assert payload["meta"]["total"] == 4
    assert (payload["data"][0]["nr"], payload["data"][0]["sub_total"]) == ("RE-2026-104", 832.56)


def test_get_order_replays_the_recorded_read(
    replay_fixture: Callable[[str, str], respx.Route], fixtures_dir: Path
) -> None:
    assert recorded_query(recorded(fixtures_dir, "order_read", "by_id")) == {"id": "3"}
    route = replay_fixture("order_read", "by_id")
    result = tasks.get_order(DEMO, 3)
    assert sent_query(route) == {"id": "3"}
    assert result.meta.endpoint == "order/read.json"
    assert result.meta.request == {"org": DEMO, "id": 3}
    order = result.data
    assert (order.nr, order.type, order.date, order.associate_name) == (
        "RE-2026-103",
        "SALES",
        datetime(2026, 6, 8),
        "Demo Bau AG",
    )
    assert (order.sub_total, order.tax, order.total, order.total_to_pay) == (
        Decimal("7169.29"),
        Decimal("580.71"),
        Decimal(7750),
        Decimal(7750),
    )
    assert (order.tax_type, order.due, order.is_book) == ("AGREED", False, False)
    assert isinstance(order, models.OrderDetailProjection)
    assert "hash" not in result.model_dump(mode="json")["data"], "withheld"
    assert all(isinstance(item, OrderItem) for item in order.items)
    assert [(i.name, i.quantity, i.unit_price, i.gross_total) for i in order.items] == [
        ("Bürostuhl Ergo", Decimal(10), Decimal(420), Decimal(4200)),
        ("Schreibtisch Basic", Decimal(5), Decimal(680), Decimal(3400)),
        ("Lieferung", Decimal(1), Decimal(150), Decimal(150)),
    ]
    chair = order.items[0]
    assert (chair.net_unit_price, chair.net_total, chair.tax_total) == (
        Decimal("388.52913969"),
        Decimal("3885.29"),
        Decimal("314.71"),
    ), "Decimal keeps upstream's digits"
    assert (chair.type, chair.tax_code, chair.tax_calc_type, chair.base_value) == (
        "ARTICLE",
        "UN1",
        "NET",
        "GROSS",
    )
    assert sum(item.gross_total or 0 for item in order.items) == order.total


@pytest.mark.anyio
async def test_get_order_as_a_tool(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    replay_fixture("order_read", "by_id")
    payload = await mcp_call(server, "cashctrl_get_order", {"org": DEMO, "id": 3})
    assert [item["quantity"] for item in payload["data"]["items"]] == [10, 5, 1]
    assert payload["data"]["total"] == 7750
    assert "hash" not in payload["data"]


def test_the_order_projection_leaves_out_the_hash_and_nothing_else() -> None:
    """``hash``, which the recorder writes as a token, reaches no caller.

    Undocumented, it may be the token of a public link to the order's document; the
    interview's third answer withholds it (https://github.com/xippios/sdk-cashctrl/issues/135).
    """
    read = set(models.OrderDetail.model_fields)
    assert read - set(models.OrderDetailProjection.model_fields) == {"hash"}
    assert set(models.OrderDetailProjection.model_fields) < read
    returned = typing.get_type_hints(tasks.get_order_async)["return"]
    assert returned == Result[models.OrderDetailProjection]


@pytest.mark.anyio
async def test_the_order_wrapper_stays_faithful(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    replay_fixture("order_read", "by_id")
    order = (await api.order_read(DEMO, 3)).payload
    assert isinstance(order, models.OrderDetail)
    assert order.hash == "REDACTED", "scrubbed by the recorder, by its field name"


@pytest.mark.anyio
async def test_get_order_says_that_its_read_sends_no_currency_code() -> None:
    """https://github.com/xippios/sdk-cashctrl/issues/203: the read's ``currency_code`` is null
    where the order's row in ``list_orders`` names the code, and the tool's description says so."""
    (tool,) = [tool for tool in await server.list_tools() if tool.name == "cashctrl_get_order"]
    description = " ".join((tool.description or "").split())
    assert "The read sends ``currency_code`` as null" in description
    assert "``list_orders`` names the order's currency code" in description


# What an organisation's own books send beside the demo organisation's
# (https://github.com/xippios/sdk-cashctrl/issues/200 and
# https://github.com/xippios/sdk-cashctrl/issues/201): a count sent as null or left out, an
# order's and a journal entry's times filled, and who sent, downloaded or imported a record.
# No recording holds one, so each test changes a recorded answer in memory and says so.

COUNTS = {"attachmentCount": "attachment_count", "allocationCount": "allocation_count"}
"""The counts a record sends, by upstream's name and by the field's."""
COUNTED: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "person": ("person_list/default", "person_read/by_id", ("attachmentCount",)),
    "account": (
        "account_list/only_active_finanz",
        "account_read/by_id",
        ("attachmentCount", "allocationCount"),
    ),
    "order": ("order_list/fp2026_sales", "order_read/by_id", ("attachmentCount",)),
}
"""Each record that sends a count no table documents: its list, its read and its counts."""


def serve_changed(
    respx_mock: respx.MockRouter, fixtures_dir: Path, fixture: str, body: dict[str, typing.Any]
) -> respx.Route:
    """Answer the operation ``fixture`` recorded with ``body``, its recorded answer changed in
    memory (conventions §10, kind 4)."""
    url = httpx.URL(recorded(fixtures_dir, *fixture.split("/")).request.url)
    return respx_mock.get(str(url.copy_with(query=None))).respond(200, json=body)


@pytest.mark.anyio
@pytest.mark.parametrize("resource", COUNTED)
async def test_a_list_takes_a_count_sent_as_null(
    respx_mock: respx.MockRouter, fixtures_dir: Path, resource: str
) -> None:
    """The recorded list, its first record's counts made ``null`` in memory, as a list of an
    organisation's own books sends them: the page parses whole, those counts ``None``."""
    listed, _, counts = COUNTED[resource]
    body = recorded_body(fixtures_dir, *listed.split("/"))
    body["data"][0].update(dict.fromkeys(counts, None))
    serve_changed(respx_mock, fixtures_dir, listed, body)
    result = await getattr(tasks, f"list_{resource}s_async")(DEMO)
    assert len(result.data) == len(body["data"])
    first = result.data[0]
    assert [getattr(first, COUNTS[name]) for name in counts] == [None] * len(counts)
    assert all(row.attachment_count == 0 for row in result.data[1:])
    payload = await mcp_call(server, f"cashctrl_list_{resource}s", {"org": DEMO})
    assert [payload["data"][0][COUNTS[name]] for name in counts] == [None] * len(counts)


@pytest.mark.anyio
@pytest.mark.parametrize("resource", COUNTED)
async def test_a_read_takes_a_count_left_out(
    respx_mock: respx.MockRouter, fixtures_dir: Path, resource: str
) -> None:
    """The recorded read, its counts taken out in memory, as a read leaves out a ``null``: the
    record parses, those counts ``None``."""
    _, read, counts = COUNTED[resource]
    body = recorded_body(fixtures_dir, *read.split("/"))
    for name in counts:
        del body["data"][name]
    serve_changed(respx_mock, fixtures_dir, read, body)
    record_id = body["data"]["id"]
    result = await getattr(tasks, f"get_{resource}_async")(DEMO, record_id)
    assert result.data.id == record_id
    assert [getattr(result.data, COUNTS[name]) for name in counts] == [None] * len(counts)
    payload = await mcp_call(server, f"cashctrl_get_{resource}", {"org": DEMO, "id": record_id})
    assert [payload["data"][COUNTS[name]] for name in counts] == [None] * len(counts)


def test_a_journal_entry_names_a_person_whose_count_is_left_out(
    respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    """The recorded collective entry, its persons' ``attachmentCount`` taken out in memory, as a
    person's read leaves out a ``null`` (conventions §10, kind 4): the entry is read whole."""
    body = recorded_body(fixtures_dir, "journal_read", "collective")
    for associate in body["data"]["associates"]:
        del associate["attachmentCount"]
    respx_mock.get(f"{BASE}/journal/read.json").respond(200, json=body)
    entry = tasks.get_journal_entry(DEMO, 47).data
    assert [(person.id, person.attachment_count) for person in entry.associates] == [
        (3, None),
        (4, None),
    ]


TIME_FORMS: dict[str, datetime] = {
    "2026-10-24T00:00:00": datetime(2026, 10, 24),
    "2026-11-23 00:00:00.0": datetime(2026, 11, 23),
    "2026-10-24 09:15:00.0": datetime(2026, 10, 24, 9, 15),
    "2026-11-23": datetime(2026, 11, 23),
}
"""Four forms a time is read from, invented values each, and the naive ``datetime`` each reads
into, since upstream names no zone (conventions §3): ISO 8601 with a ``T``, an input the type
also reads, upstream's one printed form, at midnight and at a time of day, and a date alone, the
text of digits nearest to a number that still reads as a time."""
PRINTED_TIMES: dict[type[UpstreamModel], tuple[str, dict[str, str]]] = {
    models.Order: (
        "order_list/fp2026_sales",
        {
            "sent": "sent",
            "dateDue": "date_due",
            "dateReceived": "date_received",
            "downloaded": "downloaded",
        },
    ),
    models.OrderDetail: ("order_read/by_id", {"sent": "sent", "downloaded": "downloaded"}),
    models.JournalEntry: ("journal_list/fp2025_start_0_limit_5", {"imported": "imported"}),
    models.JournalEntryDetail: ("journal_read/by_id", {"imported": "imported"}),
    models.OrderDocument: ("order_document_read/by_id", {"dateReceived": "date_received"}),
}
"""The five times of https://github.com/xippios/sdk-cashctrl/issues/201 on each model that has
them, and an order document's ``date_received``, the order's own
(https://github.com/xippios/sdk-cashctrl/issues/209): a recording of its record, and each time
by upstream's name and by the field's."""
KEPT_AS_SENT = frozenset({"sent", "downloaded", "date_received", "imported"})
"""The fields of the times that no recording shows filled, ``TimeOrAsSent`` wherever a model has
one: an order's ``sent``, ``downloaded`` and ``date_received``, an order document's
``date_received`` and a journal entry's ``imported``
(https://github.com/xippios/sdk-cashctrl/issues/214). An order's ``date_due``, recorded filled,
is not among them."""


def recorded_record(fixtures_dir: Path, fixture: str) -> dict[str, typing.Any]:
    """The first record of a recorded list, or the record of a recorded read."""
    data = recorded_body(fixtures_dir, *fixture.split("/"))["data"]
    record: dict[str, typing.Any] = data[0] if isinstance(data, list) else data
    return record


@pytest.mark.parametrize("model", PRINTED_TIMES, ids=lambda model: model.__name__)
def test_a_time_reads_into_a_naive_datetime_in_each_printed_form(
    fixtures_dir: Path, model: type[UpstreamModel]
) -> None:
    """Each time in each form of ``TIME_FORMS``, on its recorded record changed in memory, and
    ``null`` as recorded: a time of ``KEPT_AS_SENT`` is ``TimeOrAsSent``, which reads these
    forms first, and ``date_due`` a plain ``datetime``. The changed record is an input of the
    test, not an answer from CashCtrl."""
    fixture, times = PRINTED_TIMES[model]
    record = recorded_record(fixtures_dir, fixture)
    hints = typing.get_type_hints(model, include_extras=True)
    for name, field in times.items():
        assert record[name] is None
        assert getattr(model.model_validate(record), field) is None
        typed = models.TimeOrAsSent if field in KEPT_AS_SENT else datetime | None
        assert hints[field] == typed, field
        for printed, read in TIME_FORMS.items():
            value = getattr(model.model_validate({**record, name: printed}), field)
            assert (type(value), value, value.tzinfo) == (datetime, read, None), (field, printed)


@pytest.mark.anyio
async def test_an_order_s_times_reach_the_tool_in_iso_8601(
    respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    """The recorded sales orders, the first one's four times set in memory to the three forms
    of ``TIME_FORMS`` (conventions §10, kind 4): the task reads ``datetime`` values, the tool
    sends ISO 8601."""
    body = recorded_body(fixtures_dir, "order_list", "fp2026_sales")
    printed = ["2026-10-24 09:15:00.0", "2026-11-23 00:00:00.0", "2026-10-24T00:00:00"]
    body["data"][0].update(
        sent=printed[2], dateDue=printed[1], dateReceived=printed[0], downloaded=printed[0]
    )
    serve_changed(respx_mock, fixtures_dir, "order_list/fp2026_sales", body)
    order = (await tasks.list_orders_async(DEMO)).data[0]
    assert (order.sent, order.date_due, order.date_received, order.downloaded) == (
        datetime(2026, 10, 24),
        datetime(2026, 11, 23),
        datetime(2026, 10, 24, 9, 15),
        datetime(2026, 10, 24, 9, 15),
    )
    payload = await mcp_call(server, "cashctrl_list_orders", {"org": DEMO})
    first = payload["data"][0]
    assert [first[name] for name in ("sent", "date_due", "date_received", "downloaded")] == [
        "2026-10-24T00:00:00",
        "2026-11-23T00:00:00",
        "2026-10-24T09:15:00",
        "2026-10-24T09:15:00",
    ]


@pytest.mark.anyio
async def test_a_journal_entry_s_import_reaches_the_tool_in_iso_8601(
    respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    """The recorded entry, ``imported`` and ``importedBy`` set in memory as an imported entry
    holds them (conventions §10, kind 4): a ``datetime``, and the importer masked as an author."""
    body = recorded_body(fixtures_dir, "journal_read", "by_id")
    body["data"].update(imported="2026-10-24 09:15:00.0", importedBy=LIVE_TAG)
    serve_changed(respx_mock, fixtures_dir, "journal_read/by_id", body)
    entry_id = body["data"]["id"]
    entry = (await tasks.get_journal_entry_async(DEMO, entry_id)).data
    assert (entry.imported, entry.imported_by) == (
        datetime(2026, 10, 24, 9, 15),
        models.API_USER_MASK,
    )
    payload = await mcp_call(server, "cashctrl_get_journal_entry", {"org": DEMO, "id": entry_id})
    assert (payload["data"]["imported"], payload["data"]["imported_by"]) == (
        "2026-10-24T09:15:00",
        models.API_USER_MASK,
    )


def test_who_sent_or_downloaded_an_order_shows_as_its_author_does(fixtures_dir: Path) -> None:
    """The recorded order read, its author, sender and downloader set in memory to one user,
    an API user's tag, an address and ``SYSTEM`` in turn. The changed read is an input of the
    test, not an answer from CashCtrl."""
    record = recorded_record(fixtures_dir, "order_read/by_id")
    for user, shown in (
        (LIVE_TAG, models.API_USER_MASK),
        ("user@example.com", "user@example.com"),
        ("SYSTEM", "SYSTEM"),
    ):
        order = models.OrderDetail.model_validate(
            {**record, "createdBy": user, "sentBy": user, "downloadedBy": user}
        )
        assert (order.created_by, order.sent_by, order.downloaded_by) == (shown, shown, shown)


# A time that no recording shows filled (https://github.com/xippios/sdk-cashctrl/issues/214):
# a value that ``datetime`` cannot read stays as upstream sent it, so that no such value fails
# its list or its read, and so does a number, which ``datetime`` would read as Unix time. No
# recording holds one, so each test changes a recorded answer in memory and says so.

UNREADABLE_TIME = "0000-00-00 00:00:00.0"
"""A zero date in upstream's printed form, which ``datetime`` cannot read: invented, since no
recording shows one of these times filled."""
UNREADABLE: tuple[JsonValue, ...] = (
    UNREADABLE_TIME,
    "23.11.2026 09:15",
    "",
    True,
    {"date": "2026-11-23"},
)
"""Values that ``datetime`` cannot read, invented each: a zero date, a date in the order that
Switzerland prints it, an empty text, and two that are no text at all."""
NUMBERS: tuple[JsonValue, ...] = (
    0,
    1700000000,
    1.5,
    "0",
    "20261123",
    "1700000000",
    "-1",
    "+0.5",
    ".5",
    "1.",
    "1e9",
)
"""Numbers and texts that read as a number, invented each, which pydantic's ``datetime`` reads as
Unix time, an aware time of 1970 or later, all but ``"1e9"``, which it refuses: digits alone, a
sign, a decimal point on either side and an exponent. A number is no time that upstream
printed, so each stays as sent, on the line that ``TimeOrAsSent`` draws where Python's
``float`` reads a text; ``TIME_FORMS``'s date alone stands on the other side."""
AS_SENT_VALUES = {"zero date": UNREADABLE_TIME, "digits": "20261123", "number": 0}
"""One value of each kind that a time of ``KEPT_AS_SENT`` keeps as sent, through a task, a tool
and a route: a text ``datetime`` cannot read, a text of digits and a number."""
UNREADABLE_CASES: dict[str, tuple[str, dict[str, int | str], tuple[str, ...]]] = {
    "list_orders": (
        "order_list/fp2026_sales",
        {"type": "SALES", "fiscal_period_id": FP2026},
        ("sent", "downloaded", "dateReceived"),
    ),
    "get_order": ("order_read/by_id", {"id": 3}, ("sent", "downloaded")),
    "get_order_document": ("order_document_read/by_id", {"id": 3}, ("dateReceived",)),
    "list_journal_entries": (
        "journal_list/fp2025_start_0_limit_5",
        {"fiscal_period_id": FP2025, "limit": 5},
        ("imported",),
    ),
    "get_journal_entry": ("journal_read/by_id", {"id": 11}, ("imported",)),
}
"""Each task whose record holds a time of ``KEPT_AS_SENT``: the recording it is served, changed
in memory, the arguments the recording was made with, and those times by upstream's name. The
sales orders of 2026 were recorded as the one page of 100 that a list without ``limit`` asks
for, the journal of 2025 as its first page of five."""
FIELD_OF = {
    "sent": "sent",
    "downloaded": "downloaded",
    "dateReceived": "date_received",
    "imported": "imported",
}
"""Each time of ``UNREADABLE_CASES`` by upstream's name, and its field."""


def test_every_time_no_recording_shows_filled_is_time_or_as_sent() -> None:
    """Each field of ``KEPT_AS_SENT`` is the one shared type wherever a model has it, the
    projections included, so that no model reads one of these times as a plain ``datetime``."""
    found: set[tuple[str, str]] = set()
    for name in dir(models):
        model = getattr(models, name)
        if not (isinstance(model, type) and issubclass(model, UpstreamModel)):
            continue
        hints = typing.get_type_hints(model, include_extras=True)
        for field in KEPT_AS_SENT & set(model.model_fields):
            assert hints[field] == models.TimeOrAsSent, f"{name}.{field}"
            found.add((name, field))
    assert {
        ("Order", "sent"),
        ("Order", "downloaded"),
        ("Order", "date_received"),
        ("OrderDetailProjection", "sent"),
        ("OrderDetailProjection", "downloaded"),
        ("OrderDocumentProjection", "date_received"),
        ("JournalEntry", "imported"),
        ("JournalEntryDetailProjection", "imported"),
    } <= found


@pytest.mark.parametrize("model", PRINTED_TIMES, ids=lambda model: model.__name__)
def test_a_time_no_recording_shows_filled_keeps_a_value_datetime_cannot_read(
    fixtures_dir: Path, model: type[UpstreamModel]
) -> None:
    """Each value of ``UNREADABLE`` and ``NUMBERS`` in each time of ``KEPT_AS_SENT``, on its
    recorded record changed in memory: the record reads, the field holds the value as sent, and
    its JSON the same value. ``date_due``, whose form a recording shows, stays a ``datetime``
    and refuses each of ``UNREADABLE``. The changed record is an input of the test, not an
    answer from CashCtrl."""
    fixture, times = PRINTED_TIMES[model]
    record = recorded_record(fixtures_dir, fixture)
    for name, field in times.items():
        if field not in KEPT_AS_SENT:
            for value in UNREADABLE:
                with pytest.raises(ValidationError):
                    model.model_validate({**record, name: value})
            continue
        for value in (*UNREADABLE, *NUMBERS):
            read = model.model_validate({**record, name: value})
            kept = getattr(read, field)
            assert (type(kept), kept) == (type(value), value), (field, value)
            assert read.model_dump(mode="json")[field] == value, (field, value)


@pytest.mark.anyio
@pytest.mark.usefixtures("periods")
@pytest.mark.parametrize("value", AS_SENT_VALUES.values(), ids=AS_SENT_VALUES.keys())
@pytest.mark.parametrize("task", UNREADABLE_CASES)
async def test_a_time_kept_as_sent_reaches_the_task_and_the_tool_unchanged(
    respx_mock: respx.MockRouter, fixtures_dir: Path, task: str, value: JsonValue
) -> None:
    """The recorded answer, the times of ``UNREADABLE_CASES`` of its first record set in memory
    to a value of ``AS_SENT_VALUES`` (conventions §10, kind 4): the task returns every record,
    those times as upstream sent them, and the tool sends them unchanged. The task and the tool
    are each called with the arguments of ``UNREADABLE_CASES``, a list's fiscal period read
    first from the recorded fiscal periods, and each sends the query of the recording."""
    fixture, arguments, names = UNREADABLE_CASES[task]
    body = recorded_body(fixtures_dir, *fixture.split("/"))
    listed = isinstance(body["data"], list)
    record = body["data"][0] if listed else body["data"]
    record.update(dict.fromkeys(names, value))
    route = serve_changed(respx_mock, fixtures_dir, fixture, body)
    asked = recorded_query(recorded(fixtures_dir, *fixture.split("/")))
    fields = [FIELD_OF[name] for name in names]
    result = (await getattr(tasks, f"{task}_async")(DEMO, **arguments)).data
    assert sent_query(route) == asked
    if listed:
        assert [row.id for row in result] == [row["id"] for row in body["data"]]
    first = result[0] if listed else result
    assert [getattr(first, field) for field in fields] == [value] * len(fields)
    payload = await mcp_call(server, f"cashctrl_{task}", {"org": DEMO, **arguments})
    assert (route.call_count, sent_query(route)) == (2, asked)
    sent = payload["data"][0] if listed else payload["data"]
    assert [sent[field] for field in fields] == [value] * len(fields)


@pytest.mark.parametrize("value", AS_SENT_VALUES.values(), ids=AS_SENT_VALUES.keys())
def test_a_time_kept_as_sent_reaches_the_route_unchanged(
    respx_mock: respx.MockRouter, fixtures_dir: Path, value: JsonValue
) -> None:
    """The recorded order read, its ``sent`` and ``downloaded`` set in memory to a value of
    ``AS_SENT_VALUES`` and its ``date`` as recorded (conventions §10, kind 4): the route, which
    reads its answer into the model again, sends the two as upstream sent them, and the time
    it reads in ISO 8601."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from xippios.cashctrl.http import router

    body = recorded_body(fixtures_dir, "order_read", "by_id")
    body["data"].update(sent=value, downloaded=value)
    serve_changed(respx_mock, fixtures_dir, "order_read/by_id", body)
    app = FastAPI()
    app.include_router(router)
    answer = TestClient(app).get(
        f"/{SOURCE}/get_order", params={"org": DEMO, "id": body["data"]["id"]}
    )
    assert answer.status_code == 200, answer.text
    order = answer.json()["data"]
    assert (order["sent"], order["downloaded"]) == (value, value)
    assert order["date"] == OrderDetail.model_validate(body["data"]).date.isoformat()


# The marked order created with ``due_days`` 30, listed, read and deleted, and the seeded
# order whose document the live run downloads each night, listed and read, recorded on
# 2026-12-18 in one turn; the notes on them stand in ``docs/upstream/OBSERVED.md``.

DUE_ORDER = 190
"""The marked order of ``order_create/due_days``, deleted by ``order_delete/due_days``."""


@pytest.mark.anyio
@pytest.mark.usefixtures("periods")
async def test_list_orders_reads_the_due_date_of_an_order_created_with_due_days(
    replay_fixture: Callable[[str, str], respx.Route], fixtures_dir: Path
) -> None:
    """``date_due`` is the order's ``date`` and its ``due_days``, a naive ``datetime``, and the
    tool sends it in ISO 8601. The period is read first from the recorded fiscal periods."""
    route = replay_fixture("order_list", "due_days")
    result = await tasks.list_orders_async(DEMO, query="xippios-live", fiscal_period_id=FP2026)
    assert sent_query(route) == recorded_query(recorded(fixtures_dir, "order_list", "due_days"))
    (order,) = result.data
    assert (order.id, order.nr, order.due_days, order.has_due_days) == (
        DUE_ORDER,
        "xippios-live",
        30,
        True,
    )
    assert (order.date, order.date_due) == (datetime(2026, 10, 24), datetime(2026, 11, 23))
    assert (order.date_received, order.sent, order.downloaded) == (None, None, None)
    assert (order.created_by, order.sent_by, order.downloaded_by) == (
        models.API_USER_MASK,
        None,
        None,
    )
    arguments = {"org": DEMO, "query": "xippios-live", "fiscal_period_id": FP2026}
    payload = await mcp_call(server, "cashctrl_list_orders", arguments)
    (listed,) = payload["data"]
    assert (listed["date"], listed["date_due"]) == ("2026-10-24T00:00:00", "2026-11-23T00:00:00")


@pytest.mark.anyio
async def test_get_order_reads_an_order_created_with_due_days_without_its_due_date(
    replay_fixture: Callable[[str, str], respx.Route], fixtures_dir: Path
) -> None:
    """The read sends ``due_days`` and no ``dateDue``, which ``OrderDetail`` has no field for."""
    route = replay_fixture("order_read", "due_days")
    order = (await tasks.get_order_async(DEMO, DUE_ORDER)).data
    assert sent_query(route) == recorded_query(recorded(fixtures_dir, "order_read", "due_days"))
    assert (order.nr, order.due_days, order.has_due_days) == ("xippios-live", 30, True)
    assert "dateDue" not in recorded_record(fixtures_dir, "order_read/due_days")
    assert "date_due" not in models.OrderDetailProjection.model_fields
    assert (order.sent, order.downloaded) == (None, None)
    assert (order.created_by, order.sent_by, order.downloaded_by) == (
        models.API_USER_MASK,
        None,
        None,
    )


@pytest.mark.anyio
@pytest.mark.usefixtures("periods")
async def test_the_order_whose_document_the_live_run_downloads_reads_no_download(
    replay_fixture: Callable[[str, str], respx.Route], fixtures_dir: Path
) -> None:
    """The seeded sales orders listed again and the newest of them read: the order whose
    document ``test_download_order_document`` in ``tests/test_live.py`` downloads as a PDF and
    as a ZIP each night. Its ``downloaded`` and ``downloaded_by`` stay ``None``, as ``sent``
    and ``sent_by`` do, and the list answers as its first recording, field for field. The
    period is read first from the recorded fiscal periods."""
    again = replay_fixture("order_list", "fp2026_sales_again")
    listed = (await tasks.list_orders_async(DEMO, type="SALES", fiscal_period_id=FP2026)).data
    recorded_again = recorded(fixtures_dir, "order_list", "fp2026_sales_again")
    assert sent_query(again) == recorded_query(recorded_again)
    assert recorded_body(fixtures_dir, "order_list", "fp2026_sales_again") == recorded_body(
        fixtures_dir, "order_list", "fp2026_sales"
    )
    newest = listed[0]
    read = replay_fixture("order_read", "downloaded")
    order = (await tasks.get_order_async(DEMO, newest.id)).data
    assert sent_query(read) == {"id": "4"}
    assert (newest.nr, order.nr) == ("RE-2026-104", "RE-2026-104")
    for record in (newest, order):
        assert (record.downloaded, record.downloaded_by) == (None, None)
        assert (record.sent, record.sent_by) == (None, None)
        assert record.created_by == models.API_USER_MASK


# The document of the seeded invoice RE-2026-103 (order 3), recorded on 2026-10-29: its
# sender, recipient, layout, references and mailing; the bank account numbers null.

DOCUMENT_IBANS = frozenset({"org_iban", "org_qr_iban", "recipient_iban"})
"""The bank account numbers an order's document carries, as ``OrderDocument`` names them."""


def test_get_order_document_replays_the_recorded_read(
    replay_fixture: Callable[[str, str], respx.Route], fixtures_dir: Path
) -> None:
    assert recorded_query(recorded(fixtures_dir, "order_document_read", "by_id")) == {"id": "3"}
    route = replay_fixture("order_document_read", "by_id")
    result = tasks.get_order_document(DEMO, 3)
    assert sent_query(route) == {"id": "3"}
    assert result.meta.endpoint == "order/document/read.json"
    assert result.meta.request == {"org": DEMO, "id": 3}
    document = result.data
    assert isinstance(document, models.OrderDocumentProjection)
    assert (document.order_id, document.nr, document.category_id, document.associate_id) == (
        3,
        "RE-2026-103",
        4,
        10,
    )
    assert (document.name_singular or "").startswith("<values><de>Rechnung</de>"), "verbatim"
    assert (document.layout_id, document.template_id, document.language) == (7, 7, "DE")
    assert (document.org_location_id, document.recipient_address_id) == (1, 8)
    assert (document.org_bank_account_id, document.recipient_bank_account_id) == (None, None)
    assert document.recipient_address == "Demo Bau AG\nBeispielgasse 7\n6003 Luzern"
    assert document.recipient_address_csv == "Demo Bau AG, Beispielgasse 7, 6003 Luzern"
    assert document.qr_reference == "000000000000000004320261031"
    assert document.iso11649_reference == document.generated_reference == "RF560000000432026103"
    assert document.custom_reference is None
    assert (document.header, document.footer) == ("", "")
    assert (document.mail_to, document.sent_status_id) == ("user@example.com", 16), "scrubbed"
    assert (document.is_display_prices, document.is_display_item_gross) == (True, False)
    assert (document.is_file_replacement, document.is_switch_recipient) == (False, False)
    dumped = result.model_dump(mode="json")["data"]
    assert [key for key in dumped if "iban" in key] == []
    assert {"org_bic", "recipient_bic"} <= set(dumped), "a BIC stays, as PersonProjection's bic"


def test_the_order_document_projection_leaves_out_the_ibans_and_nothing_else() -> None:
    read = set(models.OrderDocument.model_fields)
    assert read - set(models.OrderDocumentProjection.model_fields) == DOCUMENT_IBANS
    assert set(models.OrderDocumentProjection.model_fields) < read


@pytest.mark.anyio
async def test_the_order_document_wrapper_stays_faithful(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    replay_fixture("order_document_read", "by_id")
    document = (await api.order_document_read(DEMO, 3)).payload
    assert isinstance(document, models.OrderDocument)
    assert {name: getattr(document, name) for name in DOCUMENT_IBANS} == dict.fromkeys(
        DOCUMENT_IBANS
    ), "only seen null"


@pytest.mark.anyio
async def test_a_live_iban_on_an_order_document_never_reaches_a_result(
    respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    """The recorded answer, its three numbers set to a made-up IBAN (conventions §10, kind 4).

    The recorder rewrites every name ending in ``iban``, as
    https://github.com/xippios/sdk-cashctrl/pull/21 has it, so no fixture holds a set
    number; the projection keeps them out of every result regardless.
    """
    fixture = recorded(fixtures_dir, "order_document_read", "by_id")
    body = json.loads(fixture.response.body)
    made_up = "CH00 0000 0000 0000 0000 0"
    body["data"].update(orgIban=made_up, orgQrIban=made_up, recipientIban=made_up)
    url = str(httpx.URL(fixture.request.url).copy_with(query=None))
    respx_mock.get(url).respond(200, json=body)
    assert made_up not in tasks.get_order_document(DEMO, 3).model_dump_json()
    payload = await mcp_call(server, "cashctrl_get_order_document", {"org": DEMO, "id": 3})
    assert made_up not in json.dumps(payload)
    read = (await api.order_document_read(DEMO, 3)).payload
    assert read.recipient_iban == made_up, "read model"


@pytest.mark.anyio
async def test_get_order_document_as_a_tool(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    replay_fixture("order_document_read", "by_id")
    payload = await mcp_call(server, "cashctrl_get_order_document", {"org": DEMO, "id": 3})
    assert (payload["data"]["nr"], payload["data"]["qr_reference"]) == (
        "RE-2026-103",
        "000000000000000004320261031",
    )
    assert payload["meta"]["endpoint"] == "order/document/read.json"
    assert [key for key in payload["data"] if "iban" in key] == []


@pytest.mark.anyio
async def test_an_order_document_s_date_received_reaches_the_tool_in_iso_8601(
    respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    """The recorded document, its ``dateReceived`` set in memory as the order's list prints it
    (conventions §10, kind 4): a ``datetime``, as ``get_order`` gives the order's own
    (https://github.com/xippios/sdk-cashctrl/issues/209), and ISO 8601 from the tool."""
    body = recorded_body(fixtures_dir, "order_document_read", "by_id")
    body["data"]["dateReceived"] = "2026-11-23 00:00:00.0"
    serve_changed(respx_mock, fixtures_dir, "order_document_read/by_id", body)
    document = (await tasks.get_order_document_async(DEMO, 3)).data
    assert document.date_received == datetime(2026, 11, 23)
    payload = await mcp_call(server, "cashctrl_get_order_document", {"org": DEMO, "id": 3})
    assert payload["data"]["date_received"] == "2026-11-23T00:00:00"


# The book entries of an order and the history, recorded on 2026-10-27: the entry the
# seeded purchase order EK-2026-001 (order 5) booked from its items, that order's history,
# and the history of the order a write fixture created, updated and deleted (order 20),
# read after the delete.

BOOKED_ORDER = 5
"""The seeded purchase order EK-2026-001, in a status that books (``docs/demo-org.md``)."""


def test_list_order_book_entries_replays_a_booked_purchase_order(
    replay_fixture: Callable[[str, str], respx.Route], fixtures_dir: Path
) -> None:
    route = replay_fixture("order_bookentry_list", "booked")
    result = tasks.list_order_book_entries(DEMO, id=BOOKED_ORDER)
    parameters = list(inspect.signature(tasks.list_order_book_entries).parameters)
    assert parameters == ["org", "id", "lang"], (
        "upstream's own names, with no alias (https://github.com/xippios/sdk-cashctrl/issues/135)"
    )
    assert sent_query(route) == {"id": "5"}, "the order's id, under upstream's name"
    assert sent_query(route) == recorded_query(
        recorded(fixtures_dir, "order_bookentry_list", "booked")
    )
    assert result.meta.endpoint == "order/bookentry/list.json"
    assert result.meta.request == {"org": DEMO, "id": BOOKED_ORDER}
    assert (result.meta.tenant, result.meta.total, len(result.data)) == (DEMO, 1, 1)
    (entry,) = result.data
    assert (entry.order_id, entry.type, entry.date) == (
        BOOKED_ORDER,
        "GENERATED",
        datetime(2026, 2, 2),
    )
    assert (entry.amount, entry.net_amount, entry.tax_amount) == (
        Decimal(4650),
        Decimal("4301.57"),
        Decimal("348.43"),
    ), "EK-2026-001's total, read as gross (docs/demo-org.md)"
    assert entry.net_amount + entry.tax_amount == entry.amount  # type: ignore[operator]
    assert (entry.debit_id, entry.credit_id, entry.tax_id) == (45, 9, 13)
    assert (entry.debit_name or "").startswith("4200 ")
    assert (entry.credit_name or "").startswith("2000 ")
    assert [(row.account_id, row.is_tax) for row in entry.rows] == [
        (45, False),
        (9, False),
        (34, True),
    ], "a row per account, the input tax apart, as a journal entry's rows"
    assert entry.created_by == "API:REDACTED"


@pytest.mark.anyio
async def test_list_order_book_entries_as_a_tool(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    replay_fixture("order_bookentry_list", "booked")
    arguments = {"org": DEMO, "id": BOOKED_ORDER}
    payload = await mcp_call(server, "cashctrl_list_order_book_entries", arguments)
    assert payload["meta"]["total"] == 1
    assert payload["meta"]["request"] == {"org": DEMO, "id": BOOKED_ORDER}
    assert (payload["data"][0]["amount"], payload["data"][0]["net_amount"]) == (4650, 4301.57)


def test_list_order_book_entries_as_a_route(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from xippios.cashctrl.http import router

    app = FastAPI()
    app.include_router(router)
    replay_fixture("order_bookentry_list", "booked")
    response = TestClient(app).get(
        "/cashctrl/list_order_book_entries", params={"org": DEMO, "id": BOOKED_ORDER}
    )
    assert response.status_code == 200, response.text
    assert response.json()["meta"]["total"] == 1
    assert response.json()["meta"]["tenant"] == DEMO


def test_list_history_replays_an_orders_history(
    replay_fixture: Callable[[str, str], respx.Route], fixtures_dir: Path
) -> None:
    route = replay_fixture("history_list", "order")
    result = tasks.list_history(DEMO, order_id=BOOKED_ORDER)
    sent = sent_query(route)
    assert sent == {"orderId": "5", "start": "0", "limit": "100"}, "every page, 100 a request"
    assert sent == recorded_query(recorded(fixtures_dir, "history_list", "order"))
    assert result.meta.endpoint == "history/list.json"
    assert result.meta.request == {"org": DEMO, "orderId": BOOKED_ORDER, "start": 0}
    assert (result.meta.tenant, result.meta.total, len(result.data)) == (DEMO, 2, 2)
    assert [(e.change_type, e.type, e.order_id, e.person_id) for e in result.data] == [
        ("STATUS", "ORDER", BOOKED_ORDER, 3),
        ("CREATE", "ORDER", BOOKED_ORDER, 3),
    ], "newest first, upstream's default dir"
    assert [entry.message for entry in result.data] == [
        "Rechnung 'EK-2026-001' Status changed to Offen.",
        "Rechnung 'EK-2026-001' created.",
    ]
    assert {entry.created_by for entry in result.data} == {"API:REDACTED"}
    assert result.data[0].created == datetime(2026, 10, 23, 10, 30, 23)
    assert result.data[0].statement_id is None


def test_list_history_with_limit_is_one_page(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    route = replay_fixture("history_list", "order")
    result = tasks.list_history(DEMO, order_id=BOOKED_ORDER, limit=100)
    assert sent_query(route) == {"orderId": "5", "start": "0", "limit": "100"}
    assert route.call_count == 1
    assert result.meta.request == {
        "org": DEMO,
        "orderId": BOOKED_ORDER,
        "start": 0,
        "limit": 100,
    }
    assert result.meta.total == 2


def test_the_history_of_a_deleted_order_is_empty(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    """Order 20, created, updated and deleted for the write fixtures, read after the delete.

    Its create and update were listed before the delete; after it upstream lists none.
    """
    replay_fixture("history_list", "deleted_order")
    result = tasks.list_history(DEMO, order_id=20)
    assert (result.data, result.meta.total) == ([], 0)


def test_list_history_sends_its_parameters_as_upstream_reads_them(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    """What is sent; the answer is the recorded history, which matches any query.

    The recorded history answers a request with other parameters within the one operation, in a
    test that asserts only what was sent (conventions §10, kind 3).
    """
    route = replay_fixture("history_list", "order")
    result = tasks.list_history(
        DEMO,
        person_id=3,
        statement_id=4,
        query="EK-2026-001",
        filter=[{"comparison": "eq", "field": "changeType", "value": "CREATE"}],  # type: ignore[list-item]
        dir="ASC",
        start=20,
        limit=20,
    )
    sent = sent_query(route)
    assert sent == {
        "dir": "ASC",
        "filter": '[{"comparison":"eq","field":"changeType","value":"CREATE"}]',
        "personId": "3",
        "query": "EK-2026-001",
        "statementId": "4",
        "start": "20",
        "limit": "20",
    }
    assert result.meta.request == {
        "org": DEMO,
        **sent,
        "personId": 3,
        "statementId": 4,
        "start": 20,
        "limit": 20,
    }


@pytest.mark.anyio
async def test_list_history_as_a_tool(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    replay_fixture("history_list", "order")
    payload = await mcp_call(server, "cashctrl_list_history", {"org": DEMO, "order_id": 5})
    assert payload["meta"]["total"] == 2
    assert [entry["change_type"] for entry in payload["data"]] == ["STATUS", "CREATE"]
    assert "note" not in payload


@pytest.mark.anyio
async def test_a_history_over_its_cap_names_the_filters_and_where_to_resume(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    """``MCP_CAPS``'s note for ``list_history``, on the recorded history with one row a page.

    The recorded history, two entries, fits the default bound, so the bound is lowered
    here and the note kept; the cut and the resume hint are core's (sdk-core ADR-0038, decision 3).
    """
    replay_fixture("history_list", "order")
    cap = dataclasses.replace(tasks.MCP_CAPS["list_history"], max_rows=1)
    capped = build_server(ToolSet(SOURCE, [tasks.list_history], caps={"list_history": cap}))
    arguments = {"org": DEMO, "order_id": BOOKED_ORDER}
    payload = json.loads(await mcp_call_text(capped, "cashctrl_list_history", arguments))
    assert len(payload["data"]) == 1
    assert payload["note"].startswith("showing 1 of 2 rows")
    assert payload["note"].endswith(
        "narrow the history with order_id, person_id, statement_id, query or filter, or "
        "page it with limit; resume with start=1"
    )


def test_list_order_categories_replays_the_sales_categories(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    route = replay_fixture("order_category_list", "default")
    result = tasks.list_order_categories(DEMO)
    assert sent_query(route) == {}, "upstream's default type, SALES"
    assert result.meta.endpoint == "order/category/list.json"
    assert result.meta.request == {"org": DEMO}
    assert (result.meta.tenant, result.meta.total) == (DEMO, 6)
    assert {category.type for category in result.data} == {"SALES"}
    (invoice,) = [
        c for c in result.data if c.name_singular and "<en>Invoice</en>" in c.name_singular
    ]
    assert (invoice.id, invoice.account_id, invoice.sequence_nr_id) == (4, 4, 1)
    draft, opened = invoice.status[:2]
    assert (draft.id, draft.is_book, opened.id, opened.is_book) == (12, False, 16, True)
    assert "<en>Draft</en>" in (draft.name or "")
    assert [template.account_id for template in invoice.book_templates] == [3, 157]


def test_list_order_categories_replays_the_purchase_categories(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    """``type=PURCHASE``, recorded on 2026-10-29 for the status the write fixtures set."""
    route = replay_fixture("order_category_list", "purchase", match_params=["type"])
    result = tasks.list_order_categories(DEMO, type="PURCHASE")
    assert sent_query(route) == recorded_query(
        recorded(fixtures_dir, "order_category_list", "purchase")
    )
    assert (result.meta.total, {category.type for category in result.data}) == (6, {"PURCHASE"})
    (invoice,) = [c for c in result.data if "<en>Invoice</en>" in (c.name_singular or "")]
    assert [(status.id, status.action_id) for status in invoice.status[:2]] == [
        (78, ""),
        (80, "CREATE_PAYMENT_ORDER"),
    ], "Open, then Payment ordered with an action the documentation does not list"


@pytest.mark.usefixtures("periods")
def test_list_order_categories_sends_type_and_period(replay_fixture: ReplayFixture) -> None:
    """The recorded purchase categories, served for a request with a fiscal period too: a
    request of the same operation, in a test that asserts only what was sent (conventions
    §10, kind 3). The period is read first from the recorded fiscal periods."""
    route = replay_fixture("order_category_list", "purchase")
    result = tasks.list_order_categories(DEMO, type="PURCHASE", fiscal_period_id=1)
    assert sent_query(route) == {"fiscalPeriodId": "1", "type": "PURCHASE"}
    assert result.meta.request == {"org": DEMO, "fiscalPeriodId": 1, "type": "PURCHASE"}
    with pytest.raises(InvalidRequestError, match="type must be SALES or PURCHASE, not 'sales'"):
        tasks.list_order_categories(DEMO, type="sales")  # type: ignore[arg-type]
    assert route.call_count == 1


@pytest.mark.anyio
async def test_list_order_categories_as_a_tool(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    replay_fixture("order_category_list", "default")
    payload = await mcp_call(server, "cashctrl_list_order_categories", {"org": DEMO})
    assert payload["meta"]["total"] == 6
    invoice = next(c for c in payload["data"] if c["id"] == 4)
    assert [status["id"] for status in invoice["status"]] == [12, 16, 40, 43, 18, 17]


def test_list_order_categories_as_a_route(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    """order_category_list/default, recorded without type, answers type=SALES, which order.md
    documents as the default, so the operation answers alike there (conventions §10, kind 3)."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from xippios.cashctrl.http import router

    app = FastAPI()
    app.include_router(router)
    replay_fixture("order_category_list", "default")
    response = TestClient(app).get(
        "/cashctrl/list_order_categories", params={"org": DEMO, "type": "SALES"}
    )
    assert response.status_code == 200, response.text
    assert response.json()["meta"]["total"] == 6
    assert response.json()["meta"]["tenant"] == DEMO


@pytest.mark.anyio
async def test_the_order_categories_are_on_the_read_server_and_the_router() -> None:
    """``list_order_categories`` is a read task: agents need its ids to form ``create_order``."""
    from fastapi.routing import APIRoute

    from xippios.cashctrl.http import router
    from xippios.cashctrl.mcp_write import server as write_server

    assert "cashctrl_list_order_categories" in {tool.name for tool in await server.list_tools()}
    routes = {route.path for route in router.routes if isinstance(route, APIRoute)}
    assert f"/{SOURCE}/list_order_categories" in routes
    write_tools = {tool.name for tool in await write_server.list_tools()}
    assert "cashctrl_list_order_categories" not in write_tools


# The discovery lists and the reports, recorded on 2026-10-27 from the demo organisation:
# CashCtrl's defaults (person categories and titles, the chart's account categories, the
# report tree) and the main location made by hand with placeholder data (docs/demo-org.md).
# The custom field and cost center lists were recorded again on 2026-10-28, each with the
# one record scripts/seed_demo.py --discovery created
# (https://github.com/xippios/sdk-cashctrl/pull/19).


def test_list_custom_fields_replays_the_recorded_list(
    replay_fixture: Callable[[str, str], respx.Route], fixtures_dir: Path
) -> None:
    route = replay_fixture("customfield_list", "person")
    result = tasks.list_custom_fields(DEMO, "PERSON")
    assert sent_query(route) == {"type": "PERSON"}
    assert sent_query(route) == recorded_query(recorded(fixtures_dir, "customfield_list", "person"))
    assert result.meta.endpoint == "customfield/list.json"
    assert result.meta.request == {"org": DEMO, "type": "PERSON"}
    assert (result.meta.tenant, result.meta.total, len(result.data)) == (DEMO, 1, 1)
    (field,) = result.data
    assert (field.id, field.type, field.data_type, field.row_label) == (
        1,
        "PERSON",
        "TEXT",
        "Kundenreferenz",
    ), "the custom field seed_demo.py --discovery created"
    assert field.field_id == "customField1", "the key a write tool's custom takes"
    assert (field.variable_name, field.default_variable_name) == ("$customField1",) * 2
    assert (field.name, field.column_name, field.pos) == ("Kundenreferenz", "Kundenreferenz", 1)
    assert (field.is_multi, field.multi, field.is_inactive, field.inactive) == (False,) * 4
    assert (field.group_id, field.group_name, field.category_id, field.variable_id) == (None,) * 4
    assert (field.field_label, field.field_info, field.max_width, field.values) == (None,) * 4
    assert field.created == datetime(2026, 10, 28, 21, 46, 59)
    assert field.created_by == field.last_updated_by == "API:REDACTED"


@pytest.mark.parametrize("value", ["person", "CONTACT", "", None])
def test_list_custom_fields_refuses_a_type_outside_the_documented_set(
    respx_mock: respx.MockRouter, value: object
) -> None:
    allowed = "JOURNAL, ACCOUNT, INVENTORY_ARTICLE, INVENTORY_ASSET, ORDER, PERSON, FILE, "
    message = f"type must be one of {allowed}SALARY_STATEMENT, not {value!r}"
    with pytest.raises(InvalidRequestError, match=re.escape(message)):
        tasks.list_custom_fields(DEMO, value)  # type: ignore[arg-type]
    assert not respx_mock.calls


@pytest.mark.anyio
async def test_list_custom_fields_as_a_tool(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    replay_fixture("customfield_list", "person")
    payload = await mcp_call(server, "cashctrl_list_custom_fields", {"org": DEMO, "type": "PERSON"})
    assert payload["meta"]["total"] == 1
    assert [(f["field_id"], f["row_label"], f["data_type"]) for f in payload["data"]] == [
        ("customField1", "Kundenreferenz", "TEXT")
    ]
    assert payload["meta"]["request"] == {"org": DEMO, "type": "PERSON"}


def test_list_custom_fields_as_a_route(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    """A ``GET``, ``type`` a query parameter."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from xippios.cashctrl.http import router

    app = FastAPI()
    app.include_router(router)
    replay_fixture("customfield_list", "person")
    client = TestClient(app)
    response = client.get("/cashctrl/list_custom_fields", params={"org": DEMO, "type": "PERSON"})
    assert response.status_code == 200, response.text
    assert response.json()["meta"]["total"] == 1
    assert response.json()["data"][0]["field_id"] == "customField1"
    assert response.json()["meta"]["tenant"] == DEMO


def test_list_person_categories_replays_the_recorded_list(
    replay_fixture: Callable[[str, str], respx.Route], fixtures_dir: Path
) -> None:
    route = replay_fixture("person_category_list", "default")
    result = tasks.list_person_categories(DEMO)
    assert sent_query(route) == {}, "the operation documents no parameters"
    assert result.meta.endpoint == "person/category/list.json"
    assert result.meta.request == {"org": DEMO}
    assert (result.meta.tenant, result.meta.total) == (DEMO, 4)
    assert [(c.id, c.parent_id) for c in result.data] == [
        (1, None),
        (2, None),
        (3, None),
        (4, None),
    ]
    customers = result.data[0]
    assert customers.name.startswith("<values><de>Kunden</de><en>Customers</en>"), "verbatim"
    assert (customers.sequence_nr_id, customers.discount_percentage) == (None, None)
    assert (customers.sequence_nr_id_inherited, customers.discount_effective) == (None, None)
    assert (customers.created, customers.created_by) == (datetime(2026, 10, 23, 7, 6, 40), "SYSTEM")
    # The persons' category_id comes from here: customers, vendors and insurances.
    persons = json.loads(recorded(fixtures_dir, "person_list", "default").response.body)["data"]
    assert {p["categoryId"] for p in persons} <= {c.id for c in result.data}


def test_list_person_titles_replays_the_recorded_list(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    route = replay_fixture("person_title_list", "default")
    result = tasks.list_person_titles(DEMO)
    assert sent_query(route) == {}, "the operation documents no parameters"
    assert result.meta.endpoint == "person/title/list.json"
    assert result.meta.request == {"org": DEMO}
    assert (result.meta.tenant, result.meta.total) == (DEMO, 3)
    assert [(t.id, t.gender, t.value) for t in result.data] == [
        (3, None, "3"),
        (2, "FEMALE", "2"),
        (1, "MALE", "1"),
    ], "upstream's order"
    they, _, mr = result.data
    assert "<en>Mr.</en>" in mr.name
    assert "<en>Dear Mr.</en>" in (mr.sentence or "")
    assert (they.sentence, they.text) == (None, None)


def test_list_account_categories_replays_the_flat_list(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    route = replay_fixture("account_category_list", "default")
    result = tasks.list_account_categories(DEMO)
    assert sent_query(route) == {}, "the operation documents no parameters"
    assert result.meta.endpoint == "account/category/list.json"
    assert result.meta.request == {"org": DEMO}
    assert (result.meta.tenant, result.meta.total, len(result.data)) == (DEMO, 38, 38)
    by_id = {category.id: category for category in result.data}
    top = [category for category in result.data if category.parent_id is None]
    assert [(c.number, c.name, c.account_class, c.is_system) for c in top] == [
        ("1", "Assets", "ASSET", True),
        ("2", "Liabilities & Equity", "LIABILITY", True),
        ("3", "Expense", "EXPENSE", True),
        ("4", "Revenue", "REVENUE", True),
        ("5", "Balance", "BALANCE", True),
    ]
    below = [category for category in result.data if category.parent_id is not None]
    assert all(category.parent_id in by_id for category in below), "every parent is listed"
    assert not any(category.is_system or category.system for category in below)
    liquid = by_id[51]
    assert (liquid.number, liquid.parent_id, liquid.account_class) == ("100", 50, "ASSET")
    assert "<en>Liquid funds</en>" in liquid.name
    assert (liquid.full_name or "").startswith("100 <values><de>Flüssige Mittel</de>")
    # Account 6900 (account_list/only_active_finanz) carries category_id 64.
    assert (by_id[64].number, by_id[64].account_class) == ("60", "EXPENSE")


def test_list_cost_centers_replays_the_recorded_list(
    replay_fixture: Callable[[str, str], respx.Route], fixtures_dir: Path
) -> None:
    route = replay_fixture("account_costcenter_list", "default")
    result = tasks.list_cost_centers(DEMO)
    assert sent_query(route) == {}
    assert sent_query(route) == recorded_query(
        recorded(fixtures_dir, "account_costcenter_list", "default")
    )
    assert result.meta.endpoint == "account/costcenter/list.json"
    assert result.meta.request == {"org": DEMO}
    assert (result.meta.tenant, result.meta.total, len(result.data)) == (DEMO, 1, 1)
    (centre,) = result.data
    assert (centre.id, centre.number, centre.name) == (1, "100", "Verkauf Büromöbel")
    assert isinstance(centre.number, str), "documented NUMBER, sent as text, as an account's"
    assert (centre.opening_amount, centre.end_amount) == (Decimal(0), Decimal(0))
    assert isinstance(centre.end_amount, Decimal)
    assert (centre.attachment_count, centre.attachments) == (0, []), "the list sends a count"
    assert (centre.is_inactive, centre.inactive) == (False, False)
    assert (centre.category_id, centre.category_name, centre.notes) == (None, None, None)
    assert (centre.target_min, centre.target_max, centre.target_display) == (None, None, None)
    assert centre.created == datetime(2026, 10, 28, 21, 47)
    assert centre.created_by == centre.last_updated_by == "API:REDACTED"


@pytest.mark.usefixtures("periods")
def test_list_cost_centers_sends_its_parameters_as_upstream_reads_them(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    """What is sent; the answer is the recorded empty list, which matches any query.

    The recorded list answers a request with every parameter within the one operation, in a test
    that asserts only what was sent (conventions §10, kind 3).
    """
    route = replay_fixture("account_costcenter_list", "default")
    result = tasks.list_cost_centers(
        DEMO,
        query="Projekt",
        filter=[{"comparison": "eq", "field": "number", "value": "100"}],  # type: ignore[list-item]
        category_id=1,
        fiscal_period_id=FP2025,
        only_active=True,
        only_notes=True,
        sort="name",
        dir="DESC",
    )
    sent = sent_query(route)
    assert sent == {
        "categoryId": "1",
        "dir": "DESC",
        "filter": '[{"comparison":"eq","field":"number","value":"100"}]',
        "fiscalPeriodId": str(FP2025),
        "onlyActive": "true",
        "onlyNotes": "true",
        "query": "Projekt",
        "sort": "name",
    }
    assert result.meta.request == {
        "org": DEMO,
        **sent,
        "categoryId": 1,
        "fiscalPeriodId": FP2025,
    }


@pytest.mark.usefixtures("periods")
def test_list_cost_centers_names_the_fiscal_period_of_its_balances(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    """The balances of 2026, which is not the current period; recorded on 2026-11-17 (#24)."""
    recording = recorded(fixtures_dir, "account_costcenter_list", "fp2026")
    assert recorded_query(recording) == {"fiscalPeriodId": str(FP2026)}
    route = replay_fixture("account_costcenter_list", "fp2026", match_params=["fiscalPeriodId"])
    result = tasks.list_cost_centers(DEMO, fiscal_period_id=FP2026)
    assert sent_query(route) == recorded_query(recording)
    assert result.meta.request == {"org": DEMO, "fiscalPeriodId": FP2026}
    assert (result.meta.total, len(result.data)) == (1, 1)
    (centre,) = result.data
    assert (centre.id, centre.number) == (1, "100")
    assert (centre.opening_amount, centre.end_amount) == (Decimal(0), Decimal(0))


@pytest.mark.anyio
@pytest.mark.usefixtures("periods")
async def test_list_cost_centers_as_a_tool_takes_the_fiscal_period(
    replay_fixture: ReplayFixture,
) -> None:
    replay_fixture("account_costcenter_list", "fp2026", match_params=["fiscalPeriodId"])
    arguments = {"org": DEMO, "fiscal_period_id": FP2026}
    payload = await mcp_call(server, "cashctrl_list_cost_centers", arguments)
    assert payload["meta"]["request"] == {"org": DEMO, "fiscalPeriodId": FP2026}
    assert payload["data"][0]["end_amount"] == 0


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"dir": "up"}, "dir must be ASC or DESC, not 'up'"),
        (
            {"filter": [{"comparison": "equals", "field": "number", "value": "1"}]},
            "filter[0].comparison must be one of eq, like, gt, lt, not 'equals'",
        ),
        ({"query": 1}, "query must be a string, not int"),
    ],
)
@pytest.mark.parametrize("name", ["list_cost_centers", "list_bank_accounts"])
def test_a_list_with_filters_refuses_what_upstream_would_ignore(
    respx_mock: respx.MockRouter, name: str, arguments: dict[str, typing.Any], message: str
) -> None:
    with pytest.raises(InvalidRequestError, match=re.escape(message)):
        getattr(tasks, name)(DEMO, **arguments)
    assert not respx_mock.calls


def test_list_cost_centers_is_a_post_route(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    """account_costcenter_list/default answers a request with onlyActive within the one
    operation, in a test that asserts only what was sent (conventions §10, kind 3)."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from xippios.cashctrl.http import router

    app = FastAPI()
    app.include_router(router)
    replay_fixture("account_costcenter_list", "default")
    client = TestClient(app)
    response = client.post("/cashctrl/list_cost_centers", json={"org": DEMO, "only_active": True})
    assert response.status_code == 200, response.text
    assert response.json()["meta"]["request"] == {"org": DEMO, "onlyActive": "true"}


OUTPUT_MODELS = {
    name: model
    for name in models.__all__
    if isinstance(model := getattr(models, name), type)
    and issubclass(model, UpstreamModel)
    and not issubclass(model, models._Input)  # inputs serialise under upstream's names
    and not model.__pydantic_generic_metadata__["parameters"]
}
"""Every model a result carries: the input models of the writes and the generic envelopes
left out."""


@pytest.mark.parametrize("model", OUTPUT_MODELS.values(), ids=OUTPUT_MODELS.keys())
def test_every_model_serialises_under_snake_case_names(model: type[UpstreamModel]) -> None:
    """A model's own field names, recorded or not: a tool in ``UNOBSERVED`` relies on it."""
    properties = model.model_json_schema(mode="serialization")["properties"]
    assert [name for name in properties if not SNAKE_CASE.fullmatch(name)] == []


def test_list_locations_replays_the_main_location(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    route = replay_fixture("location_list", "default")
    result = tasks.list_locations(DEMO)
    assert sent_query(route) == {}, "the operation documents no parameters"
    assert result.meta.endpoint == "location/list.json"
    assert result.meta.request == {"org": DEMO}
    assert (result.meta.tenant, result.meta.total) == (DEMO, 1)
    (main,) = result.data
    assert isinstance(main, models.LocationProjection)
    assert (main.id, main.type, main.name, main.org_name) == (
        1,
        "MAIN",
        "Musterstandort",
        "Muster Handel AG (Demo)",
    )
    assert (main.address, main.street_name, main.street_number) == ("Musterhof 1", "Musterhof", "1")
    assert (main.zip, main.city, main.canton, main.country) == ("8001", "Zürich", "ZH", "CHE")
    assert (main.full_address or "").splitlines() == [
        "Muster Handel AG (Demo)",
        "Musterhof 1",
        "8001 Zürich",
        "Schweiz",
    ]
    assert (main.vat_uid, main.email, main.bank_account_id, main.attachments) == (
        None,
        None,
        None,
        [],
    )
    assert (main.is_inactive, main.created_by) == (False, "user@example.com"), "scrubbed"


def test_the_location_projection_leaves_out_iban_and_qr_iban_and_nothing_else() -> None:
    assert set(models.Location.model_fields) - set(models.LocationProjection.model_fields) == {
        "iban",
        "qr_iban",
    }
    assert set(models.LocationProjection.model_fields) < set(models.Location.model_fields)


@pytest.mark.anyio
async def test_the_location_wrapper_stays_faithful(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    replay_fixture("location_list", "default")
    (location,) = (await api.location_list(DEMO)).payload.data
    assert isinstance(location, models.Location)
    assert (location.iban, location.qr_iban, location.bic) == (None, None, None), "seen null"


@pytest.mark.anyio
async def test_list_locations_as_a_tool_leaves_out_the_bank_account_numbers(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    replay_fixture("location_list", "default")
    payload = await mcp_call(server, "cashctrl_list_locations", {"org": DEMO})
    (main,) = payload["data"]
    assert (main["id"], main["type"], main["org_name"]) == (1, "MAIN", "Muster Handel AG (Demo)")
    assert not {"iban", "qr_iban", "qrIban"} & set(main)


# The lists of the groups already wrapped (https://github.com/xippios/sdk-cashctrl/issues/81),
# recorded on 2026-12-26: CashCtrl's default roundings and sequence numbers, and the cost
# center categories and bank accounts, of which the demo organisation holds none (ADR-0001).


def test_list_roundings_replays_the_recorded_list(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    route = replay_fixture("rounding_list", "default")
    result = tasks.list_roundings(DEMO)
    assert sent_query(route) == recorded_query(recorded(fixtures_dir, "rounding_list", "default"))
    assert sent_query(route) == {}, "the operation documents no parameters"
    assert result.meta.endpoint == "rounding/list.json"
    assert result.meta.request == {"org": DEMO}
    assert (result.meta.tenant, result.meta.total) == (DEMO, 2)
    assert [(r.id, r.rounding, r.mode, r.account_id) for r in result.data] == [
        (1, Decimal("0.05"), "HALF_UP", 172),
        (2, Decimal(1), "HALF_UP", 172),
    ]
    five_cents = result.data[0]
    assert five_cents.name == "<values><de>Auf 0.05 runden</de><en>Round to 0.05</en></values>"
    assert (five_cents.text, five_cents.value) == (None, None)
    assert (five_cents.created, five_cents.created_by) == (
        datetime(2026, 10, 23, 7, 6, 40),
        "SYSTEM",
    )


def test_list_sequence_numbers_replays_the_recorded_list(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    route = replay_fixture("sequencenumber_list", "default")
    result = tasks.list_sequence_numbers(DEMO)
    recording = recorded(fixtures_dir, "sequencenumber_list", "default")
    assert sent_query(route) == recorded_query(recording)
    assert sent_query(route) == {}, "the operation documents no parameters"
    assert result.meta.endpoint == "sequencenumber/list.json"
    assert result.meta.request == {"org": DEMO}
    assert (result.meta.tenant, result.meta.total, len(result.data)) == (DEMO, 17, 17)
    by_id = {sequence.id: sequence for sequence in result.data}
    persons = by_id[5]
    assert persons.name == "<values><de>Personen</de><en>People</en></values>", "verbatim"
    assert (persons.pattern, persons.current_value) == ("P-$nn", "P-00011")
    assert (persons.current_infinite_number, persons.infinite_number_digits) == (11, 5)
    assert (persons.current_daily_number, persons.current_monthly_number) == (1, 1)
    assert (persons.current_yearly_number, persons.year_digits) == (11, 4)
    assert (persons.last_increment, persons.created) == (
        datetime(2026, 10, 23, 10, 29, 23),
        datetime(2026, 10, 23, 7, 6, 39),
    )
    invoices = by_id[1]
    assert (invoices.pattern, invoices.current_value) == ("RE-$y$m$d$nd", "RE-2612261"), (
        "the day of the recording, the year in two digits, then the day's number"
    )
    assert (invoices.year_digits, invoices.month_digits, invoices.day_digits) == (2, 2, 2)
    assert all(s.current_value == s.value == s.text for s in result.data)
    assert all(s.skip_existing is s.is_skip_existing for s in result.data)
    assert [s.id for s in result.data if not s.is_skip_existing] == [6], "the journal's"


def test_an_order_category_s_sequence_is_one_of_the_sequence_numbers(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    """The ``sequence_nr_id`` of each recorded order category, sales and purchase, is listed."""
    replay_fixture("sequencenumber_list", "default")
    listed = {sequence.id for sequence in tasks.list_sequence_numbers(DEMO).data}
    named = {
        category["sequenceNrId"]
        for case in ("default", "purchase")
        for category in recorded_body(fixtures_dir, "order_category_list", case)["data"]
    } - {None}
    assert named
    assert named <= listed


EMPTY_LISTS: dict[str, tuple[str, str, dict[str, int]]] = {
    "list_articles": ("inventory_article_list", "inventory/article/list.json", {"start": 0}),
    "list_bank_accounts": ("account_bank_list", "account/bank/list.json", {}),
    "list_cost_center_categories": (
        "account_costcenter_category_list",
        "account/costcenter/category/list.json",
        {},
    ),
}
"""Each task whose list the demo organisation leaves empty: its wrapper, its operation and what
``meta.request`` holds beside ``org``."""


@pytest.mark.parametrize(("name", "case"), EMPTY_LISTS.items(), ids=EMPTY_LISTS)
def test_a_list_recorded_empty_is_replayed(
    replay_fixture: ReplayFixture,
    fixtures_dir: Path,
    name: str,
    case: tuple[str, str, dict[str, int]],
) -> None:
    wrapper, endpoint, request = case
    route = replay_fixture(wrapper, "default")
    result = getattr(tasks, name)(DEMO)
    assert sent_query(route) == recorded_query(recorded(fixtures_dir, wrapper, "default"))
    assert route.call_count == 1
    assert result.meta.endpoint == endpoint
    assert result.meta.request == {"org": DEMO, **request}
    assert (result.meta.tenant, result.meta.total, result.data) == (DEMO, 0, [])


@pytest.mark.usefixtures("periods")
def test_list_bank_accounts_sends_its_parameters_as_upstream_reads_them(
    replay_fixture: ReplayFixture,
) -> None:
    """The seven that ``account/bank/list.json`` documents, and no other.

    The recorded empty list answers a request with every parameter within the one operation, in
    a test that asserts only what was sent (conventions §10, kind 3).
    """
    route = replay_fixture("account_bank_list", "default")
    result = tasks.list_bank_accounts(
        DEMO,
        query="Kontokorrent",
        filter=[Filter(comparison="eq", field="type", value="ORDER")],
        fiscal_period_id=FP2025,
        only_active=True,
        only_notes=True,
        sort="name",
        dir="DESC",
    )
    sent = sent_query(route)
    assert sent == {
        "dir": "DESC",
        "filter": '[{"comparison":"eq","field":"type","value":"ORDER"}]',
        "fiscalPeriodId": str(FP2025),
        "onlyActive": "true",
        "onlyNotes": "true",
        "query": "Kontokorrent",
        "sort": "name",
    }
    documented = [name for name, _ in documented_parameters()["account/bank/list.json"]]
    assert set(sent) == {name for name in documented if "." not in name}
    assert result.meta.request == {"org": DEMO, **sent, "fiscalPeriodId": FP2025}


@pytest.mark.anyio
async def test_a_bank_account_comes_back_without_its_numbers(
    respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    """The organisation's own account numbers stay out of the task's result and the tool's
    (sdk-core ADR-0017), and the wrapper keeps them.

    The recorded empty list is given one record in memory (conventions §10, kind 4), under the
    names of the create table: an input of the test, not an answer from CashCtrl.
    """
    body = recorded_body(fixtures_dir, "account_bank_list", "default")
    account = {"id": 1, "name": "Kontokorrent", "type": "ORDER", "iban": IBAN, "qrIban": IBAN}
    answer = answer_with({**body, "total": 1, "data": [account]})
    respx_mock.get(f"{BASE}/account/bank/list.json").mock(return_value=answer)
    (faithful,) = (await api.account_bank_list(DEMO)).payload.data
    assert (faithful.iban, faithful.qr_iban) == (IBAN, IBAN)
    (listed,) = (await tasks.list_bank_accounts_async(DEMO)).data
    assert isinstance(listed, models.OrgBankAccountProjection)
    assert (listed.id, listed.name, listed.type) == (1, "Kontokorrent", "ORDER")
    text = await mcp_call_text(server, "cashctrl_list_bank_accounts", {"org": DEMO})
    assert "Kontokorrent" in text
    assert IBAN not in listed.model_dump_json() + text
    assert "iban" not in (listed.model_dump_json() + text).lower()


def test_the_bank_account_projection_leaves_out_iban_and_qr_iban_and_nothing_else() -> None:
    left_out = {"iban", "qr_iban"}
    account, projection = models.OrgBankAccount, models.OrgBankAccountProjection
    assert set(account.model_fields) - set(projection.model_fields) == left_out
    assert set(projection.model_fields) < set(account.model_fields)


# The lists of inventory and salary, two groups no module wrapped before
# (https://github.com/xippios/sdk-cashctrl/issues/81), recorded on 2026-12-27: CashCtrl's
# default units, certificate templates and insurance types, and the articles, of which the demo
# organisation holds none (ADR-0001).


def test_list_units_replays_the_recorded_list(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    route = replay_fixture("inventory_unit_list", "default")
    result = tasks.list_units(DEMO)
    recording = recorded(fixtures_dir, "inventory_unit_list", "default")
    assert sent_query(route) == recorded_query(recording)
    assert sent_query(route) == {}, "the operation documents no parameters"
    assert result.meta.endpoint == "inventory/unit/list.json"
    assert result.meta.request == {"org": DEMO}
    assert (result.meta.tenant, result.meta.total) == (DEMO, 5)
    assert [(unit.id, unit.name) for unit in result.data] == [
        (1, "<values><de>Min.</de><en>min.</en><fr>min.</fr><it>min.</it></values>"),
        (2, "<values><de>Std.</de><en>hrs.</en><fr>hrs.</fr><it>ore</it></values>"),
        (3, "<values><de>Tage</de><en>days</en><fr>jours</fr><it>giorni</it></values>"),
        (4, "<values><de>Stk.</de><en>pcs.</en><fr>pcs.</fr><it>pz.</it></values>"),
        (5, "<values><de>Jahre</de><en>years</en><fr>années</fr><it>anni</it></values>"),
    ]
    assert {(unit.created, unit.created_by) for unit in result.data} == {
        (datetime(2026, 10, 23, 7, 6, 39), "SYSTEM")
    }


def test_list_certificate_templates_replays_the_recorded_list(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    route = replay_fixture("salary_certificate_template_list", "default")
    result = tasks.list_certificate_templates(DEMO)
    recording = recorded(fixtures_dir, "salary_certificate_template_list", "default")
    assert sent_query(route) == recorded_query(recording)
    assert sent_query(route) == {}, "the operation documents no parameters"
    assert result.meta.endpoint == "salary/certificate/template/list.json"
    assert result.meta.request == {"org": DEMO}
    assert (result.meta.tenant, result.meta.total) == (DEMO, 5)
    assert [(t.id, t.name, t.parent_id, t.system_id, t.is_default) for t in result.data] == [
        (1, "Form 11", None, None, False),
        (5, "Form 11, window left, d/f/e", 1, "FORM11_LEFT_DFE", False),
        (4, "Form 11, window left, d/f/i", 1, "FORM11_LEFT_DFI", False),
        (3, "Form 11, window right, d/f/e", 1, "FORM11_RIGHT_DFE", False),
        (2, "Form 11, window right, d/f/i", 1, "FORM11_RIGHT_DFI", True),
    ]
    assert [t.element_count for t in result.data] == [43, 1, 1, 1, 1]
    form = result.data[0]
    assert (form.mail_subject, form.file_id, form.org_location_id) == (
        "$documentName $year",
        None,
        None,
    )
    for template in result.data:
        assert len(template.elements) == template.element_count
        assert {element.template_id for element in template.elements} == {template.id}
        assert template.default is template.is_default
        assert template.inactive is template.is_inactive is False
        assert template.system is template.is_system is True
    elements = {element.id: element for element in form.elements}
    ssn, transport, gross = elements[3], elements[8], elements[24]
    assert (ssn.code, ssn.text, ssn.calculation) == ("C", "$employeeSsn", ""), "never a number"
    assert (ssn.x, ssn.y, ssn.alignment, ssn.pos) == (Decimal("2.2"), Decimal("1.87"), "LEFT", 2)
    assert (ssn.data_type, ssn.field_info, ssn.is_overridable) == (None, None, False)
    assert (transport.code, transport.data_type) == ("F", "CHECKBOX")
    assert transport.overridable is transport.is_overridable is True
    assert (gross.calculation, gross.alignment) == ("$grossSalarySum", "RIGHT")
    assert elements[39].calculation is None


def test_list_insurance_types_replays_the_recorded_list(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    route = replay_fixture("salary_insurance_type_list", "default")
    result = tasks.list_insurance_types(DEMO)
    recording = recorded(fixtures_dir, "salary_insurance_type_list", "default")
    assert sent_query(route) == recorded_query(recording)
    assert sent_query(route) == {}, "the operation documents no parameters"
    assert result.meta.endpoint == "salary/insurance/type/list.json"
    assert result.meta.request == {"org": DEMO}
    assert (result.meta.tenant, result.meta.total) == (DEMO, 7)
    assert [insurance.id for insurance in result.data] == [1, 2, 3, 4, 5, 6, 7]
    pension = result.data[2]
    assert pension.name == "<values><de>BVG</de><en>OPP</en><it>LPP</it><fr>LPP</fr></values>"
    assert pension.description is not None
    assert "<en>Occupational pension plan</en>" in pension.description
    assert (pension.codes, pension.codes_csv) == ([], "")
    assert {i.id: [code.name for code in i.codes] for i in result.data if i.codes} == {
        5: ["A1", "A2", "B1", "B2"],
        6: ["A1", "A2", "B1"],
    }
    for insurance in result.data:
        assert ", ".join(code.name for code in insurance.codes) == insurance.codes_csv
        assert all(code.type_id == insurance.id for code in insurance.codes)
        assert [code.pos for code in insurance.codes] == list(range(len(insurance.codes)))


def test_list_articles_sends_its_parameters_as_upstream_reads_them(
    replay_fixture: ReplayFixture,
) -> None:
    """The thirteen that ``inventory/article/list.json`` documents, and no other.

    The recorded empty list answers a request with every parameter within the one operation, in
    a test that asserts only what was sent (conventions §10, kind 3).
    """
    route = replay_fixture("inventory_article_list", "default")
    result = tasks.list_articles(
        DEMO,
        query="Schraube",
        filter=[Filter(comparison="gt", field="salesPrice", value="100")],
        category_id=7,
        only_active=True,
        only_cost_centers=True,
        only_notes=True,
        only_restock=True,
        only_with_images=True,
        only_without_category=True,
        sort="name",
        dir="DESC",
        start=100,
        limit=50,
    )
    sent = sent_query(route)
    assert sent == {
        "categoryId": "7",
        "dir": "DESC",
        "filter": '[{"comparison":"gt","field":"salesPrice","value":"100"}]',
        "onlyActive": "true",
        "onlyCostCenters": "true",
        "onlyNotes": "true",
        "onlyRestock": "true",
        "onlyWithImages": "true",
        "onlyWithoutCategory": "true",
        "query": "Schraube",
        "sort": "name",
        "start": "100",
        "limit": "50",
    }
    documented = [name for name, _ in documented_parameters()["inventory/article/list.json"]]
    assert set(sent) == {name for name in documented if "." not in name}
    assert result.meta.request == {
        "org": DEMO,
        **sent,
        "categoryId": 7,
        "start": 100,
        "limit": 50,
    }


def serve_articles(respx_mock: respx.MockRouter, fixtures_dir: Path, total: int) -> respx.Route:
    """A route cutting ``total`` articles by each request's ``start`` and ``limit``.

    The recorded empty list is given records in memory (conventions §10, kind 4), under the
    names of the create table.
    """
    body = recorded_body(fixtures_dir, "inventory_article_list", "default")
    articles = [{"id": n, "nr": f"A-{n}", "name": "Schraube"} for n in range(1, total + 1)]

    def answer(request: httpx.Request) -> httpx.Response:
        start, limit = (int(request.url.params[name]) for name in ("start", "limit"))
        return answer_with({**body, "total": total, "data": articles[start : start + limit]})

    return respx_mock.get(f"{BASE}/inventory/article/list.json").mock(side_effect=answer)


def test_list_articles_collects_every_page_and_with_limit_one(
    respx_mock: respx.MockRouter, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tasks, "PAGE_SIZE", 2)
    route = serve_articles(respx_mock, fixtures_dir, total=3)
    every = tasks.list_articles(DEMO)
    assert starts(route) == [0, 2]
    assert ([article.id for article in every.data], every.meta.total) == ([1, 2, 3], 3)
    assert every.meta.request == {"org": DEMO, "start": 0}
    page = tasks.list_articles(DEMO, start=1, limit=1)
    assert starts(route) == [0, 2, 1]
    assert ([article.nr for article in page.data], page.meta.total) == (["A-2"], 3)
    assert page.meta.request == {"org": DEMO, "start": 1, "limit": 1}


@pytest.mark.anyio
async def test_articles_over_their_cap_name_the_filters_and_where_to_resume(
    respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    """``MCP_CAPS``'s note for ``list_articles``, the bound lowered to a row and the note kept;
    the cut and the resume hint are core's (sdk-core ADR-0038, decision 3)."""
    serve_articles(respx_mock, fixtures_dir, total=3)
    cap = dataclasses.replace(tasks.MCP_CAPS["list_articles"], max_rows=1)
    capped = build_server(ToolSet(SOURCE, [tasks.list_articles], caps={"list_articles": cap}))
    payload = json.loads(await mcp_call_text(capped, "cashctrl_list_articles", {"org": DEMO}))
    assert [article["nr"] for article in payload["data"]] == ["A-1"]
    assert payload["note"].startswith("showing 1 of 3 rows")
    assert payload["note"].endswith(f"{cap.note}; resume with start=1")


UNOBSERVED_MODELS = {
    "OrgBankAccount": "account/bank/create.json",
    "CostCenterCategory": "account/costcenter/category/create.json",
    "Article": "inventory/article/create.json",
}
"""The model of each list no record was observed of (ADR-0001), and the operation whose table
the model is typed from."""


@pytest.mark.parametrize(("name", "create"), UNOBSERVED_MODELS.items(), ids=UNOBSERVED_MODELS)
def test_an_unobserved_model_claims_what_its_create_table_documents_and_no_more(
    name: str, create: str
) -> None:
    """``id`` and the table's parameters under upstream's names, each but ``id`` optional
    (ADR-0001, decision 1).

    The two records are inputs of the test, not answers from CashCtrl: ``id`` alone, and
    ``id`` with every other field ``null``.
    """
    model = getattr(models, name)
    documented = [name for name, _ in documented_parameters()[create] if "." not in name]
    spelled = {field.validation_alias or name for name, field in model.model_fields.items()}
    assert spelled == {"id", *documented}
    alone = model.model_validate({"id": 1})
    assert alone == model.model_validate({"id": 1, **dict.fromkeys(documented)})
    assert {value for _, value in alone} == {1, None}


RECORDED_MODELS = {
    "Rounding": ("rounding_list", "rounding/create.json"),
    "SequenceNumber": ("sequencenumber_list", "sequencenumber/create.json"),
    "Unit": ("inventory_unit_list", "inventory/unit/create.json"),
    "CertificateTemplate": (
        "salary_certificate_template_list",
        "salary/certificate/template/create.json",
    ),
    "InsuranceType": ("salary_insurance_type_list", "salary/insurance/type/create.json"),
}
"""The model of each list recorded with its rows: the list's wrapper and the create operation."""


@pytest.mark.parametrize(("name", "case"), RECORDED_MODELS.items(), ids=RECORDED_MODELS)
def test_a_recorded_model_holds_every_field_of_its_rows(
    fixtures_dir: Path, name: str, case: tuple[str, str]
) -> None:
    """Under upstream's names, a twin such as ``skipExisting`` included, and every parameter
    of the create table is among the rows' fields."""
    wrapper, create = case
    rows = recorded_body(fixtures_dir, wrapper, "default")["data"]
    model = getattr(models, name)
    spelled = {field.validation_alias or name for name, field in model.model_fields.items()}
    assert all(set(row) == spelled for row in rows)
    assert {name for name, _ in documented_parameters()[create] if "." not in name} <= spelled


NESTED_MODELS = {
    "CertificateTemplateElement": ("CertificateTemplate", "elements"),
    "InsuranceCode": ("InsuranceType", "codes"),
}
"""The model of each object inside a recorded row: the row's model and the field that holds it."""


@pytest.mark.parametrize(("name", "case"), NESTED_MODELS.items(), ids=NESTED_MODELS)
def test_a_nested_model_holds_every_field_of_its_objects(
    fixtures_dir: Path, name: str, case: tuple[str, str]
) -> None:
    """As the rows' own model does: upstream's names, and every parameter of the nested table."""
    outer, field = case
    wrapper, create = RECORDED_MODELS[outer]
    rows = recorded_body(fixtures_dir, wrapper, "default")["data"]
    model = getattr(models, name)
    spelled = {field.validation_alias or name for name, field in model.model_fields.items()}
    objects = [item for row in rows for item in row[field]]
    assert objects
    assert all(set(item) == spelled for item in objects)
    documented = {name for name, _ in documented_parameters()[create]}
    nested = {name.removeprefix(f"{field}.") for name in documented if name.startswith(f"{field}.")}
    assert nested
    assert nested <= spelled


@pytest.mark.anyio
async def test_the_category_of_a_cost_center_names_the_list_its_id_comes_from() -> None:
    """The write tools' id arguments are held in ``tests/test_tasks_write.py``."""
    (tool,) = [t for t in await server.list_tools() if t.name == "cashctrl_list_cost_centers"]
    category = tool.input_schema["properties"]["category_id"]
    assert "``list_cost_center_categories``" in category["description"]


# A task that takes fiscal_period_id and is called without it says so in meta.notes
# (https://github.com/xippios/sdk-cashctrl/issues/82): upstream then answers for the API
# user's current period, which meta.request does not show, and no second request names it.

NO_PERIOD = (
    "No fiscal_period_id was sent, so upstream answered for the API user's current fiscal "
    "period, which get_fiscal_period (over MCP, the tool cashctrl_get_fiscal_period) names "
    "when called without an id."
)
NO_PERIOD_ASSUMED = (
    "Upstream documents no default fiscal period for this list, so the answer is assumed to "
    "be for the API user's current one, which get_fiscal_period (over MCP, the tool "
    "cashctrl_get_fiscal_period) names when called without an id."
)
"""Each note is one sentence for its one fact and names the MCP tool of the task it points
to, since it reaches the tools' answers (conventions §4 and §8); the cost centers' and the bank
accounts' leaves out that no period was sent, which ``meta.request`` shows."""
PERIOD_TASKS: dict[str, tuple[str, str, dict[str, typing.Any], str]] = {
    "list_accounts": ("account_list", "only_active_finanz", {}, NO_PERIOD),
    "list_journal_entries": ("journal_list", "fp2025_start_0_limit_5", {"limit": 5}, NO_PERIOD),
    "list_orders": ("order_list", "fp2026_sales", {"limit": 5}, NO_PERIOD),
    "list_order_categories": ("order_category_list", "default", {}, NO_PERIOD),
    "list_cost_centers": ("account_costcenter_list", "default", {}, NO_PERIOD_ASSUMED),
    "list_bank_accounts": ("account_bank_list", "default", {}, NO_PERIOD_ASSUMED),
}
"""Each read task that takes ``fiscal_period_id``: its recording, its paging and its note.

The cost centers' and the bank accounts' default period is assumed, since upstream documents
none, where
``docs/upstream/OBSERVED.md`` and ``docs/upstream/order.md`` hold the others'.
"""


def test_the_tasks_that_take_a_fiscal_period_are_those_held() -> None:
    """A new task with ``fiscal_period_id`` joins ``PERIOD_TASKS``, or the file tasks' test."""
    taking = {
        name
        for name in ORG_TASK_NAMES
        if "fiscal_period_id" in inspect.signature(getattr(tasks, name)).parameters
    }
    files = {"download_journal_entries", "download_accounts", "download_orders"}
    assert taking == {*PERIOD_TASKS, *files, "download_annual_report"}


@pytest.mark.parametrize(("name", "case"), PERIOD_TASKS.items(), ids=PERIOD_TASKS)
def test_a_task_without_fiscal_period_id_says_so_in_its_notes(
    replay_fixture: ReplayFixture, name: str, case: tuple[str, str, dict[str, typing.Any], str]
) -> None:
    """Without ``fiscal_period_id`` the note, with it none, and the note costs no request.

    The operation's recorded answer answers both calls, the test asserting only what was
    sent and the notes (conventions §10, kind 3). Given a period, each task reads the
    recorded fiscal periods first, to refuse one that no period has.
    """
    endpoint, recording, paging, note = case
    periods = replay_fixture("fiscalperiod_list", "default")
    route = replay_fixture(endpoint, recording)
    task = getattr(tasks, name)
    bare = task(DEMO, **paging)
    assert "fiscalPeriodId" not in sent_query(route)
    assert bare.meta.notes == [note]
    assert periods.call_count == 0, "no period given, none read"
    given = task(DEMO, fiscal_period_id=FP2025, **paging)
    assert sent_query(route)["fiscalPeriodId"] == str(FP2025)
    assert given.meta.notes == []
    assert route.call_count == 2, "the note costs no request"
    assert periods.call_count == 1, "read for the period given, not for the note"


@pytest.mark.anyio
async def test_the_note_reaches_the_tool(replay_fixture: ReplayFixture) -> None:
    """The recorded account list answers the call (conventions §10, kind 3)."""
    replay_fixture("account_list", "only_active_finanz")
    bare = await mcp_call(server, "cashctrl_list_accounts", {"org": DEMO})
    assert bare["meta"]["notes"] == [NO_PERIOD]


def report_nodes(nodes: list[models.ReportTreeNode]) -> Iterator[models.ReportTreeNode]:
    """Every node of a report tree, depth first."""
    for node in nodes:
        yield node
        yield from report_nodes(node.data)


def test_get_report_tree_replays_the_default_reports(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    route = replay_fixture("report_tree", "default")
    result = tasks.get_report_tree(DEMO)
    assert sent_query(route) == {}, "the operation documents no parameters"
    assert result.meta.endpoint == "report/tree.json"
    assert result.meta.request == {"org": DEMO}
    assert (result.meta.tenant, result.meta.total) == (DEMO, 8), "upstream's top-level count"
    assert [node.id for node in result.data] == [
        "collection-1",
        "collection-3",
        "collection-5",
        "collection-6",
        "collection-7",
        "collection-8",
        "element-3",
        "element-14",
    ]
    annual = result.data[0]
    assert (annual.text, annual.leaf, annual.element_id, annual.type) == (
        "Jahresbericht",
        False,
        None,
        None,
    )
    balance, profit_loss = annual.data
    assert (balance.id, balance.element_id, balance.collection_id) == ("element-1", 1, 1)
    assert (balance.type, balance.type_name, balance.text, balance.leaf) == (
        "BALANCE",
        "Balance",
        "Bilanz",
        True,
    )
    assert (profit_loss.element_id, profit_loss.type) == (2, "PLS")
    nodes = list(report_nodes(result.data))
    elements = [node for node in nodes if node.leaf]
    assert (len(nodes), len(elements)) == (44, 38)
    assert all(node.element_id is not None and node.type for node in elements)
    assert len({node.element_id for node in elements}) == 38, "an element id names one report"
    statements = result.data[-2]
    assert (statements.type, statements.collection_id, statements.data) == ("STATEMENTS", None, [])


@pytest.mark.usefixtures("periods")
def test_get_report_data_replays_the_balance_sheet_of_2025(
    replay_fixture: Callable[[str, str], respx.Route], fixtures_dir: Path
) -> None:
    replay_fixture("report_tree", "default")
    route = replay_fixture("report_element_data", "balance_fp2025")
    result = tasks.get_report_data(DEMO, 1, fiscal_period=FP2025)
    sent = sent_query(route)
    assert sent == {"elementId": "1", "fiscalPeriod": str(FP2025)}
    assert sent == recorded_query(recorded(fixtures_dir, "report_element_data", "balance_fp2025"))
    assert result.meta.endpoint == "report/element/data.json"
    assert result.meta.request == {"org": DEMO, "elementId": 1, "fiscalPeriod": FP2025}
    assert (result.meta.tenant, result.meta.total, result.data.total) == (DEMO, 2, 2)
    rows = result.data.data
    assert all(isinstance(row, dict) for row in rows)
    assets, liabilities = typing.cast(list[dict[str, typing.Any]], rows)
    assert (assets["text"], liabilities["text"]) == ("Assets", "Liabilities & Equity")
    assert assets["endAmount"] == liabilities["endAmount"] == 101709.56, "the sheet balances"
    assert "end_amount" not in assets, "kept as upstream sends it: camelCase, JSON numbers"

    def rows_below(row: dict[str, typing.Any]) -> Iterator[dict[str, typing.Any]]:
        yield row
        for child in row["data"]:
            yield from rows_below(child)

    every = [row for top in (assets, liabilities) for row in rows_below(top)]
    assert len(every) == 25
    # Account 1020, id 3, ends 2025 at 101'230.00 (docs/demo-org.md).
    (bank,) = [row for row in every if row["accountId"] == 3]
    assert (bank["text"], bank["endAmount"], bank["leaf"]) == ("1020 Bank account", 101230, True)
    properties = typing.cast(dict[str, typing.Any], result.data.properties)
    assert [column["title"] for column in properties["columns"]] == [
        "Label",
        "01/01/2025",
        "31/12/2025 (II)",
        "±%",
    ]


@pytest.mark.usefixtures("periods")
def test_get_report_data_drops_identifier_keys_at_any_depth(
    replay_fixture: Callable[[str, str], respx.Route],
    respx_mock: respx.MockRouter,
    fixtures_dir: Path,
) -> None:
    """The recorded balance sheet changed in memory (conventions §10, kind 4): no report has them.

    A report the type rule lets through may still carry ``ssn`` or ``iban`` in its rows
    (sdk-core ADR-0017; one the tree does not list, or a type the rule does not name), so the
    drop stays the second guard: the keys are injected in three letter cases, in a
    top-level row, in a row two levels down and in ``properties``. The task drops them
    and changes nothing else; the wrapper keeps them (sdk-core ADR-0028, decision 1).
    """
    original = recorded_body(fixtures_dir, "report_element_data", "balance_fp2025")
    changed = json.loads(json.dumps(original))
    top = changed["data"][0]
    nested = top["data"][0]["data"][0]
    top["ssn"] = SSN
    nested["IBAN"] = IBAN
    nested["qrIban"] = IBAN
    changed["properties"]["columns"][0]["Ssn"] = SSN
    replay_fixture("report_tree", "default")
    respx_mock.get(f"{BASE}/report/element/data.json").respond(200, json=changed)
    result = tasks.get_report_data(DEMO, 1, fiscal_period=FP2025)
    assert result.data.data == original["data"], "the keys are gone, nothing else changed"
    assert result.data.properties == original["properties"]
    assert result.data.total == original["total"]
    assert SSN not in result.model_dump_json()
    assert IBAN not in result.model_dump_json()
    faithful = sync(api.report_element_data)(DEMO, 1, fiscal_period=FP2025).payload
    assert typing.cast(dict[str, typing.Any], faithful.data[0])["ssn"] == SSN


@pytest.mark.usefixtures("periods")
def test_get_report_data_drops_every_key_ending_in_iban(
    replay_fixture: Callable[[str, str], respx.Route],
    respx_mock: respx.MockRouter,
    fixtures_dir: Path,
) -> None:
    """On the recorded balance sheet changed in memory: compound IBAN names are dropped.

    ``orgIban`` two levels down, ``recipient_iban`` in a top-level row and ``ORG-QR-IBAN``
    in ``properties`` are dropped, as the recorder rewrites every name ending in
    ``iban``; ``ibanCount``, which only starts with it, and ``ssnLabel`` stay. The recorded
    answer is changed so (conventions §10, kind 4).
    """
    original = recorded_body(fixtures_dir, "report_element_data", "balance_fp2025")
    changed = json.loads(json.dumps(original))
    top = changed["data"][0]
    nested = top["data"][0]["data"][0]
    nested["orgIban"] = IBAN
    top["recipient_iban"] = IBAN
    changed["properties"]["columns"][0]["ORG-QR-IBAN"] = IBAN
    nested["ibanCount"] = 2
    top["ssnLabel"] = "kept"
    replay_fixture("report_tree", "default")
    respx_mock.get(f"{BASE}/report/element/data.json").respond(200, json=changed)
    result = tasks.get_report_data(DEMO, 1, fiscal_period=FP2025)
    expected = json.loads(json.dumps(original))
    expected["data"][0]["data"][0]["data"][0]["ibanCount"] = 2
    expected["data"][0]["ssnLabel"] = "kept"
    assert result.data.data == expected["data"], "the IBAN keys are gone, nothing else"
    assert result.data.properties == original["properties"]
    assert IBAN not in result.model_dump_json()


def test_get_report_data_sends_the_dates_as_upstream_reads_them(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    """What is sent; the answer is the recorded one, which matches any query on the path.

    The recorded balance sheet answers a request with dates, a language and a sort within the
    one operation, in a test that asserts only what was sent (conventions §10, kind 3).
    """
    replay_fixture("report_tree", "default")
    route = replay_fixture("report_element_data", "balance_fp2025")
    result = tasks.get_report_data(
        DEMO,
        1,
        start_date=date(2025, 1, 1),
        end_date=date(2025, 6, 30),
        language="en",
        sort="text",
    )
    sent = sent_query(route)
    assert sent == {
        "elementId": "1",
        "startDate": "2025-01-01",
        "endDate": "2025-06-30",
        "language": "en",
        "sort": "text",
    }
    assert result.meta.request == {"org": DEMO, **sent, "elementId": 1}


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (
            {"fiscal_period": 2, "start_date": date(2025, 1, 1)},
            "give fiscal_period or start_date and end_date, not both",
        ),
        (
            {"fiscal_period": 2, "end_date": date(2025, 12, 31)},
            "upstream derives the dates from the fiscal period and would ignore the ones given",
        ),
        ({"element_id": "1"}, "element_id must be a whole number, not '1'"),
        ({"element_id": True}, "element_id must be a whole number, not True"),
        ({"fiscal_period": "2"}, "fiscal_period must be a whole number, not '2'"),
        ({"start_date": "2025-01-01"}, "start_date must be a date (YYYY-MM-DD), not str"),
        (
            {"end_date": datetime(2025, 12, 31)},
            "end_date must be a date (YYYY-MM-DD), not datetime",
        ),
        ({"language": 1}, "language must be a string, not int"),
        ({"sort": ["text"]}, "sort must be a string, not list"),
        (
            {"start_date": date(2025, 7, 1)},
            "give start_date and end_date together, the same date twice for one day: upstream "
            "answers one date alone for that day only. Nothing was sent.",
        ),
        (
            {"end_date": date(2025, 6, 30)},
            "give start_date and end_date together, the same date twice for one day",
        ),
    ],
)
def test_get_report_data_refuses_before_anything_is_sent(
    respx_mock: respx.MockRouter, arguments: dict[str, typing.Any], message: str
) -> None:
    arguments = {"element_id": 1, **arguments}
    with pytest.raises(InvalidRequestError, match=re.escape(message)):
        tasks.get_report_data(DEMO, **arguments)
    assert not respx_mock.calls


# The envelopes of the reports the guard passes (https://github.com/xippios/sdk-cashctrl/issues/79):
# four, one recording each, every report of the tree that the guard passes in one of them
# (docs/upstream/OBSERVED.md).

ENVELOPES = {
    "balance_fp2025": (1, {"total", "data", "properties"}),
    "balance_list_11_fp2025": (11, {"total", "data", "summary", "properties"}),
    "balance_prog_chart_16_fp2025": (16, {"total", "data", "properties"}),
    "cash_flow_chart_21_fp2025": (21, {"total", "data"}),
}
"""Each envelope's recording: its element and the keys upstream sends."""


@pytest.mark.parametrize("case", ENVELOPES, ids=ENVELOPES)
@pytest.mark.usefixtures("periods")
def test_get_report_data_returns_every_key_of_each_envelope_as_sent(
    replay_fixture: ReplayFixture, fixtures_dir: Path, case: str
) -> None:
    element, keys = ENVELOPES[case]
    replay_fixture("report_tree", "default")
    route = replay_fixture("report_element_data", case)
    result = tasks.get_report_data(DEMO, element, fiscal_period=FP2025)
    assert sent_query(route) == recorded_query(recorded(fixtures_dir, "report_element_data", case))
    body = recorded_body(fixtures_dir, "report_element_data", case)
    assert set(body) == keys
    returned = result.data.model_dump()
    assert {key: returned[key] for key in keys} == {key: body[key] for key in keys}
    assert (result.meta.total, result.data.total) == (body["total"], len(body["data"]))


@pytest.mark.usefixtures("periods")
def test_get_report_data_keeps_a_balance_list_s_summary_row(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    """The balance list's totals come in ``summary``, a row beside ``data``, never in it."""
    replay_fixture("report_tree", "default")
    replay_fixture("report_element_data", "balance_list_11_fp2025")
    result = tasks.get_report_data(DEMO, 11, fiscal_period=FP2025)
    summary = typing.cast(dict[str, typing.Any], result.data.summary)
    assert (summary["text"], summary["cls"]) == ("Total", "summary")
    rows = typing.cast(list[dict[str, typing.Any]], result.data.data)
    assert [row["text"] for row in rows] == ["1100 Accounts receivable", "2000 Accounts payable"]


@pytest.mark.usefixtures("periods")
def test_get_report_data_drops_identifier_keys_from_the_summary(
    replay_fixture: ReplayFixture, respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    """The recorded balance list changed in memory (conventions §10, kind 4): ``ssn`` and an
    ``iban`` in its summary, a form upstream was not seen to send."""
    original = recorded_body(fixtures_dir, "report_element_data", "balance_list_11_fp2025")
    changed = json.loads(json.dumps(original))
    changed["summary"] |= {"ssn": SSN, "Iban": IBAN}
    replay_fixture("report_tree", "default")
    respx_mock.get(f"{BASE}/report/element/data.json").respond(200, json=changed)
    result = tasks.get_report_data(DEMO, 11, fiscal_period=FP2025)
    assert result.data.summary == original["summary"], "the keys are gone, nothing else changed"
    assert SSN not in result.model_dump_json()
    assert IBAN not in result.model_dump_json()


def test_get_report_data_without_a_period_answers_the_current_fiscal_period(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    """The demo organisation's current period is 2025: the columns are the year's first and
    last day, as for ``fiscal_period=2``."""
    replay_fixture("report_tree", "default")
    route = replay_fixture("report_element_data", "balance_no_period")
    result = tasks.get_report_data(DEMO, 1)
    assert sent_query(route) == {"elementId": "1"}
    assert sent_query(route) == recorded_query(
        recorded(fixtures_dir, "report_element_data", "balance_no_period")
    )
    assert report_titles(result.data.properties) == ["01/01/2025", "31/12/2025 (II)"]


def test_get_report_data_sends_a_reversed_range_as_given(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    """Upstream answers it for the dates as sent: the opening balance on ``start_date``, the
    closing balance on ``end_date``, before it."""
    replay_fixture("report_tree", "default")
    route = replay_fixture("report_element_data", "balance_reversed_range")
    result = tasks.get_report_data(DEMO, 1, start_date=date(2025, 9, 30), end_date=date(2025, 4, 1))
    assert sent_query(route) == recorded_query(
        recorded(fixtures_dir, "report_element_data", "balance_reversed_range")
    )
    assert report_titles(result.data.properties) == ["30/09/2025", "01/04/2025 (II)"]


@pytest.mark.parametrize(
    ("case", "day"),
    [("balance_start_date_only", "01/07/2025"), ("balance_end_date_only", "30/06/2025")],
)
def test_one_date_alone_is_answered_for_that_one_day(
    fixtures_dir: Path, case: str, day: str
) -> None:
    """The recordings behind the refusal of one date alone: both columns on the one day."""
    body = recorded_body(fixtures_dir, "report_element_data", case)
    assert report_titles(body["properties"]) == [day, f"{day} (II)"]


def test_get_report_data_sends_the_same_date_twice_for_one_day(
    replay_fixture: ReplayFixture,
) -> None:
    """What is sent: the recorded answer for ``end_date`` alone matches any query on the path
    (conventions §10, kind 3)."""
    replay_fixture("report_tree", "default")
    route = replay_fixture("report_element_data", "balance_end_date_only")
    day = date(2025, 6, 30)
    tasks.get_report_data(DEMO, 1, start_date=day, end_date=day)
    assert sent_query(route) == {
        "elementId": "1",
        "startDate": "2025-06-30",
        "endDate": "2025-06-30",
    }


def report_titles(properties: object) -> list[str]:
    """The titles of a report's two period columns, its opening and its closing balance."""
    columns = typing.cast(dict[str, list[dict[str, str]]], properties)["columns"]
    return [column["title"] for column in columns[1:3]]


# Payroll and people reports, refused by type (https://github.com/xippios/sdk-cashctrl/pull/19):
# the type comes from the report tree, read before each report, as the report files read it
# (https://github.com/xippios/sdk-cashctrl/issues/83).

DATA_URL = f"{BASE}/report/element/data.json"
TREE_URL = f"{BASE}/report/tree.json"
REFUSED_TYPES = (
    "SALARY_LIST",
    "SALARY_TYPE_RECAP",
    "SALARY_TYPES",
    "SALARY_BOOK_ENTRIES",
    "SETTLEMENT",
    "WITHHOLDING_TAX_SETTLEMENT",
    "REVENUE_BY_PERSON",
    "EXPENSE_BY_PERSON",
    "REVENUE_BY_PERSON_CHART",
    "EXPENSE_BY_PERSON_CHART",
)
"""The ten payroll and people report types in the recorded tree, as the docstring lists them."""
RULE = (
    "payroll and people reports, every type that starts with SALARY_ or contains PERSON, "
    "and SETTLEMENT, WITHHOLDING_TAX_SETTLEMENT, PEOPLE and ORG_CHART "
    "(personal data, sdk-core ADR-0017). Only the report tree was read."
)
RULE_GIVEN_A_PERIOD = RULE.replace(
    "Only the report tree was read.", "Only the fiscal periods and the report tree were read."
)
"""The rule's refusal of a call given a ``fiscal_period``, which reads the periods first."""
REFUSED_DOCUMENTED_TYPES = {
    "SALARY_BOOK_ENTRIES",
    "SALARY_LIST",
    "SALARY_TYPES",
    "SALARY_TYPE_RECAP",
    "SALARY_CONFIGURATION",
    "SETTLEMENT",
    "WITHHOLDING_TAX_SETTLEMENT",
    "PEOPLE",
    "ORG_CHART",
    "RESULT_BY_ARTICLE_PER_PERSON",
    "EXPENSE_BY_PERSON",
    "REVENUE_BY_PERSON",
    "REVENUE_BY_RESPONSIBLE_PERSON",
    "EXPENSE_BY_PERSON_CHART",
    "REVENUE_BY_PERSON_CHART",
}
"""The 15 of the 41 documented report types the rule refuses.

https://github.com/xippios/sdk-cashctrl/pull/19 extended the rule to the documented types
the demo tree lacks.
"""


def tree_nodes(nodes: list[dict[str, typing.Any]]) -> Iterator[dict[str, typing.Any]]:
    """Every node of a recorded tree body, depth first."""
    for node in nodes:
        yield node
        yield from tree_nodes(node.get("data") or [])


def recorded_elements() -> dict[int, str]:
    """The recorded tree's element ids and their report types."""
    body = json.loads(load_fixture(FIXTURES / "report_tree" / "default.json").response.body)
    return {n["elementId"]: n["type"] for n in tree_nodes(body["data"]) if n.get("elementId")}


ELEMENTS = recorded_elements()
REFUSED_ELEMENTS = {e: kind for e, kind in ELEMENTS.items() if kind in REFUSED_TYPES}
PASSED_ELEMENTS = {e: kind for e, kind in ELEMENTS.items() if kind not in REFUSED_TYPES}


def changed_tree(fixtures_dir: Path, **types: str) -> dict[str, typing.Any]:
    """The recorded tree with the types of some elements changed (``e24="BALANCE"``)."""
    body = recorded_body(fixtures_dir, "report_tree", "default")
    for node in tree_nodes(body["data"]):
        changed = types.get(f"e{node.get('elementId')}")
        if changed is not None:
            node["type"] = changed
    return body


def test_the_recorded_tree_holds_the_ten_refused_types() -> None:
    assert set(REFUSED_ELEMENTS.values()) == set(REFUSED_TYPES)
    assert len(REFUSED_ELEMENTS) == 18, "SALARY_TYPE_RECAP and SALARY_TYPES twice, SETTLEMENT x7"
    assert len(PASSED_ELEMENTS) == 20
    assert all(tasks._is_refused_report_type(kind) for kind in REFUSED_TYPES)
    assert not any(tasks._is_refused_report_type(kind) for kind in PASSED_ELEMENTS.values())


def test_the_rule_over_every_documented_report_type() -> None:
    """``report/element/create.json`` lists 41 types; the rule refuses 15 of them."""
    snapshot = (Path(__file__).resolve().parents[1] / "docs" / "upstream" / "report.md").read_text(
        encoding="utf-8"
    )
    listed = re.search(r"The type of the report\. Possible values: ([A-Z_, ]+)\.", snapshot)
    assert listed is not None
    documented = [name.strip() for name in listed.group(1).split(",")]
    assert len(documented) == 41
    refused = {name for name in documented if tasks._is_refused_report_type(name)}
    assert refused == REFUSED_DOCUMENTED_TYPES
    assert "WITHHOLDING_TAX_RATES" not in refused, "rates, no persons"


# The value sets written by hand in models.py, held against the snapshot in docs/upstream/
# (https://github.com/xippios/sdk-cashctrl/issues/139): a value added to a Literal, or one
# taken from upstream's table, fails here.

UPSTREAM_DOCS = Path(__file__).resolve().parents[1] / "docs" / "upstream"
PARAMETER_NAME = re.compile(
    r"<tr><th><code>(?P<html>[^<]+)</code></th>|^\| `(?P<markdown>[^`]+)` \|"
)
POSSIBLE_VALUES = re.compile(r"Possible values: (?P<values>[^<|]*?)\.?\s*(?:</td>|\|)")
DOCUMENTED_PATH = re.compile(r"^(?:GET|POST) /api/v1/(\S+)$")


def documented_parameters() -> dict[str, list[tuple[str, str]]]:
    """Every operation's parameters, by its path: each one's name and its table's line.

    An operation is a ``### `` section of a page, its parameter tables before its
    ``#### Endpoint``, ``GET /api/v1/<path>``. A parameter of a nested table, the items of
    a JSON array such as an address, is named under its parent: ``addresses.type``.
    """
    operations: dict[str, list[tuple[str, str]]] = {}
    for page in sorted(UPSTREAM_DOCS.glob("*.md")):
        rows: list[tuple[str, str]] = []
        depth, parent, last = 0, "", ""
        for line in page.read_text(encoding="utf-8").splitlines():
            if line.startswith("### "):
                rows, depth = [], 0
            depth += line.count("<table>")
            if line.count("<table>") and depth == 2:
                parent = last
            if (row := PARAMETER_NAME.search(line)) is not None:
                name = row["html"] or row["markdown"]
                if depth <= 1:
                    last = name
                rows.append((f"{parent}.{name}" if depth >= 2 else name, line))
            depth -= line.count("</table>")
            if (path := DOCUMENTED_PATH.match(line)) is not None:
                operations[path[1]] = rows
    return operations


def documented_value_sets() -> dict[str, list[tuple[str, tuple[str, ...]]]]:
    """Every operation's parameters with "Possible values", by its path: name and values."""
    return {
        path: [
            (name, tuple(value.strip() for value in listed["values"].split(",")))
            for name, line in rows
            if (listed := POSSIBLE_VALUES.search(line)) is not None
        ]
        for path, rows in documented_parameters().items()
    }


def test_upstream_documents_no_list_of_users_and_none_of_order_groups() -> None:
    """The docstrings of ``user_id``, ``notify_user_id`` and ``group_id`` say so: a refreshed
    snapshot that documents such a list fails here."""
    paths = documented_parameters()
    assert [path for path in paths if "user" in path] == []
    assert {path for path in paths if re.match(r"order/.*(?:dossier|group)", path)} == {
        "order/dossier.json",
        "order/dossier_add.json",
        "order/dossier_remove.json",
    }


PERSON_WRITES = ("person/create.json", "person/update.json")
ORDER_WRITES = ("order/create.json", "order/update.json")
RECURRING = ("journal/create.json", "journal/update.json", *ORDER_WRITES)
VALUE_SETS: dict[str, tuple[object, str, tuple[str, ...]]] = {
    "Comparison": (
        models.Comparison,
        "filter.comparison",
        ("account/list.json", "journal/list.json", "inventory/article/list.json"),
    ),
    "Direction": (
        models.Direction,
        "dir",
        ("account/list.json", "history/list.json", "inventory/article/list.json"),
    ),
    "OrderType": (models.OrderType, "type", ("order/list.json", "order/category/list.json")),
    "CustomFieldType": (models.CustomFieldType, "type", ("customfield/list.json",)),
    "NotifyType": (models.NotifyType, "notifyType", RECURRING),
    "Recurrence": (models.Recurrence, "recurrence", RECURRING),
    "Language": (models.Language, "language", (*PERSON_WRITES, *ORDER_WRITES)),
    "Color": (models.Color, "color", PERSON_WRITES),
    "AddressType": (models.AddressType, "addresses.type", PERSON_WRITES),
    "Canton": (models.Canton, "addresses.canton", PERSON_WRITES),
    "ContactType": (models.ContactType, "contacts.type", PERSON_WRITES),
    "BankAccountType": (models.BankAccountType, "bankAccounts.type", PERSON_WRITES),
    "OrderItemType": (models.OrderItemType, "items.type", ORDER_WRITES),
    "PaymentType": (models.PaymentType, "type", ("order/payment/create.json",)),
}
"""Each ``Literal`` of a documented parameter: the parameter and the operations that take it."""


@pytest.mark.parametrize(("literal", "parameter", "paths"), VALUE_SETS.values(), ids=VALUE_SETS)
def test_a_value_set_written_by_hand_is_upstreams(
    literal: object, parameter: str, paths: tuple[str, ...]
) -> None:
    """Each operation lists the parameter's "Possible values" as the set holds them."""
    operations = documented_value_sets()
    for path in paths:
        listed = [values for name, values in operations[path] if name == parameter]
        assert listed, f"{path} documents no {parameter} with its possible values"
        assert listed == [typing.get_args(literal)] * len(listed), (path, parameter, listed)


FILE_FORMATS = {
    "ExportFormat": models.ExportFormat,
    "PersonExportFormat": models.PersonExportFormat,
    "ReportFormat": models.ReportFormat,
    "ReportCollectionFormat": models.ReportCollectionFormat,
    "OrderDocumentFormat": models.OrderDocumentFormat,
}
"""The formats of the file tasks, each the extensions of the paths of one operation."""


def test_the_file_formats_are_the_extensions_upstream_documents() -> None:
    """Each file format is the extensions of the paths, not a table, and none is left out.

    A list file is a format that each of the four lists documents, and the person list's
    vCard besides; a report's file one that the element's download documents, a
    collection's one that the collection's does, and the order documents' one that
    ``order/document/read`` does beside its ``.json``
    (https://github.com/xippios/sdk-cashctrl/issues/75).
    """
    operations = documented_value_sets()

    def extensions(stem: str) -> set[str]:
        return {path.rsplit(".", 1)[1] for path in operations if path.rsplit(".", 1)[0] == stem}

    def formats(name: str) -> set[str]:
        return set(typing.get_args(FILE_FORMATS[name]))

    lists = [extensions(f"{module}/list") - {"json"} for module in EXPORT_MODULES]
    assert set.intersection(*lists) == formats("ExportFormat"), "each of the four lists has each"
    assert extensions("person/list") - {"json"} == formats("PersonExportFormat")
    assert set.union(*lists) == formats("PersonExportFormat"), "the vCard is the person list's"
    assert extensions("report/element/download") == formats("ReportFormat")
    assert extensions("report/collection/download") == formats("ReportCollectionFormat")
    assert extensions("order/document/read") - {"json"} == formats("OrderDocumentFormat")


def test_lang_is_the_languages_upstream_lists() -> None:
    """``Lang`` is no table's "Possible values": ``docs/upstream/language.md`` lists them."""
    page = (UPSTREAM_DOCS / "language.md").read_text(encoding="utf-8")
    listed = re.search(r"Available languages: ([a-z, ]+)\.", page)
    assert listed is not None
    assert typing.get_args(models.Lang) == tuple(listed.group(1).split(", "))


EXPORT_MODULES = ("journal", "account", "person", "order")
"""The lists whose file ``download_<list>`` writes, the four modules upstream exports."""


def test_every_value_set_written_by_hand_is_held() -> None:
    """The twenty ``Literal`` sets of ``models.py``: fourteen tables, five file formats and
    ``Lang``."""
    held = {*VALUE_SETS, *FILE_FORMATS, "Lang"}
    written = {
        name
        for name in models.__all__
        if typing.get_origin(getattr(models, name)) is typing.Literal
    }
    assert written == held
    assert len(held) == 20


@pytest.mark.parametrize(
    ("element_id", "report_type"), REFUSED_ELEMENTS.items(), ids=map(str, REFUSED_ELEMENTS)
)
def test_a_payroll_or_people_report_is_refused_before_any_data_request(
    replay_fixture: Callable[[str, str], respx.Route],
    periods: respx.Route,
    element_id: int,
    report_type: str,
) -> None:
    """On the recorded tree: the message names the element, its type and the rule, no row.

    The period given is read first from the recorded fiscal periods.
    """
    tree = replay_fixture("report_tree", "default")
    data = replay_fixture("report_element_data", "balance_fp2025")
    with pytest.raises(InvalidRequestError) as refused:
        tasks.get_report_data(DEMO, element_id, fiscal_period=FP2025)
    assert refused.value.message == (
        f"report element {element_id} is of type {report_type}: get_report_data refuses "
        f"{RULE_GIVEN_A_PERIOD}"
    )
    assert (periods.call_count, tree.call_count, data.call_count) == (1, 1, 0)


def test_each_refusal_reads_the_tree_and_says_so(
    replay_fixture: Callable[[str, str], respx.Route],
    periods: respx.Route,
) -> None:
    """Each call reads the tree before the report, so each refusal follows that read.

    A refusal after a request says what was sent (conventions §5): the tree, every time, and
    the fiscal periods before it where a period is given.
    """
    tree = replay_fixture("report_tree", "default")
    data = replay_fixture("report_element_data", "balance_fp2025")
    element_id, report_type = next(iter(REFUSED_ELEMENTS.items()))
    subject = f"report element {element_id} is of type {report_type}: get_report_data refuses"
    for call in (1, 2):
        with pytest.raises(InvalidRequestError) as refused:
            tasks.get_report_data(DEMO, element_id)
        assert refused.value.message == f"{subject} {RULE}"
        assert refused.value.message.endswith(". Only the report tree was read.")
        assert (periods.call_count, tree.call_count, data.call_count) == (0, call, 0)
    with pytest.raises(InvalidRequestError) as refused:
        tasks.get_report_data(DEMO, element_id, fiscal_period=FP2025)
    assert refused.value.message == f"{subject} {RULE_GIVEN_A_PERIOD}"
    assert refused.value.message.endswith(
        ". Only the fiscal periods and the report tree were read."
    )
    assert (periods.call_count, tree.call_count, data.call_count) == (1, 3, 0)


@pytest.mark.usefixtures("periods")
def test_a_report_retyped_to_a_payroll_type_since_the_last_call_is_refused(
    replay_fixture: Callable[[str, str], respx.Route],
    respx_mock: respx.MockRouter,
    fixtures_dir: Path,
) -> None:
    """Element 1 is read, then retyped ``SALARY_LIST`` upstream: the next call refuses it.

    The first tree is the recorded one, the second the recorded one changed in memory
    (conventions §10, kind 4), as an element's ``update.json``, which takes ``type``, could
    change it (``docs/upstream/report.md``). A tree kept from the first call would let the
    payroll report through (https://github.com/xippios/sdk-cashctrl/issues/83).
    """
    answers = [
        recorded_body(fixtures_dir, "report_tree", "default"),
        changed_tree(fixtures_dir, e1="SALARY_LIST"),
    ]
    tree = respx_mock.get(TREE_URL).mock(
        side_effect=lambda request: httpx.Response(200, json=answers.pop(0))
    )
    data = replay_fixture("report_element_data", "balance_fp2025")
    tasks.get_report_data(DEMO, 1, fiscal_period=FP2025)
    assert (tree.call_count, data.call_count) == (1, 1)
    with pytest.raises(InvalidRequestError, match="report element 1 is of type SALARY_LIST: "):
        tasks.get_report_data(DEMO, 1, fiscal_period=FP2025)
    assert (tree.call_count, data.call_count) == (2, 1), "the tree read again, no data request"


@pytest.mark.parametrize(
    ("element_id", "report_type"),
    [
        (1, "SALARY_CONFIGURATION"),
        (5, "RESULT_BY_PERSON_CHART"),
        (2, "salary_list"),
        (1, "PEOPLE"),
        (2, "ORG_CHART"),
        (9, "REVENUE_BY_RESPONSIBLE_PERSON"),
        (12, "RESULT_BY_ARTICLE_PER_PERSON"),
    ],
)
@pytest.mark.usefixtures("periods")
def test_the_refusal_reads_the_type_from_the_tree_by_pattern(
    replay_fixture: ReplayFixture,
    respx_mock: respx.MockRouter,
    fixtures_dir: Path,
    element_id: int,
    report_type: str,
) -> None:
    """The recorded tree changed in memory (conventions §10, kind 4): a documented type the
    demo tree lacks, a made-up one the pattern still names, a type in lower case."""
    body = changed_tree(fixtures_dir, **{f"e{element_id}": report_type})
    respx_mock.get(TREE_URL).respond(200, json=body)
    data = replay_fixture("report_element_data", "balance_fp2025")
    with pytest.raises(InvalidRequestError, match=re.escape(f"is of type {report_type}:")):
        tasks.get_report_data(DEMO, element_id, fiscal_period=FP2025)
    assert not data.called


@pytest.mark.parametrize("report_type", ["BALANCE", "WITHHOLDING_TAX_RATES"])
@pytest.mark.usefixtures("periods")
def test_a_payroll_element_retyped_in_the_tree_is_read(
    replay_fixture: Callable[[str, str], respx.Route],
    respx_mock: respx.MockRouter,
    fixtures_dir: Path,
    report_type: str,
) -> None:
    """The rule follows the tree, not the id: element 24 retyped is read.

    The tree is the recorded one, changed in memory (conventions §10, kind 4).

    ``WITHHOLDING_TAX_RATES``, a documented type the demo tree lacks, lists rates and no
    persons, so it passes (https://github.com/xippios/sdk-cashctrl/pull/19).

    The recorded balance sheet answers the request for element 24 within the one operation, in a
    test that asserts only what was sent (conventions §10, kind 3).
    """
    respx_mock.get(TREE_URL).respond(200, json=changed_tree(fixtures_dir, e24=report_type))
    data = replay_fixture("report_element_data", "balance_fp2025")
    result = tasks.get_report_data(DEMO, 24, fiscal_period=FP2025)
    assert data.call_count == 1
    assert result.meta.request["elementId"] == 24


@pytest.mark.usefixtures("periods")
def test_every_other_report_is_read_each_after_its_own_tree(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    """The recorded tree's 20 other elements: one tree read and one data request each.

    The recorded balance sheet answers the request for each other element within the one
    operation, in a test that asserts only what was sent (conventions §10, kind 3).
    """
    tree = replay_fixture("report_tree", "default")
    data = replay_fixture("report_element_data", "balance_fp2025")
    for element_id in PASSED_ELEMENTS:
        tasks.get_report_data(DEMO, element_id, fiscal_period=FP2025)
    assert (tree.call_count, data.call_count) == (len(PASSED_ELEMENTS), len(PASSED_ELEMENTS))
    assert {request.url.params["elementId"] for request, _ in data.calls} == {
        str(element_id) for element_id in PASSED_ELEMENTS
    }


def test_each_organisation_reads_its_own_tree_before_each_report(
    replay_fixture: ReplayFixture,
    respx_mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Demo's three calls read demo's tree three times; xa's call reads xa's tree alone.

    NOT RECORDED: xa's tree, composed in the shape ``report_tree/default`` recorded, lists no
    element (conventions §10, kind 2); its report is the recorded balance sheet served at
    xa's host, a request of the same operation that upstream answers alike (kind 3).

    Demo's requests for other elements are answered by the recorded balance sheet in the same
    way, the test asserting only what was sent (conventions §10, kind 3). xa's fiscal periods
    are the recorded ones served at xa's host, the period given read first there (kind 3).
    """
    periods = replay_fixture("fiscalperiod_list", "default")
    tree = replay_fixture("report_tree", "default")
    data = replay_fixture("report_element_data", "balance_fp2025")
    tasks.get_report_data(DEMO, 1, fiscal_period=FP2025)
    tasks.get_report_data(DEMO, 2, fiscal_period=FP2025)
    with pytest.raises(InvalidRequestError, match="is of type SALARY_LIST"):
        tasks.get_report_data(DEMO, 24, fiscal_period=FP2025)
    assert (periods.call_count, tree.call_count, data.call_count) == (3, 3, 2)

    monkeypatch.setenv(TENANTS.list_var, "xa")
    monkeypatch.setenv(TENANTS.var("xa", "SUBDOMAIN"), "xa-books")
    other_host = "https://xa-books.cashctrl.com/api/v1"
    other_periods = replay_fixture(
        "fiscalperiod_list", "default", url=f"{other_host}/fiscalperiod/list.json"
    )
    other = respx_mock.get(f"{other_host}/report/tree.json").respond(
        200, json={"total": 0, "data": []}
    )
    replay_fixture(
        "report_element_data", "balance_fp2025", url=f"{other_host}/report/element/data.json"
    )
    tasks.get_report_data("xa", 24, fiscal_period=FP2025)
    assert other.call_count == 1, "xa's own tree, which lists no element 24: upstream answers"
    assert other_periods.call_count == 1, "xa's own fiscal periods"
    assert (periods.call_count, tree.call_count) == (3, 3), "demo's are not read for xa"


@pytest.mark.usefixtures("periods")
def test_a_report_read_after_get_report_tree_reads_the_tree_again(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    """``get_report_tree`` keeps nothing: the report's own call reads the tree as it is now."""
    tree = replay_fixture("report_tree", "default")
    data = replay_fixture("report_element_data", "balance_fp2025")
    tasks.get_report_tree(DEMO)
    with pytest.raises(InvalidRequestError, match="is of type SETTLEMENT"):
        tasks.get_report_data(DEMO, 28, fiscal_period=FP2025)
    assert (tree.call_count, data.call_count) == (2, 0)


@pytest.mark.usefixtures("periods")
def test_an_element_the_tree_lacks_is_asked_of_upstream(
    replay_fixture: Callable[[str, str], respx.Route],
    respx_mock: respx.MockRouter,
    fixtures_dir: Path,
) -> None:
    """Element 98 the recorded tree lacks is asked of upstream; 99, added since, is judged.

    The tree with element 99 is the recorded one changed so (conventions §10, kind 4).
    An element the tree does not list is asked of upstream (fidelity, sdk-core ADR-0028,
    decision 1), the identifier drop the guard; one the tree lists is judged by its type.

    The recorded balance sheet answers the request for element 98 within the one
    operation, in a test that asserts only what was sent and the refusal (conventions §10,
    kind 3).
    """
    recorded_tree = recorded_body(fixtures_dir, "report_tree", "default")
    grown = json.loads(json.dumps(recorded_tree))
    payroll = grown["data"][5]["data"]
    payroll.append({**payroll[0], "id": "element-99", "elementId": 99, "type": "SALARY_LIST"})
    answers = [recorded_tree, grown]
    tree = respx_mock.get(TREE_URL).mock(
        side_effect=lambda request: httpx.Response(200, json=answers.pop(0))
    )
    data = replay_fixture("report_element_data", "balance_fp2025")

    tasks.get_report_data(DEMO, 98, fiscal_period=FP2025)
    assert (tree.call_count, data.call_count) == (1, 1), "the tree lacks 98: upstream answers"
    with pytest.raises(InvalidRequestError, match="report element 99 is of type SALARY_LIST"):
        tasks.get_report_data(DEMO, 99, fiscal_period=FP2025)
    assert (tree.call_count, data.call_count) == (2, 1), "99 found in the tree and refused"


@pytest.mark.anyio
@pytest.mark.usefixtures("periods")
async def test_a_refused_report_is_an_error_text_for_the_tool(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    replay_fixture("report_tree", "default")
    data = replay_fixture("report_element_data", "balance_fp2025")
    arguments = {"org": DEMO, "element_id": 35, "fiscal_period": FP2025}
    text = await mcp_call_text(server, "cashctrl_get_report_data", arguments)
    assert text == (
        "error: InvalidRequestError: report element 35 is of type WITHHOLDING_TAX_SETTLEMENT: "
        f"get_report_data refuses {RULE_GIVEN_A_PERIOD}"
    )
    assert not data.called


@pytest.mark.anyio
@pytest.mark.usefixtures("periods")
async def test_get_report_data_as_a_tool(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    replay_fixture("report_tree", "default")
    replay_fixture("report_element_data", "balance_fp2025")
    arguments = {"org": DEMO, "element_id": 1, "fiscal_period": FP2025}
    payload = await mcp_call(server, "cashctrl_get_report_data", arguments)
    assert payload["meta"]["total"] == payload["data"]["total"] == 2
    assert [row["text"] for row in payload["data"]["data"]] == ["Assets", "Liabilities & Equity"]
    both = {**arguments, "start_date": "2025-01-01"}
    text = await mcp_call_text(server, "cashctrl_get_report_data", both)
    assert text.startswith("error: InvalidRequestError: ")
    assert "give fiscal_period or start_date and end_date, not both" in text


@pytest.mark.anyio
@pytest.mark.usefixtures("periods")
async def test_a_report_over_its_cap_is_cut_by_its_rows_with_a_note_naming_the_period(
    replay_fixture: Callable[[str, str], respx.Route],
) -> None:
    """``MCP_CAPS``'s note for ``get_report_data``, on the recorded sheet with a smaller bound.

    The recorded balance sheet, about 17 KB, fits the 128 KB the tool has, so the bound is
    lowered here and the note kept. The cut is core's (``cap_result``): the report holds
    one list, its rows, so they are cut as a list's are, its first top-level row of two
    kept, and ``total`` and ``properties`` stay whole.
    """
    replay_fixture("report_tree", "default")
    replay_fixture("report_element_data", "balance_fp2025")
    cap = dataclasses.replace(tasks.MCP_CAPS["get_report_data"], max_bytes=10_000)
    capped = build_server(ToolSet(SOURCE, [tasks.get_report_data], caps={"get_report_data": cap}))
    arguments = {"org": DEMO, "element_id": 1, "fiscal_period": FP2025}
    payload = json.loads(await mcp_call_text(capped, "cashctrl_get_report_data", arguments))
    whole = await mcp_call(server, "cashctrl_get_report_data", arguments)
    assert "note" not in whole, "the tool's own cap, 128 KB, holds the recorded sheet"
    assert set(payload) == {"data", "meta", "note"}
    assert payload["data"]["data"] == whole["data"]["data"][:1]
    assert len(whole["data"]["data"]) == 2
    assert (payload["data"]["total"], payload["data"]["properties"]) == (
        whole["data"]["total"],
        whole["data"]["properties"],
    )
    assert payload["note"] == (
        "showing 1 of 2 rows (cap: 200 rows or 10000 bytes); narrow the period "
        "(fiscal_period, or start_date and end_date) or read a smaller report of "
        "get_report_tree to see the rest"
    )


def test_every_cap_names_a_task_and_only_parameters_it_takes() -> None:
    """A cap's note never promises a filter the tool lacks (sdk-core ADR-0038)."""
    every_parameter = {
        name
        for task_name in tasks.__all__
        for name in inspect.signature(getattr(tasks, task_name)).parameters
    }
    assert set(tasks.MCP_CAPS) <= set(tasks.__all__)
    for name, cap in tasks.MCP_CAPS.items():
        named = set(re.findall(r"[a-z]+(?:_[a-z]+)*", cap.note or "")) & every_parameter
        assert named <= set(inspect.signature(getattr(tasks, name)).parameters), name
    assert {"query", "filter", "category_id", "only_active", "limit"} <= set(
        re.findall(r"[a-z]+(?:_[a-z]+)*", tasks.MCP_CAPS["list_articles"].note or "")
    )
    assert {"query", "filter", "only_active", "only_notes"} <= set(
        re.findall(r"[a-z]+(?:_[a-z]+)*", tasks.MCP_CAPS["list_bank_accounts"].note or "")
    )
    assert {"query", "filter", "category_id", "only_active"} <= set(
        re.findall(r"[a-z]+(?:_[a-z]+)*", tasks.MCP_CAPS["list_cost_centers"].note or "")
    )
    assert {"order_id", "person_id", "statement_id", "query", "filter", "limit"} <= set(
        re.findall(r"[a-z]+(?:_[a-z]+)*", tasks.MCP_CAPS["list_history"].note or "")
    )
    assert tasks.MCP_CAPS["list_accounts"].note == ACCOUNTS_NOTE


@pytest.mark.anyio
async def test_the_discovery_lists_and_reports_are_read_tools_and_routes() -> None:
    """Agents need their ids to form write calls: on the read server, never the write one.

    The book entries of an order and the history are reads too, served the same way.
    """
    from fastapi.routing import APIRoute

    from xippios.cashctrl.http import router
    from xippios.cashctrl.mcp_write import server as write_server

    new = [
        "list_custom_fields",
        "list_person_categories",
        "list_person_titles",
        "list_account_categories",
        "list_cost_centers",
        "list_locations",
        "get_report_tree",
        "get_report_data",
        "list_order_book_entries",
        "list_history",
        "list_bank_accounts",
        "list_cost_center_categories",
        "list_roundings",
        "list_sequence_numbers",
        "list_articles",
        "list_certificate_templates",
        "list_insurance_types",
        "list_units",
    ]
    read_tools = {tool.name for tool in await server.list_tools()}
    write_tools = {tool.name for tool in await write_server.list_tools()}
    routes = {route.path for route in router.routes if isinstance(route, APIRoute)}
    for name in new:
        assert f"cashctrl_{name}" in read_tools
        assert f"cashctrl_{name}" not in write_tools
        assert f"/{SOURCE}/{name}" in routes


PAGED_LISTS = (
    "list_articles",
    "list_history",
    "list_journal_entries",
    "list_orders",
    "list_persons",
)
"""The tasks that page by ``start`` and ``limit``."""


def test_the_paged_lists_are_the_tasks_that_take_start() -> None:
    taking = {
        n for n in TOOL_TASK_NAMES if "start" in inspect.signature(getattr(tasks, n)).parameters
    }
    assert taking == set(PAGED_LISTS)


@pytest.mark.parametrize("name", PAGED_LISTS)
def test_a_paged_list_states_the_most_requests_of_one_call(name: str) -> None:
    """Conventions §8: the text before ``Args:`` counts a walk's pages, the read of the fiscal
    periods where the task takes a period, and both again with the client's retries."""
    task = getattr(tasks, name)
    most = tasks.WALK_PAGES + ("fiscal_period_id" in inspect.signature(task).parameters)
    attempts = client_for(DEMO).config.retry.max_attempts
    stated = set(re.findall(r"\d+", (inspect.getdoc(task) or "").split("Args:")[0]))
    assert {str(most), str(most * attempts)} <= stated


@pytest.mark.parametrize("name", PAGED_LISTS)
@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"dir": "up"}, "dir must be ASC or DESC, not 'up'"),
        (
            {"filter": [{"comparison": "equals", "field": "nr", "value": "1"}]},
            "filter[0].comparison must be one of eq, like, gt, lt, not 'equals'",
        ),
        ({"filter": [UNVALIDATED]}, "filter[0].comparison must be one of eq, like, gt, lt"),
        ({"query": 1}, "query must be a string, not int"),
        ({"start": -1}, "start must be a whole number of at least 0, not -1"),
        ({"start": "5"}, "start must be a whole number of at least 0, not '5'"),
        ({"limit": 0}, "limit must be a whole number of at least 1, not 0"),
        ({"limit": True}, "limit must be a whole number of at least 1, not True"),
    ],
)
def test_the_paged_lists_refuse_what_upstream_would_ignore(
    respx_mock: respx.MockRouter,
    name: str,
    arguments: dict[str, typing.Any],
    message: str,
) -> None:
    with pytest.raises(InvalidRequestError, match=re.escape(message)):
        getattr(tasks, name)(DEMO, **arguments)
    assert not respx_mock.calls


@pytest.mark.parametrize("value", ["sales", "BOTH", ""])
def test_list_orders_refuses_an_unknown_type(respx_mock: respx.MockRouter, value: str) -> None:
    arguments: dict[str, typing.Any] = {"type": value}
    with pytest.raises(InvalidRequestError, match=re.escape(f"not {value!r}")):
        tasks.list_orders(DEMO, **arguments)
    assert not respx_mock.calls


@pytest.mark.anyio
async def test_the_paged_tool_schemas_show_paging_and_value_sets() -> None:
    tools = {tool.name: tool for tool in await server.list_tools()}
    for name in PAGED_LISTS:
        properties = tools[f"cashctrl_{name}"].input_schema["properties"]
        assert (properties["start"]["type"], properties["start"]["default"]) == ("integer", 0)
        assert {"type": "integer"} in properties["limit"]["anyOf"]
        assert {"enum": ["ASC", "DESC"], "type": "string"} in properties["dir"]["anyOf"]
    order_type = tools["cashctrl_list_orders"].input_schema["properties"]["type"]
    assert {"enum": ["SALES", "PURCHASE"], "type": "string"} in order_type["anyOf"]


PAGED_ROUTES: dict[str, tuple[str, dict[str, typing.Any], int]] = {
    "list_journal_entries": (
        "journal_list/fp2026_start_0_limit_5",
        {"fiscal_period_id": FP2026, "limit": 5},
        38,
    ),
    "list_persons": ("person_list/only_vendors", {"only_vendors": True}, 4),
    "list_orders": ("order_list/fp2026_sales", {"type": "SALES", "fiscal_period_id": FP2026}, 4),
    "list_history": ("history_list/order", {"order_id": BOOKED_ORDER}, 2),
    "list_articles": ("inventory_article_list/default", {}, 0),
}


@pytest.mark.parametrize(("task", "case"), PAGED_ROUTES.items(), ids=PAGED_ROUTES.keys())
def test_the_paged_lists_are_post_routes_with_upstreams_total(
    replay_fixture: Callable[[str, str], respx.Route],
    task: str,
    case: tuple[str, dict[str, typing.Any], int],
) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from xippios.cashctrl.http import router

    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    fixture, arguments, total = case
    if "fiscal_period_id" in arguments:
        replay_fixture("fiscalperiod_list", "default")
    replay_fixture(*fixture.split("/"))
    response = client.post(f"/cashctrl/{task}", json={"org": DEMO, **arguments})
    assert response.status_code == 200, response.text
    assert response.json()["meta"]["total"] == total


RECORDED_LISTS: dict[str, tuple[Callable[..., typing.Any], dict[str, typing.Any]]] = {
    "fiscalperiod_list/default": (api.fiscalperiod_list, {}),
    "currency_list/default": (api.currency_list, {}),
    "tax_list/default": (api.tax_list, {}),
    "account_list/only_active_finanz": (
        api.account_list,
        {"only_active": True, "query": "Finanz"},
    ),
    "account_list/filter_number_eq": (api.account_list, {"filter": [NUMBER_1020]}),
    "person_list/default": (api.person_list, {"start": 0, "limit": 100}),
    "person_list/only_vendors": (api.person_list, {"only_vendors": True}),
    "order_list/fp2026_sales": (api.order_list, {"type": "SALES", "fiscal_period_id": 1}),
    "order_list/fp2026_purchase": (api.order_list, {"type": "PURCHASE", "fiscal_period_id": 1}),
    "order_category_list/default": (api.order_category_list, {}),
    "person_category_list/default": (api.person_category_list, {}),
    "person_title_list/default": (api.person_title_list, {}),
    "account_category_list/default": (api.account_category_list, {}),
    "location_list/default": (api.location_list, {}),
    "customfield_list/person": (api.customfield_list, {"type": "PERSON"}),
    "account_costcenter_list/default": (api.account_costcenter_list, {}),
    "report_tree/default": (api.report_tree, {}),
    "order_bookentry_list/booked": (api.order_bookentry_list, {"id": BOOKED_ORDER}),
    "history_list/order": (api.history_list, {"order_id": BOOKED_ORDER, "start": 0, "limit": 100}),
    "rounding_list/default": (api.rounding_list, {}),
    "sequencenumber_list/default": (api.sequencenumber_list, {}),
    "inventory_unit_list/default": (api.inventory_unit_list, {}),
    "salary_certificate_template_list/default": (api.salary_certificate_template_list, {}),
    "salary_insurance_type_list/default": (api.salary_insurance_type_list, {}),
}


@pytest.mark.anyio
@pytest.mark.parametrize(("case", "call"), RECORDED_LISTS.items(), ids=RECORDED_LISTS.keys())
async def test_a_recorded_list_is_whole(
    replay_fixture: Callable[[str, str], respx.Route],
    case: str,
    call: tuple[Callable[..., typing.Any], dict[str, typing.Any]],
) -> None:
    """Upstream's ``total`` equals the records in the one answer: nothing is left behind.

    The journal pages are not whole by design (``journal_list/fp2025_*``, ``fp2026_*``).

    Each list was recorded with start=0 and limit=100 and answers the wrapper's request without
    them: the operation answers alike, since person.md and order.md document both as the
    defaults (conventions §10, kind 3).
    """
    replay_fixture(*case.split("/"))
    wrapper, arguments = call
    response = (await wrapper(DEMO, **arguments)).payload
    assert response.total == len(response.data) > 0


SNAKE_CASE = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*")


def keys(node: object) -> Iterator[str]:
    """Every key of a decoded JSON document, at any depth."""
    if isinstance(node, dict):
        for name, value in node.items():
            yield str(name)
            yield from keys(value)
    elif isinstance(node, list):
        for item in node:
            yield from keys(item)


TOOL_CASES: dict[str, tuple[str, dict[str, typing.Any]]] = {
    "cashctrl_list_fiscal_periods": ("fiscalperiod_list/default", {}),
    "cashctrl_list_currencies": ("currency_list/default", {}),
    "cashctrl_list_tax_codes": ("tax_list/default", {}),
    "cashctrl_list_accounts": ("account_list/filter_number_eq", {"filter": [NUMBER_1020]}),
    "cashctrl_get_account": ("account_read/by_id", {}),
    "cashctrl_get_fiscal_period": ("fiscalperiod_read/by_id", {}),
    "cashctrl_list_journal_entries": (
        "journal_list/fp2026_start_0_limit_5",
        {"fiscal_period_id": 1, "limit": 5},
    ),
    "cashctrl_get_journal_entry": ("journal_read/collective", {}),
    "cashctrl_list_persons": ("person_list/default", {}),
    "cashctrl_get_person": ("person_read/by_id", {}),
    "cashctrl_list_orders": ("order_list/fp2026_sales", {"type": "SALES", "fiscal_period_id": 1}),
    "cashctrl_get_order": ("order_read/by_id", {}),
    "cashctrl_get_order_document": ("order_document_read/by_id", {}),
    "cashctrl_list_order_categories": ("order_category_list/default", {}),
    "cashctrl_list_custom_fields": ("customfield_list/person", {"type": "PERSON"}),
    "cashctrl_list_person_categories": ("person_category_list/default", {}),
    "cashctrl_list_person_titles": ("person_title_list/default", {}),
    "cashctrl_list_account_categories": ("account_category_list/default", {}),
    "cashctrl_list_cost_centers": ("account_costcenter_list/default", {}),
    "cashctrl_list_locations": ("location_list/default", {}),
    "cashctrl_get_report_tree": ("report_tree/default", {}),
    "cashctrl_get_report_data": (
        "report_element_data/balance_fp2025",
        {"element_id": 1, "fiscal_period": FP2025},
    ),
    "cashctrl_list_order_book_entries": ("order_bookentry_list/booked", {"id": 5}),
    "cashctrl_list_history": ("history_list/order", {"order_id": 5}),
    "cashctrl_list_bank_accounts": ("account_bank_list/default", {}),
    "cashctrl_list_cost_center_categories": ("account_costcenter_category_list/default", {}),
    "cashctrl_list_roundings": ("rounding_list/default", {}),
    "cashctrl_list_sequence_numbers": ("sequencenumber_list/default", {}),
    "cashctrl_list_articles": ("inventory_article_list/default", {}),
    "cashctrl_list_certificate_templates": ("salary_certificate_template_list/default", {}),
    "cashctrl_list_insurance_types": ("salary_insurance_type_list/default", {}),
    "cashctrl_list_units": ("inventory_unit_list/default", {}),
}
UNOBSERVED = frozenset(
    {
        "cashctrl_list_articles",
        "cashctrl_list_bank_accounts",
        "cashctrl_list_cost_center_categories",
    }
)
"""Tools whose recorded answer is an empty list, left out of the snake_case checks on results:
the demo organisation holds no such record, so each model is typed from its create table
(ADR-0001). Every model's field names are checked on its schema as well
(``test_every_model_serialises_under_snake_case_names``)."""
AS_SENT: dict[str, frozenset[str]] = {
    "cashctrl_get_report_data": frozenset({"data", "summary", "properties"})
}
"""Fields of a tool's ``data`` that hold upstream's JSON as sent (``JsonValue``, as
https://github.com/xippios/sdk-cashctrl/pull/15 decided): their own names are snake_case,
the keys inside them upstream's."""
SNAKE_CASES = {tool: case for tool, case in TOOL_CASES.items() if tool not in UNOBSERVED}
READ_FIRST: dict[str, tuple[str, ...]] = {
    "report_element_data": ("fiscalperiod_list/default", "report_tree/default"),
    "journal_list": ("fiscalperiod_list/default",),
    "order_list": ("fiscalperiod_list/default",),
}
"""Fixtures a task reads before the one its case names: ``get_report_data`` reads the report
tree first, for the report's type (https://github.com/xippios/sdk-cashctrl/pull/19), and
``list_journal_entries``, ``list_orders`` and ``get_report_data`` the fiscal periods, for the
period their cases give (https://github.com/xippios/sdk-cashctrl/issues/185,
https://github.com/xippios/sdk-cashctrl/issues/204)."""


def replay_case(replay_fixture: Callable[[str, str], respx.Route], fixture: str) -> respx.Route:
    """Mount ``fixture`` (``<endpoint>/<case>``) and what its task reads first."""
    endpoint, case = fixture.split("/")
    for first in READ_FIRST.get(endpoint, ()):
        replay_fixture(*first.split("/"))
    return replay_fixture(endpoint, case)


def test_the_unobserved_tools_are_those_recorded_empty(fixtures_dir: Path) -> None:
    """A tool leaves ``UNOBSERVED`` once its recording holds a record (ADR-0001, decision 4)."""
    empty = {
        tool
        for tool, (fixture, _) in TOOL_CASES.items()
        if recorded_body(fixtures_dir, *fixture.split("/"))["data"] == []
    }
    assert empty == UNOBSERVED


def test_every_task_has_a_tool_case() -> None:
    """Every task a tool serves; the file tasks are tested in ``tests/test_downloads.py``."""
    assert set(TOOL_CASES) == {tool_name(SOURCE, getattr(tasks, n)) for n in TOOL_TASK_NAMES}


def tool_arguments(
    tool: str, case: tuple[str, dict[str, typing.Any]], fixtures_dir: Path
) -> dict[str, typing.Any]:
    """The arguments ``case`` was recorded with, as JSON: a read by id takes the recorded id."""
    arguments = case[1]
    query = recorded_query(recorded(fixtures_dir, *case[0].split("/")))
    if tool.startswith("cashctrl_get_") and "id" in query:
        arguments = {"id": int(query["id"])}
    return {
        key: [item.model_dump() for item in value] if key == "filter" else value
        for key, value in arguments.items()
    }


def snake_case_violations(data: object, as_sent: frozenset[str] = frozenset()) -> list[str]:
    """The keys of ``data``, at any depth, that are not snake_case; none must be.

    ``as_sent`` names fields of ``data`` that hold upstream's JSON as sent (``AS_SENT``):
    their names are checked, the keys inside them are not.
    """
    if isinstance(data, dict) and as_sent:
        data = {name: None if name in as_sent else value for name, value in data.items()}
    found = sorted(set(keys(data)))
    assert found, "a result without keys proves nothing"
    return [key for key in found if not SNAKE_CASE.fullmatch(key)]


@pytest.mark.anyio
@pytest.mark.parametrize(("tool", "case"), SNAKE_CASES.items(), ids=SNAKE_CASES.keys())
async def test_tool_results_carry_snake_case_keys(
    replay_fixture: Callable[[str, str], respx.Route],
    fixtures_dir: Path,
    tool: str,
    case: tuple[str, dict[str, typing.Any]],
) -> None:
    """Models read upstream's camelCase with ``validation_alias``; nothing dumps it back.

    ``meta.request`` is not checked: it records the parameters as sent, under upstream's
    names (``onlyActive``).
    """
    replay_case(replay_fixture, case[0])
    arguments = tool_arguments(tool, case, fixtures_dir)
    payload = await mcp_call(server, tool, {"org": DEMO, **arguments})
    assert snake_case_violations(payload["data"], AS_SENT.get(tool, frozenset())) == []


@pytest.mark.parametrize(("tool", "case"), SNAKE_CASES.items(), ids=SNAKE_CASES.keys())
def test_route_results_carry_snake_case_keys(
    replay_fixture: Callable[[str, str], respx.Route],
    fixtures_dir: Path,
    tool: str,
    case: tuple[str, dict[str, typing.Any]],
) -> None:
    """The HTTP twin: every key of every route's ``data`` is snake_case, GET and POST alike."""
    from fastapi import FastAPI
    from fastapi.routing import APIRoute
    from fastapi.testclient import TestClient

    from xippios.cashctrl.http import router

    app = FastAPI()
    app.include_router(router)
    path = f"/cashctrl/{tool.removeprefix('cashctrl_')}"
    (route,) = [r for r in router.routes if isinstance(r, APIRoute) and r.path == path]
    replay_case(replay_fixture, case[0])
    arguments = {"org": DEMO, **tool_arguments(tool, case, fixtures_dir)}
    client = TestClient(app)
    if route.methods == {"POST"}:
        response = client.post(path, json=arguments)
    else:
        response = client.get(path, params=arguments)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert snake_case_violations(data, AS_SENT.get(tool, frozenset())) == []


@pytest.mark.parametrize(("tool", "case"), TOOL_CASES.items(), ids=TOOL_CASES.keys())
def test_every_task_names_its_organisation_as_the_tenant(
    replay_fixture: Callable[[str, str], respx.Route],
    fixtures_dir: Path,
    tool: str,
    case: tuple[str, dict[str, typing.Any]],
) -> None:
    """``meta.tenant`` is ``org``, by name, and ``org`` stays in ``meta.request``.

    A result names its tenant by name (sdk-core ADR-0036, decision 5).
    """
    replay_case(replay_fixture, case[0])
    task = getattr(tasks, tool.removeprefix("cashctrl_"))
    result = task(DEMO, **tool_arguments(tool, case, fixtures_dir))
    assert result.meta.tenant == DEMO
    assert result.meta.request["org"] == DEMO


@pytest.mark.anyio
@pytest.mark.parametrize(("tool", "case"), TOOL_CASES.items(), ids=TOOL_CASES.keys())
async def test_every_tool_names_its_organisation_as_the_tenant(
    replay_fixture: Callable[[str, str], respx.Route],
    fixtures_dir: Path,
    tool: str,
    case: tuple[str, dict[str, typing.Any]],
) -> None:
    replay_case(replay_fixture, case[0])
    arguments = tool_arguments(tool, case, fixtures_dir)
    payload = await mcp_call(server, tool, {"org": DEMO, **arguments})
    assert payload["meta"]["tenant"] == DEMO


# The API user tag (https://github.com/xippios/sdk-cashctrl/pull/19). CashCtrl names the
# API user that wrote a record ``API:`` and the first four characters of its key in
# ``createdBy`` and ``lastUpdatedBy``; the recorder writes ``API:REDACTED``, and every
# model masks a live tag to the same, so a live answer has a fixture's shape. The fields
# that name who sent, downloaded or imported a record name the same users
# (https://github.com/xippios/sdk-cashctrl/issues/201).

LIVE_TAG = "API:Zq7k"
"""A tag shaped as upstream writes it, four made-up characters: tests only."""
AUDIT_KEYS = frozenset({"createdBy", "lastUpdatedBy", "sentBy", "downloadedBy", "importedBy"})
"""Where upstream writes who made, last changed, sent, downloaded or imported a record, at any
depth."""
AUDIT_FIELDS = frozenset(
    {"created_by", "last_updated_by", "sent_by", "downloaded_by", "imported_by"}
)
"""The same fields as every model and every result names them."""


def tagged(node: typing.Any, tag: str) -> tuple[typing.Any, int]:
    """``node`` with every ``createdBy`` and ``lastUpdatedBy`` value made ``tag``, and how many."""
    if isinstance(node, dict):
        count = 0
        changed: dict[str, typing.Any] = {}
        for name, value in node.items():
            if name in AUDIT_KEYS:
                changed[name], count = tag, count + 1
            else:
                changed[name], found = tagged(value, tag)
                count += found
        return changed, count
    if isinstance(node, list):
        items = [tagged(item, tag) for item in node]
        return [item for item, _ in items], sum(found for _, found in items)
    return node, 0


def audit_values(node: object) -> Iterator[object]:
    """Every value of a ``created_by`` or ``last_updated_by`` key in a dumped result."""
    if isinstance(node, dict):
        for name, value in node.items():
            if name in AUDIT_FIELDS:
                yield value
            else:
                yield from audit_values(value)
    elif isinstance(node, list):
        for item in node:
            yield from audit_values(item)


def _audited(fixture: str) -> bool:
    body = json.loads(load_fixture(FIXTURES / f"{fixture}.json").response.body)
    return tagged(body, LIVE_TAG)[1] > 0


AUDITED_CASES = {tool: case for tool, case in TOOL_CASES.items() if _audited(case[0])}
"""Every tool whose recorded answer names who wrote its records: each model family once."""


def test_the_audited_cases_cover_every_model_family() -> None:
    reports = {"cashctrl_get_report_tree", "cashctrl_get_report_data"}
    authorless = {"cashctrl_get_order_document"}  # an order's document names no author
    assert set(TOOL_CASES) - set(AUDITED_CASES) == reports | authorless | UNOBSERVED, (
        "every recorded answer but the reports, the order document and the empty ones names "
        "who wrote its records"
    )


@pytest.mark.anyio
@pytest.mark.parametrize(("tool", "case"), AUDITED_CASES.items(), ids=AUDITED_CASES.keys())
async def test_every_model_family_masks_a_live_api_user_tag(
    respx_mock: respx.MockRouter,
    replay_fixture: ReplayFixture,
    fixtures_dir: Path,
    tool: str,
    case: tuple[str, dict[str, typing.Any]],
) -> None:
    """On the recorded answer changed in memory: every author put back as a live tag.

    The answer is the recorded one changed so (conventions §10, kind 4).

    The task's result and the tool's carry ``API:REDACTED`` wherever the answer carried
    the tag, nested records (a journal entry's ``associates``, an order category's
    statuses) included, and the tag nowhere. What the task reads first is served as
    recorded (``READ_FIRST``).
    """
    for first in READ_FIRST.get(case[0].split("/")[0], ()):
        replay_fixture(*first.split("/"))
    fixture = recorded(fixtures_dir, *case[0].split("/"))
    body, count = tagged(json.loads(fixture.response.body), LIVE_TAG)
    assert count > 0
    respx_mock.get(str(httpx.URL(fixture.request.url).copy_with(query=None))).respond(
        200, json=body
    )
    arguments = tool_arguments(tool, case, fixtures_dir)
    task = getattr(tasks, f"{tool.removeprefix('cashctrl_')}_async")
    result = await task(DEMO, **arguments)
    users = list(audit_values(result.model_dump(mode="json")["data"]))
    assert users
    assert set(users) == {models.API_USER_MASK}
    payload = await mcp_call(server, tool, {"org": DEMO, **arguments})
    assert set(audit_values(payload["data"])) == {models.API_USER_MASK}
    assert LIVE_TAG.lower() not in json.dumps(payload).lower()


@pytest.mark.parametrize(
    ("sent", "kept"),
    [
        (LIVE_TAG, "API:REDACTED"),
        ("api:zq7k", "API:REDACTED"),
        ("API:Zq-7", "API:REDACTED"),
        ("API:REDACTED", "API:REDACTED"),
        ("SYSTEM", "SYSTEM"),
        ("user@example.com", "user@example.com"),
        ("Anna Muster", "Anna Muster"),
        ("XAPI:Zq7k", "XAPI:Zq7k"),
        ("", ""),
        (None, None),
    ],
)
def test_the_mask_rewrites_an_api_user_tag_and_nothing_else(sent: str | None, kept: str) -> None:
    """A text starting with ``API:``, in any letter case, is masked whole; the rest passes.

    The two records are inputs of the test, not answers from CashCtrl: the author is the
    one field the mask reads.
    """
    by_alias = models.HistoryEntry.model_validate({"id": 1, "createdBy": sent})
    by_name = models.Currency.model_validate(
        {
            "id": 1,
            "code": "CHF",
            "default": True,
            "isDefault": True,
            "auto": False,
            "isAuto": False,
            "last_updated_by": sent,
        }
    )
    assert (by_alias.created_by, by_name.last_updated_by) == (kept, kept)


def test_every_model_with_an_author_field_masks_it() -> None:
    """Each field that names a user, ``created_by`` and ``last_updated_by``, an order's
    ``sent_by`` and ``downloaded_by`` and a journal entry's ``imported_by``, is ``AuditUser``
    wherever a model has it."""
    found: list[tuple[str, str]] = []
    for name in dir(models):
        model = getattr(models, name)
        if not (isinstance(model, type) and issubclass(model, UpstreamModel)):
            continue
        for field in sorted(AUDIT_FIELDS & set(model.model_fields)):
            metadata = model.model_fields[field].metadata
            masks = [
                item
                for item in metadata
                if isinstance(item, BeforeValidator) and item.func is models._mask_api_user
            ]
            assert masks, f"{name}.{field} is not AuditUser"
            found.append((name, field))
    assert {"FiscalPeriod", "Person", "PersonDetailProjection", "CustomField", "CostCenter"} <= {
        name for name, _ in found
    }
    assert ("HistoryEntry", "created_by") in found
    assert {
        ("Order", "sent_by"),
        ("Order", "downloaded_by"),
        ("OrderDetailProjection", "sent_by"),
        ("OrderDetailProjection", "downloaded_by"),
        ("JournalEntry", "imported_by"),
        ("JournalEntryDetailProjection", "imported_by"),
    } <= set(found)


def test_no_fixture_carries_an_api_user_tag_but_the_mask(fixtures_dir: Path) -> None:
    """Fixtures hold ``API:REDACTED`` only, so a replayed answer and a live one look alike."""
    tags = {
        tag
        for path in sorted(fixtures_dir.rglob("*.json"))
        for tag in re.findall(r"API:[A-Za-z0-9]+", path.read_text(encoding="utf-8"), re.IGNORECASE)
    }
    assert tags == {models.API_USER_MASK}


# Unknown names and ids, each answer recorded (docs/upstream/OBSERVED.md): a filter on a field,
# a sort on a column the list does not have, and an id no record has, on the four reads of
# https://github.com/xippios/sdk-cashctrl/issues/84 and the seven id filters of
# https://github.com/xippios/sdk-cashctrl/issues/148. An ignored name or id answers what the
# list answers without it: the first page of 2025, ids 12 to 8 of 12.

FIRST_PAGE_2025 = [12, 11, 10, 9, 8]


@pytest.mark.parametrize(
    ("case", "arguments"),
    [
        (
            "unknown_filter_field",
            {"filter": [{"comparison": "eq", "field": "noSuchField", "value": "xippios"}]},
        ),
        ("unknown_sort", {"sort": "noSuchColumn"}),
    ],
)
@pytest.mark.usefixtures("periods")
def test_an_unknown_filter_field_or_sort_column_is_ignored(
    replay_fixture: ReplayFixture, fixtures_dir: Path, case: str, arguments: dict[str, typing.Any]
) -> None:
    route = replay_fixture("journal_list", case)
    result = tasks.list_journal_entries(
        DEMO, fiscal_period_id=FP2025, start=0, limit=5, **arguments
    )
    assert sent_query(route) == recorded_query(recorded(fixtures_dir, "journal_list", case))
    assert [entry.id for entry in result.data] == FIRST_PAGE_2025
    assert result.meta.total == 12, "the whole year, as without the filter or the sort"


@pytest.mark.anyio
async def test_upstream_answers_an_unknown_fiscal_period_id_with_the_current_period(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    """The demo organisation's current period is 2025: its entries come back, unannounced,
    which is why ``list_journal_entries`` refuses such an id before the list is sent."""
    route = replay_fixture("journal_list", "unknown_fiscal_period_id")
    answer = await api.journal_list(DEMO, fiscal_period_id=999999999, start=0, limit=5)
    assert sent_query(route) == recorded_query(
        recorded(fixtures_dir, "journal_list", "unknown_fiscal_period_id")
    )
    assert [entry.id for entry in answer.payload.data] == FIRST_PAGE_2025
    assert answer.payload.total == 12


UNKNOWN_PERIOD = (
    "fiscal_period_id 999999999 names no fiscal period: list_fiscal_periods (over MCP, the "
    "tool cashctrl_list_fiscal_periods) lists 1, 2. Only the fiscal periods were read."
)
"""The refusal names the list task's MCP tool, which ``cashctrl_list_journal_entries``
returns it over (conventions §8)."""


def test_list_journal_entries_refuses_an_unknown_fiscal_period_id_after_reading_the_periods(
    respx_mock: respx.MockRouter, periods: respx.Route
) -> None:
    """Upstream would answer the current period's entries: the recorded fiscal periods
    refuse the id, and the journal's list is never sent
    (https://github.com/xippios/sdk-cashctrl/issues/148)."""
    with pytest.raises(InvalidRequestError) as refused:
        tasks.list_journal_entries(DEMO, fiscal_period_id=999999999, start=0, limit=5)
    assert str(refused.value) == UNKNOWN_PERIOD
    assert periods.call_count == 1
    assert [call.request.url.path for call in respx_mock.calls] == [
        "/api/v1/fiscalperiod/list.json"
    ]


@pytest.mark.anyio
async def test_the_unknown_fiscal_period_s_refusal_reaches_the_tool(periods: respx.Route) -> None:
    arguments = {"org": DEMO, "fiscal_period_id": 999999999, "limit": 5}
    text = await mcp_call_text(server, "cashctrl_list_journal_entries", arguments)
    assert UNKNOWN_PERIOD in text
    assert periods.call_count == 1


def test_the_unknown_fiscal_period_s_refusal_lists_20_ids_and_the_count_of_the_rest(
    respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    """An organisation's periods are not the package's to fix, so the refusal lists 20 at most.

    The recorded list, 1 and 2, is lengthened in memory to 25 periods, ids 1 to 25, each a
    copy of the recorded 2025 with its id changed (conventions §10, kind 4; conventions §5).
    """
    body = recorded_body(fixtures_dir, "fiscalperiod_list", "default")
    (first, *_) = body["data"]
    body["data"] = [{**first, "id": known} for known in range(25, 0, -1)]
    body["total"] = 25
    periods = respx_mock.get(f"{BASE}/fiscalperiod/list.json").mock(return_value=answer_with(body))
    with pytest.raises(InvalidRequestError) as refused:
        tasks.list_journal_entries(DEMO, fiscal_period_id=999999999, limit=5)
    listed = ", ".join(str(known) for known in range(1, 21))
    assert str(refused.value) == (
        "fiscal_period_id 999999999 names no fiscal period: list_fiscal_periods (over MCP, the "
        f"tool cashctrl_list_fiscal_periods) lists {listed} and 5 more. "
        "Only the fiscal periods were read."
    )
    assert periods.call_count == 1
    assert [call.request.url.path for call in respx_mock.calls] == [
        "/api/v1/fiscalperiod/list.json"
    ]


UNKNOWN_PERIOD_ID = 999999999
"""The id no fiscal period has, as ``journal_list/unknown_fiscal_period_id`` sent it."""
PERIOD_CHECKED = {
    "download_accounts",
    "download_annual_report",
    "download_journal_entries",
    "download_orders",
    "download_report",
    "download_report_collection",
    "get_report_data",
    "list_accounts",
    "list_bank_accounts",
    "list_cost_centers",
    "list_journal_entries",
    "list_order_categories",
    "list_orders",
}
"""The tasks that refuse a fiscal period that no period has, after reading the periods
(https://github.com/xippios/sdk-cashctrl/issues/185,
https://github.com/xippios/sdk-cashctrl/issues/204); ``tests/test_downloads.py`` holds the
file tasks' refusals."""
UPSTREAM_REFUSES: dict[str, str] = {}
"""The tasks whose operation refuses an unknown period itself, so that they keep their one
request, each with the words of its docstring that say what upstream answers."""
PERIOD_REFUSALS: dict[str, tuple[str, dict[str, typing.Any]]] = {
    "list_accounts": ("fiscal_period_id", {}),
    "list_orders": ("fiscal_period_id", {"limit": 5}),
    "list_order_categories": ("fiscal_period_id", {}),
    "list_cost_centers": ("fiscal_period_id", {}),
    "list_bank_accounts": ("fiscal_period_id", {}),
    "get_report_data": ("fiscal_period", {"element_id": 1}),
}
"""Each read task with a tool, beside ``list_journal_entries``: the argument that names its
period, as the task takes it, and the others the call needs."""


def unknown_period(parameter: str) -> str:
    """The refusal of ``UNKNOWN_PERIOD_ID`` as ``parameter``, after the recorded periods."""
    return (
        f"{parameter} {UNKNOWN_PERIOD_ID} names no fiscal period: list_fiscal_periods (over "
        "MCP, the tool cashctrl_list_fiscal_periods) lists 1, 2. Only the fiscal periods were "
        "read."
    )


def takes_a_period(name: str) -> bool:
    """Whether a task takes a fiscal period, ``fiscal_period_id`` or ``fiscal_period``."""
    parameters = inspect.signature(getattr(tasks, name)).parameters
    return bool({"fiscal_period_id", "fiscal_period"} & set(parameters))


def test_every_task_that_takes_a_period_refuses_an_unknown_one_or_says_what_upstream_does() -> None:
    """A task whose operation answers an unknown period for another or with nothing reads the
    periods first and refuses it, and its docstring says so and what the read costs; one
    whose operation refuses it itself says what upstream answers
    (https://github.com/xippios/sdk-cashctrl/issues/185,
    https://github.com/xippios/sdk-cashctrl/issues/204)."""
    takers = {name for name in ORG_TASK_NAMES if takes_a_period(name)}
    assert takers == PERIOD_CHECKED | UPSTREAM_REFUSES.keys()
    assert not PERIOD_CHECKED & UPSTREAM_REFUSES.keys()
    for name in sorted(PERIOD_CHECKED):
        doc = " ".join((inspect.getdoc(getattr(tasks, name)) or "").split())
        assert re.search(r"refused\b[^.]*``InvalidRequestError``", doc), name
        assert "the fiscal periods" in doc, name
    for name, words in UPSTREAM_REFUSES.items():
        doc = " ".join((inspect.getdoc(getattr(tasks, name)) or "").split())
        assert words in doc, name


@pytest.mark.parametrize(("name", "case"), PERIOD_REFUSALS.items(), ids=PERIOD_REFUSALS)
def test_a_read_refuses_an_unknown_period_after_reading_the_periods_alone(
    respx_mock: respx.MockRouter,
    periods: respx.Route,
    name: str,
    case: tuple[str, dict[str, typing.Any]],
) -> None:
    """The recorded fiscal periods, 1 and 2, refuse the id, and the task's own operation,
    and for the report the report tree, are never sent."""
    parameter, arguments = case
    with pytest.raises(InvalidRequestError) as refused:
        getattr(tasks, name)(DEMO, **arguments, **{parameter: UNKNOWN_PERIOD_ID})
    assert str(refused.value) == unknown_period(parameter)
    assert periods.call_count == 1
    assert [call.request.url.path for call in respx_mock.calls] == [
        "/api/v1/fiscalperiod/list.json"
    ]


@pytest.mark.anyio
@pytest.mark.parametrize(("name", "case"), PERIOD_REFUSALS.items(), ids=PERIOD_REFUSALS)
async def test_an_unknown_period_s_refusal_reaches_each_tool(
    periods: respx.Route, name: str, case: tuple[str, dict[str, typing.Any]]
) -> None:
    parameter, arguments = case
    tool = tool_name(SOURCE, getattr(tasks, name))
    text = await mcp_call_text(
        server, tool, {"org": DEMO, **arguments, parameter: UNKNOWN_PERIOD_ID}
    )
    assert unknown_period(parameter) in text
    assert periods.call_count == 1


@pytest.mark.parametrize("name", sorted(PERIOD_REFUSALS))
@pytest.mark.parametrize("value", ["2", 2.0, True])
def test_a_read_refuses_a_period_that_is_no_whole_number_before_anything_is_sent(
    respx_mock: respx.MockRouter, name: str, value: typing.Any
) -> None:
    """From Python, whose arguments no adapter checks: ``"2"`` would otherwise be looked up
    and refused as an id that no period has, which names the wrong problem."""
    parameter, arguments = PERIOD_REFUSALS[name]
    with pytest.raises(InvalidRequestError, match=f"{parameter} must be a whole number"):
        getattr(tasks, name)(DEMO, **arguments, **{parameter: value})
    assert not respx_mock.calls


UNKNOWN_PERIOD_ANSWERS: dict[
    str, tuple[Callable[..., typing.Any], tuple[typing.Any, ...], dict[str, typing.Any], str | None]
] = {
    "account_list/unknown_fiscal_period_id": (
        api.account_list,
        (),
        {"fiscal_period_id": UNKNOWN_PERIOD_ID, "filter": [NUMBER_1020]},
        "account_list/filter_number_eq",
    ),
    "order_list/unknown_fiscal_period_id": (
        api.order_list,
        (),
        {"fiscal_period_id": UNKNOWN_PERIOD_ID, "start": 0, "limit": 5},
        None,
    ),
    "order_category_list/unknown_fiscal_period_id": (
        api.order_category_list,
        (),
        {"fiscal_period_id": UNKNOWN_PERIOD_ID},
        "order_category_list/default",
    ),
    "account_costcenter_list/unknown_fiscal_period_id": (
        api.account_costcenter_list,
        (),
        {"fiscal_period_id": UNKNOWN_PERIOD_ID},
        "account_costcenter_list/default",
    ),
    "report_element_data/unknown_fiscal_period": (
        api.report_element_data,
        (1,),
        {"fiscal_period": UNKNOWN_PERIOD_ID},
        "report_element_data/balance_no_period",
    ),
}
"""Each recording of an operation sent ``UNKNOWN_PERIOD_ID``: its wrapper, the arguments it
sent and the recording of the same request without a period, which the answer equals; the
order list's has none, and 2025, the current period, holds no order."""


@pytest.mark.parametrize("case", UNKNOWN_PERIOD_ANSWERS, ids=UNKNOWN_PERIOD_ANSWERS)
def test_an_operation_answers_an_unknown_period_for_the_current_one(
    replay_fixture: ReplayFixture, fixtures_dir: Path, case: str
) -> None:
    """The recordings behind every task's refusal of a period that no period has: upstream
    refuses none of them, and answers each for the API user's current period, 2025, as
    without a period, so that only the task's check tells the caller
    (https://github.com/xippios/sdk-cashctrl/issues/185,
    https://github.com/xippios/sdk-cashctrl/issues/204). Each is replayed through its wrapper,
    which sends what the recording sent and reads its answer."""
    wrapper, positional, arguments, without = UNKNOWN_PERIOD_ANSWERS[case]
    endpoint, name = case.split("/")
    route = replay_fixture(endpoint, name)
    answer = sync(wrapper)(DEMO, *positional, **arguments)
    assert sent_query(route) == recorded_query(recorded(fixtures_dir, endpoint, name))
    body = recorded_body(fixtures_dir, endpoint, name)
    assert "success" not in body, "no refusal"
    if without is None:
        assert (body["total"], body["data"]) == (0, [])
        assert answer.payload.total == 0
    else:
        assert body == recorded_body(fixtures_dir, *without.split("/")), "as without a period"


def test_an_account_s_name_is_the_same_with_lang(fixtures_dir: Path) -> None:
    """``lang=fr`` leaves account 1020 as stored: its ``name`` is the XML of every language,
    as without ``lang``, not the French one
    (https://github.com/xippios/sdk-cashctrl/issues/188)."""
    body = recorded_body(fixtures_dir, "account_list", "lang_fr")
    assert recorded_query(recorded(fixtures_dir, "account_list", "lang_fr"))["lang"] == "fr"
    assert body == recorded_body(fixtures_dir, "account_list", "filter_number_eq")
    (account,) = body["data"]
    assert account["name"].startswith("<values><de>Bank</de><en>Bank account</en><fr>")


def test_list_journal_entries_reads_the_fiscal_periods_first_and_only_for_a_period(
    respx_mock: respx.MockRouter, replay_fixture: ReplayFixture
) -> None:
    """With an id, the fiscal periods and then the list, two requests; without, the list.

    The recorded first page of 2025 answers the call without a period too, which upstream
    answers for the current period, 2025, alike; the test asserts what was sent
    (conventions §10, kind 3).
    """
    route = replay_fixture("journal_list", "fp2025_start_0_limit_5")
    tasks.list_journal_entries(DEMO, limit=5)
    assert [call.request.url.path for call in respx_mock.calls] == ["/api/v1/journal/list.json"]
    periods = replay_fixture("fiscalperiod_list", "default")
    tasks.list_journal_entries(DEMO, fiscal_period_id=FP2025, limit=5)
    assert [call.request.url.path for call in respx_mock.calls][1:] == [
        "/api/v1/fiscalperiod/list.json",
        "/api/v1/journal/list.json",
    ]
    assert (periods.call_count, route.call_count) == (1, 2)


@pytest.mark.parametrize("fiscal_period_id", ["2", 2.0, True])
def test_list_journal_entries_refuses_a_fiscal_period_id_that_is_no_whole_number(
    respx_mock: respx.MockRouter, fiscal_period_id: typing.Any
) -> None:
    with pytest.raises(InvalidRequestError, match="fiscal_period_id must be a whole number"):
        tasks.list_journal_entries(DEMO, fiscal_period_id=fiscal_period_id, limit=5)
    assert not respx_mock.calls


@pytest.mark.usefixtures("periods")
def test_an_unknown_account_id_of_the_journal_is_refused(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    """A list's refusal is no unknown id by its request alone, so it stays ``RequestRejected``."""
    route = replay_fixture("journal_list", "unknown_account_id")
    with pytest.raises(RequestRejected) as info:
        tasks.list_journal_entries(
            DEMO, account_id=999999999, fiscal_period_id=FP2025, start=0, limit=5
        )
    assert sent_query(route) == recorded_query(
        recorded(fixtures_dir, "journal_list", "unknown_account_id")
    )
    assert info.value.upstream_message == "This account does not exist."


@pytest.mark.parametrize(
    ("task", "case", "arguments"),
    [
        ("list_journal_entries", "unknown_associate_id", {"associate_id": 999999999}),
        ("list_orders", "unknown_category_id", {"category_id": 999999999}),
        ("list_orders", "unknown_status_id", {"status_id": 999999999}),
        ("list_orders", "unknown_person_id", {"person_id": 999999999}),
        ("list_orders", "unknown_group_id", {"group_id": 999999999}),
    ],
)
@pytest.mark.usefixtures("periods")
def test_an_unknown_id_filter_answers_an_empty_list(
    replay_fixture: ReplayFixture,
    fixtures_dir: Path,
    task: str,
    case: str,
    arguments: dict[str, typing.Any],
) -> None:
    """The journal of 2025 and the orders of 2026, where the seed books them: no record matches."""
    wrapper = "journal_list" if task == "list_journal_entries" else "order_list"
    period = FP2025 if task == "list_journal_entries" else FP2026
    route = replay_fixture(wrapper, case)
    result = getattr(tasks, task)(DEMO, fiscal_period_id=period, start=0, limit=5, **arguments)
    assert sent_query(route) == recorded_query(recorded(fixtures_dir, wrapper, case))
    assert (result.data, result.meta.total) == ([], 0)


@pytest.mark.parametrize(
    ("task", "wrapper", "message"),
    [
        ("get_person", "person_read", "This person does not exist."),
        ("get_order", "order_read", "This document does not exist."),
        ("get_order_document", "order_document_read", "This document does not exist."),
    ],
)
def test_a_read_of_an_unknown_id_raises_not_found(
    replay_fixture: ReplayFixture, task: str, wrapper: str, message: str
) -> None:
    replay_fixture(wrapper, "unknown_id", match_params=["id"])
    with pytest.raises(NotFoundError, match=re.escape(message)):
        getattr(tasks, task)(DEMO, 999999999)


def test_list_order_book_entries_raises_not_found_for_an_unknown_order(
    replay_fixture: ReplayFixture,
) -> None:
    """The list's one parameter is the order's id, so its refusal is an unknown order, as
    ``get_order`` raises it for the same id."""
    replay_fixture("order_bookentry_list", "unknown_order", match_params=["id"])
    with pytest.raises(NotFoundError, match=re.escape("This document does not exist.")):
        tasks.list_order_book_entries(DEMO, id=999999999)


# The caller's language (https://github.com/xippios/sdk-cashctrl/issues/188): every read task
# that sends a request takes ``lang``, as the write tasks and the file tasks do.


@pytest.mark.parametrize("name", TOOL_TASK_NAMES)
def test_every_read_task_that_sends_a_request_takes_lang(name: str) -> None:
    """``lang``, keyword-only and last, typed as upstream's four languages, ``None`` by default.

    The names are ``tasks.__all__`` without the tenant list, which sends no request, and the
    file tasks, which ``tests/test_downloads.py`` holds, so a list added later is held too.
    """
    task = getattr(tasks, name)
    lang = list(inspect.signature(task).parameters.values())[-1]
    assert (lang.name, lang.kind, lang.default) == ("lang", lang.KEYWORD_ONLY, None)
    assert typing.get_type_hints(task)["lang"] == models.Lang | None


@pytest.mark.parametrize(("tool", "case"), TOOL_CASES.items(), ids=TOOL_CASES.keys())
def test_a_read_sends_lang_last_and_records_it(
    replay_fixture: ReplayFixture,
    fixtures_dir: Path,
    tool: str,
    case: tuple[str, dict[str, typing.Any]],
) -> None:
    """``lang`` joins the query and ``meta.request``; left out, it is in neither.

    The answer recorded without ``lang`` answers both calls, a replay for another query in a
    test that asserts only what was sent (conventions §10, kind 3).
    """
    route = replay_case(replay_fixture, case[0])
    task = getattr(tasks, tool.removeprefix("cashctrl_"))
    arguments = tool_arguments(tool, case, fixtures_dir)
    without = task(DEMO, **arguments)
    before = sent_query(route)
    assert "lang" not in before
    asked = task(DEMO, **arguments, lang="de")
    assert list(sent_query(route).items()) == [*before.items(), ("lang", "de")]
    assert asked.meta.request == {**without.meta.request, "lang": "de"}


@pytest.mark.anyio
@pytest.mark.parametrize(("tool", "case"), TOOL_CASES.items(), ids=TOOL_CASES.keys())
async def test_every_read_tool_takes_lang(
    replay_fixture: ReplayFixture,
    fixtures_dir: Path,
    tool: str,
    case: tuple[str, dict[str, typing.Any]],
) -> None:
    """The MCP twin, a replay for another query that asserts only what was sent
    (conventions §10, kind 3)."""
    route = replay_case(replay_fixture, case[0])
    arguments = tool_arguments(tool, case, fixtures_dir)
    payload = await mcp_call(server, tool, {"org": DEMO, **arguments, "lang": "fr"})
    assert sent_query(route)["lang"] == "fr"
    assert payload["meta"]["request"]["lang"] == "fr"


@pytest.mark.parametrize(("tool", "case"), TOOL_CASES.items(), ids=TOOL_CASES.keys())
def test_a_read_refuses_a_lang_upstream_does_not_list(
    respx_mock: respx.MockRouter,
    fixtures_dir: Path,
    tool: str,
    case: tuple[str, dict[str, typing.Any]],
) -> None:
    """In the words of the write tasks and the file tasks, before anything is sent: not the
    fiscal periods or the report tree that a task reads first either."""
    task = getattr(tasks, tool.removeprefix("cashctrl_"))
    with pytest.raises(InvalidRequestError) as raised:
        task(DEMO, **tool_arguments(tool, case, fixtures_dir), lang="es")
    assert str(raised.value) == "lang must be one of de, fr, it, en, not 'es'. Nothing was sent."
    assert not respx_mock.calls


@pytest.mark.parametrize(("name", "case"), PERIOD_TASKS.items(), ids=PERIOD_TASKS)
def test_a_list_given_a_period_sends_lang_with_the_list_alone(
    periods: respx.Route,
    replay_fixture: ReplayFixture,
    name: str,
    case: tuple[str, str, dict[str, typing.Any], str],
) -> None:
    """The fiscal periods are read as the recording was, without ``lang``, as by the files.

    The list's answer recorded without ``lang`` is a replay for another query in a test that
    asserts only what was sent (conventions §10, kind 3).
    """
    endpoint, recording, paging, _ = case
    route = replay_fixture(endpoint, recording)
    getattr(tasks, name)(DEMO, fiscal_period_id=FP2025, lang="de", **paging)
    assert sent_query(periods) == {}
    assert sent_query(route)["lang"] == "de"


def test_a_report_sends_lang_with_its_data_alone_beside_its_language(
    periods: respx.Route, replay_fixture: ReplayFixture
) -> None:
    """``language`` is the report's own parameter and ``lang`` every request's; both are sent.

    The fiscal periods and the report tree, by whose types a report is refused, are read as
    the recordings were, without ``lang``. The balance sheet recorded with neither is a
    replay for another query in a test that asserts only what was sent (conventions §10,
    kind 3).
    """
    tree = replay_fixture("report_tree", "default")
    route = replay_fixture("report_element_data", "balance_fp2025")
    result = tasks.get_report_data(DEMO, 1, fiscal_period=FP2025, language="en", lang="de")
    assert sent_query(periods) == sent_query(tree) == {}
    sent = {"elementId": "1", "fiscalPeriod": str(FP2025), "language": "en", "lang": "de"}
    assert sent_query(route) == sent
    assert result.meta.request == {"org": DEMO, **sent, "elementId": 1, "fiscalPeriod": FP2025}


@pytest.mark.usefixtures("periods")
def test_a_walk_sends_lang_with_every_page(
    respx_mock: respx.MockRouter, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pages recorded without ``lang`` answer it, replays for another query in a test that
    asserts only what was sent (conventions §10, kind 3)."""
    monkeypatch.setattr(tasks, "PAGE_SIZE", 5)  # the size the pages were recorded with
    route = serve_by_start(respx_mock, fixtures_dir)
    result = tasks.list_journal_entries(DEMO, fiscal_period_id=FP2025, lang="it")
    pages = [httpx.URL(url).params for url in sent_urls(route)]
    assert [(page["start"], page["lang"]) for page in pages] == [
        ("0", "it"),
        ("5", "it"),
        ("10", "it"),
    ]
    assert result.meta.request == {"org": DEMO, "fiscalPeriodId": 2, "start": 0, "lang": "it"}


@pytest.mark.parametrize(
    ("case", "lang", "message"),
    [
        ("unknown_id", None, "This account does not exist."),
        ("unknown_id_lang_de", "de", "Dieses Konto existiert nicht."),
    ],
)
def test_an_unknown_account_is_refused_in_german_with_lang_de_and_in_english_without(
    replay_fixture: ReplayFixture,
    fixtures_dir: Path,
    case: str,
    lang: models.Lang | None,
    message: str,
) -> None:
    """The refusal of one unknown id, each answer recorded for the query sent here. It is a
    ``NotFoundError`` in both languages, told by the request and not by the text."""
    route = replay_fixture("account_read", case)
    with pytest.raises(NotFoundError, match=re.escape(message)):
        tasks.get_account(DEMO, 999999999, lang=lang)
    assert sent_query(route) == recorded_query(recorded(fixtures_dir, "account_read", case))


def leaves(
    value: JsonValue, path: tuple[str | int, ...] = ()
) -> Iterator[tuple[tuple[str | int, ...], JsonValue]]:
    """Every value of a JSON tree that is no object and no array, with its path."""
    if isinstance(value, dict):
        for key, child in value.items():
            yield from leaves(child, (*path, key))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from leaves(child, (*path, index))
    else:
        yield path, value


@pytest.mark.usefixtures("periods")
def test_the_balance_sheet_comes_in_german_with_lang_de_and_in_english_without(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    """Every row's text and the titles of three columns differ, and nothing else does.

    One report of one period, each answer recorded for the query sent here: ``lang`` turns the
    texts, an account's name among them, and the way a title writes its date, and leaves every
    key, id and amount as it was.
    """
    replay_fixture("report_tree", "default")
    reports: dict[str, dict[tuple[str | int, ...], JsonValue]] = {}
    cases: list[tuple[str, models.Lang | None]] = [
        ("balance_fp2025", None),
        ("balance_fp2025_lang_de", "de"),
    ]
    for case, lang in cases:
        route = replay_fixture("report_element_data", case)
        result = tasks.get_report_data(DEMO, 1, fiscal_period=FP2025, lang=lang)
        sent = recorded_query(recorded(fixtures_dir, "report_element_data", case))
        assert sent_query(route) == sent
        assert sent.get("lang") == lang
        reports[case] = dict(leaves(result.data.model_dump()))
    english, german = reports.values()
    assert english.keys() == german.keys()
    changed = {path for path, text in english.items() if german[path] != text}
    texts = {path for path in english if path[0] == "data" and path[-1] == "text"}
    titles = {
        ("properties", "columns", column, name)
        for column in range(3)
        for name in ("title", "defaultTitle", "menuTitle")
    }
    assert len(texts) == 25
    assert changed == texts | titles
    bank = ("data", 0, "data", 0, "data", 0, "data", 0, "text")
    assert (english[bank], german[bank]) == ("1020 Bank account", "1020 Bank")
    assert [german["properties", "columns", column, "title"] for column in range(4)] == [
        "Bezeichnung",
        "01.01.2025",
        "31.12.2025 (II)",
        "±%",
    ], "in English: Label, 01/01/2025, 31/12/2025 (II) and ±%"
