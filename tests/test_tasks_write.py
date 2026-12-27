"""The write tasks: previews send nothing, confirmed writes replay, updates fail closed.

Every fixture here was recorded from the synthetic demo organisation with
``scripts/record_fixture.py --method POST``, in this order, so that every record created
was deleted again: on 2026-10-24 the journal entry 51 (created, a refused create without
``debitId``, read, updated, deleted, deleted again) and the person 14 (created, read,
updated, deleted); on 2026-10-27 the order 20 (created with the body the order 7 was
created with on 2026-10-24, read, updated, read again, deleted). A preview's ``payload``
is compared with the body the confirmed call sent, as the fixture recorded it: the
preview is what upstream receives.

The negative update cases change a recorded read in memory (a field removed, a stored
list filled in) and serve it with ``respx``; they are not fixtures, and they say so.

``update_order_status`` and ``create_order_payment``
(https://github.com/xippios/sdk-cashctrl/pull/21) take their status ids from the recorded
categories (``order_category_list/default`` and ``purchase``), never a guess. Their
fixtures of 2026-10-29 record the marked purchase order 26 (created and deleted through
the write tools, not recorded): its status set, its payment as ``PAIN`` refused and as
``CASH_PDF`` created.

The book entries (https://github.com/xippios/sdk-cashctrl/issues/43) record on 2026-11-17
the marked purchase order 70 (created and deleted through the write tools, not
recorded): its book entry 146 booked, read, updated, read back and deleted, and the entry
150, booked on it through the create tool, read after the order's delete. The entry the
seeded purchase order 5 booked from its items is ``order_bookentry_read/generated``.

The stored lists (https://github.com/xippios/sdk-cashctrl/issues/77) record on 2026-12-04,
each created, read, updated and deleted, the forms the tasks themselves sent: the person 80
with a bank account (``bank_account``, the example IBAN for Switzerland that SWIFT's IBAN
Registry publishes, ``REDACTED`` in every fixture), the journal entry 368 allocated to cost
centre 1 (``allocations``), the collective entry 369 whose second line is
(``line_allocations``) and the order 146 whose item is (``item_allocations``).
"""

import inspect
import json
import re
import typing
from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl

import pytest
import respx
from xippios.core import (
    Answer,
    InvalidRequestError,
    NotFoundError,
    Result,
    XippiosError,
    tool_name,
)
from xippios.core import ValidationError as CoreValidationError
from xippios.core.testing import (
    ReplayFixture,
    assert_time_between,
    assert_write_tools,
    load_fixture,
    mcp_call,
    mcp_call_text,
    sent_bodies,
    sent_query,
)

from xippios.cashctrl import api, mcp_write, tasks_write
from xippios.cashctrl._client import DEMO, SOURCE
from xippios.cashctrl.api._form import (
    FORM_CONTENT_TYPE,
    custom_xml,
    form_fields,
    form_value,
    json_text,
    merge_custom,
)
from xippios.cashctrl.errors import FieldError, RequestRejected
from xippios.cashctrl.http import router
from xippios.cashctrl.mcp import server as read_server
from xippios.cashctrl.mcp_write import server as write_server
from xippios.cashctrl.models import (
    AllocationInput,
    BankAccountInput,
    InsuranceContractInput,
    JournalEntryDetail,
    JournalEntryDetailProjection,
    JournalItemInput,
    Lang,
    ListResponse,
    OrderBookEntry,
    OrderCategory,
    OrderDetail,
    OrderDetailProjection,
    OrderItemInput,
    PersonAddressInput,
    PersonDetail,
    PersonDetailProjection,
    ReadResponse,
    WritePreview,
    WriteResult,
)

BASE = "https://demo.cashctrl.com/api/v1"
_FIXTURES = Path(__file__).parent / "fixtures"
DAY = date(2026, 10, 24)
JOURNAL_ENTRY = 51
PERSON = 14
ORDER = 20

WRITE_TASKS: dict[str, Callable[..., Any]] = {
    name: getattr(tasks_write, name) for name in tasks_write.__all__
}


def recorded_body(fixtures_dir: Path, endpoint: str, case: str) -> list[tuple[str, str]]:
    """The form fields the recorded call sent, decoded, in their order."""
    body = load_fixture(fixtures_dir / endpoint / f"{case}.json").request.body
    assert body is not None, f"{endpoint}/{case} recorded no request body"
    return parse_qsl(body, keep_blank_values=True, strict_parsing=True)


def recorded_read(fixtures_dir: Path, endpoint: str, case: str) -> dict[str, Any]:
    """The decoded answer of a recorded read, to change in memory for a negative case."""
    body: dict[str, Any] = json.loads(
        load_fixture(fixtures_dir / endpoint / f"{case}.json").response.body
    )
    return body


def preview_of(result: Result[Any]) -> WritePreview[Any]:
    """The preview a write task returned while ``confirm`` was false."""
    assert isinstance(result.data, WritePreview)
    return result.data


def serve_read(respx_mock: respx.MockRouter, path: str, body: dict[str, Any]) -> respx.Route:
    """Answer ``GET <path>`` with ``body``, a recorded read changed in memory (conventions
    §10, kind 4)."""
    return respx_mock.get(f"{BASE}/{path}").respond(200, json=body)


# Structure ---------------------------------------------------------------------------


@pytest.mark.parametrize("task", WRITE_TASKS.values(), ids=WRITE_TASKS.keys())
def test_every_write_task_is_a_sync_facade_with_confirm_last(task: Callable[..., Any]) -> None:
    assert hasattr(task, "async_fn"), "write the async function and derive the sync one"
    parameters = list(inspect.signature(task).parameters.values())
    confirm = parameters[-1]
    assert confirm.name == "confirm"
    assert typing.get_type_hints(task)["confirm"] is bool
    assert confirm.default is False
    doc = inspect.getdoc(task) or ""
    assert doc.splitlines()[0].endswith(".")
    assert "Args:" in doc
    assert "confirm" in doc
    for parameter in parameters:
        assert re.search(rf"^\s+{parameter.name}:", doc, re.MULTILINE), parameter.name


ACCOUNT_IDS = ("debit_id", "credit_id", "account_id")


@pytest.mark.parametrize("task", WRITE_TASKS.values(), ids=WRITE_TASKS.keys())
def test_an_account_id_is_the_id_and_not_the_account_number(task: Callable[..., Any]) -> None:
    """The line of each account's id under ``Args:`` says it, since it reaches the schema."""
    doc = inspect.getdoc(task) or ""
    args = doc.split("\nArgs:\n", 1)[1]
    entries = {
        match[1]: " ".join(match[2].split())
        for match in re.finditer(r"^    (\w+): (.*?)(?=^    \w+: |\Z)", args, re.M | re.S)
    }
    for name in ACCOUNT_IDS:
        if name in entries:
            assert "not the account number" in entries[name], name


@pytest.mark.parametrize("task", WRITE_TASKS.values(), ids=WRITE_TASKS.keys())
def test_every_write_task_returns_a_preview_or_a_result(task: Callable[..., Any]) -> None:
    """``Result[WritePreview[<record>] | WriteResult]``: ``performed`` tells them apart."""
    facade: Any = task
    returned = typing.get_type_hints(facade.async_fn)["return"]
    (outcome,) = returned.__pydantic_generic_metadata__["args"]
    preview, result = typing.get_args(outcome)
    assert preview.__pydantic_generic_metadata__["origin"] is WritePreview
    assert preview.__pydantic_generic_metadata__["args"][0] in (
        JournalEntryDetailProjection,
        PersonDetailProjection,
        OrderDetailProjection,
        OrderBookEntry,
    )
    assert result is WriteResult


# The write server --------------------------------------------------------------------


@pytest.mark.anyio
async def test_the_write_server_serves_write_tasks_only() -> None:
    """Conventions §8: a write server, its tools exactly the write tasks, confirm last.

    So the organisation list, a reference tool, stays on the read server. Fourteen write
    tasks: create, update and delete for journal entries, persons and orders, an order's
    status and an order's payment (https://github.com/xippios/sdk-cashctrl/pull/21), and
    create, update and delete for an order's book entries
    (https://github.com/xippios/sdk-cashctrl/issues/43).
    """
    assert len(WRITE_TASKS) == 14
    assert {"update_order_status", "create_order_payment"} <= WRITE_TASKS.keys()
    assert {
        "create_order_book_entry",
        "update_order_book_entry",
        "delete_order_book_entry",
    } <= WRITE_TASKS.keys()
    await assert_write_tools(
        mcp_write.build(), list(WRITE_TASKS.values()), read_server=read_server, router=router
    )


# Journal entries ---------------------------------------------------------------------


def create_the_recorded_journal_entry(confirm: bool = False, lang: Lang | None = None) -> Any:
    return tasks_write.create_journal_entry(
        DEMO,
        date_added=DAY,
        amount=Decimal("100.00"),
        debit_id=3,
        credit_id=42,
        title="xippios-live fixture",
        tax_id=9,
        lang=lang,
        confirm=confirm,
    )


def test_create_journal_entry_previews_without_a_request(
    respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    result = create_the_recorded_journal_entry()
    assert not respx_mock.calls, "a create's preview sends nothing"
    preview = result.data
    assert isinstance(preview, WritePreview)
    assert preview.performed is False
    assert preview.endpoint == "journal/create.json"
    assert list(preview.payload.items()) == recorded_body(fixtures_dir, "journal_create", "ok")
    assert (preview.before, preview.changes) == (None, None)
    assert (result.meta.endpoint, result.meta.tenant) == ("journal/create.json", DEMO)
    assert result.meta.request == {"org": DEMO}, "the payload is in data, never twice"


@pytest.mark.parametrize("status", [429, 503])
def test_a_confirmed_write_is_sent_once_whatever_upstream_answers(
    respx_mock: respx.MockRouter, status: int
) -> None:
    """Core sends a write once, after a 429 or a 5xx too (sdk-core ADR-0011).

    NOT RECORDED: a 429 and a 503, the statuses that ``docs/upstream/error-handling.md``
    documents, with the text body ``busy``, of no shape upstream sends, to show that the source
    leaves a write's repeat to core (conventions §10, kind 5). After a 5xx the error says that
    the outcome is unknown, and the description of ``create_journal_entry`` names the read that
    shows it.
    """
    url = "https://demo.cashctrl.com/api/v1/journal/create.json"
    route = respx_mock.post(url).respond(status, text="busy")
    with pytest.raises(XippiosError) as info:
        create_the_recorded_journal_entry(confirm=True)
    assert route.call_count == 1, "never repeated"
    if status >= 500:
        assert "The request was sent once and its outcome is unknown." in str(info.value)
    doc = " ".join((inspect.getdoc(tasks_write.create_journal_entry) or "").split())
    assert "``list_journal_entries`` shows whether it was booked" in doc


def test_a_preview_carries_the_time_of_its_read(
    fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``meta.retrieved_at`` of a preview that read first is the read's, the client's time.

    The read is replaced by one that answers the recorded entry, parsed, with a time of its
    own, so the preview's choice shows (conventions §4). The read's ``Answer`` is an input of
    the test, not an answer from CashCtrl.
    """
    body = load_fixture(fixtures_dir / "journal_read" / "for_update.json").response.body
    entry = ReadResponse[JournalEntryDetail].model_validate_json(body).data
    read_at = datetime(2026, 11, 24, 9, 0, 1, tzinfo=UTC)

    async def journal_read(
        org: str, id: int, *, lang: str | None = None
    ) -> Answer[JournalEntryDetail]:
        return Answer(entry, read_at)

    monkeypatch.setattr(api, "journal_read", journal_read)
    preview = tasks_write.update_journal_entry(DEMO, JOURNAL_ENTRY, title="x")
    assert isinstance(preview.data, WritePreview)
    assert preview.meta.retrieved_at == read_at


def test_a_performed_write_carries_the_time_its_result_was_built(
    replay_fixture: ReplayFixture,
) -> None:
    """Core's ``post_json`` answers without a time, so a written result takes its own."""
    replay_fixture("journal_create", "ok")
    before = datetime.now(UTC)
    result = create_the_recorded_journal_entry(confirm=True)
    after = datetime.now(UTC)
    assert isinstance(result.data, WriteResult)
    assert_time_between(result.meta.retrieved_at, before, after)


def test_create_journal_entry_with_confirm_replays_the_recorded_create(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    route = replay_fixture("journal_create", "ok")
    result = create_the_recorded_journal_entry(confirm=True)
    sent = route.calls.last.request
    assert sent.method == "POST"
    assert sent.headers["Content-Type"] == FORM_CONTENT_TYPE
    assert sent_bodies(route)[-1] == dict(recorded_body(fixtures_dir, "journal_create", "ok"))
    written = result.data
    assert isinstance(written, WriteResult)
    assert (written.performed, written.insert_id, written.message) == (
        True,
        JOURNAL_ENTRY,
        "Book entry saved",
    )
    assert result.meta.tenant == DEMO
    assert result.meta.request == {
        "org": DEMO,
        **dict(recorded_body(fixtures_dir, "journal_create", "ok")),
    }


def test_a_refused_create_names_the_field(replay_fixture: ReplayFixture) -> None:
    """The first recorded field-error list: HTTP 200, ``success`` false, ``errors``."""
    replay_fixture("journal_create", "rejected")
    with pytest.raises(RequestRejected) as raised:
        tasks_write.create_journal_entry(
            DEMO,
            date_added=DAY,
            amount=Decimal("100.00"),
            credit_id=42,
            title="xippios-live fixture rejected",
            tax_id=9,
            confirm=True,
        )
    assert raised.value.errors == [
        FieldError(field="debitId", message="This field cannot be empty.")
    ]
    assert str(raised.value) == (
        "CashCtrl rejected the request: debitId: This field cannot be empty. "
        "(POST /api/v1/journal/create.json)"
    )


def test_a_collective_entry_sends_its_items_as_json(respx_mock: respx.MockRouter) -> None:
    """Items as models or, from Python, as mappings; upstream's keys, numbers as numbers."""
    result = tasks_write.create_journal_entry(
        DEMO,
        title="xippios-live collective",
        items=[
            JournalItemInput(account_id=3, debit=Decimal("500.50")),
            {"accountId": 42, "credit": Decimal("500.50"), "description": "Erlös"},  # type: ignore[list-item]
        ],
    )
    assert not respx_mock.calls
    assert preview_of(result).payload == {
        "items": (
            '[{"accountId":3,"debit":500.5},{"accountId":42,"credit":500.5,"description":"Erlös"}]'
        ),
        "title": "xippios-live collective",
    }


def test_update_journal_entry_previews_the_whole_record_after_one_read(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    read = replay_fixture("journal_read", "for_update")
    result = tasks_write.update_journal_entry(
        DEMO, JOURNAL_ENTRY, title="xippios-live fixture updated"
    )
    assert read.call_count == 1, "one read, never a write"
    preview = result.data
    assert isinstance(preview, WritePreview)
    assert list(preview.payload.items()) == recorded_body(fixtures_dir, "journal_update", "ok")
    assert preview.changes == {"title": "xippios-live fixture updated"}
    assert isinstance(preview.before, JournalEntryDetailProjection)
    assert (preview.before.id, preview.before.title) == (JOURNAL_ENTRY, "xippios-live fixture")
    assert result.meta.endpoint == "journal/update.json"
    assert result.meta.request == {"org": DEMO}


def test_update_journal_entry_with_confirm_reads_then_sends_the_whole_record(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    read = replay_fixture("journal_read", "for_update")
    update = replay_fixture("journal_update", "ok")
    result = tasks_write.update_journal_entry(
        DEMO, JOURNAL_ENTRY, title="xippios-live fixture updated", confirm=True
    )
    assert (read.call_count, update.call_count) == (1, 1)
    assert sent_bodies(update)[-1] == dict(recorded_body(fixtures_dir, "journal_update", "ok"))
    assert isinstance(result.data, WriteResult)
    assert (result.data.insert_id, result.data.message) == (JOURNAL_ENTRY, "Book entry saved")
    assert result.meta.request["id"] == str(JOURNAL_ENTRY)


@pytest.mark.parametrize("confirm", [False, True])
def test_update_journal_entry_refuses_when_a_mandatory_parameter_cannot_be_derived(
    respx_mock: respx.MockRouter, fixtures_dir: Path, confirm: bool
) -> None:
    """The recorded read without ``debitId``, changed in memory: nothing is written."""
    body = recorded_read(fixtures_dir, "journal_read", "for_update")
    del body["data"]["debitId"]
    serve_read(respx_mock, "journal/read.json", body)
    write = respx_mock.post(f"{BASE}/journal/update.json")
    with pytest.raises(InvalidRequestError, match=r"gives no debitId, which update\.json requires"):
        tasks_write.update_journal_entry(DEMO, JOURNAL_ENTRY, title="x", confirm=confirm)
    assert not write.called
    tasks_write.update_journal_entry(DEMO, JOURNAL_ENTRY, debit_id=3)  # given: derivable


def test_update_journal_entry_refuses_stored_lists_it_cannot_carry(
    respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    """Attachments were never observed filled in; changed in memory to hold one."""
    body = recorded_read(fixtures_dir, "journal_read", "for_update")
    body["data"]["attachments"] = [{"fileId": 3}]
    serve_read(respx_mock, "journal/read.json", body)
    with pytest.raises(InvalidRequestError, match="holds attachments") as raised:
        tasks_write.update_journal_entry(DEMO, JOURNAL_ENTRY, title="x")
    assert "pass attachments to replace it" in str(raised.value)
    replaced = tasks_write.update_journal_entry(DEMO, JOURNAL_ENTRY, attachments=[])
    assert "attachments" not in preview_of(replaced).payload
    assert preview_of(replaced).changes == {"attachments": "[]"}, "an empty list is shown"
    cleared = tasks_write.update_journal_entry(DEMO, JOURNAL_ENTRY, clear=["attachments"])
    assert "attachments" not in preview_of(cleared).payload
    assert preview_of(cleared).changes == {"attachments": "[]"}


ALLOCATIONS = [{"share": 3, "toCostCenterId": 1}, {"share": 1.5, "toCostCenterId": 2}]
"""Two allocations under the keys the allocations table documents, split 3:1.5."""
ALLOCATED = [{"share": 1, "toCostCenterId": 1}]
"""The one allocation of each record recorded on 2026-12-04: all of it to cost centre 1."""
ENTRY, LINE_ENTRY, BANK_PERSON, ALLOCATED_ORDER = 368, 369, 80, 146
"""The records of 2026-12-04: an entry and a collective entry with allocations, a person
with a bank account and an order whose item has an allocation."""
DUE_ORDER = 190
"""The marked order of 2026-12-18, created with ``due_days`` 30 (``order_create/due_days``)."""

UNCARRIED_ALLOCATIONS = [
    [{"share": 1}],
    [{"toCostCenterId": 1}],
    [{"share": 1, "toCostCenterId": 1, "dimension": 2}],
]
"""Allocations the update cannot send back as stored: no cost center, no share, and one in a
dimension other than ``1``, the one value seen, which the allocations table cannot send."""
UNCARRIED_IDS = ["no-cost-center", "no-share", "another-dimension"]
UNREAD_ALLOCATIONS = [[{"share": "a third", "toCostCenterId": 1}], [1]]
"""Allocations the read model refuses: a share that is no number, an item that is no object."""
UNREAD_IDS = ["share-not-a-number", "not-an-object"]


def test_update_journal_entry_carries_its_allocations_back(
    respx_mock: respx.MockRouter, replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    """The recorded read given two allocations in memory: the update sends them back.

    Each goes back under the keys the allocations table of ``journal/update.json``
    documents. The confirmed call is answered by the recorded ``journal_update/ok``, served
    for another form in a test that asserts only what was sent (conventions §10, kind 3).
    """
    body = recorded_read(fixtures_dir, "journal_read", "for_update")
    body["data"]["allocations"] = ALLOCATIONS
    serve_read(respx_mock, "journal/read.json", body)
    preview = preview_of(tasks_write.update_journal_entry(DEMO, JOURNAL_ENTRY, title="x"))
    assert json.loads(preview.payload["allocations"]) == ALLOCATIONS
    assert preview.changes == {"title": "x"}
    write = replay_fixture("journal_update", "ok")
    tasks_write.update_journal_entry(DEMO, JOURNAL_ENTRY, title="x", confirm=True)
    assert json.loads(sent_bodies(write)[-1]["allocations"]) == ALLOCATIONS


@pytest.mark.parametrize("stored", UNCARRIED_ALLOCATIONS, ids=UNCARRIED_IDS)
def test_update_journal_entry_refuses_allocations_it_cannot_carry(
    respx_mock: respx.MockRouter, fixtures_dir: Path, stored: list[Any]
) -> None:
    """Changed in memory: an allocation outside the table's keys or value sets is not guessed."""
    body = recorded_read(fixtures_dir, "journal_read", "for_update")
    body["data"]["allocations"] = stored
    serve_read(respx_mock, "journal/read.json", body)
    write = respx_mock.post(f"{BASE}/journal/update.json")
    with pytest.raises(
        InvalidRequestError,
        match="holds allocations, one outside the documented keys or value sets",
    ) as raised:
        tasks_write.update_journal_entry(DEMO, JOURNAL_ENTRY, title="x", confirm=True)
    assert "pass allocations to replace it" in str(raised.value)
    assert not write.called
    replaced = tasks_write.update_journal_entry(DEMO, JOURNAL_ENTRY, allocations=[])
    assert "allocations" not in preview_of(replaced).payload


@pytest.mark.parametrize("stored", UNREAD_ALLOCATIONS, ids=UNREAD_IDS)
def test_an_allocation_the_read_model_refuses_writes_nothing(
    respx_mock: respx.MockRouter, fixtures_dir: Path, stored: list[Any]
) -> None:
    """Changed in memory: the read itself is refused, before any write."""
    body = recorded_read(fixtures_dir, "journal_read", "for_update")
    body["data"]["allocations"] = stored
    serve_read(respx_mock, "journal/read.json", body)
    write = respx_mock.post(f"{BASE}/journal/update.json")
    with pytest.raises(CoreValidationError):
        tasks_write.update_journal_entry(DEMO, JOURNAL_ENTRY, title="x", confirm=True)
    assert not write.called


def test_update_journal_entry_sends_a_collective_entrys_allocations_as_recorded(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    """The recorded collective entry lists its line's allocation under the entry as well.

    That copy names its line (``fromJournalItemId``) and the allocation's id, which the line
    lists too. The update sends the allocation at both levels, with its line and under the
    entry, which is the form the recorded update sent and CashCtrl answered.
    """
    replay_fixture("journal_read", "line_allocations")
    recorded = recorded_body(fixtures_dir, "journal_update", "line_allocations")
    title = "xippios-live fixture line allocations updated"
    preview = preview_of(tasks_write.update_journal_entry(DEMO, LINE_ENTRY, title=title))
    assert list(preview.payload.items()) == recorded
    assert json.loads(preview.payload["allocations"]) == ALLOCATED
    lines = json.loads(preview.payload["items"])
    assert [line.get("allocations") for line in lines] == [None, ALLOCATED]
    update = replay_fixture("journal_update", "line_allocations")
    result = tasks_write.update_journal_entry(DEMO, LINE_ENTRY, title=title, confirm=True)
    assert sent_bodies(update)[-1] == dict(recorded)
    assert isinstance(result.data, WriteResult)
    assert (result.data.insert_id, result.data.message) == (LINE_ENTRY, "Book entry saved")


def test_update_journal_entry_refuses_an_entrys_copy_of_a_line_allocation_no_line_lists(
    respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    """The recorded collective entry, its line's allocation removed in memory, not the copy."""
    body = recorded_read(fixtures_dir, "journal_read", "line_allocations")
    body["data"]["items"][1]["allocations"] = []
    serve_read(respx_mock, "journal/read.json", body)
    with pytest.raises(
        InvalidRequestError,
        match="holds allocations, one outside the documented keys or value sets",
    ):
        tasks_write.update_journal_entry(DEMO, LINE_ENTRY, title="x")


def test_update_journal_entry_carries_the_allocations_of_its_lines(
    respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    """The recorded collective entry, its first line given two allocations in memory."""
    body = recorded_read(fixtures_dir, "journal_read", "collective")
    body["data"]["items"][0]["allocations"] = ALLOCATIONS
    serve_read(respx_mock, "journal/read.json", body)
    entry_id = body["data"]["id"]
    payload = preview_of(tasks_write.update_journal_entry(DEMO, entry_id, title="x")).payload
    lines = json.loads(payload["items"])
    assert lines[0]["allocations"] == ALLOCATIONS
    assert all("allocations" not in line for line in lines[1:]), "an empty list is not sent"


@pytest.mark.parametrize("stored", UNCARRIED_ALLOCATIONS, ids=UNCARRIED_IDS)
def test_update_journal_entry_refuses_lines_with_allocations_it_cannot_carry(
    respx_mock: respx.MockRouter, fixtures_dir: Path, stored: list[Any]
) -> None:
    """The recorded collective entry's lines, one given an allocation in memory."""
    body = recorded_read(fixtures_dir, "journal_read", "collective")
    body["data"]["items"][0]["allocations"] = stored
    serve_read(respx_mock, "journal/read.json", body)
    entry_id = body["data"]["id"]
    with pytest.raises(
        InvalidRequestError,
        match="holds items, a line with allocations outside the documented keys or value sets",
    ) as raised:
        tasks_write.update_journal_entry(DEMO, entry_id, title="x")
    assert "pass items to replace it" in str(raised.value)


def test_update_journal_entry_carries_a_collective_entrys_lines(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    """A collective entry needs no amount, debitId or creditId: upstream ignores them."""
    replay_fixture("journal_read", "collective")
    entry_id = recorded_read(fixtures_dir, "journal_read", "collective")["data"]["id"]
    payload = preview_of(tasks_write.update_journal_entry(DEMO, entry_id, title="x")).payload
    lines = json.loads(payload["items"])
    assert len(lines) == 3
    assert all(
        set(line) <= {"accountId", "associateId", "credit", "debit", "description", "taxId"}
        for line in lines
    )
    assert payload["title"] == "x"


def test_update_journal_entry_keeps_the_stored_custom_values(
    respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    body = recorded_read(fixtures_dir, "journal_read", "for_update")
    stored = "<values><customField1>A</customField1><customField2>B &amp; C</customField2></values>"
    body["data"]["custom"] = stored
    serve_read(respx_mock, "journal/read.json", body)
    untouched = tasks_write.update_journal_entry(DEMO, JOURNAL_ENTRY, title="x")
    assert preview_of(untouched).payload["custom"] == stored, "sent back as stored, unparsed"
    changed = tasks_write.update_journal_entry(DEMO, JOURNAL_ENTRY, custom={"customField2": "<D>"})
    assert preview_of(changed).payload["custom"] == (
        "<values><customField1>A</customField1><customField2>&lt;D&gt;</customField2></values>"
    )
    assert preview_of(changed).changes == {
        "custom": "<values><customField2>&lt;D&gt;</customField2></values>"
    }


def test_update_journal_entry_clears_the_parameters_named_in_clear(
    replay_fixture: ReplayFixture,
) -> None:
    replay_fixture("journal_read", "for_update")
    result = tasks_write.update_journal_entry(
        DEMO, JOURNAL_ENTRY, title="x", clear=["tax_id", "notes", "items"]
    )
    preview = preview_of(result)
    assert "taxId" not in preview.payload, "left out: upstream empties what is left out"
    assert preview.payload["title"] == "x"
    assert preview.changes == {"title": "x", "taxId": "", "notes": "", "items": "[]"}


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"clear": ["tax"]}, "clear: 'tax' is not an update.json parameter here"),
        ({"clear": ["id"]}, "clear: 'id' is not an update.json parameter here"),
        ({"clear": ["taxId"]}, "clear: 'taxId' is not an update.json parameter here"),
        ({"clear": "notes"}, "clear takes a list of parameter names, not str"),
        (
            {"clear": ["sequence_number_id"]},
            "clear: 'sequence_number_id' is not stored, and an update sends it only when "
            "it is given",
        ),
        ({"title": "x", "clear": ["title"]}, "clear: 'title' is both changed and cleared"),
        (
            {"custom": {"customField1": "x"}, "clear": ["custom"]},
            "clear: 'custom' is both changed and cleared",
        ),
        ({"associate_id": "Muster AG"}, "associate_id must be a person's id, a whole number"),
        ({"associate_id": True}, "associate_id must be a person's id"),
        ({"items": [{"account_id": 3, "associate_id": "Neu AG"}]}, "items[0].associate_id"),
    ],
)
def test_an_update_refuses_its_arguments_before_any_request(
    respx_mock: respx.MockRouter, arguments: dict[str, Any], message: str
) -> None:
    with pytest.raises(InvalidRequestError, match=re.escape(message)):
        tasks_write.update_journal_entry(DEMO, JOURNAL_ENTRY, **arguments)
    assert not respx_mock.calls


@pytest.mark.parametrize("field", ["orderId", "orderBookEntryId", "salaryBookEntryId"], ids=str)
def test_update_journal_entry_refuses_an_entry_another_module_booked(
    respx_mock: respx.MockRouter, fixtures_dir: Path, field: str
) -> None:
    """The recorded read with one of the three set, changed in memory: nothing is written."""
    body = recorded_read(fixtures_dir, "journal_read", "for_update")
    body["data"][field] = 3
    serve_read(respx_mock, "journal/read.json", body)
    write = respx_mock.post(f"{BASE}/journal/update.json")
    with pytest.raises(
        InvalidRequestError,
        match=f"booked by an order or a salary run \\({field} set\\); upstream documents "
        "that such entries cannot be updated here",
    ):
        tasks_write.update_journal_entry(DEMO, JOURNAL_ENTRY, title="x", confirm=True)
    assert not write.called


def test_a_create_takes_a_persons_id_only(respx_mock: respx.MockRouter) -> None:
    with pytest.raises(
        InvalidRequestError,
        match=r"create a new person with create_person \(over MCP, the tool "
        r"cashctrl_create_person\) first",
    ):
        tasks_write.create_journal_entry(DEMO, associate_id="Neu AG")  # type: ignore[arg-type]
    with pytest.raises(InvalidRequestError, match=r"items\[0\]\.associate_id"):
        tasks_write.create_journal_entry(
            DEMO,
            items=[{"account_id": 3, "debit": 1, "associate_id": "Neu AG"}],  # type: ignore[list-item]
        )
    assert not respx_mock.calls
    sent = tasks_write.create_journal_entry(DEMO, associate_id=7, title="t")
    assert preview_of(sent).payload == {"associateId": "7", "title": "t"}


def test_an_update_refuses_a_wrong_custom_name_before_the_read(
    respx_mock: respx.MockRouter,
) -> None:
    with pytest.raises(InvalidRequestError, match="'colour' is not a custom field name"):
        tasks_write.update_journal_entry(DEMO, JOURNAL_ENTRY, custom={"colour": "blue"})
    assert not respx_mock.calls


# One refusal names the first problem and says what was sent
# (https://github.com/xippios/sdk-cashctrl/issues/138): "Nothing was sent." before any
# request, and after the read of the record an update or a delete would change, that the
# record was read and nothing was written.


def test_a_write_refusal_names_the_first_problem_alone(respx_mock: respx.MockRouter) -> None:
    arguments: dict[str, Any] = {"associate_id": "Muster AG", "notify_type": "SMS"}
    with pytest.raises(InvalidRequestError) as raised:
        tasks_write.create_journal_entry(DEMO, **arguments)
    assert str(raised.value) == (
        "associate_id must be a person's id, a whole number, not 'Muster AG'; create a new "
        "person with create_person (over MCP, the tool cashctrl_create_person) first. "
        "Nothing was sent."
    )
    with pytest.raises(InvalidRequestError) as raised:
        tasks_write.update_order_status(DEMO, [], status_id=0)
    assert str(raised.value) == (
        "ids takes a list of at least one order id, e.g. [20], not []. Nothing was sent."
    )
    custom: dict[str, Any] = {"colour": "blue", "customField1": 3}
    with pytest.raises(InvalidRequestError) as raised:
        tasks_write.create_person(DEMO, last_name="Muster", custom=custom)
    assert str(raised.value) == (
        "custom: 'colour' is not a custom field name; upstream names them customField<ID>, "
        "e.g. customField1. Nothing was sent."
    )
    assert not respx_mock.calls


def test_an_updates_own_values_are_refused_before_its_read(respx_mock: respx.MockRouter) -> None:
    """The values a call gives are encoded before the record is read, so nothing is sent."""
    item = {"account_id": 42, "name": "Stuhl", "unit_price": Decimal("0.1000000000000000000001")}
    with pytest.raises(InvalidRequestError) as raised:
        tasks_write.update_order(DEMO, ORDER, items=[item])  # type: ignore[list-item]
    assert str(raised.value) == (
        "0.1000000000000000000001 has more digits than a JSON number carries; round it. "
        "Nothing was sent."
    )
    assert not respx_mock.calls


def test_a_refusal_after_the_read_names_the_first_problem_and_the_read(
    respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    """The recorded order changed in memory to hold two lists the update cannot carry."""
    body = recorded_read(fixtures_dir, "order_read", "for_update")
    body["data"]["attachments"] = [{"fileId": 3}]
    body["data"]["items"][0]["allocations"] = [{"share": 1, "toCostCenterId": 2}]
    read = serve_read(respx_mock, "order/read.json", body)
    write = respx_mock.post(f"{BASE}/order/update.json")
    with pytest.raises(InvalidRequestError) as raised:
        tasks_write.update_order(DEMO, ORDER, description="x", confirm=True)
    assert str(raised.value) == (
        "the order holds attachments, never observed filled, which the update cannot send "
        "back as stored, and upstream would empty it; pass attachments to replace it, or "
        "clear it, or change the record in CashCtrl. The order was read and nothing was "
        "written."
    )
    assert (read.call_count, write.called) == (1, False)


def test_stored_custom_values_are_refused_as_read() -> None:
    """The stored XML comes from the record's read: its refusal says so.

    The stored value is an input of the test, not an answer from CashCtrl: a form that
    ``journal.md`` does not document for ``custom``, which no read was recorded holding.
    """
    with pytest.raises(InvalidRequestError) as raised:
        merge_custom("plain text", {"customField1": "y"})
    assert str(raised.value) == (
        "custom: the record's stored custom field values are not <values> with one text "
        "element per field, so they cannot be carried over. The record was read and nothing "
        "was written."
    )


def test_delete_journal_entry_previews_the_entry_it_would_delete(
    replay_fixture: ReplayFixture,
) -> None:
    read = replay_fixture("journal_read", "for_update")
    result = tasks_write.delete_journal_entry(DEMO, JOURNAL_ENTRY)
    assert read.call_count == 1
    preview = result.data
    assert isinstance(preview, WritePreview)
    assert preview.payload == {"ids": str(JOURNAL_ENTRY)}
    assert isinstance(preview.before, JournalEntryDetailProjection)
    assert preview.before.id == JOURNAL_ENTRY
    assert preview.changes is None


def test_delete_journal_entry_with_confirm_reads_then_deletes(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    """The read the preview makes, made again: the booked-entry check needs the record."""
    read = replay_fixture("journal_read", "for_update")
    route = replay_fixture("journal_delete", "ok")
    result = tasks_write.delete_journal_entry(DEMO, JOURNAL_ENTRY, confirm=True)
    assert (read.call_count, route.call_count) == (1, 1)
    assert sent_bodies(route)[-1] == dict(recorded_body(fixtures_dir, "journal_delete", "ok"))
    assert isinstance(result.data, WriteResult)
    assert (result.data.insert_id, result.data.message) == (None, "1 book entry deleted")
    assert result.meta.request == {"org": DEMO, "ids": str(JOURNAL_ENTRY)}


def test_deleting_a_gone_entry_is_refused(replay_fixture: ReplayFixture) -> None:
    """Observed: ``success`` false with a top-level ``message``; a refusal, not a 404.

    The read recorded before the entry was deleted, the delete recorded after it: an
    entry that goes between the confirmed call's read and its delete.
    """
    replay_fixture("journal_read", "for_update")
    replay_fixture("journal_delete", "already_deleted")
    with pytest.raises(RequestRejected) as raised:
        tasks_write.delete_journal_entry(DEMO, JOURNAL_ENTRY, confirm=True)
    assert raised.value.errors == []
    assert raised.value.upstream_message == "This book entry does not exist."
    assert str(raised.value) == (
        "CashCtrl rejected the request: This book entry does not exist. "
        "(POST /api/v1/journal/delete.json)"
    )


@pytest.mark.parametrize("confirm", [False, True])
def test_a_delete_of_an_unknown_id_is_not_found(
    replay_fixture: ReplayFixture, respx_mock: respx.MockRouter, confirm: bool
) -> None:
    """The read refuses it, previewed or confirmed: the delete is never sent."""
    replay_fixture("journal_read", "unknown_id")
    write = respx_mock.post(f"{BASE}/journal/delete.json")
    with pytest.raises(NotFoundError):
        tasks_write.delete_journal_entry(DEMO, 999999999, confirm=confirm)
    assert not write.called


@pytest.mark.parametrize("confirm", [False, True])
@pytest.mark.parametrize("field", ["orderId", "orderBookEntryId", "salaryBookEntryId"], ids=str)
def test_delete_journal_entry_refuses_an_entry_another_module_booked(
    respx_mock: respx.MockRouter, fixtures_dir: Path, field: str, confirm: bool
) -> None:
    """The recorded read with one of the three set, changed in memory: nothing is deleted."""
    body = recorded_read(fixtures_dir, "journal_read", "for_update")
    body["data"][field] = 3
    read = serve_read(respx_mock, "journal/read.json", body)
    write = respx_mock.post(f"{BASE}/journal/delete.json")
    with pytest.raises(
        InvalidRequestError,
        match=f"booked by an order or a salary run \\({field} set\\); upstream documents "
        "that such entries cannot be deleted here",
    ):
        tasks_write.delete_journal_entry(DEMO, JOURNAL_ENTRY, confirm=confirm)
    assert (read.call_count, write.called) == (1, False)


ORDER_BOOKED = 50
"""The entry a seeded purchase order booked, recorded as ``journal_read/order_booked``."""


@pytest.mark.parametrize(
    ("write", "path", "call"),
    [
        (
            "deleted",
            "journal/delete.json",
            lambda: tasks_write.delete_journal_entry(DEMO, ORDER_BOOKED),
        ),
        (
            "updated",
            "journal/update.json",
            lambda: tasks_write.update_journal_entry(DEMO, ORDER_BOOKED, title="x"),
        ),
    ],
    ids=["delete", "update"],
)
def test_a_preview_refuses_an_entry_an_order_booked(
    replay_fixture: ReplayFixture,
    respx_mock: respx.MockRouter,
    write: str,
    path: str,
    call: Callable[[], Any],
) -> None:
    """The recorded read of an entry an order booked, ``journal_read/order_booked``: refused.

    ``orderId`` is set, ``attachmentCount`` is ``null``; without ``confirm`` the delete's
    and the update's read refuses it, and nothing is written.
    """
    read = replay_fixture("journal_read", "order_booked")
    sent = respx_mock.post(f"{BASE}/{path}")
    with pytest.raises(
        InvalidRequestError,
        match=rf"journal entry {ORDER_BOOKED} was booked by an order or a salary run "
        rf"\(orderId set\); upstream documents that such entries cannot be {write} here",
    ):
        call()
    assert (read.call_count, sent.called) == (1, False)


# Persons -----------------------------------------------------------------------------


def create_the_recorded_person(confirm: bool = False) -> Any:
    return tasks_write.create_person(
        DEMO,
        company="xippios-live Fixture GmbH",
        addresses=[
            PersonAddressInput(
                type="MAIN",
                address="Musterstrasse 1",
                zip="8001",
                city="Zürich",
                canton="ZH",
                country="CHE",
            )
        ],
        contacts=[{"type": "EMAIL_WORK", "address": "user@example.com"}],  # type: ignore[list-item]
        is_customer=True,
        nr="xippios-live",
        language="DE",
        confirm=confirm,
    )


def test_create_person_previews_without_a_request(
    respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    result = create_the_recorded_person()
    assert not respx_mock.calls
    assert list(preview_of(result).payload.items()) == recorded_body(
        fixtures_dir, "person_create", "ok"
    )
    assert result.meta.request == {"org": DEMO}


def test_create_person_with_confirm_replays_the_recorded_create(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    route = replay_fixture("person_create", "ok")
    result = create_the_recorded_person(confirm=True)
    assert sent_bodies(route)[-1] == dict(recorded_body(fixtures_dir, "person_create", "ok"))
    assert isinstance(result.data, WriteResult)
    assert (result.data.insert_id, result.data.message) == (PERSON, "Person saved")
    assert result.meta.tenant == DEMO


def test_update_person_previews_the_whole_record_after_one_read(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    read = replay_fixture("person_read", "for_update")
    result = tasks_write.update_person(DEMO, PERSON, company="xippios-live Fixture AG")
    assert read.call_count == 1
    preview = result.data
    assert isinstance(preview, WritePreview)
    assert list(preview.payload.items()) == recorded_body(fixtures_dir, "person_update", "ok")
    assert preview.changes == {"company": "xippios-live Fixture AG"}
    assert isinstance(preview.before, PersonDetailProjection)
    assert preview.before.company == "xippios-live Fixture GmbH"
    assert preview.before.addresses[0].city == "Zürich", "the umlaut came back as sent"


def test_update_person_with_confirm_reads_then_sends_the_whole_record(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    replay_fixture("person_read", "for_update")
    update = replay_fixture("person_update", "ok")
    result = tasks_write.update_person(
        DEMO, PERSON, company="xippios-live Fixture AG", confirm=True
    )
    assert sent_bodies(update)[-1] == dict(recorded_body(fixtures_dir, "person_update", "ok"))
    assert isinstance(result.data, WriteResult)
    assert (result.data.insert_id, result.data.message) == (PERSON, "Person saved")


def test_update_person_refuses_a_person_without_company_or_name(
    respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    """The recorded read without ``company``, changed in memory: nothing is written."""
    body = recorded_read(fixtures_dir, "person_read", "for_update")
    del body["data"]["company"]
    serve_read(respx_mock, "person/read.json", body)
    write = respx_mock.post(f"{BASE}/person/update.json")
    with pytest.raises(InvalidRequestError, match="gives no company, firstName, lastName"):
        tasks_write.update_person(DEMO, PERSON, department="x", confirm=True)
    assert not write.called
    tasks_write.update_person(DEMO, PERSON, last_name="Muster")


@pytest.mark.parametrize(
    ("field", "stored", "parameter"),
    [
        ("children", [{"name": "Anna"}], "children"),
        ("servicePeriods", [{"dateEntry": "2020-01-01"}], "service_periods"),
        ("insuranceContracts", [{"typeId": 1}], "insurance_contracts"),
        ("attachments", [{"fileId": 3}], "attachments"),
        ("certificateValuesMap", {"F": True}, "certificate_values"),
    ],
)
def test_update_person_refuses_stored_lists_it_cannot_carry(
    respx_mock: respx.MockRouter, fixtures_dir: Path, field: str, stored: Any, parameter: str
) -> None:
    """Changed in memory: these were only ever seen empty, so their shape is unknown."""
    body = recorded_read(fixtures_dir, "person_read", "for_update")
    body["data"][field] = stored
    serve_read(respx_mock, "person/read.json", body)
    with pytest.raises(InvalidRequestError, match=f"holds {parameter},"):
        tasks_write.update_person(DEMO, PERSON, department="x")


@pytest.mark.parametrize(
    ("where", "change", "message"),
    [
        ("addresses", {"titleId": 1}, "addresses, one with a titleId"),
        ("contacts", {"purpose": "INVOICE"}, "contacts, one with a purpose"),
    ],
)
def test_update_person_refuses_undocumented_stored_keys(
    respx_mock: respx.MockRouter,
    fixtures_dir: Path,
    where: str,
    change: dict[str, Any],
    message: str,
) -> None:
    """An address's ``titleId`` is stored and read back, a contact's ``purpose`` is not
    (``docs/upstream/OBSERVED.md``); neither is in its table, so neither can be sent back."""
    body = recorded_read(fixtures_dir, "person_read", "for_update")
    body["data"][where][0].update(change)
    serve_read(respx_mock, "person/read.json", body)
    with pytest.raises(InvalidRequestError, match=message):
        tasks_write.update_person(DEMO, PERSON, department="x")
    replaced = tasks_write.update_person(DEMO, PERSON, clear=[where])
    assert where not in preview_of(replaced).payload


@pytest.mark.parametrize(
    ("role", "unknown"),
    [("isEmployee", ["user_id"]), ("isInsurance", ["insurance_nr", "insurance_member_nr"])],
)
def test_update_person_refuses_fields_whose_absence_is_unknown(
    respx_mock: respx.MockRouter, fixtures_dir: Path, role: str, unknown: list[str]
) -> None:
    """An employee's ``userId`` and an insurance's numbers were never seen come back."""
    body = recorded_read(fixtures_dir, "person_read", "for_update")
    body["data"][role] = True
    serve_read(respx_mock, "person/read.json", body)
    write = respx_mock.post(f"{BASE}/person/update.json")
    with pytest.raises(InvalidRequestError, match=f"read shows no {unknown[0]};"):
        tasks_write.update_person(DEMO, PERSON, department="x", confirm=True)
    assert not write.called
    cleared = preview_of(tasks_write.update_person(DEMO, PERSON, department="x", clear=unknown))
    assert cleared.changes == {"department": "x", **{PERSON_NAMES[n]: "" for n in unknown}}
    values: dict[str, Any] = dict.fromkeys(unknown, "1")
    given = tasks_write.update_person(DEMO, PERSON, **values)
    assert preview_of(given).payload[PERSON_NAMES[unknown[0]]] == "1"


PERSON_NAMES = {
    "user_id": "userId",
    "insurance_nr": "insuranceNr",
    "insurance_member_nr": "insuranceMemberNr",
}


def test_update_person_clears_and_validates_clear(
    respx_mock: respx.MockRouter, replay_fixture: ReplayFixture
) -> None:
    with pytest.raises(InvalidRequestError, match=r"clear: 'id' is not an update\.json parameter"):
        tasks_write.update_person(DEMO, PERSON, clear=["id"])
    with pytest.raises(InvalidRequestError, match="'nr' is both changed and cleared"):
        tasks_write.update_person(DEMO, PERSON, nr="x", clear=["nr"])
    assert not respx_mock.calls
    replay_fixture("person_read", "for_update")
    preview = preview_of(tasks_write.update_person(DEMO, PERSON, clear=["nr", "contacts"]))
    assert "nr" not in preview.payload
    assert "contacts" not in preview.payload
    assert preview.changes == {"nr": "", "contacts": "[]"}


def test_clearing_a_flag_sends_false(
    respx_mock: respx.MockRouter, replay_fixture: ReplayFixture
) -> None:
    """Clearing a yes/no value means ``false``: the payload sends it, ``changes`` shows it.

    The recorded person is a customer (``isCustomer`` true) and not inactive; the
    confirmed call is answered by the recorded ``person_update/ok``, served for another
    form in a test that asserts only what was sent (conventions §10, kind 3).
    """
    replay_fixture("person_read", "for_update")
    preview = preview_of(
        tasks_write.update_person(DEMO, PERSON, clear=["is_customer", "is_inactive"])
    )
    assert (preview.payload["isCustomer"], preview.payload["isInactive"]) == ("false", "false")
    assert preview.changes == {"isCustomer": "false", "isInactive": "false"}
    assert preview.payload["isVendor"] == "false", "a flag not cleared is carried over"
    write = replay_fixture("person_update", "ok")
    tasks_write.update_person(DEMO, PERSON, clear=["is_customer"], confirm=True)
    assert sent_bodies(write)[-1]["isCustomer"] == "false"
    assert sent_bodies(write)[-1] == dict(
        preview_of(tasks_write.update_person(DEMO, PERSON, clear=["is_customer"])).payload
    )


UPDATE_TABLES: dict[str, dict[str, str]] = {
    "update_journal_entry": tasks_write.JOURNAL_UPDATE,
    "update_person": tasks_write.PERSON_UPDATE,
    "update_order": tasks_write.ORDER_UPDATE,
    "update_order_book_entry": tasks_write.BOOK_ENTRY_UPDATE,
}
"""Each update task's table of the parameters its ``update.json`` documents."""
UPDATES = [getattr(tasks_write, name) for name in UPDATE_TABLES]
NUMBERED = [
    getattr(tasks_write, name)
    for name, table in UPDATE_TABLES.items()
    if "sequence_number_id" in table
]
"""The updates whose ``update.json`` documents ``sequenceNumberId``; a book entry's does not."""


@pytest.mark.parametrize("task", NUMBERED, ids=lambda t: t.__name__)
def test_clearing_a_parameter_that_is_never_sent_is_refused(
    respx_mock: respx.MockRouter, task: Callable[..., Any]
) -> None:
    """``sequence_number_id`` is sent only when given; a clear of it would be a no-op."""
    with pytest.raises(InvalidRequestError) as raised:
        task(DEMO, 1, clear=["sequence_number_id"])
    assert str(raised.value).endswith(
        "would change nothing: drop it from clear. Nothing was sent."
    ), "the refusal says what to do"
    assert not respx_mock.calls


@pytest.mark.parametrize("task", UPDATES, ids=lambda t: t.__name__)
def test_every_boolean_update_parameter_is_a_flag(task: Callable[..., Any]) -> None:
    """``_FLAGS`` holds every ``bool | None`` parameter of an update task, ``confirm`` aside."""
    facade: Any = task
    hints = typing.get_type_hints(facade.async_fn)
    booleans = {name for name, hint in hints.items() if hint == bool | None}
    assert booleans <= tasks_write._FLAGS
    table = UPDATE_TABLES[task.__name__]
    assert tasks_write._FLAGS & set(table) == booleans
    assert tasks_write._FLAGS.issubset(set().union(*UPDATE_TABLES.values()))


def test_every_update_task_has_a_table() -> None:
    """The write tasks named ``update_*`` are exactly those with a table here, but one.

    ``update_order_status`` calls ``order/update_status.json``, no ``update.json``: it
    sends the ids and the status it is given, no record to read and merge.
    """
    updates = {name for name in tasks_write.__all__ if name.startswith("update_")}
    assert updates - {"update_order_status"} == set(UPDATE_TABLES)


def test_the_update_takes_every_documented_parameter_but_the_unsent_from_the_record(
    fixtures_dir: Path,
) -> None:
    """``_UNSENT`` is exactly what an update neither derives nor blocks on, per resource."""
    entry = JournalEntryDetail.model_validate(
        recorded_read(fixtures_dir, "journal_read", "for_update")["data"]
    )
    values, stored = tasks_write._journal_values(entry)
    assert set(tasks_write.JOURNAL_UPDATE) - set(values) - set(stored) == set(tasks_write._UNSENT)
    person = PersonDetail.model_validate(
        recorded_read(fixtures_dir, "person_read", "for_update")["data"]
    )
    person_values, person_stored, _ = tasks_write._person_values(person)
    assert set(tasks_write.PERSON_UPDATE) - set(person_values) - set(person_stored) == set(
        tasks_write._UNSENT
    )
    order = OrderDetail.model_validate(
        recorded_read(fixtures_dir, "order_read", "for_update")["data"]
    )
    order_values, order_stored = tasks_write._order_values(order)
    assert set(tasks_write.ORDER_UPDATE) - set(order_values) - set(order_stored) == set(
        tasks_write._UNSENT
    )
    book_entry = OrderBookEntry.model_validate(
        recorded_read(fixtures_dir, "order_bookentry_read", "generated")["data"]
    )
    entry_values, entry_stored = tasks_write._book_entry_values(book_entry)
    assert set(tasks_write.BOOK_ENTRY_UPDATE) == set(entry_values), "nothing it cannot derive"
    assert set(entry_stored) == {"allocations"}, "not an update parameter, so never sent"


def test_update_person_refuses_an_address_it_cannot_carry(
    respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    """An address type outside the documented value set, changed in memory."""
    body = recorded_read(fixtures_dir, "person_read", "for_update")
    body["data"]["addresses"][0]["type"] = "SUMMER_HOUSE"
    serve_read(respx_mock, "person/read.json", body)
    with pytest.raises(InvalidRequestError, match="holds addresses,"):
        tasks_write.update_person(DEMO, PERSON, department="x")
    given = tasks_write.update_person(DEMO, PERSON, addresses=[{"type": "MAIN", "city": "Bern"}])  # type: ignore[list-item]
    assert preview_of(given).payload["addresses"] == '[{"type":"MAIN","city":"Bern"}]'


def test_delete_person_previews_then_deletes(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    replay_fixture("person_read", "for_update")
    preview = tasks_write.delete_person(DEMO, PERSON).data
    assert isinstance(preview, WritePreview)
    assert isinstance(preview.before, PersonDetailProjection)
    assert (preview.before.id, preview.payload) == (PERSON, {"ids": str(PERSON)})
    route = replay_fixture("person_delete", "ok")
    result = tasks_write.delete_person(DEMO, PERSON, confirm=True)
    assert sent_bodies(route)[-1] == dict(recorded_body(fixtures_dir, "person_delete", "ok"))
    assert isinstance(result.data, WriteResult)
    assert result.data.message == "1 person deleted"


def test_update_and_delete_person_read_a_person_whose_count_is_left_out(
    respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    """The recorded read without ``attachmentCount``, changed in memory, as a person's read
    leaves out a ``null`` (https://github.com/xippios/sdk-cashctrl/issues/200): both previews
    read the person, and the update's payload is the one recorded, since the count is no
    parameter of the update."""
    body = recorded_read(fixtures_dir, "person_read", "for_update")
    del body["data"]["attachmentCount"]
    serve_read(respx_mock, "person/read.json", body)
    update = preview_of(tasks_write.update_person(DEMO, PERSON, company="xippios-live Fixture AG"))
    assert list(update.payload.items()) == recorded_body(fixtures_dir, "person_update", "ok")
    assert isinstance(update.before, PersonDetailProjection)
    assert update.before.attachment_count is None
    delete = preview_of(tasks_write.delete_person(DEMO, PERSON))
    assert isinstance(delete.before, PersonDetailProjection)
    assert (delete.before.id, delete.before.attachment_count) == (PERSON, None)


SSN = "756.0000.0000.00"
"""A made-up social security number: tests only, never sent anywhere."""
IBAN = "CH00 TEST 0000 0000 0000 0"
"""A made-up IBAN: tests only, never sent anywhere."""


def test_create_person_never_echoes_ssn_or_iban(replay_fixture: ReplayFixture) -> None:
    """The values go upstream, but neither the preview nor ``meta.request`` shows them.

    The personal identifiers stay out of every result (sdk-core ADR-0017).

    The confirmed call is answered by the recorded ``person_create/ok``, served for a form
    with the values a fixture never carries, in a test that asserts only what was sent
    (conventions §10, kind 3).
    """
    arguments: dict[str, Any] = {
        "company": "xippios-live Fixture GmbH",
        "ssn": SSN,
        "bank_accounts": [BankAccountInput(iban=IBAN, type="SALARY", bic="TESTCHZZ")],
    }
    preview = preview_of(tasks_write.create_person(DEMO, **arguments))
    assert preview.payload["ssn"] == "REDACTED"
    assert json.loads(preview.payload["bankAccounts"]) == [
        {"iban": "REDACTED", "type": "SALARY", "bic": "TESTCHZZ"}
    ]
    write = replay_fixture("person_create", "ok")
    result = tasks_write.create_person(DEMO, **arguments, confirm=True)
    sent = sent_bodies(write)[-1]
    assert sent["ssn"] == SSN, "upstream receives the value"
    assert json.loads(sent["bankAccounts"])[0]["iban"] == IBAN
    assert result.meta.request["ssn"] == "REDACTED"
    assert json.loads(result.meta.request["bankAccounts"])[0]["iban"] == "REDACTED"
    shown = result.model_dump_json() + preview.model_dump_json()
    assert SSN not in shown
    assert IBAN not in shown


def test_update_person_shows_no_stored_or_given_ssn(
    respx_mock: respx.MockRouter, replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    """The recorded read with an ``ssn``, changed in memory: the update sends it back.

    The preview's ``payload`` and ``changes`` show ``REDACTED`` and its ``before`` has no
    ``ssn``; a cleared ``ssn`` shows as empty, which reveals nothing. The confirmed call is
    answered by the recorded ``person_update/ok``, served for another form in a test that
    asserts only what was sent (conventions §10, kind 3).
    """
    body = recorded_read(fixtures_dir, "person_read", "for_update")
    body["data"]["ssn"] = SSN
    serve_read(respx_mock, "person/read.json", body)
    kept = preview_of(tasks_write.update_person(DEMO, PERSON, department="x"))
    assert kept.payload["ssn"] == "REDACTED"
    assert isinstance(kept.before, PersonDetailProjection)
    assert not hasattr(kept.before, "ssn")
    given = preview_of(tasks_write.update_person(DEMO, PERSON, ssn="756.1111.1111.11"))
    assert given.changes == {"ssn": "REDACTED"}
    assert given.payload["ssn"] == "REDACTED"
    cleared = preview_of(tasks_write.update_person(DEMO, PERSON, clear=["ssn"]))
    assert cleared.changes == {"ssn": ""}
    assert "ssn" not in cleared.payload
    write = replay_fixture("person_update", "ok")
    result = tasks_write.update_person(DEMO, PERSON, department="x", confirm=True)
    assert sent_bodies(write)[-1]["ssn"] == SSN, "the stored value is carried over"
    assert result.meta.request["ssn"] == "REDACTED"


def test_a_previewed_record_leaves_out_ssn_and_iban(
    respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    """Changed in memory: a stored ``ssn`` and bank account stay out of ``before``."""
    body = recorded_read(fixtures_dir, "person_read", "for_update")
    body["data"]["ssn"] = SSN
    body["data"]["bankAccounts"] = [{"iban": IBAN, "type": "DEFAULT"}]
    serve_read(respx_mock, "person/read.json", body)
    preview = preview_of(tasks_write.delete_person(DEMO, PERSON))
    assert isinstance(preview.before, PersonDetailProjection)
    assert [a.model_dump(exclude_none=True) for a in preview.before.bank_accounts] == [
        {"type": "DEFAULT"}
    ]
    assert SSN not in preview.model_dump_json()
    assert IBAN not in preview.model_dump_json()


def test_update_person_never_echoes_a_given_iban(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    """sdk-core ADR-0017: an ``iban`` given to ``update_person`` goes upstream, never into a result.

    The recorded read the update starts from, and for the confirmed call the recorded
    update's answer: a replay never matches the request body, so the form asserted here
    is the one the task sent, with the made-up value no fixture carries (conventions §10,
    kind 3).
    """
    accounts = [BankAccountInput(iban=IBAN, type="DEFAULT", bic="TESTCHZZ")]
    shown = [{"iban": "REDACTED", "type": "DEFAULT", "bic": "TESTCHZZ"}]
    read = replay_fixture("person_read", "for_update")
    preview = preview_of(tasks_write.update_person(DEMO, PERSON, bank_accounts=accounts))
    assert preview.changes is not None
    assert set(preview.changes) == {"bankAccounts"}
    assert json.loads(preview.changes["bankAccounts"]) == shown
    assert json.loads(preview.payload["bankAccounts"]) == shown
    update = replay_fixture("person_update", "ok")
    result = tasks_write.update_person(DEMO, PERSON, bank_accounts=accounts, confirm=True)
    assert read.call_count == 2, "the confirmed call reads again"
    sent = sent_bodies(update)[-1]
    assert json.loads(sent["bankAccounts"]) == [
        {"iban": IBAN, "type": "DEFAULT", "bic": "TESTCHZZ"}
    ], "upstream receives the value"
    assert isinstance(result.data, WriteResult)
    assert (result.data.insert_id, result.data.message) == (PERSON, "Person saved")
    assert json.loads(result.meta.request["bankAccounts"]) == shown
    assert IBAN not in result.model_dump_json() + preview.model_dump_json()


def test_update_person_carries_its_bank_accounts_back(
    respx_mock: respx.MockRouter, replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    """The recorded read given two bank accounts in memory: the update sends them back.

    Each goes back under the keys the ``bankAccounts`` table documents, its ``iban`` to
    upstream as stored and as ``REDACTED`` in what a result shows (sdk-core ADR-0017). The
    confirmed call is answered by the recorded ``person_update/ok``, served for another form
    in a test that asserts only what was sent (conventions §10, kind 3).
    """
    stored = [
        {"iban": IBAN, "type": "DEFAULT", "bic": "TESTCHZZ"},
        {"iban": IBAN, "type": "SALARY", "notes": "Lohn"},
    ]
    body = recorded_read(fixtures_dir, "person_read", "for_update")
    body["data"]["bankAccounts"] = stored
    serve_read(respx_mock, "person/read.json", body)
    preview = preview_of(tasks_write.update_person(DEMO, PERSON, notes="x"))
    assert json.loads(preview.payload["bankAccounts"]) == [
        {"iban": "REDACTED", "type": "DEFAULT", "bic": "TESTCHZZ"},
        {"iban": "REDACTED", "type": "SALARY", "notes": "Lohn"},
    ]
    assert preview.changes == {"notes": "x"}
    write = replay_fixture("person_update", "ok")
    result = tasks_write.update_person(DEMO, PERSON, notes="x", confirm=True)
    assert json.loads(sent_bodies(write)[-1]["bankAccounts"]) == stored, "the iban as stored"
    assert IBAN not in result.model_dump_json() + preview.model_dump_json()


@pytest.mark.parametrize(
    "stored",
    [
        [{"iban": IBAN}],
        [{"type": "DEFAULT"}],
        [{"iban": IBAN, "type": "DEFAULT", "currencyId": 2}],
    ],
    ids=["no-type", "no-iban", "with-a-currency"],
)
def test_update_person_refuses_a_bank_account_it_cannot_carry(
    respx_mock: respx.MockRouter, fixtures_dir: Path, stored: list[Any]
) -> None:
    """Changed in memory: an account the update cannot send back as stored is not guessed.

    A currency was only seen ``null`` and the ``bankAccounts`` table cannot send one.
    """
    body = recorded_read(fixtures_dir, "person_read", "for_update")
    body["data"]["bankAccounts"] = stored
    serve_read(respx_mock, "person/read.json", body)
    write = respx_mock.post(f"{BASE}/person/update.json")
    with pytest.raises(
        InvalidRequestError,
        match="holds bank_accounts, one outside the documented keys or value sets",
    ) as raised:
        tasks_write.update_person(DEMO, PERSON, department="x", confirm=True)
    assert "pass bank_accounts to replace it" in str(raised.value)
    assert not write.called
    assert IBAN not in str(raised.value)
    cleared = preview_of(tasks_write.update_person(DEMO, PERSON, clear=["bank_accounts"]))
    assert "bankAccounts" not in cleared.payload


@pytest.mark.parametrize(
    "stored",
    [[{"iban": IBAN, "type": "SAVINGS"}], [IBAN]],
    ids=["type-outside-the-value-set", "not-an-object"],
)
def test_a_bank_account_the_read_model_refuses_writes_nothing(
    respx_mock: respx.MockRouter, fixtures_dir: Path, stored: list[Any]
) -> None:
    """Changed in memory: the read itself is refused, before any write, the value unnamed."""
    body = recorded_read(fixtures_dir, "person_read", "for_update")
    body["data"]["bankAccounts"] = stored
    serve_read(respx_mock, "person/read.json", body)
    write = respx_mock.post(f"{BASE}/person/update.json")
    with pytest.raises(CoreValidationError) as raised:
        tasks_write.update_person(DEMO, PERSON, department="x", confirm=True)
    assert not write.called
    assert IBAN not in str(raised.value)


def test_a_shown_iban_is_redacted_whatever_the_case_of_its_key() -> None:
    """The key of an item of ``bankAccounts`` is matched in any case, as the projection's.

    ``BankAccountInput`` sends ``iban`` only, so this goes to ``_shown`` directly.
    """
    sent = json_text(
        [
            {"IBAN": IBAN, "type": "DEFAULT"},
            {"Iban": IBAN, "type": "SALARY"},
            {"iban": "", "type": "OTHER"},
        ]
    )
    shown = tasks_write._shown({"bankAccounts": sent, "company": "x"})
    assert json.loads(shown["bankAccounts"]) == [
        {"IBAN": "REDACTED", "type": "DEFAULT"},
        {"Iban": "REDACTED", "type": "SALARY"},
        {"iban": "", "type": "OTHER"},
    ]
    assert shown["company"] == "x"
    assert IBAN not in json.dumps(shown)


# Orders ------------------------------------------------------------------------------


def create_the_recorded_order(confirm: bool = False) -> Any:
    return tasks_write.create_order(
        DEMO,
        associate_id=7,
        category_id=4,
        date=DAY,
        nr="xippios-live",
        description="xippios-live fixture",
        language="DE",
        items=[
            OrderItemInput(
                account_id=42,
                name="xippios-live item",
                unit_price=Decimal("100.00"),
                quantity=Decimal(1),
                tax_id=9,
            )
        ],
        confirm=confirm,
    )


def test_create_order_previews_without_a_request(
    respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    result = create_the_recorded_order()
    assert not respx_mock.calls
    assert list(preview_of(result).payload.items()) == recorded_body(
        fixtures_dir, "order_create", "ok"
    )


def test_create_order_with_confirm_replays_the_recorded_create(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    route = replay_fixture("order_create", "ok")
    result = create_the_recorded_order(confirm=True)
    assert sent_bodies(route)[-1] == dict(recorded_body(fixtures_dir, "order_create", "ok"))
    assert isinstance(result.data, WriteResult)
    assert (result.data.insert_id, result.data.message) == (ORDER, "Rechnung saved")
    assert result.meta.endpoint == "order/create.json"


def test_create_order_sends_several_partners_comma_separated(respx_mock: respx.MockRouter) -> None:
    result = tasks_write.create_order(DEMO, associate_id=[7, 8], category_id=4, date=DAY)
    assert preview_of(result).payload == {
        "associateId": "7,8",
        "categoryId": "4",
        "date": "2026-10-24",
    }
    with pytest.raises(InvalidRequestError, match="associate_id takes a person's id"):
        tasks_write.create_order(DEMO, associate_id=[], category_id=4, date=DAY)
    assert not respx_mock.calls


def update_the_recorded_order(confirm: bool = False) -> Any:
    """The update recorded on 2026-10-27: two header fields changed, no ``items`` given."""
    return tasks_write.update_order(
        DEMO,
        ORDER,
        description="xippios-live fixture updated",
        due_days=30,
        confirm=confirm,
    )


def test_update_order_previews_the_whole_order_after_one_read(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    read = replay_fixture("order_read", "for_update")
    result = update_the_recorded_order()
    assert read.call_count == 1, "one read, never a write"
    preview = preview_of(result)
    assert preview.endpoint == "order/update.json"
    assert list(preview.payload.items()) == recorded_body(fixtures_dir, "order_update", "ok")
    assert preview.changes == {"description": "xippios-live fixture updated", "dueDays": "30"}
    assert isinstance(preview.before, OrderDetailProjection), "get_order's, without hash"
    assert (preview.before.id, preview.before.description, preview.before.due_days) == (
        ORDER,
        "xippios-live fixture",
        None,
    )
    assert result.meta.endpoint == "order/update.json"
    assert (result.meta.tenant, result.meta.request) == (DEMO, {"org": DEMO})


def test_update_order_with_confirm_reads_then_sends_the_whole_order(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    read = replay_fixture("order_read", "for_update")
    update = replay_fixture("order_update", "ok")
    result = update_the_recorded_order(confirm=True)
    assert (read.call_count, update.call_count) == (1, 1)
    sent = update.calls.last.request
    assert sent.headers["Content-Type"] == FORM_CONTENT_TYPE
    assert sent_bodies(update)[-1] == dict(recorded_body(fixtures_dir, "order_update", "ok"))
    written = result.data
    assert isinstance(written, WriteResult)
    assert (written.performed, written.insert_id, written.message) == (
        True,
        ORDER,
        "Rechnung saved",
    ), "an update answers the order's own id"
    assert result.meta.request == {
        "org": DEMO,
        **dict(recorded_body(fixtures_dir, "order_update", "ok")),
    }


ITEM_KEYS = frozenset(OrderItemInput.model_fields)
"""The keys the items table documents, by task name: what an update carries back."""


def test_update_order_carries_the_items_back_unchanged(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    """The items the update sent are the stored ones, and the read after it shows them so.

    ``order_read/after_update`` was recorded right after the update: every field of the
    item is as before, the computed totals included, but its ``id``: upstream stores the
    items an update sends anew (26 became 27).
    """
    replay_fixture("order_read", "for_update")
    payload = preview_of(update_the_recorded_order()).payload
    before = OrderDetail.model_validate(
        recorded_read(fixtures_dir, "order_read", "for_update")["data"]
    )
    after = OrderDetail.model_validate(
        recorded_read(fixtures_dir, "order_read", "after_update")["data"]
    )
    assert json.loads(payload["items"]) == [
        {
            "accountId": 42,
            "name": "xippios-live item",
            "unitPrice": 100,
            "quantity": 1,
            "taxId": 9,
            "type": "ARTICLE",
        }
    ], "the stored item under the table's keys, none of the computed ones"
    assert [item.model_dump(exclude={"id"}) for item in after.items] == [
        item.model_dump(exclude={"id"}) for item in before.items
    ]
    assert ([i.id for i in before.items], [i.id for i in after.items]) == ([26], [27])
    assert (after.description, after.due_days) == ("xippios-live fixture updated", 30)
    assert (after.sub_total, after.tax, after.total) == (
        before.sub_total,
        before.tax,
        before.total,
    )
    assert after.status_id == before.status_id, "statusId sent back as stored"


def test_update_order_carries_the_allocations_of_its_items(
    respx_mock: respx.MockRouter, replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    """The recorded order's item given two allocations in memory: the update sends them back.

    The confirmed call is answered by the recorded ``order_update/ok``, served for another
    form in a test that asserts only what was sent (conventions §10, kind 3).
    """
    body = recorded_read(fixtures_dir, "order_read", "for_update")
    body["data"]["items"][0]["allocations"] = ALLOCATIONS
    serve_read(respx_mock, "order/read.json", body)
    preview = preview_of(tasks_write.update_order(DEMO, ORDER, description="x"))
    (item,) = json.loads(preview.payload["items"])
    assert item["allocations"] == ALLOCATIONS
    write = replay_fixture("order_update", "ok")
    tasks_write.update_order(DEMO, ORDER, description="x", confirm=True)
    (sent,) = json.loads(sent_bodies(write)[-1]["items"])
    assert sent["allocations"] == ALLOCATIONS


def test_update_order_replaces_the_items_when_given(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    replay_fixture("order_read", "for_update")
    items: list[Any] = [
        OrderItemInput(account_id=42, name="xippios-live chair", unit_price=Decimal("172.32")),
        {"account_id": 42, "name": "xippios-live desk", "unit_price": 680, "quantity": 2},
    ]
    preview = preview_of(tasks_write.update_order(DEMO, ORDER, items=items))
    sent = (
        '[{"accountId":42,"name":"xippios-live chair","unitPrice":172.32},'
        '{"accountId":42,"name":"xippios-live desk","unitPrice":680,"quantity":2}]'
    )
    assert preview.payload["items"] == sent
    assert preview.changes == {"items": sent}
    recorded = dict(recorded_body(fixtures_dir, "order_update", "ok"))
    stored = {name: value for name, value in recorded.items() if name not in ("items", "dueDays")}
    assert {name: value for name, value in preview.payload.items() if name != "items"} == {
        **stored,
        "description": "xippios-live fixture",
    }, "every other field as stored: the recorded update without its two changes"


def test_update_order_clears_items_flags_and_text(replay_fixture: ReplayFixture) -> None:
    replay_fixture("order_read", "for_update")
    preview = preview_of(
        tasks_write.update_order(
            DEMO, ORDER, clear=["items", "is_display_item_gross", "notes", "description"]
        )
    )
    assert "items" not in preview.payload, "left out: upstream empties what is left out"
    assert "description" not in preview.payload
    assert preview.payload["isDisplayItemGross"] == "false"
    assert preview.changes == {
        "items": "[]",
        "isDisplayItemGross": "false",
        "notes": "",
        "description": "",
    }
    emptied = preview_of(tasks_write.update_order(DEMO, ORDER, items=[]))
    assert "items" not in emptied.payload
    assert emptied.changes == {"items": "[]"}, "an empty list given is shown"


def test_update_order_keeps_the_stored_custom_values(
    respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    """The recorded read with custom values, changed in memory."""
    body = recorded_read(fixtures_dir, "order_read", "for_update")
    stored = (
        "<values><customField3>A-17</customField3><customField4>B &amp; C</customField4></values>"
    )
    body["data"]["custom"] = stored
    serve_read(respx_mock, "order/read.json", body)
    untouched = tasks_write.update_order(DEMO, ORDER, description="x")
    assert preview_of(untouched).payload["custom"] == stored, "sent back as stored, unparsed"
    changed = tasks_write.update_order(DEMO, ORDER, custom={"customField3": "A-18"})
    assert preview_of(changed).payload["custom"] == (
        "<values><customField3>A-18</customField3><customField4>B &amp; C</customField4></values>"
    )
    assert preview_of(changed).changes == {
        "custom": "<values><customField3>A-18</customField3></values>"
    }
    cleared = tasks_write.update_order(DEMO, ORDER, clear=["custom"])
    assert "custom" not in preview_of(cleared).payload
    assert preview_of(cleared).changes == {"custom": ""}


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            lambda data: data.update(attachments=[{"fileId": 3}]),
            "holds attachments, never observed filled",
        ),
        (
            lambda data: data["items"][0].update(allocations=[{"share": 1}]),
            "holds items, one with allocations outside the documented keys or value sets",
        ),
        (
            lambda data: data["items"][0].update(attachments=[{"fileId": 3}]),
            "holds items, one with attachments, a key the items table does not document",
        ),
        (
            lambda data: data["items"][0].update(isOptional=True, optional=True),
            "holds items, one marked optional, a key the items table does not document",
        ),
        (
            lambda data: data["items"][0].update(accountId=None),
            "holds items, one outside the documented value sets or without its account",
        ),
        (
            lambda data: data["items"][0].update(type="BUNDLE"),
            "holds items, one outside the documented value sets",
        ),
    ],
    ids=[
        "attachments",
        "item-allocations",
        "item-attachments",
        "item-optional",
        "item-without-account",
        "item-type",
    ],
)
def test_update_order_refuses_what_it_cannot_carry(
    respx_mock: respx.MockRouter,
    fixtures_dir: Path,
    change: Callable[[dict[str, Any]], None],
    message: str,
) -> None:
    """The recorded read changed in memory: nothing is written, unless replaced or cleared."""
    body = recorded_read(fixtures_dir, "order_read", "for_update")
    change(body["data"])
    serve_read(respx_mock, "order/read.json", body)
    write = respx_mock.post(f"{BASE}/order/update.json")
    with pytest.raises(InvalidRequestError, match=re.escape(message)) as raised:
        tasks_write.update_order(DEMO, ORDER, description="x", confirm=True)
    assert str(raised.value).endswith(". The order was read and nothing was written.")
    assert not write.called
    parameter = "attachments" if "holds attachments" in message else "items"
    assert f"pass {parameter} to replace it" in str(raised.value)
    cleared = preview_of(tasks_write.update_order(DEMO, ORDER, clear=[parameter]))
    assert parameter not in cleared.payload
    emptied: dict[str, Any] = {parameter: []}
    replaced = preview_of(tasks_write.update_order(DEMO, ORDER, **emptied))
    assert replaced.changes == {parameter: "[]"}


@pytest.mark.parametrize(
    ("change", "arguments", "missing"),
    [
        (lambda data: data.pop("associateId"), {"description": "x"}, "associateId"),
        (lambda data: None, {"clear": ["associate_id"]}, "associateId"),
        (lambda data: None, {"clear": ["category_id", "date"]}, "categoryId"),
    ],
    ids=["read-without-partner", "partner-cleared", "category-and-date-cleared"],
)
def test_update_order_refuses_an_order_without_a_mandatory_parameter(
    respx_mock: respx.MockRouter,
    fixtures_dir: Path,
    change: Callable[[dict[str, Any]], object],
    arguments: dict[str, Any],
    missing: str,
) -> None:
    """``associateId``, ``categoryId`` and ``date`` are mandatory: given, stored or refused."""
    body = recorded_read(fixtures_dir, "order_read", "for_update")
    change(body["data"])
    serve_read(respx_mock, "order/read.json", body)
    write = respx_mock.post(f"{BASE}/order/update.json")
    with pytest.raises(
        InvalidRequestError, match=f"gives no {missing}, which update.json requires"
    ):
        tasks_write.update_order(DEMO, ORDER, **arguments, confirm=True)
    assert not write.called


def test_update_order_takes_a_partner_the_read_lacks(
    respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    body = recorded_read(fixtures_dir, "order_read", "for_update")
    del body["data"]["associateId"]
    serve_read(respx_mock, "order/read.json", body)
    preview = preview_of(tasks_write.update_order(DEMO, ORDER, associate_id=8))
    assert preview.payload["associateId"] == "8"
    assert preview.changes == {"associateId": "8"}


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"associate_id": "Muster AG"}, "associate_id must be a person's id, a whole number"),
        ({"associate_id": True}, "associate_id must be a person's id"),
        ({"items": [{"name": "x", "unit_price": 1}]}, "items[0].account_id: Field required"),
        ({"items": {"account_id": 42}}, "items takes a list, not dict"),
        ({"language": "de"}, "language must be one of DE, EN, FR, IT"),
        ({"recurrence": "HOURLY"}, "recurrence must be one of MONTHLY"),
        ({"notify_type": "SOMETIMES"}, "notify_type must be one of NONE"),
        ({"description": "x", "clear": ["description"]}, "'description' is both changed"),
        ({"clear": ["dueDays"]}, "clear: 'dueDays' is not an update.json parameter here"),
        ({"clear": ["id"]}, "clear: 'id' is not an update.json parameter here"),
        ({"custom": {"colour": "blue"}}, "'colour' is not a custom field name"),
    ],
)
def test_update_order_refuses_its_arguments_before_any_request(
    respx_mock: respx.MockRouter, arguments: dict[str, Any], message: str
) -> None:
    with pytest.raises(InvalidRequestError, match=re.escape(message)):
        tasks_write.update_order(DEMO, ORDER, **arguments)
    assert not respx_mock.calls


def test_delete_order_previews_the_order_then_deletes(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    """The preview reads a seeded order (``order_read/by_id``): a preview never writes."""
    replay_fixture("order_read", "by_id")
    preview = tasks_write.delete_order(DEMO, 3).data
    assert isinstance(preview, WritePreview)
    assert isinstance(preview.before, OrderDetailProjection)
    assert "hash" not in preview.model_dump()["before"]
    assert (preview.before.nr, preview.payload) == ("RE-2026-103", {"ids": "3"})
    route = replay_fixture("order_delete", "ok")
    result = tasks_write.delete_order(DEMO, ORDER, confirm=True)
    assert sent_bodies(route)[-1] == dict(recorded_body(fixtures_dir, "order_delete", "ok"))
    assert isinstance(result.data, WriteResult)
    assert result.data.message == "1 document deleted"


# A time that no recording shows filled ------------------------------------------------

UNREADABLE_TIME = "0000-00-00 00:00:00.0"
"""A zero date in upstream's printed form, which ``datetime`` cannot read: invented, since no
recording shows an order's ``sent`` and ``downloaded`` or a journal entry's ``imported`` filled
(https://github.com/xippios/sdk-cashctrl/issues/214)."""


@pytest.mark.anyio
async def test_an_order_whose_times_datetime_cannot_read_is_updated_and_previewed(
    respx_mock: respx.MockRouter, replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    """The recorded read, its ``sent`` and ``downloaded`` set in memory to ``UNREADABLE_TIME``
    (conventions §10, kind 4): the update's preview shows them as sent in ``before``, from the
    task and from the tool, and its ``payload`` is the recorded update's, which the confirmed
    call sends; the delete's preview reads the order alike. The confirmed call is answered by
    the recorded ``order_update/ok`` (conventions §10, kind 3)."""
    body = recorded_read(fixtures_dir, "order_read", "for_update")
    body["data"].update(sent=UNREADABLE_TIME, downloaded=UNREADABLE_TIME)
    serve_read(respx_mock, "order/read.json", body)
    preview = preview_of(update_the_recorded_order())
    assert isinstance(preview.before, OrderDetailProjection)
    assert (preview.before.sent, preview.before.downloaded) == (UNREADABLE_TIME, UNREADABLE_TIME)
    assert list(preview.payload.items()) == recorded_body(fixtures_dir, "order_update", "ok")
    arguments = {"org": DEMO, "id": ORDER, "description": "xippios-live fixture updated"}
    payload = await mcp_call(write_server, "cashctrl_update_order", arguments)
    assert payload["data"]["before"]["sent"] == UNREADABLE_TIME
    write = replay_fixture("order_update", "ok")
    update_the_recorded_order(confirm=True)
    assert sent_bodies(write)[-1] == dict(recorded_body(fixtures_dir, "order_update", "ok"))
    deleting = preview_of(tasks_write.delete_order(DEMO, ORDER))
    assert isinstance(deleting.before, OrderDetailProjection)
    assert deleting.before.downloaded == UNREADABLE_TIME


def test_a_journal_entry_whose_import_datetime_cannot_read_is_updated_and_previewed(
    respx_mock: respx.MockRouter, replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    """The recorded read, its ``imported`` set in memory to ``UNREADABLE_TIME`` (conventions
    §10, kind 4): the update's preview shows it as sent in ``before`` and its ``payload`` is the
    recorded update's, which the confirmed call sends; the delete's preview reads the entry
    alike. The confirmed call is answered by the recorded ``journal_update/ok`` (conventions
    §10, kind 3)."""
    body = recorded_read(fixtures_dir, "journal_read", "for_update")
    body["data"]["imported"] = UNREADABLE_TIME
    serve_read(respx_mock, "journal/read.json", body)
    title = "xippios-live fixture updated"
    preview = preview_of(tasks_write.update_journal_entry(DEMO, JOURNAL_ENTRY, title=title))
    assert isinstance(preview.before, JournalEntryDetailProjection)
    assert preview.before.imported == UNREADABLE_TIME
    assert list(preview.payload.items()) == recorded_body(fixtures_dir, "journal_update", "ok")
    write = replay_fixture("journal_update", "ok")
    tasks_write.update_journal_entry(DEMO, JOURNAL_ENTRY, title=title, confirm=True)
    assert sent_bodies(write)[-1] == dict(recorded_body(fixtures_dir, "journal_update", "ok"))
    deleting = preview_of(tasks_write.delete_journal_entry(DEMO, JOURNAL_ENTRY))
    assert isinstance(deleting.before, JournalEntryDetailProjection)
    assert deleting.before.imported == UNREADABLE_TIME


# Stored lists, recorded --------------------------------------------------------------

EXAMPLE_IBAN = "CH9300762011623852957"
"""The IBAN the person 80 was created with: the example for Switzerland that SWIFT's IBAN
Registry publishes, no account's, and an input of the test, not an answer from CashCtrl. Its
fixtures hold ``REDACTED``."""
TO_CENTER_1 = [AllocationInput(share=Decimal(1), to_cost_center_id=1)]

RECORDED_CREATES: dict[str, Callable[[bool], Any]] = {
    "person_create/bank_account": lambda confirm: tasks_write.create_person(
        DEMO,
        company="xippios-live Bank Fixture GmbH",
        is_customer=True,
        language="DE",
        nr="xippios-live",
        bank_accounts=[BankAccountInput(iban=EXAMPLE_IBAN, type="DEFAULT")],
        confirm=confirm,
    ),
    "journal_create/allocations": lambda confirm: tasks_write.create_journal_entry(
        DEMO,
        date_added=DAY,
        amount=Decimal("100.00"),
        debit_id=3,
        credit_id=42,
        tax_id=9,
        title="xippios-live fixture allocations",
        allocations=TO_CENTER_1,
        confirm=confirm,
    ),
    "journal_create/line_allocations": lambda confirm: tasks_write.create_journal_entry(
        DEMO,
        date_added=DAY,
        title="xippios-live fixture line allocations",
        items=[
            JournalItemInput(account_id=3, debit=Decimal(100)),
            JournalItemInput(account_id=42, credit=Decimal(100), allocations=TO_CENTER_1),
        ],
        confirm=confirm,
    ),
    "order_create/item_allocations": lambda confirm: tasks_write.create_order(
        DEMO,
        associate_id=7,
        category_id=4,
        date=DAY,
        nr="xippios-live",
        description="xippios-live fixture item allocations",
        language="DE",
        items=[
            OrderItemInput(
                account_id=42,
                name="xippios-live item",
                unit_price=Decimal(100),
                quantity=Decimal(1),
                tax_id=9,
                allocations=TO_CENTER_1,
            )
        ],
        confirm=confirm,
    ),
    "order_create/due_days": lambda confirm: tasks_write.create_order(
        DEMO,
        associate_id=7,
        category_id=4,
        date=DAY,
        nr="xippios-live",
        description="xippios-live fixture due days",
        language="DE",
        due_days=30,
        items=[
            OrderItemInput(
                account_id=42,
                name="xippios-live item",
                unit_price=Decimal(100),
                quantity=Decimal(1),
                tax_id=9,
            )
        ],
        confirm=confirm,
    ),
}
"""The creates of 2026-12-04 and 2026-12-18 by fixture, called as the turn that recorded them
called them; the last of them is the marked order whose ``date_due`` ``test_tasks.py`` reads."""


@pytest.mark.parametrize("fixture", RECORDED_CREATES, ids=RECORDED_CREATES)
def test_a_create_with_a_stored_list_previews_and_replays_its_recording(
    respx_mock: respx.MockRouter,
    replay_fixture: ReplayFixture,
    fixtures_dir: Path,
    fixture: str,
) -> None:
    """The preview is the recorded form, the IBAN ``REDACTED`` in both; the write replays it."""
    endpoint, case = fixture.split("/")
    preview = preview_of(RECORDED_CREATES[fixture](False))
    assert not respx_mock.calls, "a create's preview sends nothing"
    recorded = recorded_body(fixtures_dir, endpoint, case)
    assert list(preview.payload.items()) == recorded
    route = replay_fixture(endpoint, case)
    result = RECORDED_CREATES[fixture](True)
    sent = sent_bodies(route)[-1]
    assert tasks_write._shown(sent) == dict(recorded)
    if "bankAccounts" in sent:
        assert json.loads(sent["bankAccounts"]) == [{"iban": EXAMPLE_IBAN, "type": "DEFAULT"}]
    answer = json.loads(load_fixture(fixtures_dir / endpoint / f"{case}.json").response.body)
    assert isinstance(result.data, WriteResult)
    assert result.data.insert_id == answer["insertId"]
    assert EXAMPLE_IBAN not in result.model_dump_json() + preview.model_dump_json()


RECORDED_UPDATES: dict[str, tuple[str, Callable[[bool], Any]]] = {
    "bank_account": (
        "person",
        lambda confirm: tasks_write.update_person(
            DEMO, BANK_PERSON, company="xippios-live Bank Fixture AG", confirm=confirm
        ),
    ),
    "allocations": (
        "journal",
        lambda confirm: tasks_write.update_journal_entry(
            DEMO, ENTRY, title="xippios-live fixture allocations updated", confirm=confirm
        ),
    ),
    "line_allocations": (
        "journal",
        lambda confirm: tasks_write.update_journal_entry(
            DEMO, LINE_ENTRY, title="xippios-live fixture line allocations updated", confirm=confirm
        ),
    ),
    "item_allocations": (
        "order",
        lambda confirm: tasks_write.update_order(
            DEMO,
            ALLOCATED_ORDER,
            description="xippios-live fixture item allocations updated",
            confirm=confirm,
        ),
    ),
}
"""The updates of 2026-12-04 by case: each read the recorded read and sent the recorded form."""


@pytest.mark.parametrize("case", RECORDED_UPDATES, ids=RECORDED_UPDATES)
def test_an_update_sends_its_stored_list_back_as_recorded(
    replay_fixture: ReplayFixture, fixtures_dir: Path, case: str
) -> None:
    """The recorded read, the update's preview the recorded form, the confirmed call replayed."""
    resource, update = RECORDED_UPDATES[case]
    read = replay_fixture(f"{resource}_read", case)
    recorded = recorded_body(fixtures_dir, f"{resource}_update", case)
    preview = preview_of(update(False))
    assert read.call_count == 1
    assert list(preview.payload.items()) == recorded
    route = replay_fixture(f"{resource}_update", case)
    result = update(True)
    assert sent_bodies(route)[-1] == dict(recorded)
    assert isinstance(result.data, WriteResult)
    assert result.data.insert_id == int(dict(recorded)["id"])


RECORDED_DELETES: dict[str, tuple[str, int, Callable[..., Any], str]] = {
    "bank_account": ("person", BANK_PERSON, tasks_write.delete_person, "1 person deleted"),
    "allocations": ("journal", ENTRY, tasks_write.delete_journal_entry, "1 book entry deleted"),
    "line_allocations": (
        "journal",
        LINE_ENTRY,
        tasks_write.delete_journal_entry,
        "1 book entry deleted",
    ),
    "item_allocations": (
        "order",
        ALLOCATED_ORDER,
        tasks_write.delete_order,
        "1 document deleted",
    ),
    "due_days": ("order", DUE_ORDER, tasks_write.delete_order, "1 document deleted"),
}
"""The deletes of 2026-12-04 and 2026-12-18 by case; a journal entry's reads the entry first."""


@pytest.mark.parametrize("case", RECORDED_DELETES, ids=RECORDED_DELETES)
def test_a_record_with_a_stored_list_is_deleted_as_recorded(
    replay_fixture: ReplayFixture, fixtures_dir: Path, case: str
) -> None:
    resource, record, delete, message = RECORDED_DELETES[case]
    if resource == "journal":
        replay_fixture("journal_read", case)
    route = replay_fixture(f"{resource}_delete", case)
    result = delete(DEMO, record, confirm=True)
    assert sent_bodies(route)[-1] == dict(recorded_body(fixtures_dir, f"{resource}_delete", case))
    assert isinstance(result.data, WriteResult)
    assert result.data.message == message


# Order statuses and payments ----------------------------------------------------------


def recorded_invoice_statuses() -> list[int]:
    """The status ids of the default invoice category, in their order, as recorded.

    From ``order_category_list/default`` (recorded on 2026-10-24): never a guessed id. The
    recorded category list is an input of the test, not an answer from CashCtrl.
    """
    raw = load_fixture(_FIXTURES / "order_category_list" / "default.json").response.body
    categories = ListResponse[OrderCategory].model_validate_json(raw or "")
    (invoice,) = [
        category
        for category in categories.data
        if "<en>Invoice</en>" in (category.name_singular or "") and not category.is_inactive
    ]
    return [status.id for status in invoice.status]


OPEN = recorded_invoice_statuses()[1]
"""The second status of the invoice category (Open in the recording, after Draft)."""
PAY_DAY = DAY
"""The payment's execution date: the date of every record the live tests write."""
PAID = 26
"""The marked purchase order the status and payment fixtures of 2026-10-29 record."""


def recorded_purchase_invoice_status() -> int:
    """The status the recorded update set, chosen as the live test chooses it.

    From ``order_category_list/purchase`` (recorded on 2026-10-29): the purchase invoice
    category's next status after the first that names no follow-up action, an open one
    first, as https://github.com/xippios/sdk-cashctrl/pull/21 chose it. The recorded category
    list is an input of the test, not an answer from CashCtrl.
    """
    raw = load_fixture(_FIXTURES / "order_category_list" / "purchase.json").response.body
    categories = ListResponse[OrderCategory].model_validate_json(raw or "")
    (invoice,) = [
        category
        for category in categories.data
        if "<en>Invoice</en>" in (category.name_singular or "") and not category.is_inactive
    ]
    _, *others = invoice.status
    actionless = [status for status in others if not status.action_id]
    return min(actionless, key=lambda status: (status.is_closed, status.pos or 0)).id


REMINDED = recorded_purchase_invoice_status()
"""The status ``order_update_status/ok`` set on the order 26 (Reminded 1)."""


def test_update_order_status_previews_the_payload_without_a_request(
    respx_mock: respx.MockRouter,
) -> None:
    result = tasks_write.update_order_status(DEMO, [ORDER, 21], OPEN)
    assert not respx_mock.calls, "nothing is read and nothing is sent"
    preview = preview_of(result)
    assert preview.endpoint == "order/update_status.json"
    assert list(preview.payload.items()) == [("ids", f"{ORDER},21"), ("statusId", str(OPEN))]
    assert (preview.before, preview.changes) == (None, None)
    assert (result.meta.endpoint, result.meta.tenant) == ("order/update_status.json", DEMO)
    assert result.meta.request == {"org": DEMO}, "the payload is in data, never twice"


def test_update_order_status_with_confirm_replays_the_recorded_update(
    replay_fixture: ReplayFixture, respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    preview = preview_of(tasks_write.update_order_status(DEMO, [PAID], REMINDED))
    recorded = recorded_body(fixtures_dir, "order_update_status", "ok")
    assert list(preview.payload.items()) == recorded, "the preview is what upstream received"
    route = replay_fixture("order_update_status", "ok")
    result = tasks_write.update_order_status(DEMO, [PAID], REMINDED, confirm=True)
    assert route.call_count == 1
    assert len(respx_mock.calls) == 1, "no read before the write"
    assert route.calls.last.request.headers["Content-Type"] == FORM_CONTENT_TYPE
    assert sent_bodies(route)[-1] == dict(recorded)
    assert isinstance(result.data, WriteResult)
    assert (result.data.performed, result.data.insert_id, result.data.message) == (
        True,
        None,
        "Status changed",
    )
    assert result.meta.request == {"org": DEMO, **dict(recorded)}


def test_create_order_payment_previews_the_payload_without_a_request(
    respx_mock: respx.MockRouter,
) -> None:
    result = tasks_write.create_order_payment(
        DEMO,
        PAY_DAY,
        [ORDER, 21],
        amount=Decimal("50.00"),
        is_combine=False,
        status_id=OPEN,
        type="CASH_PDF",
    )
    assert not respx_mock.calls
    preview = preview_of(result)
    assert preview.endpoint == "order/payment/create.json"
    assert list(preview.payload.items()) == [
        ("date", "2026-10-24"),
        ("orderIds", f"{ORDER},21"),
        ("amount", "50.00"),
        ("isCombine", "false"),
        ("statusId", str(OPEN)),
        ("type", "CASH_PDF"),
    ], "the order of the parameter table"
    assert (preview.before, preview.changes) == (None, None)
    assert result.meta.request == {"org": DEMO}


def test_create_order_payment_leaves_upstreams_defaults_to_upstream(
    respx_mock: respx.MockRouter,
) -> None:
    """Without ``amount`` and ``type`` upstream pays every open amount as ``PAIN``."""
    preview = preview_of(tasks_write.create_order_payment(DEMO, PAY_DAY, [ORDER]))
    assert preview.payload == {"date": "2026-10-24", "orderIds": str(ORDER)}
    assert not respx_mock.calls


def test_create_order_payment_with_confirm_replays_the_recorded_payment(
    replay_fixture: ReplayFixture, respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    """``CASH_PDF`` for the order 26: created, no ``insertId`` in the answer."""
    preview = preview_of(tasks_write.create_order_payment(DEMO, PAY_DAY, [PAID], type="CASH_PDF"))
    recorded = recorded_body(fixtures_dir, "order_payment_create", "cash_pdf")
    assert list(preview.payload.items()) == recorded, "the preview is what upstream received"
    route = replay_fixture("order_payment_create", "cash_pdf")
    result = tasks_write.create_order_payment(DEMO, PAY_DAY, [PAID], type="CASH_PDF", confirm=True)
    assert len(respx_mock.calls) == 1, "no read before the write"
    assert route.calls.last.request.headers["Content-Type"] == FORM_CONTENT_TYPE
    assert sent_bodies(route)[-1] == dict(recorded)
    assert isinstance(result.data, WriteResult)
    assert (result.data.insert_id, result.data.message) == (None, "Payment order created")
    assert result.meta.endpoint == "order/payment/create.json"
    assert result.meta.request == {"org": DEMO, **dict(recorded)}


def test_a_refused_payment_names_the_date_and_the_bank_accounts(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    """``PAIN`` for the order 26: refused, its fields and messages named (``OBSERVED.md``)."""
    preview = preview_of(tasks_write.create_order_payment(DEMO, PAY_DAY, [PAID], type="PAIN"))
    recorded = recorded_body(fixtures_dir, "order_payment_create", "pain")
    assert list(preview.payload.items()) == recorded
    route = replay_fixture("order_payment_create", "pain")
    with pytest.raises(RequestRejected) as refused:
        tasks_write.create_order_payment(DEMO, PAY_DAY, [PAID], type="PAIN", confirm=True)
    assert sent_bodies(route)[-1] == dict(recorded)
    assert [(error.field, error.message) for error in refused.value.errors] == [
        ("date", "The date cannot be in the past."),
        (None, "Rechnung xippios-live: Sender: Bank account must be set."),
        (None, "Rechnung xippios-live: Recipient: Bank account must be set."),
        (None, "Rechnung xippios-live: Sender: BIC must be set."),
    ]
    assert str(refused.value).startswith(
        "CashCtrl rejected the request: date: The date cannot be in the past.; "
    )
    assert str(refused.value).endswith(
        "Sender: BIC must be set. (POST /api/v1/order/payment/create.json)"
    )


@pytest.mark.parametrize(
    ("call", "message"),
    [
        (lambda: tasks_write.update_order_status(DEMO, [], OPEN), "ids takes a list of at least"),
        (
            lambda: tasks_write.update_order_status(DEMO, ORDER, OPEN),  # type: ignore[arg-type]
            "ids takes a list of at least one order id, e.g. [20], not 20",
        ),
        (
            lambda: tasks_write.update_order_status(DEMO, "20,21", OPEN),  # type: ignore[arg-type]
            "ids takes a list",
        ),
        (
            lambda: tasks_write.update_order_status(DEMO, [ORDER, 0, True], OPEN),
            "ids: an id is a whole number of at least 1, not 0. Nothing was sent.",
        ),
        (
            lambda: tasks_write.update_order_status(DEMO, [ORDER], 0),
            "status_id must be a status id from list_order_categories (over MCP, the tool "
            "cashctrl_list_order_categories), a whole number of at least 1, not 0",
        ),
        (
            lambda: tasks_write.update_order_status(DEMO, [ORDER], None),  # type: ignore[arg-type]
            "status_id must be a status id",
        ),
        (
            lambda: tasks_write.create_order_payment(DEMO, PAY_DAY, []),
            "order_ids takes a list of at least one order id",
        ),
        (
            lambda: tasks_write.create_order_payment(DEMO, PAY_DAY, [ORDER], status_id=-1),
            "status_id must be a status id",
        ),
        (
            lambda: tasks_write.create_order_payment(DEMO, PAY_DAY, [ORDER], type="SWIFT"),  # type: ignore[arg-type]
            "type must be one of PAIN, SEPA_PAIN, WIRE_PDF, CASH_PDF, not 'SWIFT'",
        ),
    ],
)
def test_status_and_payment_arguments_are_refused_before_any_request(
    respx_mock: respx.MockRouter, call: Callable[[], Any], message: str
) -> None:
    with pytest.raises(InvalidRequestError, match=re.escape(message)):
        call()
    assert not respx_mock.calls


@pytest.mark.anyio
async def test_status_and_payment_through_the_write_server(
    replay_fixture: ReplayFixture, respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    """The tools preview without a request and write with ``confirm``: the recordings."""
    status = replay_fixture("order_update_status", "ok")
    payment = replay_fixture("order_payment_create", "cash_pdf")
    arguments = {"org": DEMO, "ids": [PAID], "status_id": REMINDED}
    preview = await mcp_call(write_server, "cashctrl_update_order_status", arguments)
    assert preview["data"] == preview["data"] | {
        "performed": False,
        "payload": dict(recorded_body(fixtures_dir, "order_update_status", "ok")),
    }
    paying = {"org": DEMO, "date": "2026-10-24", "order_ids": [PAID], "type": "CASH_PDF"}
    planned = await mcp_call(write_server, "cashctrl_create_order_payment", paying)
    assert planned["data"]["payload"] == dict(
        recorded_body(fixtures_dir, "order_payment_create", "cash_pdf")
    )
    assert not respx_mock.calls
    done = await mcp_call(
        write_server, "cashctrl_update_order_status", {**arguments, "confirm": True}
    )
    paid = await mcp_call(
        write_server, "cashctrl_create_order_payment", {**paying, "confirm": True}
    )
    assert (done["data"]["performed"], paid["data"]["performed"]) == (True, True)
    assert (status.call_count, payment.call_count) == (1, 1)


@pytest.mark.anyio
async def test_the_payment_tool_lists_the_payment_types() -> None:
    tools = {tool.name: tool for tool in await write_server.list_tools()}
    schema = tools["cashctrl_create_order_payment"].input_schema
    assert schema["required"] == ["org", "date", "order_ids"]
    kinds = schema["properties"]["type"]["anyOf"][0]
    assert kinds == {"enum": ["PAIN", "SEPA_PAIN", "WIRE_PDF", "CASH_PDF"], "type": "string"}
    assert tools["cashctrl_update_order_status"].input_schema["required"] == [
        "org",
        "ids",
        "status_id",
    ]


def test_the_status_and_payment_wrappers_build_upstreams_fields() -> None:
    assert api.order_update_status_fields(ids=[3, 5], status_id=OPEN) == {
        "ids": "3,5",
        "statusId": str(OPEN),
    }
    assert api.order_payment_create_fields(date=PAY_DAY, order_ids=[3]) == {
        "date": "2026-10-24",
        "orderIds": "3",
    }
    assert api.order_payment_create_fields(
        date=PAY_DAY, order_ids=[3, 5], is_combine=True, amount=Decimal("12.5")
    ) == {"date": "2026-10-24", "orderIds": "3,5", "amount": "12.5", "isCombine": "true"}


# Order book entries ------------------------------------------------------------------

GENERATED_ENTRY = 5
"""The entry the seeded purchase order 5 booked from its items (``order_bookentry_read``)."""


def test_create_order_book_entry_previews_the_payload_without_a_request(
    respx_mock: respx.MockRouter,
) -> None:
    result = tasks_write.create_order_book_entry(
        DEMO,
        3,
        [ORDER, 21],
        amount=Decimal("50.00"),
        currency_id=2,
        currency_rate=Decimal("0.95"),
        date=DAY,
        description="Zahlung",
        reference="ZA-1",
        tax_id=9,
        template_id=4,
    )
    assert not respx_mock.calls, "a create's preview sends nothing"
    preview = preview_of(result)
    assert preview.endpoint == "order/bookentry/create.json"
    assert list(preview.payload.items()) == [
        ("accountId", "3"),
        ("orderIds", f"{ORDER},21"),
        ("amount", "50.00"),
        ("currencyId", "2"),
        ("currencyRate", "0.95"),
        ("date", "2026-10-24"),
        ("description", "Zahlung"),
        ("reference", "ZA-1"),
        ("taxId", "9"),
        ("templateId", "4"),
    ], "the order of the parameter table"
    assert (preview.before, preview.changes) == (None, None)
    assert (result.meta.endpoint, result.meta.tenant) == ("order/bookentry/create.json", DEMO)
    assert result.meta.request == {"org": DEMO}, "the payload is in data, never twice"


def test_create_order_book_entry_leaves_upstreams_defaults_to_upstream(
    respx_mock: respx.MockRouter,
) -> None:
    """Without ``amount`` upstream books the order's open amount, in the default currency."""
    preview = preview_of(tasks_write.create_order_book_entry(DEMO, 3, [ORDER]))
    assert preview.payload == {"accountId": "3", "orderIds": str(ORDER)}
    assert not respx_mock.calls


@pytest.mark.parametrize("confirm", [False, True])
@pytest.mark.parametrize("write", ["update", "delete"])
def test_an_entry_booked_from_the_items_is_refused_after_one_read(
    replay_fixture: ReplayFixture, respx_mock: respx.MockRouter, confirm: bool, write: str
) -> None:
    """Upstream: an entry made from the items "cannot be manipulated directly"; never sent.

    The seeded order 5's entry, ``type`` ``GENERATED``, read as recorded.
    """
    read = replay_fixture("order_bookentry_read", "generated")
    sent = respx_mock.post(url__regex=rf"{re.escape(BASE)}/order/bookentry/.*")
    arguments: dict[str, Any] = {"description": "x"} if write == "update" else {}
    task = WRITE_TASKS[f"{write}_order_book_entry"]
    with pytest.raises(InvalidRequestError) as refused:
        task(DEMO, GENERATED_ENTRY, **arguments, confirm=confirm)
    assert str(refused.value) == (
        f"book entry {GENERATED_ENTRY} was booked from its order's items (type GENERATED); "
        f"upstream documents that such entries cannot be {write}d directly, only by changing "
        "the order's items with update_order (over MCP, the tool cashctrl_update_order). "
        "The book entry was read and nothing was written."
    )
    assert read.call_count == 1, "one read, confirmed or not"
    assert not sent.called


def test_update_order_book_entry_refuses_allocations_it_cannot_send(
    respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    """``update.json`` documents no allocations, which upstream would empty; changed in memory.

    The recorded entry is made a manual one holding an allocation, never observed filled.
    """
    body = recorded_read(fixtures_dir, "order_bookentry_read", "generated")
    body["data"].update(type="MANUAL", allocations=[{"share": 1, "toCostCenterId": 1}])
    read = serve_read(respx_mock, "order/bookentry/read.json", body)
    write = respx_mock.post(f"{BASE}/order/bookentry/update.json")
    with pytest.raises(InvalidRequestError, match="allocations, never observed filled"):
        tasks_write.update_order_book_entry(DEMO, GENERATED_ENTRY, description="x", confirm=True)
    assert (read.call_count, write.called) == (1, False)


def test_update_order_book_entry_refuses_an_entry_without_its_account(
    respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    """``accountId`` is mandatory: a read without it, changed in memory, stops the update."""
    body = recorded_read(fixtures_dir, "order_bookentry_read", "generated")
    body["data"].update(type="MANUAL", accountId=None)
    serve_read(respx_mock, "order/bookentry/read.json", body)
    write = respx_mock.post(f"{BASE}/order/bookentry/update.json")
    refusal = re.escape(
        "the book entry gives no accountId, which update.json requires; pass account_id, an "
        "id from list_accounts (over MCP, the tool cashctrl_list_accounts). The book entry "
        "was read and nothing was written."
    )
    with pytest.raises(InvalidRequestError, match=refusal):
        tasks_write.update_order_book_entry(DEMO, GENERATED_ENTRY, description="x")
    with pytest.raises(InvalidRequestError, match=refusal):
        tasks_write.update_order_book_entry(DEMO, GENERATED_ENTRY, clear=["account_id"])
    preview = preview_of(tasks_write.update_order_book_entry(DEMO, GENERATED_ENTRY, account_id=3))
    assert preview.payload["accountId"] == "3", "given, it is sent"
    assert not write.called


@pytest.mark.parametrize(
    ("call", "message"),
    [
        (
            lambda: tasks_write.create_order_book_entry(DEMO, 3, []),
            "order_ids takes a list of at least one order id",
        ),
        (
            lambda: tasks_write.create_order_book_entry(DEMO, 3, ORDER),  # type: ignore[arg-type]
            "order_ids takes a list of at least one order id, e.g. [20], not 20",
        ),
        (
            lambda: tasks_write.create_order_book_entry(DEMO, 3, [ORDER, 0]),
            "order_ids: an id is a whole number of at least 1, not 0",
        ),
        (
            lambda: tasks_write.update_order_book_entry(DEMO, 0, description="x"),
            "id must be a whole number of at least 1",
        ),
        (
            lambda: tasks_write.delete_order_book_entry(DEMO, True),
            "id must be a whole number of at least 1",
        ),
        (
            lambda: tasks_write.update_order_book_entry(DEMO, 31, clear=["sequence_number_id"]),
            "clear: 'sequence_number_id' is not an update.json parameter here",
        ),
        (
            lambda: tasks_write.update_order_book_entry(DEMO, 31, clear=["orderIds"]),
            "clear: 'orderIds' is not an update.json parameter here",
        ),
        (
            lambda: tasks_write.update_order_book_entry(
                DEMO, 31, reference="ZA-2", clear=["reference"]
            ),
            "clear: 'reference' is both changed and cleared",
        ),
    ],
)
def test_book_entry_arguments_are_refused_before_any_request(
    respx_mock: respx.MockRouter, call: Callable[[], Any], message: str
) -> None:
    with pytest.raises(InvalidRequestError, match=re.escape(message)):
        call()
    assert not respx_mock.calls


@pytest.mark.anyio
async def test_the_book_entry_tools_take_their_ids() -> None:
    tools = {tool.name: tool for tool in await write_server.list_tools()}
    assert tools["cashctrl_create_order_book_entry"].input_schema["required"] == [
        "org",
        "account_id",
        "order_ids",
    ]
    assert tools["cashctrl_update_order_book_entry"].input_schema["required"] == ["org", "id"]
    assert tools["cashctrl_delete_order_book_entry"].input_schema["required"] == ["org", "id"]


def test_the_book_entry_wrappers_build_upstreams_fields() -> None:
    assert api.order_bookentry_fields(account_id=3, order_ids=[5, 6]) == {
        "accountId": "3",
        "orderIds": "5,6",
    }
    assert api.order_bookentry_fields(
        id=31, account_id=3, amount=Decimal("12.5"), date=DAY, reference=None
    ) == {"id": "31", "accountId": "3", "amount": "12.5", "date": "2026-10-24"}


@pytest.mark.anyio
async def test_the_book_entry_read_stays_faithful(replay_fixture: ReplayFixture) -> None:
    """The read an update and a delete start from: the entry as upstream sends it."""
    route = replay_fixture("order_bookentry_read", "generated")
    entry = (await api.order_bookentry_read(DEMO, GENERATED_ENTRY)).payload
    assert isinstance(entry, OrderBookEntry)
    assert (entry.id, entry.order_id, entry.type, entry.account_id) == (5, 5, "GENERATED", 45)
    assert (entry.date, entry.amount, entry.tax_id) == (datetime(2026, 2, 2), Decimal("4650"), 13)
    assert len(entry.rows) == 3
    assert route.call_count == 1


BOOKED = 70
"""The marked purchase order the book entry fixtures of 2026-11-17 book on."""
BOOK_ENTRY = 146
"""Its book entry, booked, read, updated, read back and deleted for the fixtures."""


def book_the_recorded_entry(confirm: bool = False) -> Any:
    """The call that books ``order_bookentry_create/ok``: 50.00 from the bank (1020, id 3)."""
    return tasks_write.create_order_book_entry(
        DEMO,
        3,
        [BOOKED],
        amount=Decimal("50.00"),
        date=DAY,
        description="xippios-live payment",
        confirm=confirm,
    )


def update_the_recorded_entry(confirm: bool = False) -> Any:
    """The call that sent ``order_bookentry_update/ok``: a new amount and description."""
    return tasks_write.update_order_book_entry(
        DEMO,
        BOOK_ENTRY,
        amount=Decimal("60.00"),
        description="xippios-live payment updated",
        confirm=confirm,
    )


def test_create_order_book_entry_with_confirm_replays_the_recorded_create(
    replay_fixture: ReplayFixture, respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    recorded = recorded_body(fixtures_dir, "order_bookentry_create", "ok")
    preview = preview_of(book_the_recorded_entry())
    assert list(preview.payload.items()) == recorded, "the preview is what upstream received"
    route = replay_fixture("order_bookentry_create", "ok")
    result = book_the_recorded_entry(confirm=True)
    assert len(respx_mock.calls) == 1, "no read before a create"
    assert route.calls.last.request.headers["Content-Type"] == FORM_CONTENT_TYPE
    assert sent_bodies(route)[-1] == dict(recorded)
    assert isinstance(result.data, WriteResult)
    assert (result.data.insert_id, result.data.message) == (BOOK_ENTRY, "null saved"), (
        "upstream's message, as it was sent"
    )
    assert result.meta.endpoint == "order/bookentry/create.json"
    assert result.meta.request == {"org": DEMO, **dict(recorded)}


def test_update_order_book_entry_previews_the_whole_entry_after_one_read(
    replay_fixture: ReplayFixture, respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    read = replay_fixture("order_bookentry_read", "for_update")
    write = respx_mock.post(f"{BASE}/order/bookentry/update.json")
    preview = preview_of(update_the_recorded_entry())
    assert (read.call_count, write.called) == (1, False)
    recorded = recorded_body(fixtures_dir, "order_bookentry_update", "ok")
    assert list(preview.payload.items()) == recorded, "every parameter the entry gives"
    assert preview.changes == {"amount": "60.00", "description": "xippios-live payment updated"}
    assert isinstance(preview.before, OrderBookEntry)
    assert (preview.before.type, preview.before.order_id, preview.before.amount) == (
        "MANUAL",
        BOOKED,
        Decimal("50"),
    )


def test_update_order_book_entry_with_confirm_reads_then_sends_the_whole_entry(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    read = replay_fixture("order_bookentry_read", "for_update")
    route = replay_fixture("order_bookentry_update", "ok")
    result = update_the_recorded_entry(confirm=True)
    assert (read.call_count, route.call_count) == (1, 1), "one read, then the write"
    recorded = recorded_body(fixtures_dir, "order_bookentry_update", "ok")
    assert sent_bodies(route)[-1] == dict(recorded)
    assert isinstance(result.data, WriteResult)
    assert (result.data.insert_id, result.data.message) == (BOOK_ENTRY, "Book entry saved")
    assert result.meta.request == {"org": DEMO, **dict(recorded)}


def test_the_recorded_update_kept_every_field_it_did_not_change(fixtures_dir: Path) -> None:
    """``order_bookentry_read/after_update``: the two changed, every other as stored."""
    before = OrderBookEntry.model_validate(
        recorded_read(fixtures_dir, "order_bookentry_read", "for_update")["data"]
    )
    after = OrderBookEntry.model_validate(
        recorded_read(fixtures_dir, "order_bookentry_read", "after_update")["data"]
    )
    values, _ = tasks_write._book_entry_values(before)
    changed, _ = tasks_write._book_entry_values(after)
    assert changed == values | {
        "amount": Decimal("60"),
        "description": "xippios-live payment updated",
    }
    assert (after.type, after.order_id) == (before.type, before.order_id)


def test_update_order_book_entry_clears_what_it_is_told_to(replay_fixture: ReplayFixture) -> None:
    """A cleared amount is left out, so upstream books the order's open amount."""
    replay_fixture("order_bookentry_read", "for_update")
    preview = preview_of(
        tasks_write.update_order_book_entry(DEMO, BOOK_ENTRY, clear=["amount", "description"])
    )
    assert list(preview.payload.items()) == [
        ("id", str(BOOK_ENTRY)),
        ("accountId", "3"),
        ("date", "2026-10-24"),
    ]
    assert preview.changes == {"amount": "", "description": ""}


def test_delete_order_book_entry_reads_the_entry_then_deletes(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    """The entry is read, confirmed or not; the preview sends no write."""
    read = replay_fixture("order_bookentry_read", "after_update")
    write = replay_fixture("order_bookentry_delete", "ok")
    preview = preview_of(tasks_write.delete_order_book_entry(DEMO, BOOK_ENTRY))
    assert (read.call_count, write.call_count) == (1, 0)
    assert isinstance(preview.before, OrderBookEntry)
    assert (preview.before.description, preview.payload) == (
        "xippios-live payment updated",
        {"ids": str(BOOK_ENTRY)},
    )
    result = tasks_write.delete_order_book_entry(DEMO, BOOK_ENTRY, confirm=True)
    assert (read.call_count, write.call_count) == (2, 1)
    assert sent_bodies(write)[-1] == dict(
        recorded_body(fixtures_dir, "order_bookentry_delete", "ok")
    )
    assert isinstance(result.data, WriteResult)
    assert (result.data.insert_id, result.data.message) == (None, "1 book entry deleted")


def test_an_orders_delete_takes_its_manual_entries(
    replay_fixture: ReplayFixture, respx_mock: respx.MockRouter
) -> None:
    """The check of https://github.com/xippios/sdk-cashctrl/issues/44, made once, live.

    The entry 150, booked by the create tool on the marked order 70, read after the
    order's delete: upstream answers that it does not exist (``docs/upstream/OBSERVED.md``).
    """
    replay_fixture("order_bookentry_read", "order_deleted")
    write = respx_mock.post(url__regex=rf"{re.escape(BASE)}/order/bookentry/.*")
    with pytest.raises(NotFoundError):
        tasks_write.delete_order_book_entry(DEMO, 150, confirm=True)
    with pytest.raises(NotFoundError):
        tasks_write.update_order_book_entry(DEMO, 150, description="x", confirm=True)
    assert not write.called


@pytest.mark.parametrize("confirm", [False, True])
@pytest.mark.parametrize("write", ["update", "delete"])
@pytest.mark.parametrize(
    ("kind", "shown"),
    [(None, "no type"), ("absent", "no type"), ("IMPORTED", "type IMPORTED")],
    ids=["null", "absent", "IMPORTED"],
)
def test_only_an_entry_booked_by_hand_is_changed_or_deleted(
    respx_mock: respx.MockRouter,
    fixtures_dir: Path,
    confirm: bool,
    write: str,
    kind: str | None,
    shown: str,
) -> None:
    """``MANUAL`` is the type of an entry booked by hand (``docs/upstream/OBSERVED.md``): any other
    type, or none, is refused after the read, since upstream's answer to a write of it was
    never observed. The recorded read ``order_bookentry_read/for_update`` changed in memory
    (conventions §10, kind 4).
    """
    body = recorded_read(fixtures_dir, "order_bookentry_read", "for_update")
    if kind == "absent":
        del body["data"]["type"]
    else:
        body["data"]["type"] = kind
    read = serve_read(respx_mock, "order/bookentry/read.json", body)
    sent = respx_mock.post(url__regex=rf"{re.escape(BASE)}/order/bookentry/.*")
    arguments: dict[str, Any] = {"description": "x"} if write == "update" else {}
    task = WRITE_TASKS[f"{write}_order_book_entry"]
    with pytest.raises(InvalidRequestError) as refused:
        task(DEMO, BOOK_ENTRY, **arguments, confirm=confirm)
    assert str(refused.value) == (
        f"book entry {BOOK_ENTRY} has {shown}, not MANUAL, the type of an entry booked by "
        f"hand; how upstream answers a write to it was never observed, so it is not {write}d "
        "here. The book entry was read and nothing was written."
    )
    assert read.call_count == 1, "one read, confirmed or not"
    assert not sent.called


@pytest.mark.anyio
async def test_the_book_entry_writes_through_the_write_server(
    replay_fixture: ReplayFixture, respx_mock: respx.MockRouter, fixtures_dir: Path
) -> None:
    """The create tool previews without a request and books with ``confirm``; a refusal."""
    create = replay_fixture("order_bookentry_create", "ok")
    booking = {
        "org": DEMO,
        "account_id": 3,
        "order_ids": [BOOKED],
        "amount": "50.00",
        "date": "2026-10-24",
        "description": "xippios-live payment",
    }
    planned = await mcp_call(write_server, "cashctrl_create_order_book_entry", booking)
    assert planned["data"]["payload"] == dict(
        recorded_body(fixtures_dir, "order_bookentry_create", "ok")
    )
    assert not respx_mock.calls
    done = await mcp_call(
        write_server, "cashctrl_create_order_book_entry", {**booking, "confirm": True}
    )
    assert (done["data"]["performed"], done["data"]["insert_id"]) == (True, BOOK_ENTRY)
    assert create.call_count == 1
    replay_fixture("order_bookentry_read", "generated")
    refused = await mcp_call_text(
        write_server,
        "cashctrl_delete_order_book_entry",
        {"org": DEMO, "id": GENERATED_ENTRY, "confirm": True},
    )
    assert refused.startswith(
        "error: InvalidRequestError: book entry 5 was booked from its order's items"
    )


# The confirm gate --------------------------------------------------------------------

NOT_TRUE: list[Any] = ["false", "no", 1, [0], "true", 1.0]
"""Values a Python caller might pass for ``confirm`` that are not ``True``: each previews."""


@pytest.mark.parametrize("confirm", NOT_TRUE, ids=[repr(value) for value in NOT_TRUE])
def test_a_create_writes_only_when_confirm_is_true(
    respx_mock: respx.MockRouter, confirm: Any
) -> None:
    result = create_the_recorded_journal_entry(confirm=confirm)
    assert isinstance(result.data, WritePreview)
    assert not respx_mock.calls, "no request at all"


@pytest.mark.parametrize("confirm", NOT_TRUE, ids=[repr(value) for value in NOT_TRUE])
def test_an_update_writes_only_when_confirm_is_true(
    replay_fixture: ReplayFixture, respx_mock: respx.MockRouter, confirm: Any
) -> None:
    read = replay_fixture("journal_read", "for_update")
    write = respx_mock.post(f"{BASE}/journal/update.json")
    result = tasks_write.update_journal_entry(DEMO, JOURNAL_ENTRY, title="x", confirm=confirm)
    assert isinstance(result.data, WritePreview)
    assert (read.call_count, write.called) == (1, False), "the read only, never the write"


@pytest.mark.parametrize("confirm", NOT_TRUE, ids=[repr(value) for value in NOT_TRUE])
def test_an_order_update_writes_only_when_confirm_is_true(
    replay_fixture: ReplayFixture, respx_mock: respx.MockRouter, confirm: Any
) -> None:
    read = replay_fixture("order_read", "for_update")
    write = respx_mock.post(f"{BASE}/order/update.json")
    result = tasks_write.update_order(DEMO, ORDER, description="x", confirm=confirm)
    assert isinstance(result.data, WritePreview)
    assert (read.call_count, write.called) == (1, False), "the read only, never the write"


@pytest.mark.parametrize("confirm", NOT_TRUE, ids=[repr(value) for value in NOT_TRUE])
def test_a_status_or_a_payment_writes_only_when_confirm_is_true(
    respx_mock: respx.MockRouter, confirm: Any
) -> None:
    status = tasks_write.update_order_status(DEMO, [ORDER], OPEN, confirm=confirm)
    payment = tasks_write.create_order_payment(DEMO, PAY_DAY, [ORDER], confirm=confirm)
    assert isinstance(status.data, WritePreview)
    assert isinstance(payment.data, WritePreview)
    assert not respx_mock.calls, "no request at all"


@pytest.mark.parametrize("confirm", NOT_TRUE, ids=[repr(value) for value in NOT_TRUE])
def test_a_book_entry_write_writes_only_when_confirm_is_true(
    replay_fixture: ReplayFixture, respx_mock: respx.MockRouter, confirm: Any
) -> None:
    read = replay_fixture("order_bookentry_read", "for_update")
    writes = respx_mock.post(url__regex=rf"{re.escape(BASE)}/order/bookentry/.*")
    results = [
        book_the_recorded_entry(confirm=confirm),
        tasks_write.update_order_book_entry(DEMO, BOOK_ENTRY, description="x", confirm=confirm),
        tasks_write.delete_order_book_entry(DEMO, BOOK_ENTRY, confirm=confirm),
    ]
    assert all(isinstance(result.data, WritePreview) for result in results)
    assert (read.call_count, writes.called) == (2, False), "the reads only, never a write"


@pytest.mark.parametrize("confirm", NOT_TRUE, ids=[repr(value) for value in NOT_TRUE])
def test_a_delete_writes_only_when_confirm_is_true(
    replay_fixture: ReplayFixture, respx_mock: respx.MockRouter, confirm: Any
) -> None:
    replay_fixture("person_read", "for_update")
    write = respx_mock.post(f"{BASE}/person/delete.json")
    result = tasks_write.delete_person(DEMO, PERSON, confirm=confirm)
    assert isinstance(result.data, WritePreview)
    assert not write.called


# Python callers' arguments -----------------------------------------------------------


@pytest.mark.parametrize(
    ("call", "message"),
    [
        (
            lambda: tasks_write.create_journal_entry(DEMO, notify_type="SOMETIMES"),  # type: ignore[arg-type]
            "notify_type must be one of NONE, USER, PERSON, RESPONSIBLE_PERSON, EMAIL",
        ),
        (
            lambda: tasks_write.create_journal_entry(DEMO, items=[{"debit": 1}]),  # type: ignore[list-item]
            "items[0].account_id: Field required",
        ),
        (
            lambda: tasks_write.create_journal_entry(DEMO, items={"accountId": 1}),  # type: ignore[arg-type]
            "items takes a list, not dict",
        ),
        (
            lambda: tasks_write.create_person(
                DEMO,
                contacts=[{"type": "PIGEON", "address": "x"}],  # type: ignore[list-item]
            ),
            "contacts[0].type: Input should be",
        ),
        (
            lambda: tasks_write.create_person(DEMO, language="de"),  # type: ignore[arg-type]
            "language must be one of",
        ),
        (lambda: tasks_write.update_person(DEMO, 0), "id must be a whole number of at least 1"),
        (lambda: tasks_write.delete_order(DEMO, True), "id must be a whole number of at least 1"),
        (
            lambda: tasks_write.create_order(
                DEMO,
                associate_id=7,
                category_id=4,
                date=DAY,
                items=[{"name": "x"}],  # type: ignore[list-item]
            ),
            "items[0].account_id: Field required",
        ),
        (
            lambda: tasks_write.create_journal_entry(DEMO, custom={"customField0": "x"}),
            "'customField0' is not a custom field name",
        ),
    ],
)
def test_arguments_are_refused_before_any_request(
    respx_mock: respx.MockRouter, call: Callable[[], Any], message: str
) -> None:
    with pytest.raises(InvalidRequestError, match=re.escape(message)):
        call()
    assert not respx_mock.calls


def test_an_input_model_refuses_an_unknown_key() -> None:
    """The line is an input of the test, not an answer from CashCtrl: a misspelt key."""
    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        JournalItemInput.model_validate({"account_id": 3, "debitt": 1})


# The form encoding -------------------------------------------------------------------


def test_form_values_are_encoded_as_upstream_reads_them() -> None:
    assert form_value(True) == "true"
    assert form_value(False) == "false"
    assert form_value(Decimal("125.50")) == "125.50"
    assert form_value(Decimal("1E+2")) == "100", "plain digits, never an exponent"
    assert form_value(42) == "42"
    assert form_value(0.1) == "0.1"
    assert form_value(date(2020, 1, 15)) == "2020-01-15"
    assert form_value("Zürich & Co") == "Zürich & Co"
    assert form_value("") == "", "an empty text is sent: it empties a field"
    assert form_value(None) is None
    assert form_value([]) is None, "an empty list is not sent"


def test_lists_are_compact_json_under_upstreams_keys() -> None:
    item = OrderItemInput(account_id=42, name="Stuhl", unit_price=Decimal("172.32"), quantity=6)
    assert json_text([item]) == (
        '[{"accountId":42,"name":"Stuhl","unitPrice":172.32,"quantity":6}]'
    ), "None fields left out, whole numbers as integers, others as floats"
    assert json_text([{"dateEntry": date(2020, 1, 15), "notes": None}]) == (
        '[{"dateEntry":"2020-01-15"}]'
    )
    assert json_text({"F": True, "2.3a": "Bonus"}) == '{"F":true,"2.3a":"Bonus"}'


def test_a_number_a_json_float_cannot_carry_is_refused() -> None:
    with pytest.raises(InvalidRequestError, match="more digits than a JSON number carries"):
        json_text([{"debit": Decimal("0.1000000000000000000001")}])


def test_form_fields_leave_out_what_is_not_set() -> None:
    assert form_fields({"a": None, "b": True, "c": [], "d": "x", "e": 0}) == {
        "b": "true",
        "d": "x",
        "e": "0",
    }


def test_custom_fields_are_upstreams_xml_with_values_escaped() -> None:
    assert custom_xml({"customField1": "Blau & <Grün>", "customField12": '["a","b"]'}) == (
        "<values><customField1>Blau &amp; &lt;Grün&gt;</customField1>"
        '<customField12>["a","b"]</customField12></values>'
    )


@pytest.mark.parametrize(
    ("custom", "message"),
    [
        ({"customfield1": "x"}, "'customfield1' is not a custom field name"),
        ({"customField": "x"}, "'customField' is not a custom field name"),
        ({"customField01": "x"}, "'customField01' is not a custom field name"),
        ({"$myField": "x"}, "'$myField' is not a custom field name"),
        ({"customField1><x": "x"}, "is not a custom field name"),
        ({"customField1": 3}, "the value of 'customField1' must be text, not int"),
        ({"customField1": "a\x00b"}, "holds a control character XML cannot carry"),
    ],
)
def test_custom_field_names_and_values_are_checked(custom: Any, message: str) -> None:
    with pytest.raises(InvalidRequestError, match=re.escape(message)):
        custom_xml(custom)


def test_merging_custom_fields_keeps_what_is_not_changed() -> None:
    """The stored value is an input of the test, not an answer from CashCtrl, in the form
    ``journal.md`` documents for ``custom``."""
    stored = "<values><customField1>A</customField1><customField2>B</customField2></values>"
    assert merge_custom(stored, {}) == stored
    assert merge_custom(None, {}) is None
    assert merge_custom(stored, {"customField2": "", "customField3": "C"}) == (
        "<values><customField1>A</customField1><customField2></customField2>"
        "<customField3>C</customField3></values>"
    )
    assert (
        merge_custom(None, {"customField1": "A"})
        == "<values><customField1>A</customField1></values>"
    )


@pytest.mark.parametrize(
    "stored",
    [
        "<values><customField1><b>x</b></customField1></values>",
        "<other><customField1>x</customField1></other>",
        '<!DOCTYPE v [<!ENTITY a "aaaa">]><values><customField1>&a;</customField1></values>',
        "<values><customField1>x</customField1>",
        "plain text",
    ],
    ids=["nested", "other-root", "dtd", "unclosed", "text"],
)
def test_stored_custom_values_that_cannot_be_carried_are_refused(stored: str) -> None:
    """Each stored value is an input of the test, not an answer from CashCtrl: forms that
    ``journal.md`` does not document for ``custom``, which no read was recorded holding."""
    with pytest.raises(InvalidRequestError, match="cannot be carried over"):
        merge_custom(stored, {"customField1": "y"})


def test_the_write_wrappers_build_upstreams_fields() -> None:
    assert api.journal_fields(id=5, title="t", items=[]) == {"id": "5", "title": "t"}
    assert api.delete_fields([3, 5]) == {"ids": "3,5"}
    assert api.order_fields(associate_id=7, category_id=4, date=DAY) == {
        "associateId": "7",
        "categoryId": "4",
        "date": "2026-10-24",
    }
    assert api.person_fields(certificate_values={}) == {}, "an empty map is not sent"


# Through the write server ------------------------------------------------------------


@pytest.mark.anyio
async def test_a_preview_through_the_write_server(fixtures_dir: Path) -> None:
    arguments = {
        "org": DEMO,
        "date_added": "2026-10-24",
        "amount": "100.00",
        "debit_id": 3,
        "credit_id": 42,
        "title": "xippios-live fixture",
        "tax_id": 9,
    }
    payload = await mcp_call(write_server, "cashctrl_create_journal_entry", arguments)
    assert payload["data"]["performed"] is False
    assert list(payload["data"]["payload"].items()) == recorded_body(
        fixtures_dir, "journal_create", "ok"
    )
    assert payload["meta"] == payload["meta"] | {"tenant": DEMO, "request": {"org": DEMO}}


@pytest.mark.anyio
async def test_an_order_update_through_the_write_server(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    """The tool previews, then writes with ``confirm``: the recorded update, end to end."""
    replay_fixture("order_read", "for_update")
    update = replay_fixture("order_update", "ok")
    arguments = {
        "org": DEMO,
        "id": ORDER,
        "description": "xippios-live fixture updated",
        "due_days": 30,
    }
    preview = await mcp_call(write_server, "cashctrl_update_order", arguments)
    assert preview["data"]["performed"] is False
    assert list(preview["data"]["payload"].items()) == recorded_body(
        fixtures_dir, "order_update", "ok"
    )
    assert preview["data"]["before"]["items"][0]["name"] == "xippios-live item"
    assert not update.called
    done = await mcp_call(write_server, "cashctrl_update_order", {**arguments, "confirm": True})
    assert (done["data"]["performed"], done["data"]["insert_id"]) == (True, ORDER)
    assert sent_bodies(update)[-1] == dict(recorded_body(fixtures_dir, "order_update", "ok"))
    assert done["meta"]["tenant"] == DEMO


@pytest.mark.anyio
async def test_a_refusal_through_the_write_server(
    respx_mock: respx.MockRouter, fixtures_dir: Path, replay_fixture: ReplayFixture
) -> None:
    body = recorded_read(fixtures_dir, "journal_read", "for_update")
    del body["data"]["creditId"]
    serve_read(respx_mock, "journal/read.json", body)
    write = respx_mock.post(f"{BASE}/journal/update.json")
    text = await mcp_call_text(
        write_server,
        "cashctrl_update_journal_entry",
        {"org": DEMO, "id": JOURNAL_ENTRY, "title": "x", "confirm": True},
    )
    assert text.startswith("error: InvalidRequestError: the journal entry gives no creditId")
    assert not write.called
    replay_fixture("journal_create", "rejected")
    rejected = await mcp_call_text(
        write_server,
        "cashctrl_create_journal_entry",
        {
            "org": DEMO,
            "date_added": "2026-10-24",
            "credit_id": 42,
            "amount": "100.00",
            "title": "xippios-live fixture rejected",
            "tax_id": 9,
            "confirm": True,
        },
    )
    assert rejected == (
        "error: RequestRejected: CashCtrl rejected the request: "
        "debitId: This field cannot be empty. (POST /api/v1/journal/create.json)"
    )


@pytest.mark.anyio
async def test_the_write_tool_schemas_show_snake_case_inside_lists() -> None:
    tools = {tool.name: tool for tool in await write_server.list_tools()}
    for name in ("cashctrl_create_order", "cashctrl_update_order"):
        schema = tools[name].input_schema
        item = schema["$defs"]["OrderItemInput"]["properties"]
        assert {"account_id", "unit_price", "tax_id"} <= set(item), name
        assert "accountId" not in item, name
    schema = tools["cashctrl_create_order"].input_schema
    assert schema["properties"]["confirm"] == {
        "default": False,
        "description": "``true`` creates the order; ``false`` (the default) only previews it.",
        "title": "Confirm",
        "type": "boolean",
    }
    custom = tools["cashctrl_create_person"].input_schema["properties"]["custom"]
    assert {"additionalProperties": {"type": "string"}, "type": "object"} in custom["anyOf"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("parameter", "source", "record"),
    [
        ("certificate_template_id", "list_certificate_templates", "person"),
        ("group_id", "list_orders", "order"),
        ("notify_user_id", "list_journal_entries", "journal_entry"),
        ("notify_user_id", "list_orders", "order"),
        ("notify_user_id", "list_persons", "order"),
        ("rounding_id", "list_roundings", "order"),
        ("sequence_number_id", "list_sequence_numbers", "order"),
        ("user_id", "list_persons", "person"),
    ],
)
async def test_an_id_argument_names_the_list_its_id_comes_from(
    parameter: str, source: str, record: str
) -> None:
    """On its own line of each write tool that takes it (``docs/write-tools.md``)."""
    taking = {
        tool.name: tool.input_schema["properties"][parameter]["description"]
        for tool in await write_server.list_tools()
        if parameter in tool.input_schema["properties"]
    }
    assert {f"cashctrl_create_{record}", f"cashctrl_update_{record}"} <= set(taking)
    assert {name for name, line in taking.items() if f"``{source}``" not in line} == set()


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("parameter", "field", "source", "record"),
    [
        ("items", "inventory_id", "list_articles", "order"),
        ("items", "unit_id", "list_units", "order"),
        ("insurance_contracts", "type_id", "list_insurance_types", "person"),
    ],
)
async def test_an_id_inside_a_list_names_the_list_its_id_comes_from(
    parameter: str, field: str, source: str, record: str
) -> None:
    """On the line of the parameter that holds the list, as the next code span after the field's
    but for ``id``, and in the field's own line of the list's model."""
    tools = {tool.name: tool for tool in await write_server.list_tools()}
    for name in (f"cashctrl_create_{record}", f"cashctrl_update_{record}"):
        line = tools[name].input_schema["properties"][parameter]["description"]
        spans = [span for span in re.findall(r"``([^`]+)``", line) if span != "id"]
        assert source in spans[spans.index(field) + 1 : spans.index(field) + 2], name
    model = {"items": OrderItemInput, "insurance_contracts": InsuranceContractInput}[parameter]
    attributes = (inspect.getdoc(model) or "").split("Attributes:")[1]
    described = re.split(r"\n    (?=\w+: )", attributes)
    (own,) = [text for text in described if text.startswith(f"{field}: ")]
    assert f"``{source}``" in own


SNAKE_CASE = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*")
UPSTREAM_FIELDS = frozenset({"payload", "changes"})
"""Form fields under upstream's names, as ``meta.request``; their keys are not checked."""


def result_keys(node: object) -> set[str]:
    """Every key of a decoded result but those inside ``payload`` and ``changes``."""
    found: set[str] = set()
    if isinstance(node, dict):
        for name, value in node.items():
            found.add(str(name))
            if name not in UPSTREAM_FIELDS:
                found |= result_keys(value)
    elif isinstance(node, list):
        for item in node:
            found |= result_keys(item)
    return found


WRITE_TOOL_CASES: dict[str, tuple[list[tuple[str, str]], dict[str, Any]]] = {
    "preview of an update": (
        [("journal_read", "for_update")],
        {"tool": "cashctrl_update_journal_entry", "id": JOURNAL_ENTRY, "title": "x"},
    ),
    "preview of a person delete": (
        [("person_read", "for_update")],
        {"tool": "cashctrl_delete_person", "id": PERSON},
    ),
    "preview of an order delete": (
        [("order_read", "by_id")],
        {"tool": "cashctrl_delete_order", "id": 3},
    ),
    "preview of an order update": (
        [("order_read", "for_update")],
        {"tool": "cashctrl_update_order", "id": ORDER, "due_days": 30},
    ),
    "preview of a book entry update": (
        [("order_bookentry_read", "for_update")],
        {"tool": "cashctrl_update_order_book_entry", "id": BOOK_ENTRY, "description": "x"},
    ),
    "a performed status update": (
        [("order_update_status", "ok")],
        {
            "tool": "cashctrl_update_order_status",
            "ids": [PAID],
            "status_id": REMINDED,
            "confirm": True,
        },
    ),
    "a performed payment": (
        [("order_payment_create", "cash_pdf")],
        {
            "tool": "cashctrl_create_order_payment",
            "date": "2026-10-24",
            "order_ids": [PAID],
            "type": "CASH_PDF",
            "confirm": True,
        },
    ),
    "a performed create": (
        [("order_create", "ok")],
        {
            "tool": "cashctrl_create_order",
            "associate_id": 7,
            "category_id": 4,
            "date": "2026-10-24",
            "confirm": True,
        },
    ),
}


@pytest.mark.anyio
@pytest.mark.parametrize(("fixtures", "arguments"), WRITE_TOOL_CASES.values(), ids=WRITE_TOOL_CASES)
async def test_write_tool_results_carry_snake_case_keys(
    replay_fixture: ReplayFixture,
    fixtures: list[tuple[str, str]],
    arguments: dict[str, Any],
) -> None:
    """``before`` is a read record, snake_case like every read result; the form fields in
    ``payload`` and ``changes`` keep upstream's names, as ``meta.request`` does.

    Where a case sends another form than its recording, as the order's create does, the recorded
    answer answers it within the one operation: a create answers any form it takes with the same
    keys, all the test reads of it (conventions §10, kind 3).
    """
    for endpoint, case in fixtures:
        replay_fixture(endpoint, case)
    call = dict(arguments)
    tool = call.pop("tool")
    payload = await mcp_call(write_server, tool, {"org": DEMO, **call})
    keys = result_keys(payload["data"])
    assert keys, "a result without keys proves nothing"
    assert sorted(key for key in keys if not SNAKE_CASE.fullmatch(key)) == []
    assert payload["meta"]["tenant"] == DEMO


def test_no_write_task_is_a_route() -> None:
    from fastapi.routing import APIRoute

    paths = {route.path for route in router.routes if isinstance(route, APIRoute)}
    assert not {f"/cashctrl/{name}" for name in WRITE_TASKS} & paths


def test_a_preview_carries_the_form_fields_only_once(replay_fixture: ReplayFixture) -> None:
    """A preview's ``meta.request`` is ``org``; a performed write's holds the fields."""
    preview = create_the_recorded_journal_entry()
    dumped = preview.model_dump_json()
    assert dumped.count('"title":"xippios-live fixture"') == 1
    replay_fixture("journal_create", "ok")
    performed = create_the_recorded_journal_entry(confirm=True)
    assert performed.model_dump_json().count('"title":"xippios-live fixture"') == 1


# What a preview read -------------------------------------------------------------------

PREVIEW_READS: dict[str, list[str]] = {
    "create_journal_entry": [],
    "update_journal_entry": ["journal/read.json"],
    "delete_journal_entry": ["journal/read.json"],
    "create_person": [],
    "update_person": ["person/read.json"],
    "delete_person": ["person/read.json"],
    "create_order": [],
    "update_order": ["order/read.json"],
    "delete_order": ["order/read.json"],
    "update_order_status": [],
    "create_order_payment": [],
    "create_order_book_entry": [],
    "update_order_book_entry": ["order/bookentry/read.json"],
    "delete_order_book_entry": ["order/bookentry/read.json"],
}
"""What each write task's preview reads, by the operation: one ``read.json`` or nothing."""

PREVIEW_CALLS: dict[str, dict[str, Any]] = {
    "create_journal_entry": {
        "org": DEMO,
        "date_added": "2026-10-24",
        "amount": "100.00",
        "debit_id": 3,
        "credit_id": 42,
        "title": "xippios-live fixture",
        "tax_id": 9,
    },
    "update_journal_entry": {"org": DEMO, "id": JOURNAL_ENTRY, "title": "x"},
    "delete_journal_entry": {"org": DEMO, "id": JOURNAL_ENTRY},
    "create_person": {"org": DEMO, "company": "xippios-live Fixture GmbH"},
    "update_person": {"org": DEMO, "id": PERSON, "company": "xippios-live Fixture AG"},
    "delete_person": {"org": DEMO, "id": PERSON},
    "create_order": {"org": DEMO, "associate_id": 7, "category_id": 4, "date": "2026-10-24"},
    "update_order": {"org": DEMO, "id": ORDER, "due_days": 30},
    "delete_order": {"org": DEMO, "id": 3},
    "update_order_status": {"org": DEMO, "ids": [PAID], "status_id": REMINDED},
    "create_order_payment": {
        "org": DEMO,
        "date": "2026-10-24",
        "order_ids": [PAID],
        "type": "CASH_PDF",
    },
    "create_order_book_entry": {
        "org": DEMO,
        "account_id": 3,
        "order_ids": [BOOKED],
        "amount": "50.00",
        "date": "2026-10-24",
        "description": "xippios-live payment",
    },
    "update_order_book_entry": {"org": DEMO, "id": BOOK_ENTRY, "description": "x"},
    "delete_order_book_entry": {"org": DEMO, "id": BOOK_ENTRY},
}
"""A call of each write tool without ``confirm``, as an agent previews it, by the task's name."""

PREVIEW_RECORDINGS = [
    ("journal_read", "for_update"),
    ("person_read", "for_update"),
    ("order_read", "for_update"),
    ("order_read", "by_id"),
    ("order_bookentry_read", "for_update"),
]
"""The recorded reads the previews of ``PREVIEW_CALLS`` send, each for its own id."""


def serve_the_reads_of_the_previews(replay_fixture: ReplayFixture) -> None:
    """Each recorded read at its own path, matched by its ``id``, as recorded."""
    for endpoint, case in PREVIEW_RECORDINGS:
        replay_fixture(endpoint, case, match_params=["id"])


def test_every_write_task_has_its_preview_call_and_reads() -> None:
    assert PREVIEW_CALLS.keys() == PREVIEW_READS.keys() == WRITE_TASKS.keys()


@pytest.mark.anyio
@pytest.mark.parametrize("name", PREVIEW_READS, ids=PREVIEW_READS)
async def test_every_preview_names_what_it_read(replay_fixture: ReplayFixture, name: str) -> None:
    """``reads`` holds the record's ``read.json`` for the eight that read it, ``[]`` for six.

    https://github.com/xippios/sdk-cashctrl/issues/88: an agent sees what the preview cost.
    """
    serve_the_reads_of_the_previews(replay_fixture)
    payload = await mcp_call(
        write_server, tool_name(SOURCE, WRITE_TASKS[name]), PREVIEW_CALLS[name]
    )
    assert payload["data"]["performed"] is False
    assert payload["data"]["reads"] == PREVIEW_READS[name]


@pytest.mark.anyio
async def test_no_preview_sends_a_write_and_each_names_its_reads(
    replay_fixture: ReplayFixture, respx_mock: respx.MockRouter
) -> None:
    """Core's dry run calls every write tool without ``confirm`` (sdk-core ADR-0050).

    A preview sends no request but a read, a ``GET``, and its ``reads`` is empty exactly when
    it sent none.
    """
    serve_the_reads_of_the_previews(replay_fixture)
    await assert_write_tools(
        mcp_write.build(), list(WRITE_TASKS.values()), dry_run=PREVIEW_CALLS, sent=respx_mock
    )


@pytest.mark.parametrize("name", PREVIEW_READS, ids=PREVIEW_READS)
def test_every_write_docstring_says_whether_its_preview_sends_a_read(name: str) -> None:
    """The tool's description says what its preview costs (conventions §8, sdk-core ADR-0050)."""
    doc = " ".join((inspect.getdoc(WRITE_TASKS[name]) or "").split())
    reads = PREVIEW_READS[name]
    if not reads:
        assert "The preview sends no request, and its ``reads`` is empty." in doc
    else:
        (read,) = reads
        said = rf"The preview reads the [a-z ]+ once with ``{re.escape(read)}``, one request, "
        assert re.search(said + r"and names it in ``reads``\.", doc), doc[:200]


# The caller's language ---------------------------------------------------------------

LANG_REFUSED = "lang must be one of de, fr, it, en, not 'es'. Nothing was sent."
LEAST_ARGUMENTS: dict[str, dict[str, Any]] = {
    "create_journal_entry": {},
    "create_order": {"associate_id": 1, "category_id": 1, "date": DAY},
    "create_order_book_entry": {"account_id": 1, "order_ids": [ORDER]},
    "create_order_payment": {"date": DAY, "order_ids": [ORDER]},
    "create_person": {},
    "delete_journal_entry": {"id": JOURNAL_ENTRY},
    "delete_order": {"id": ORDER},
    "delete_order_book_entry": {"id": 1},
    "delete_person": {"id": PERSON},
    "update_journal_entry": {"id": JOURNAL_ENTRY},
    "update_order": {"id": ORDER},
    "update_order_book_entry": {"id": 1},
    "update_order_status": {"ids": [ORDER], "status_id": 1},
    "update_person": {"id": PERSON},
}
"""Each write task's required arguments, valid, so that ``lang`` is the one refused."""


@pytest.mark.parametrize("task", WRITE_TASKS.values(), ids=WRITE_TASKS.keys())
def test_every_write_task_takes_lang_before_confirm(task: Callable[..., Any]) -> None:
    """``lang`` is upstream's own parameter, ``de``, ``fr``, ``it`` or ``en``, and left out
    by default, so a call without it sends what it sent before
    (https://github.com/xippios/sdk-cashctrl/issues/74)."""
    parameters = list(inspect.signature(task).parameters.values())
    lang = parameters[-2]
    assert lang.name == "lang"
    assert lang.kind is inspect.Parameter.KEYWORD_ONLY
    assert lang.default is None
    assert typing.get_type_hints(task)["lang"] == Lang | None
    doc = " ".join((inspect.getdoc(task) or "").split())
    assert "lang: The language of upstream's answer, its refusal's messages among them" in doc


def test_least_arguments_name_every_write_task() -> None:
    assert set(LEAST_ARGUMENTS) == set(WRITE_TASKS)


@pytest.mark.parametrize("confirm", [False, True])
@pytest.mark.parametrize("name", sorted(LEAST_ARGUMENTS))
def test_a_write_refuses_an_unknown_lang_before_anything_is_sent(
    respx_mock: respx.MockRouter, name: str, confirm: bool
) -> None:
    """A preview's read is a request as well: none is sent, confirmed or not."""
    with pytest.raises(InvalidRequestError) as raised:
        WRITE_TASKS[name](DEMO, **LEAST_ARGUMENTS[name], lang="es", confirm=confirm)
    assert str(raised.value) == LANG_REFUSED
    assert not respx_mock.calls


def test_a_create_sends_lang_after_its_fields(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    """The recorded create's pairs, then ``lang``, in the preview and in the write.

    The create recorded without ``lang`` answers it, a replay for another form in a test
    that asserts only what was sent (conventions §10, kind 3).
    """
    recorded = recorded_body(fixtures_dir, "journal_create", "ok")
    preview = preview_of(create_the_recorded_journal_entry(lang="de"))
    assert list(preview.payload.items()) == [*recorded, ("lang", "de")]
    route = replay_fixture("journal_create", "ok")
    create_the_recorded_journal_entry(lang="de", confirm=True)
    assert list(sent_bodies(route)[-1].items()) == [*recorded, ("lang", "de")]


@pytest.mark.parametrize(
    ("case", "lang", "message"),
    [
        ("rejected_lang_en", "en", "This field cannot be empty."),
        ("rejected_lang_de", "de", "Dieses Feld darf nicht leer sein."),
        ("rejected_no_lang", None, "This field cannot be empty."),
    ],
)
def test_a_refusal_comes_in_lang_and_in_english_without_it(
    replay_fixture: ReplayFixture,
    fixtures_dir: Path,
    case: str,
    lang: Lang | None,
    message: str,
) -> None:
    """The recorded refusal of a create without ``debitId``, asked in English, in German
    and without ``lang``: the field error in the language asked, English left out
    (``docs/upstream/OBSERVED.md``). Each answer was recorded for the form sent here."""
    route = replay_fixture("journal_create", case)
    with pytest.raises(RequestRejected) as raised:
        tasks_write.create_journal_entry(
            DEMO,
            date_added=DAY,
            amount=Decimal("100.00"),
            credit_id=42,
            title="xippios-live fixture rejected",
            tax_id=9,
            lang=lang,
            confirm=True,
        )
    assert list(sent_bodies(route)[-1].items()) == recorded_body(
        fixtures_dir, "journal_create", case
    )
    assert raised.value.errors == [FieldError(field="debitId", message=message)]
    assert str(raised.value) == (
        f"CashCtrl rejected the request: debitId: {message} (POST /api/v1/journal/create.json)"
    )


def test_an_update_reads_and_writes_in_lang(
    replay_fixture: ReplayFixture, fixtures_dir: Path
) -> None:
    """The read the update starts from asks in ``lang`` too, so that its refusal does.

    The read and the update recorded without ``lang`` answer them, replays for another
    query and form in a test that asserts only what was sent (conventions §10, kind 3).
    """
    read = replay_fixture("journal_read", "for_update")
    update = replay_fixture("journal_update", "ok")
    tasks_write.update_journal_entry(
        DEMO, JOURNAL_ENTRY, title="xippios-live fixture updated", lang="fr", confirm=True
    )
    assert sent_query(read) == {"id": str(JOURNAL_ENTRY), "lang": "fr"}
    recorded = recorded_body(fixtures_dir, "journal_update", "ok")
    assert list(sent_bodies(update)[-1].items()) == [*recorded, ("lang", "fr")]


def test_a_delete_reads_and_deletes_in_lang(replay_fixture: ReplayFixture) -> None:
    """``lang`` on the read the delete starts from, and on the delete.

    The read and the delete recorded without ``lang`` answer them, replays for another
    query and form in a test that asserts only what was sent (conventions §10, kind 3).
    """
    read = replay_fixture("journal_read", "for_update")
    route = replay_fixture("journal_delete", "ok")
    preview = preview_of(tasks_write.delete_journal_entry(DEMO, JOURNAL_ENTRY, lang="it"))
    assert preview.payload == {"ids": str(JOURNAL_ENTRY), "lang": "it"}
    tasks_write.delete_journal_entry(DEMO, JOURNAL_ENTRY, lang="it", confirm=True)
    assert sent_query(read) == {"id": str(JOURNAL_ENTRY), "lang": "it"}
    assert sent_bodies(route)[-1] == {"ids": str(JOURNAL_ENTRY), "lang": "it"}


def test_a_write_without_lang_sends_none(replay_fixture: ReplayFixture) -> None:
    """Left out, ``lang`` is in no request: upstream answers in its default, as before."""
    read = replay_fixture("journal_read", "for_update")
    route = replay_fixture("journal_delete", "ok")
    tasks_write.delete_journal_entry(DEMO, JOURNAL_ENTRY, confirm=True)
    assert sent_query(read) == {"id": str(JOURNAL_ENTRY)}
    assert sent_bodies(route)[-1] == {"ids": str(JOURNAL_ENTRY)}
