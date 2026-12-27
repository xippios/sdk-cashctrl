"""Write tasks for CashCtrl: journal entries, persons, orders, statuses, payments and book entries.

Served only by ``xippios-cashctrl-mcp-write``, never by the read-only server and never
on the HTTP router (conventions §8). List the sync names in ``__all__``.

``org: str`` is the first, required parameter of every write task, and ``confirm: bool =
False`` its last. The gate is ``confirm is True``: from Python, anything but ``True``
(``"false"``, ``1``, ``[0]``) previews; over MCP the tool schema turns ``"true"``,
``"yes"``, ``"1"`` and ``1`` into ``True`` and ``"false"``, ``"no"``, ``"0"`` and ``0``
into ``False``, and refuses anything else. The decisions taken for these tools:

1. **Preview.** While ``confirm`` is false a task writes nothing and returns a
   ``WritePreview``: the exact form ``payload`` upstream would receive (upstream names,
   encoded values) and, for an ``update.json`` or a delete, the record as it is now
   (``before``), for an update next to the ``changes``. A create's preview sends no
   request, nor does a status's or a payment's (item 8); an ``update.json``'s or a
   delete's sends one read, never a write. With ``confirm`` true the result is a
   ``WriteResult`` (``performed``, ``insert_id``, ``message``).
2. **Updates fail closed.** Upstream treats every parameter an ``update.json`` leaves
   out as empty. ``update_journal_entry``, ``update_person`` and ``update_order``
   therefore read the record (``read.json``), apply the caller's changes, and send
   every parameter the ``update.json`` table documents, derived from the record, as
   ``update_order_book_entry`` does (item 9). A mandatory parameter that neither the
   record nor the call gives, or a stored list it cannot carry over (a shape never
   observed, such as attachments, or an item outside the keys and value sets its table
   documents), stops it with ``InvalidRequestError`` before anything is written; none
   sends a partial record. Bank accounts and allocations go back under the keys their
   tables document (``_carried``).
   ``update_order_status`` reads nothing (item 8).
3. **Custom fields.** Every create and update task takes ``custom``, a mapping from
   upstream's custom field names (``customField<ID>``) to text, sent as the XML upstream
   documents, every value escaped. An update keeps every stored custom value it is not
   given.
4. **Ids for orders.** ``list_order_categories`` (``tasks.py``, the read server) lists
   the categories and their statuses, the ids ``create_order`` and ``update_order``
   take.
5. **Live tests mark, delete and sweep** (``tests/test_live.py``).
6. **Deletes** preview the record they would delete. A journal delete reads the entry,
   confirmed or not, and refuses one an order or a salary run booked
   (https://github.com/xippios/sdk-cashctrl/pull/9).
7. Core's form bodies (``data=``) carry the fields (``api/_form.py``).
8. **Order statuses and payments**: ``update_order_status`` and
   ``create_order_payment`` send the fields they are given, nothing read first, so a
   preview sends no request. A payment creates no book entry, and upstream documents
   no way to delete it.
9. **Order book entries** (https://github.com/xippios/sdk-cashctrl/issues/43,
   2026-11-17): ``create_order_book_entry``, ``update_order_book_entry`` and
   ``delete_order_book_entry`` book, change and delete the manual book entries of
   orders, such as a payment received for an invoice. A create's preview sends no
   request. The update and the delete read the entry (``order/bookentry/read.json``),
   confirmed or not, and write only one booked by hand (``type`` ``MANUAL``): one booked
   from the order's items (``GENERATED``) upstream documents cannot be changed
   directly, and a write to any other type, or none, was never observed. The update
   then sends the whole entry (item 2).

``meta.endpoint`` is the write operation (``journal/create.json``) and ``meta.tenant``
the organisation. ``meta.request`` is ``org`` plus the form fields as sent when the
write was performed, and ``org`` alone for a preview, whose ``payload`` holds them:
the payload never appears twice. ``tests/test_tasks_write.py`` checks every name in
``__all__``.

Personal identifiers (sdk-core ADR-0017): ``create_person`` and ``update_person`` take ``ssn``
and, in ``bank_accounts``, each account's ``iban``, and send them as given, but no
result echoes them: a preview's ``payload`` and ``changes`` and a performed write's
``meta.request`` show ``REDACTED`` instead (``_shown``), and the record a preview shows
as ``before`` is the read tasks' projection, without ``ssn`` and ``iban``, and an
order's without its ``hash``, which the recorder treats as a token.
"""

import json
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Any, get_args

from pydantic import BaseModel, JsonValue, ValidationError
from xippios.core import REDACTED, InvalidRequestError, Result, sync

from xippios.cashctrl import api
from xippios.cashctrl._client import nothing_written, refused
from xippios.cashctrl.api._form import json_text, with_lang
from xippios.cashctrl.models import (
    Allocation,
    AllocationInput,
    AttachmentInput,
    BankAccount,
    BankAccountInput,
    ChildInput,
    Color,
    InsuranceContractInput,
    JournalEntryDetail,
    JournalEntryDetailProjection,
    JournalItemInput,
    Lang,
    Language,
    NotifyType,
    OrderBookEntry,
    OrderDetail,
    OrderDetailProjection,
    OrderItemInput,
    PaymentType,
    PersonAddressInput,
    PersonContactInput,
    PersonDetail,
    PersonDetailProjection,
    Recurrence,
    ServicePeriodInput,
    WriteAnswer,
    WritePreview,
    WriteResult,
)
from xippios.cashctrl.tasks import (
    _check_lang,
    _journal_entry_detail,
    _meta,
    _order_detail,
    _person_detail,
    _whole,
)

__all__ = [
    "create_journal_entry",
    "create_order",
    "create_order_book_entry",
    "create_order_payment",
    "create_person",
    "delete_journal_entry",
    "delete_order",
    "delete_order_book_entry",
    "delete_person",
    "update_journal_entry",
    "update_order",
    "update_order_book_entry",
    "update_order_status",
    "update_person",
]

JournalOutcome = WritePreview[JournalEntryDetailProjection] | WriteResult
"""A journal write's result: a preview (``performed`` false) or what was written (true)."""
PersonOutcome = WritePreview[PersonDetailProjection] | WriteResult
"""A person write's result: a preview (``performed`` false) or what was written (true)."""
OrderOutcome = WritePreview[OrderDetailProjection] | WriteResult
"""An order write's result: a preview (``performed`` false) or what was written (true)."""
BookEntryOutcome = WritePreview[OrderBookEntry] | WriteResult
"""A book entry write's result: a preview (``performed`` false) or what was written (true)."""

MCP_INSTRUCTIONS = (
    "CashCtrl write tools via xippios. "
    "Every tool takes org, the name of a configured organisation. "
    "Every tool returns a preview unless confirm=true is passed. "
    "Call it once without confirm, show the preview, then confirm."
)
"""The write server's instructions, which core's ``ToolSet.from_tasks`` reads (conventions §8)."""
MCP_BOUND_INSTRUCTIONS = (
    "CashCtrl write tools via xippios. "
    "Every tool returns a preview unless confirm=true is passed. "
    "Call it once without confirm, show the preview, then confirm."
)
"""The text of a write server ``--org`` binds, whose tools take no ``org``: core's sentence
that names the organisation ends it."""

NOTIFY_TYPES: tuple[str, ...] = get_args(NotifyType)
RECURRENCES: tuple[str, ...] = get_args(Recurrence)
LANGUAGES: tuple[str, ...] = get_args(Language)
COLORS: tuple[str, ...] = get_args(Color)
PAYMENT_TYPES: tuple[str, ...] = get_args(PaymentType)


IDENTIFIERS = frozenset({"ssn"})
"""Form fields that hold a documented personal identifier (sdk-core ADR-0017), by upstream name."""
IDENTIFIERS_IN_LISTS = {"bankAccounts": "iban"}
"""JSON list fields whose items hold one, by upstream name: the list and the item's key.

The item's key is matched in any case, as the projections and the recorder match it.
"""


def _redacted_items(text: str, key: str) -> str:
    """A JSON list field with ``key`` (in any case) of each item ``REDACTED`` where it is set."""
    try:
        items = json.loads(text)
    except ValueError:
        return REDACTED
    if not isinstance(items, list):
        return REDACTED
    shown = [
        {
            name: REDACTED if name.lower() == key.lower() and value not in (None, "") else value
            for name, value in item.items()
        }
        if isinstance(item, dict)
        else item
        for item in items
    ]
    return json_text(shown)


def _shown(fields: Mapping[str, str]) -> dict[str, str]:
    """``fields`` as a result may show them: no personal identifier's value (sdk-core ADR-0017).

    ``ssn`` and the ``iban`` of each item of ``bankAccounts`` become ``REDACTED``; every
    other field, and an identifier sent empty (a cleared ``ssn``, which reveals nothing),
    is kept. Only what a result shows changes: upstream receives the values.
    """
    shown = dict(fields)
    for name, value in fields.items():
        if name in IDENTIFIERS and value:
            shown[name] = REDACTED
        elif name in IDENTIFIERS_IN_LISTS and value:
            shown[name] = _redacted_items(value, IDENTIFIERS_IN_LISTS[name])
    return shown


def _preview[T](
    org: str,
    endpoint: str,
    payload: dict[str, str],
    *,
    reads: Sequence[str],
    before: T | None = None,
    changes: dict[str, str] | None = None,
    retrieved_at: datetime | None = None,
) -> Result[WritePreview[T] | WriteResult]:
    preview = WritePreview[T](
        endpoint=endpoint,
        payload=_shown(payload),
        reads=list(reads),
        before=before,
        changes=None if changes is None else _shown(changes),
    )
    meta = _meta(org, endpoint, {}, retrieved_at=retrieved_at)
    return Result[WritePreview[T] | WriteResult](data=preview, meta=meta)


def _performed[T](
    org: str, endpoint: str, payload: dict[str, str], answer: WriteAnswer
) -> Result[WritePreview[T] | WriteResult]:
    result = WriteResult(insert_id=answer.insert_id, message=answer.message)
    meta = _meta(org, endpoint, _shown(payload), retrieved_at=None)
    return Result[WritePreview[T] | WriteResult](data=result, meta=meta)


def _check_id(id: object) -> int:
    """``id`` when it is a record id, a whole number of at least 1; refused otherwise."""
    if not _whole(id) or id < 1:
        raise refused(f"id must be a whole number of at least 1, not {id!r}")
    return id


def _inputs[M: BaseModel](
    name: str, values: Sequence[Any] | None, model: type[M]
) -> list[M] | None:
    """``values`` as ``model`` objects (a mapping is validated as one); refused at the first error.

    The adapters validate a tool's arguments before the task runs; this is for Python
    callers, who may pass mappings, as ``list_accounts`` takes its filters.
    """
    if values is None:
        return None
    if isinstance(values, str | bytes | Mapping) or not isinstance(values, Sequence):
        raise refused(f"{name} takes a list, not {type(values).__name__}")
    parsed: list[M] = []
    for index, value in enumerate(values):
        if isinstance(value, model):
            parsed.append(value)
            continue
        if not isinstance(value, Mapping):
            raise refused(
                f"{name}[{index}] must be a {model.__name__} or a mapping, "
                f"not {type(value).__name__}"
            )
        try:
            parsed.append(model.model_validate(dict(value)))
        except ValidationError as error:
            detail = error.errors()[0]
            where = ".".join(str(part) for part in detail["loc"])
            raise refused(f"{name}[{index}].{where}: {detail['msg']}") from None
    return parsed


def _ids(name: str, values: object) -> list[int]:
    """``values`` as a list of at least one order id; refused at the first wrong one.

    Every id is a whole number of at least 1, as ``_check_id`` takes one: a list of
    them, not one id on its own nor a text such as ``"20,21"``, which the task joins.
    """
    if isinstance(values, str | bytes | Mapping) or not isinstance(values, Sequence) or not values:
        raise refused(f"{name} takes a list of at least one order id, e.g. [20], not {values!r}")
    for value in values:
        if not _whole(value) or value < 1:
            raise refused(f"{name}: an id is a whole number of at least 1, not {value!r}")
    return list(values)


def _check_status(status_id: object, *, required: bool) -> None:
    """``status_id`` is a status's id from ``list_order_categories``, or ``None`` if allowed."""
    if status_id is None and not required:
        return
    if not _whole(status_id) or status_id < 1:
        raise refused(
            "status_id must be a status id from list_order_categories (over MCP, the tool "
            f"cashctrl_list_order_categories), a whole number of at least 1, not {status_id!r}"
        )


def _check_associate(associate_id: object) -> None:
    """``associate_id`` is a person's id: upstream would create a person from a name."""
    if associate_id is not None and not _whole(associate_id):
        raise refused(
            f"associate_id must be a person's id, a whole number, not {associate_id!r}; "
            "create a new person with create_person (over MCP, the tool "
            "cashctrl_create_person) first"
        )


def _choices(**named: tuple[object, tuple[str, ...]]) -> None:
    """Refuse a value outside a documented value set (``notify_type``, ``language``)."""
    for name, (value, allowed) in named.items():
        if value is not None and value not in allowed:
            raise refused(f"{name} must be one of {', '.join(allowed)}, not {value!r}")


def _day(value: datetime | None) -> date | None:
    """A date the read gives with its time, as the date an update sends (``YYYY-MM-DD``).

    Upstream sends a record's dates with a time of day (``2026-10-24 00:00:00.0``), which
    the read models keep, and documents its update parameters as dates.
    """
    return None if value is None else value.date()


def _custom(custom: Mapping[str, str] | None) -> str | None:
    """A create's ``custom``: upstream's XML, or ``None`` (not sent) when none is given."""
    return api.custom_xml(custom) if custom else None


def _given(**values: Any) -> dict[str, Any]:
    """The arguments an update was given: every one that is not ``None``."""
    return {name: value for name, value in values.items() if value is not None}


def _clear_names(
    clear: object,
    documented: Mapping[str, str],
    given: Mapping[str, Any],
    custom: Mapping[str, str] | None,
) -> list[str]:
    """The parameters ``clear`` names, checked against ``update.json``; refused at the first.

    Every name must be a documented update parameter of the resource, by its task name
    (``tax_id``, ``notes``), not one in ``_UNSENT`` (``sequence_number_id``, sent only
    when given, so clearing it would change nothing), and must not be changed by the
    same call.
    """
    if clear is None:
        return []
    if isinstance(clear, str | bytes) or not isinstance(clear, Sequence):
        raise refused(f"clear takes a list of parameter names, not {type(clear).__name__}")
    names: list[str] = []
    for name in clear:
        if not isinstance(name, str) or name not in documented:
            raise refused(
                f"clear: {name!r} is not an update.json parameter here; one of "
                + ", ".join(documented)
            )
        if name in _UNSENT:
            raise refused(f"clear: {name!r} {_UNSENT[name]}")
        if name in given or (name == "custom" and custom):
            raise refused(f"clear: {name!r} is both changed and cleared")
        if name not in names:
            names.append(name)
    return names


def _changes(
    encode: Any,
    documented: Mapping[str, str],
    given: Mapping[str, Any],
    cleared: Sequence[str],
    custom: Mapping[str, str] | None,
) -> dict[str, str]:
    """What an update changes, upstream name to encoded text, for the preview.

    The values given, encoded as sent; a list or map given empty as ``[]`` or ``{}``,
    which the payload leaves out (upstream empties what is left out); a cleared
    parameter as ``""``, ``[]`` or ``{}``, by its kind, and a cleared flag as ``false``,
    the value the payload sends for it.
    """
    extra = {"custom": api.custom_xml(custom) if custom else None} if "custom" in documented else {}
    changes: dict[str, str] = encode(**given, **extra)
    for name, value in given.items():
        if isinstance(value, list | tuple | Mapping) and not value:
            changes[documented[name]] = "{}" if isinstance(value, Mapping) else "[]"
    for name in cleared:
        changes[documented[name]] = "false" if name in _FLAGS else _EMPTY.get(name, "")
    return changes


def _cleared(cleared: Sequence[str]) -> dict[str, Any]:
    """The values the cleared parameters are sent with: ``False`` for a flag, else ``None``.

    ``None`` and an empty list are left out of the form, which upstream reads as empty
    ("omitted parameters are treated as empty values"). A flag has no empty value:
    clearing it means ``false``, so it is sent as ``false``.
    """
    return {name: False if name in _FLAGS else None for name in cleared}


_EMPTY = {
    "items": "[]",
    "allocations": "[]",
    "attachments": "[]",
    "addresses": "[]",
    "contacts": "[]",
    "bank_accounts": "[]",
    "children": "[]",
    "insurance_contracts": "[]",
    "service_periods": "[]",
    "certificate_values": "{}",
}
"""How ``changes`` shows a cleared list or map parameter; a flag is ``false``, others ``""``."""

_FLAGS = frozenset(
    {
        "is_auto_fill_responsible_person",
        "is_customer",
        "is_display_item_gross",
        "is_employee",
        "is_family",
        "is_inactive",
        "is_insurance",
        "is_vendor",
    }
)
"""The boolean update parameters ("Possible values: true, false"): a person's and an order's.

``journal/update.json`` documents none; ``order/update.json`` one,
``isDisplayItemGross``. A flag named in ``clear`` is sent as ``false``.
"""

_UNSENT = {
    "sequence_number_id": (
        "is not stored, and an update sends it only when it is given; left out, upstream "
        "already reads it as empty, so clearing it would change nothing: drop it from clear"
    ),
}
"""Update parameters an update never takes from the record, and why ``clear`` refuses them.

``sequenceNumberId`` is not stored ("If this is empty, the sequence number will not
update when ``reference`` is set"; for a person, ``nr``): the update leaves it out unless
the call gives it, so a cleared one would be sent exactly as an omitted one.
"""


def _blocked(stored: Mapping[str, str | None], decided: Iterable[str]) -> tuple[str, str] | None:
    """The first stored value an update cannot carry over, by name, and why; ``None`` if none.

    A value the call replaced or cleared is carried by the call, so it blocks nothing.
    """
    settled = set(decided)
    return next(((name, why) for name, why in stored.items() if why and name not in settled), None)


def _cannot_carry(resource: str, blocked: tuple[str, str]) -> InvalidRequestError:
    """The refusal of an update that cannot send back what ``_blocked`` found, after its read."""
    name, why = blocked
    return refused(
        f"the {resource} holds {why}, which the update cannot send back as stored, and "
        f"upstream would empty it; pass {name} to replace it, or clear it, or change the "
        "record in CashCtrl",
        sent=nothing_written(resource),
    )


def _never_seen(name: str, stored: object) -> str | None:
    return f"{name}, never observed filled" if stored else None


def _carried[M: BaseModel](stored: Sequence[BaseModel], model: type[M]) -> list[M] | None:
    """Each stored item of a list as ``model``, under the keys its table documents; else ``None``.

    ``model`` is the list's input model (``BankAccountInput``, ``AllocationInput``), whose
    fields are the keys the update's table documents, taken from the read model's fields of
    the same names. What the read adds beside them, its own bookkeeping (the item's ``id``,
    its owner's id, ``pos``, a cost center's ``full_name``), is not sent back. An item that
    lacks a mandatory key cannot be carried, and ``None`` says so: the update is refused
    rather than guessed.
    """
    carried: list[M] = []
    for item in stored:
        documented = {name: getattr(item, name, None) for name in model.model_fields}
        try:
            carried.append(model.model_validate(documented))
        except ValidationError:
            return None
    return carried


SEEN_DIMENSION = 1
"""The one ``dimension`` an allocation was seen in, which the allocations table cannot send."""


def _allocations(stored: Sequence[Allocation]) -> list[AllocationInput] | None:
    """Stored allocations as the update sends them back, or ``None`` if one cannot be.

    One in another ``dimension`` than the one seen cannot be: the table has no dimension,
    and what upstream would make of it is unknown.
    """
    if any(item.dimension not in (None, SEEN_DIMENSION) for item in stored):
        return None
    return _carried(stored, AllocationInput)


def _bank_accounts(stored: Sequence[BankAccount]) -> list[BankAccountInput] | None:
    """Stored bank accounts as the update sends them back, or ``None`` if one cannot be.

    One with a currency cannot be: ``currencyId`` was only seen ``null``, and the
    ``bankAccounts`` table cannot send it.
    """
    if any(account.currency_id is not None for account in stored):
        return None
    return _carried(stored, BankAccountInput)


def _outside(name: str) -> str:
    """Why a stored list ``name`` cannot be carried: an item outside its table."""
    return f"{name}, one outside the documented keys or value sets"


def _missing(resource: str, name: str, hint: str) -> InvalidRequestError:
    """The refusal of an update whose record and call give no mandatory ``name``, after its read."""
    return refused(
        f"the {resource} gives no {name}, which update.json requires; {hint}",
        sent=nothing_written(resource),
    )


# Journal entries ---------------------------------------------------------------------


def _journal_items(entry: JournalEntryDetail) -> tuple[list[JournalItemInput] | None, bool]:
    """The record's lines as inputs, and whether one holds allocations it cannot carry.

    A line's allocations go back with it under the keys the allocations table documents
    (``_allocations``); a line without any sends none, as it was read.
    """
    if not entry.items:
        return None, False
    allocations = [_allocations(item.allocations) for item in entry.items]
    if any(carried is None for carried in allocations):
        return None, True
    lines = [
        JournalItemInput(
            account_id=item.account_id,
            allocations=carried or None,
            associate_id=item.associate_id,
            credit=item.credit,
            debit=item.debit,
            description=item.description,
            tax_id=item.tax_id,
        )
        for item, carried in zip(entry.items, allocations, strict=True)
    ]
    return lines, False


def _entry_allocations(entry: JournalEntryDetail) -> list[AllocationInput] | None:
    """The entry's allocations, its lines' copies included; ``None`` if not carried.

    A copy whose id no line lists was never seen, so it is not carried.
    """
    of_lines = {allocation.id for line in entry.items for allocation in line.allocations}
    copies = [item for item in entry.allocations if item.from_journal_item_id is not None]
    if any(copy.id is None or copy.id not in of_lines for copy in copies):
        return None
    return _allocations(entry.allocations)


def _journal_values(entry: JournalEntryDetail) -> tuple[dict[str, Any], dict[str, str | None]]:
    """Every ``update.json`` parameter of ``entry`` by task name, and what it cannot carry.

    ``sequenceNumberId`` is not stored: an update leaves it out, so the reference stays
    as it is ("If this is empty, the sequence number will not update when ``reference``
    is set"). ``attachments`` were only ever seen empty, so a record holding them cannot
    be carried over. ``allocations``, the record's and each line's, go back under the keys
    the allocations table documents (``_allocations``); one outside them cannot be carried.
    A collective entry lists each line's allocation under the entry as well, naming its
    line (``from_journal_item_id``): that copy goes back at both levels, with its line and
    under the entry, the form the recorded update sent (``docs/upstream/OBSERVED.md``), and
    one whose id no line lists cannot be carried.
    """
    items, items_blocked = _journal_items(entry)
    allocations = _entry_allocations(entry)
    values: dict[str, Any] = {
        "allocations": allocations or None,
        "amount": entry.amount,
        "credit_id": entry.credit_id,
        "debit_id": entry.debit_id,
        "associate_id": entry.associate_id,
        "currency_id": entry.currency_id,
        "currency_rate": entry.currency_rate,
        "custom": entry.custom,
        "date_added": _day(entry.date_added),
        "days_before": entry.days_before,
        "end_date": _day(entry.end_date),
        "items": items,
        "notes": entry.notes,
        "notify_email": entry.notify_email,
        "notify_person_id": entry.notify_person_id,
        "notify_type": entry.notify_type,
        "notify_user_id": entry.notify_user_id,
        "recurrence": entry.recurrence,
        "reference": entry.reference,
        "start_date": _day(entry.start_date),
        "tax_id": entry.tax_id,
        "title": entry.title,
    }
    stored = {
        "allocations": _outside("allocations") if allocations is None else None,
        "attachments": _never_seen("attachments", entry.attachments),
        "items": (
            "items, a line with allocations outside the documented keys or value sets"
            if items_blocked
            else None
        ),
    }
    return values, stored


JOURNAL_UPDATE: dict[str, str] = {
    "amount": "amount",
    "credit_id": "creditId",
    "debit_id": "debitId",
    "allocations": "allocations",
    "associate_id": "associateId",
    "attachments": "attachments",
    "currency_id": "currencyId",
    "currency_rate": "currencyRate",
    "custom": "custom",
    "date_added": "dateAdded",
    "days_before": "daysBefore",
    "end_date": "endDate",
    "items": "items",
    "notes": "notes",
    "notify_email": "notifyEmail",
    "notify_person_id": "notifyPersonId",
    "notify_type": "notifyType",
    "notify_user_id": "notifyUserId",
    "recurrence": "recurrence",
    "reference": "reference",
    "sequence_number_id": "sequenceNumberId",
    "start_date": "startDate",
    "tax_id": "taxId",
    "title": "title",
}
"""Every parameter ``journal/update.json`` documents but ``id``: task name to upstream name."""

_BOOKED_BY = {
    "order_id": "orderId",
    "order_book_entry_id": "orderBookEntryId",
    "salary_book_entry_id": "salaryBookEntryId",
}
"""The read fields that mark an entry an order or a salary run booked."""


def _booked(entry: JournalEntryDetail, write: str) -> InvalidRequestError | None:
    """A refusal for an entry another module booked, ``write`` ``updated`` or ``deleted``.

    ``journal/update.json``: "you cannot update automatically created entries this way";
    ``journal/delete.json``: "you cannot delete automatically created entries here".
    """
    marks = [upstream for name, upstream in _BOOKED_BY.items() if getattr(entry, name) is not None]
    if not marks:
        return None
    return refused(
        f"journal entry {entry.id} was booked by an order or a salary run ({', '.join(marks)} "
        f"set); upstream documents that such entries cannot be {write} here, only through "
        "that module",
        sent=nothing_written("journal entry"),
    )


async def create_journal_entry_async(
    org: str,
    *,
    date_added: date | None = None,
    amount: Decimal | None = None,
    debit_id: int | None = None,
    credit_id: int | None = None,
    title: str | None = None,
    tax_id: int | None = None,
    associate_id: int | None = None,
    reference: str | None = None,
    notes: str | None = None,
    items: list[JournalItemInput] | None = None,
    allocations: list[AllocationInput] | None = None,
    attachments: list[AttachmentInput] | None = None,
    currency_id: int | None = None,
    currency_rate: Decimal | None = None,
    sequence_number_id: int | None = None,
    recurrence: Recurrence | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    days_before: int | None = None,
    notify_type: NotifyType | None = None,
    notify_email: str | None = None,
    notify_person_id: int | None = None,
    notify_user_id: int | None = None,
    custom: Mapping[str, str] | None = None,
    lang: Lang | None = None,
    confirm: bool = False,
) -> Result[JournalOutcome]:
    """Book a manual journal entry; without confirm=true it only previews the entry.

    Without ``confirm`` nothing is written: the preview, ``performed`` false, holds the exact
    ``payload`` CashCtrl would receive; ``confirm=true`` answers ``performed`` true with
    ``insert_id``, the new entry's id. A simple entry takes ``amount``, ``debit_id`` and
    ``credit_id``; a collective entry takes ``items``, and upstream then ignores those three.
    ``amount`` with a ``tax_id`` is gross, VAT included, although the tax codes' calculation
    type reads NET. CashCtrl checks the entry and refuses it naming the fields, e.g. ``debitId:
    This field cannot be empty.``. The write is sent once: where it fails with its outcome
    unknown, ``list_journal_entries`` shows whether it was booked.

    The preview sends no request, and its ``reads`` is empty.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        date_added: The date of the entry, e.g. ``2026-10-24``.
        amount: The amount, e.g. ``125.50``; gross when ``tax_id`` is set.
        debit_id: The account on the debit side, an ``id`` from ``list_accounts``, e.g. ``3``;
            the ``id``, not the account number.
        credit_id: The account on the credit side, an ``id`` from ``list_accounts``, e.g.
            ``42``; the ``id``, not the account number.
        title: The description of the entry, at most 250 characters, e.g. ``"Miete Oktober"``.
        tax_id: A tax code, an ``id`` from ``list_tax_codes``, e.g. ``9`` (``UN1``).
        associate_id: The business partner, an ``id`` from ``list_persons``, e.g. ``7``;
            a new person is created with ``create_person`` first.
        reference: A reference or receipt number, at most 100 characters, e.g. ``"RE-1"``.
        notes: Notes, limited HTML allowed, e.g. ``"<p>paid in cash</p>"``.
        items: The lines of a collective entry, each with ``account_id`` and ``debit`` or
            ``credit``, and optionally ``description``, ``tax_id``, ``associate_id`` and
            ``allocations``, e.g. ``[{"account_id": 3, "debit": 500},
            {"account_id": 42, "credit": 500}]``.
        allocations: Allocations to cost centers, each a ``share`` and a
            ``to_cost_center_id`` from ``list_cost_centers``, e.g.
            ``[{"share": 1, "to_cost_center_id": 2}]``.
        attachments: Files to attach, e.g. ``[{"file_id": 24}]``.
        currency_id: A currency, an ``id`` from ``list_currencies``; the default currency
            when left out.
        currency_rate: The exchange rate into the default currency, e.g. ``0.92``.
        sequence_number_id: The sequence number that generates ``reference``, an ``id`` from
            ``list_sequence_numbers``, e.g. ``6``.
        recurrence: How often the entry repeats: ``MONTHLY``, ``WEEKLY``, ``DAILY``,
            ``YEARLY``, ``SEMESTRAL``, ``QUARTERLY``, ``BI_MONTHLY`` or ``BI_WEEKLY``.
        start_date: The next date the entry repeats on, e.g. ``2026-11-01``.
        end_date: The date the recurrence stops, e.g. ``2027-12-31``.
        days_before: Create the next entry this many days before ``start_date``, e.g. ``5``.
        notify_type: Who is notified of a repeated entry: ``NONE``, ``USER``, ``PERSON``,
            ``RESPONSIBLE_PERSON`` or ``EMAIL``.
        notify_email: The address notified with ``notify_type`` ``EMAIL``.
        notify_person_id: The person notified with ``notify_type`` ``PERSON``.
        notify_user_id: The user notified with ``notify_type`` ``USER``. Upstream documents
            no list of users. ``list_journal_entries``, ``get_journal_entry``, ``list_orders``
            and ``get_order`` return a record's ``notify_user_id``, and ``list_persons`` and
            ``get_person`` a person's ``user_id``. No recorded answer holds either filled.
        custom: Custom field values by upstream's name, ``customField<id>`` with an
            ``id`` from ``list_custom_fields`` (``type`` ``JOURNAL``), e.g.
            ``{"customField1": "Projekt A"}``.
        lang: The language of upstream's answer, its refusal's messages among them: ``de``,
            ``fr``, ``it`` or ``en``, e.g. ``de``; sent with every request of the call,
            and upstream's default when left out.
        confirm: ``true`` books the entry; ``false`` (the default) only previews it.
    """
    _check_associate(associate_id)
    item_inputs = _inputs("items", items, JournalItemInput)
    allocation_inputs = _inputs("allocations", allocations, AllocationInput)
    attachment_inputs = _inputs("attachments", attachments, AttachmentInput)
    _choices(notify_type=(notify_type, NOTIFY_TYPES), recurrence=(recurrence, RECURRENCES))
    _check_lang(lang)
    fields = api.journal_fields(
        amount=amount,
        credit_id=credit_id,
        debit_id=debit_id,
        allocations=allocation_inputs,
        associate_id=associate_id,
        attachments=attachment_inputs,
        currency_id=currency_id,
        currency_rate=currency_rate,
        custom=_custom(custom),
        date_added=date_added,
        days_before=days_before,
        end_date=end_date,
        items=item_inputs,
        notes=notes,
        notify_email=notify_email,
        notify_person_id=notify_person_id,
        notify_type=notify_type,
        notify_user_id=notify_user_id,
        recurrence=recurrence,
        reference=reference,
        sequence_number_id=sequence_number_id,
        start_date=start_date,
        tax_id=tax_id,
        title=title,
    )
    fields = with_lang(fields, lang)
    endpoint = "journal/create.json"
    if confirm is not True:
        return _preview(org, endpoint, fields, reads=[])
    answer = await api.journal_create(org, fields)
    return _performed(org, endpoint, fields, answer)


async def update_journal_entry_async(
    org: str,
    id: int,
    *,
    date_added: date | None = None,
    amount: Decimal | None = None,
    debit_id: int | None = None,
    credit_id: int | None = None,
    title: str | None = None,
    tax_id: int | None = None,
    associate_id: int | None = None,
    reference: str | None = None,
    notes: str | None = None,
    items: list[JournalItemInput] | None = None,
    allocations: list[AllocationInput] | None = None,
    attachments: list[AttachmentInput] | None = None,
    currency_id: int | None = None,
    currency_rate: Decimal | None = None,
    sequence_number_id: int | None = None,
    recurrence: Recurrence | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    days_before: int | None = None,
    notify_type: NotifyType | None = None,
    notify_email: str | None = None,
    notify_person_id: int | None = None,
    notify_user_id: int | None = None,
    custom: Mapping[str, str] | None = None,
    clear: list[str] | None = None,
    lang: Lang | None = None,
    confirm: bool = False,
) -> Result[JournalOutcome]:
    """Change a manual journal entry; without confirm=true it only previews the change.

    The entry is read first, the parameters given are applied, and every parameter the update
    documents is sent, the stored value where none is given, since upstream empties what an
    update leaves out. Without ``confirm`` nothing is written: the preview shows the
    ``payload``, the entry as it is (``before``) and the ``changes``. Refused before anything is
    written: an entry an order or a salary run booked, a simple entry without ``amount``,
    ``debit_id`` or ``credit_id``, and one holding attachments, or allocations outside the
    documented keys, that the call does not replace or clear. A confirmed call sends two
    requests, the read and the write, five with the read's retries; the write is sent once, and
    where it fails with its outcome unknown, ``get_journal_entry`` shows whether it was applied.

    The preview reads the entry once with ``journal/read.json``, one request, and names it in
    ``reads``.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        id: The entry's ``id`` from ``list_journal_entries``, e.g. ``52``.
        date_added: The date of the entry, e.g. ``2026-10-24``.
        amount: The amount, e.g. ``125.50``; gross when ``tax_id`` is set.
        debit_id: The account on the debit side, an ``id`` from ``list_accounts``, e.g. ``3``;
            the ``id``, not the account number.
        credit_id: The account on the credit side, an ``id`` from ``list_accounts``, e.g.
            ``42``; the ``id``, not the account number.
        title: The description of the entry, at most 250 characters, e.g. ``"Miete Oktober"``.
        tax_id: A tax code, an ``id`` from ``list_tax_codes``, e.g. ``9`` (``UN1``).
        associate_id: The business partner, an ``id`` from ``list_persons``, e.g. ``7``;
            a new person is created with ``create_person`` first.
        reference: A reference or receipt number, at most 100 characters, e.g. ``"RE-1"``.
        notes: Notes, limited HTML allowed, e.g. ``"<p>paid in cash</p>"``.
        items: The lines of a collective entry, replacing the stored ones, each with
            ``account_id`` and ``debit`` or ``credit``, e.g.
            ``[{"account_id": 3, "debit": 500}, {"account_id": 42, "credit": 500}]``.
        allocations: Allocations to cost centers, replacing the stored ones, each a
            ``share`` and a ``to_cost_center_id`` from ``list_cost_centers``, e.g.
            ``[{"share": 1, "to_cost_center_id": 2}]``.
        attachments: Files to attach, replacing the stored ones, e.g. ``[{"file_id": 24}]``.
        currency_id: A currency, an ``id`` from ``list_currencies``.
        currency_rate: The exchange rate into the default currency, e.g. ``0.92``.
        sequence_number_id: The sequence number that generates ``reference``, an ``id`` from
            ``list_sequence_numbers``, e.g. ``6``.
        recurrence: How often the entry repeats: ``MONTHLY``, ``WEEKLY``, ``DAILY``,
            ``YEARLY``, ``SEMESTRAL``, ``QUARTERLY``, ``BI_MONTHLY`` or ``BI_WEEKLY``.
        start_date: The next date the entry repeats on, e.g. ``2026-11-01``.
        end_date: The date the recurrence stops, e.g. ``2027-12-31``.
        days_before: Create the next entry this many days before ``start_date``, e.g. ``5``.
        notify_type: ``NONE``, ``USER``, ``PERSON``, ``RESPONSIBLE_PERSON`` or ``EMAIL``.
        notify_email: The address notified with ``notify_type`` ``EMAIL``.
        notify_person_id: The person notified with ``notify_type`` ``PERSON``.
        notify_user_id: The user notified with ``notify_type`` ``USER``. Upstream documents
            no list of users. ``list_journal_entries``, ``get_journal_entry``, ``list_orders``
            and ``get_order`` return a record's ``notify_user_id``, and ``list_persons`` and
            ``get_person`` a person's ``user_id``. No recorded answer holds either filled.
        custom: Custom field values to set by upstream's name, ``customField<id>`` with
            an ``id`` from ``list_custom_fields`` (``type`` ``JOURNAL``), e.g.
            ``{"customField1": "Projekt B"}``; the other stored values are kept.
        clear: Parameters to send empty, by these names, e.g. ``["tax_id", "notes"]``;
            ``["custom"]`` empties every custom field. A parameter cannot be both given
            and cleared, and ``sequence_number_id``, not stored and sent only when
            given, cannot be cleared.
        lang: The language of upstream's answer, its refusal's messages among them: ``de``,
            ``fr``, ``it`` or ``en``, e.g. ``de``; sent with every request of the call,
            and upstream's default when left out.
        confirm: ``true`` writes the change; ``false`` (the default) only previews it; ``true``
            reads the entry again and recomputes the payload, which can differ from the preview's if
            the entry changed in between.
    """
    _check_id(id)
    _check_lang(lang)
    _check_associate(associate_id)
    given = _given(
        date_added=date_added,
        amount=amount,
        debit_id=debit_id,
        credit_id=credit_id,
        title=title,
        tax_id=tax_id,
        associate_id=associate_id,
        reference=reference,
        notes=notes,
        items=_inputs("items", items, JournalItemInput),
        allocations=_inputs("allocations", allocations, AllocationInput),
        attachments=_inputs("attachments", attachments, AttachmentInput),
        currency_id=currency_id,
        currency_rate=currency_rate,
        sequence_number_id=sequence_number_id,
        recurrence=recurrence,
        start_date=start_date,
        end_date=end_date,
        days_before=days_before,
        notify_type=notify_type,
        notify_email=notify_email,
        notify_person_id=notify_person_id,
        notify_user_id=notify_user_id,
    )
    _choices(notify_type=(notify_type, NOTIFY_TYPES), recurrence=(recurrence, RECURRENCES))
    cleared = _clear_names(clear, JOURNAL_UPDATE, given, custom)
    changes = _changes(api.journal_fields, JOURNAL_UPDATE, given, cleared, custom)
    read = await api.journal_read(org, id, lang=lang)
    entry = read.payload
    booked = _booked(entry, "updated")
    if booked is not None:
        raise booked
    values, stored = _journal_values(entry)
    blocked = _blocked(stored, [*given, *cleared])
    if blocked is not None:
        raise _cannot_carry("journal entry", blocked)
    merged = {**values, **given, "custom": api.merge_custom(entry.custom, custom or {})}
    merged.update(_cleared(cleared))
    if not merged["items"]:
        for name, upstream in (
            ("amount", "amount"),
            ("credit_id", "creditId"),
            ("debit_id", "debitId"),
        ):
            if merged[name] is None:
                raise _missing(
                    "journal entry", upstream, "pass amount, credit_id and debit_id, or items"
                )
    fields = api.journal_fields(id=entry.id, **merged)
    fields = with_lang(fields, lang)
    endpoint = "journal/update.json"
    if confirm is not True:
        before = _journal_entry_detail(entry)
        return _preview(
            org,
            endpoint,
            fields,
            reads=["journal/read.json"],
            retrieved_at=read.retrieved_at,
            before=before,
            changes=changes,
        )
    answer = await api.journal_update(org, fields)
    return _performed(org, endpoint, fields, answer)


async def delete_journal_entry_async(
    org: str, id: int, *, lang: Lang | None = None, confirm: bool = False
) -> Result[JournalOutcome]:
    """Delete one manual journal entry; without confirm=true it only shows the entry.

    The entry is read first, with ``confirm`` as well, and one that an order or a salary run
    booked is refused with ``InvalidRequestError`` before anything is deleted, as
    ``update_journal_entry`` refuses it: upstream documents that such entries cannot be deleted
    here, and a confirmed delete reads again, so the check holds for the entry as it is when
    deleted. Without ``confirm`` nothing is deleted: the preview shows the entry (``before``)
    and the ``payload``, ``ids`` with this one id. A confirmed call sends two requests, the read
    and the delete, five with the read's retries; the delete is sent once, and where it fails
    with its outcome unknown, ``get_journal_entry`` shows whether it was applied.

    The preview reads the entry once with ``journal/read.json``, one request, and names it in
    ``reads``.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        id: The entry's ``id`` from ``list_journal_entries``, e.g. ``52``. An unknown id raises
            ``NotFoundError`` at the read, and an entry deleted between the read and the delete is
            refused by upstream with ``RequestRejected`` ("This book entry does not exist.",
            observed).
        lang: The language of upstream's answer, its refusal's messages among them: ``de``,
            ``fr``, ``it`` or ``en``, e.g. ``de``; sent with every request of the call,
            and upstream's default when left out.
        confirm: ``true`` deletes the entry; ``false`` (the default) only shows it.
    """
    _check_id(id)
    _check_lang(lang)
    fields = api.delete_fields([id], lang)
    endpoint = "journal/delete.json"
    read = await api.journal_read(org, id, lang=lang)
    entry = read.payload
    booked = _booked(entry, "deleted")
    if booked is not None:
        raise booked
    if confirm is not True:
        return _preview(
            org,
            endpoint,
            fields,
            reads=["journal/read.json"],
            retrieved_at=read.retrieved_at,
            before=_journal_entry_detail(entry),
        )
    answer = await api.journal_delete(org, [id], lang=lang)
    return _performed(org, endpoint, fields, answer)


# Persons -----------------------------------------------------------------------------


def _addresses(person: PersonDetail) -> list[PersonAddressInput]:
    """The record's addresses under the keys the ``addresses`` table documents."""
    return [
        PersonAddressInput.model_validate(
            {
                "type": address.type,
                "address": address.address,
                "canton": address.canton,
                "city": address.city,
                "company": address.company,
                "country": address.country,
                "first_name": address.first_name,
                "is_hide_company": address.is_hide_company,
                "is_hide_name": address.is_hide_name,
                "last_name": address.last_name,
                "zip": address.zip,
            }
        )
        for address in person.addresses
    ]


def _contacts(person: PersonDetail) -> list[PersonContactInput]:
    """The record's contacts under the keys the ``contacts`` table documents."""
    return [
        PersonContactInput.model_validate(
            {"address": contact.address, "type": contact.type, "notes": contact.notes}
        )
        for contact in person.contacts
    ]


def _person_values(
    person: PersonDetail,
) -> tuple[dict[str, Any], dict[str, str | None], list[str]]:
    """Every ``update.json`` parameter of ``person``, what it cannot carry or cannot know.

    As ``docs/upstream/OBSERVED.md`` notes, ``person/read.json`` returns every stored
    documented field under its
    own name and leaves out the empty ones, so a field the read lacks is empty, and the
    mapping takes each by name. Three fields were not seen come back: ``insuranceNr`` and
    ``insuranceMemberNr`` (not stored for a person who is no insurance, as documented;
    for an insurance, unverified) and ``userId`` (not sent: it links a CashCtrl login).
    For an insurance or an employee, a lack of them is therefore unknown, not empty, and
    the update needs them given or cleared.

    ``sequenceNumberId`` is not stored: an update leaves it out, so ``nr`` stays as it
    is. ``attachments``, ``children``, ``insuranceContracts``, ``servicePeriods`` and
    ``certificateValues`` were only ever seen empty; a record holding one of them cannot
    be carried over. ``bankAccounts`` go back under the keys their table documents,
    ``iban`` included (``_bank_accounts``); one outside them cannot be carried. Addresses and
    contacts are carried with the keys their tables document; one outside upstream's
    value sets cannot be carried, nor an address with a ``titleId`` (stored and read back,
    observed, but not in the addresses table) nor a contact with a ``purpose`` (not in the
    contacts table; sent, it was not stored).
    """
    bank_accounts = _bank_accounts(person.bank_accounts)
    stored: dict[str, str | None] = {
        "attachments": _never_seen("attachments", person.attachments),
        "bank_accounts": _outside("bank_accounts") if bank_accounts is None else None,
        "children": _never_seen("children", person.children),
        "insurance_contracts": _never_seen("insurance_contracts", person.insurance_contracts),
        "service_periods": _never_seen("service_periods", person.service_periods),
        "certificate_values": _never_seen(
            "certificate_values", person.certificate_values or person.certificate_values_map
        ),
    }
    addresses: list[PersonAddressInput] | None = None
    contacts: list[PersonContactInput] | None = None
    try:
        addresses = _addresses(person)
    except ValidationError:
        stored["addresses"] = "addresses, one outside the documented value sets"
    if any(address.title_id is not None for address in person.addresses):
        stored["addresses"] = "addresses, one with a titleId the addresses table does not document"
    try:
        contacts = _contacts(person)
    except ValidationError:
        stored["contacts"] = "contacts, one outside the documented value sets"
    if any(contact.purpose is not None for contact in person.contacts):
        stored["contacts"] = "contacts, one with a purpose the contacts table does not document"
    unknown = [
        name
        for name, applies in (
            ("insurance_nr", person.is_insurance),
            ("insurance_member_nr", person.is_insurance),
            ("user_id", person.is_employee),
        )
        if applies and getattr(person, name) is None
    ]
    values: dict[str, Any] = {
        "company": person.company,
        "first_name": person.first_name,
        "last_name": person.last_name,
        "addresses": addresses,
        "alt_name": person.alt_name,
        "bank_accounts": bank_accounts or None,
        "bank_data": person.bank_data,
        "category_id": person.category_id,
        "certificate_template_id": person.certificate_template_id,
        "color": person.color,
        "contacts": contacts,
        "custom": person.custom,
        "date_birth": _day(person.date_birth),
        "department": person.department,
        "discount_percentage": person.discount_percentage,
        "industry": person.industry,
        "insurance_member_nr": person.insurance_member_nr,
        "insurance_nr": person.insurance_nr,
        "is_auto_fill_responsible_person": person.is_auto_fill_responsible_person,
        "is_customer": person.is_customer,
        "is_employee": person.is_employee,
        "is_family": person.is_family,
        "is_inactive": person.is_inactive,
        "is_insurance": person.is_insurance,
        "is_vendor": person.is_vendor,
        "language": person.language,
        "location_id": person.location_id,
        "notes": person.notes,
        "nr": person.nr,
        "position": person.position,
        "ssn": person.ssn,
        "superior_id": person.superior_id,
        "title_id": person.title_id,
        "user_id": person.user_id,
        "vat_uid": person.vat_uid,
    }
    return values, stored, unknown


PERSON_UPDATE: dict[str, str] = {
    "company": "company",
    "first_name": "firstName",
    "last_name": "lastName",
    "addresses": "addresses",
    "alt_name": "altName",
    "attachments": "attachments",
    "bank_accounts": "bankAccounts",
    "bank_data": "bankData",
    "category_id": "categoryId",
    "certificate_template_id": "certificateTemplateId",
    "certificate_values": "certificateValues",
    "children": "children",
    "color": "color",
    "contacts": "contacts",
    "custom": "custom",
    "date_birth": "dateBirth",
    "department": "department",
    "discount_percentage": "discountPercentage",
    "industry": "industry",
    "insurance_contracts": "insuranceContracts",
    "insurance_member_nr": "insuranceMemberNr",
    "insurance_nr": "insuranceNr",
    "is_auto_fill_responsible_person": "isAutoFillResponsiblePerson",
    "is_customer": "isCustomer",
    "is_employee": "isEmployee",
    "is_family": "isFamily",
    "is_inactive": "isInactive",
    "is_insurance": "isInsurance",
    "is_vendor": "isVendor",
    "language": "language",
    "location_id": "locationId",
    "notes": "notes",
    "nr": "nr",
    "position": "position",
    "sequence_number_id": "sequenceNumberId",
    "service_periods": "servicePeriods",
    "ssn": "ssn",
    "superior_id": "superiorId",
    "title_id": "titleId",
    "user_id": "userId",
    "vat_uid": "vatUid",
}
"""Every parameter ``person/update.json`` documents but ``id``: task name to upstream name."""


def _person_inputs(
    *,
    addresses: Sequence[Any] | None,
    attachments: Sequence[Any] | None,
    bank_accounts: Sequence[Any] | None,
    children: Sequence[Any] | None,
    contacts: Sequence[Any] | None,
    insurance_contracts: Sequence[Any] | None,
    service_periods: Sequence[Any] | None,
) -> dict[str, Any]:
    return {
        "addresses": _inputs("addresses", addresses, PersonAddressInput),
        "attachments": _inputs("attachments", attachments, AttachmentInput),
        "bank_accounts": _inputs("bank_accounts", bank_accounts, BankAccountInput),
        "children": _inputs("children", children, ChildInput),
        "contacts": _inputs("contacts", contacts, PersonContactInput),
        "insurance_contracts": _inputs(
            "insurance_contracts", insurance_contracts, InsuranceContractInput
        ),
        "service_periods": _inputs("service_periods", service_periods, ServicePeriodInput),
    }


async def create_person_async(
    org: str,
    *,
    company: str | None = None,
    first_name: str | None = None,
    last_name: str | None = None,
    addresses: list[PersonAddressInput] | None = None,
    contacts: list[PersonContactInput] | None = None,
    category_id: int | None = None,
    is_customer: bool | None = None,
    is_vendor: bool | None = None,
    is_employee: bool | None = None,
    is_insurance: bool | None = None,
    is_family: bool | None = None,
    is_inactive: bool | None = None,
    nr: str | None = None,
    sequence_number_id: int | None = None,
    language: Language | None = None,
    title_id: int | None = None,
    alt_name: str | None = None,
    position: str | None = None,
    department: str | None = None,
    industry: str | None = None,
    vat_uid: str | None = None,
    bank_data: str | None = None,
    bank_accounts: list[BankAccountInput] | None = None,
    discount_percentage: Decimal | None = None,
    date_birth: date | None = None,
    color: Color | None = None,
    superior_id: int | None = None,
    notes: str | None = None,
    attachments: list[AttachmentInput] | None = None,
    user_id: int | None = None,
    is_auto_fill_responsible_person: bool | None = None,
    location_id: int | None = None,
    ssn: str | None = None,
    children: list[ChildInput] | None = None,
    service_periods: list[ServicePeriodInput] | None = None,
    certificate_template_id: int | None = None,
    certificate_values: dict[str, JsonValue] | None = None,
    insurance_nr: str | None = None,
    insurance_member_nr: str | None = None,
    insurance_contracts: list[InsuranceContractInput] | None = None,
    custom: Mapping[str, str] | None = None,
    lang: Lang | None = None,
    confirm: bool = False,
) -> Result[PersonOutcome]:
    """Create a person (customer, vendor, employee, ...); without confirm=true only a preview.

    Without ``confirm`` nothing is written: the preview, ``performed`` false, holds the exact
    ``payload`` CashCtrl would receive; ``confirm=true`` answers ``performed`` true with
    ``insert_id``, the new person's id. Upstream needs at least one of ``company``,
    ``first_name`` or ``last_name`` and refuses a person without, naming the fields. A role flag
    left out is not sent, so upstream applies its default. The write is sent once: where it
    fails with its outcome unknown, ``list_persons`` shows whether the person was created.

    The preview sends no request, and its ``reads`` is empty.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        company: The company name, at most 100 characters, e.g. ``"Muster AG"``.
        first_name: The first name, at most 50 characters, e.g. ``"Anna"``.
        last_name: The last name, at most 50 characters, e.g. ``"Muster"``.
        addresses: Addresses, each with ``type`` (``MAIN``, ``INVOICE``, ``DELIVERY``,
            ``SALARY``, ``HISTORICAL``, ``OTHER``) and optionally ``address``, ``zip``,
            ``city``, ``canton`` (``ZH``), ``country`` (ISO 3166 alpha-3, ``CHE``),
            ``company``, ``first_name``, ``last_name``, ``is_hide_company``,
            ``is_hide_name``, e.g. ``[{"type": "MAIN", "address": "Musterstrasse 1",
            "zip": "8001", "city": "Zürich", "country": "CHE"}]``.
        contacts: Contact information, each with ``type`` (``EMAIL_WORK``,
            ``EMAIL_INVOICE``, ``PHONE_WORK``, ``MOBILE_WORK``, ``WEBSITE``, ...) and
            ``address``, optionally ``notes``, e.g.
            ``[{"type": "EMAIL_WORK", "address": "info@muster.example"}]``.
        category_id: A person category, an ``id`` from ``list_person_categories``,
            e.g. ``1``.
        is_customer: ``true`` for a customer.
        is_vendor: ``true`` for a vendor.
        is_employee: ``true`` for an employee.
        is_insurance: ``true`` for an insurance company.
        is_family: ``true`` for a family.
        is_inactive: ``true`` marks the person inactive; upstream's default is false.
        nr: The person number, at most 50 characters, e.g. ``"K-1001"``. Without it and
            ``sequence_number_id`` upstream may number the person from a sequence itself.
        sequence_number_id: The sequence number that generates ``nr``, an ``id`` from
            ``list_sequence_numbers``, e.g. ``5``.
        language: ``DE``, ``EN``, ``FR`` or ``IT``, e.g. for documents.
        title_id: A title (Mr., Mrs., Dr.), an ``id`` from ``list_person_titles``,
            e.g. ``1``.
        alt_name: An alternative name for the organisational chart.
        position: The job title, at most 100 characters.
        department: The department, at most 100 characters.
        industry: The industry or trade, at most 100 characters.
        vat_uid: The VAT number (UID), at most 32 characters, e.g. ``"CHE-123.456.789"``.
        bank_data: Unstructured bank information when no IBAN is known.
        bank_accounts: Bank accounts, each with ``iban`` and ``type`` (``DEFAULT``,
            ``ORDER``, ``SALARY``, ``HISTORICAL``, ``OTHER``), optionally ``bic``,
            ``notes``; each ``iban`` is sent as given and shown as ``REDACTED`` in the
            preview and in ``meta.request``.
        discount_percentage: A discount for orders, 0 to 100, e.g. ``5``.
        date_birth: The date of birth, e.g. ``1980-05-17``.
        color: The colour in the organisational chart: ``BLUE``, ``GREEN``, ``RED``,
            ``YELLOW``, ``ORANGE``, ``BLACK``, ``GRAY``, ``BROWN``, ``VIOLET``, ``PINK``.
        superior_id: The superior, an ``id`` from ``list_persons``.
        notes: Notes, limited HTML allowed.
        attachments: Files to attach, e.g. ``[{"file_id": 24}]``.
        user_id: The CashCtrl user linked to an employee. Upstream documents no list of
            users. ``list_persons`` and ``get_person`` return the ``user_id`` of a person,
            which no recorded answer holds filled.
        is_auto_fill_responsible_person: ``true`` fills this person in as responsible
            person on order documents (with ``user_id``).
        location_id: The employee's workplace, an ``id`` from ``list_locations``.
        ssn: The employee's social security number; sent as given, shown as
            ``REDACTED`` in the preview and in ``meta.request``.
        children: Children of an employee or family, each with ``name``.
        service_periods: Service periods of an employee, each with ``date_entry``.
        certificate_template_id: The salary certificate template of an employee, an ``id`` from
            ``list_certificate_templates``.
        certificate_values: Values printed on the salary certificate, e.g.
            ``{"F": true, "2.3a": "Bonus"}``.
        insurance_nr: The insurance number of an insurance.
        insurance_member_nr: The member number at an insurance.
        insurance_contracts: Insurance contracts, each with ``type_id``, an ``id`` from
            ``list_insurance_types``.
        custom: Custom field values by upstream's name, ``customField<id>`` with an
            ``id`` from ``list_custom_fields`` (``type`` ``PERSON``), e.g.
            ``{"customField2": "Gold"}``.
        lang: The language of upstream's answer, its refusal's messages among them: ``de``,
            ``fr``, ``it`` or ``en``, e.g. ``de``; sent with every request of the call,
            and upstream's default when left out.
        confirm: ``true`` creates the person; ``false`` (the default) only previews it.
    """
    lists = _person_inputs(
        addresses=addresses,
        attachments=attachments,
        bank_accounts=bank_accounts,
        children=children,
        contacts=contacts,
        insurance_contracts=insurance_contracts,
        service_periods=service_periods,
    )
    _choices(language=(language, LANGUAGES), color=(color, COLORS))
    _check_lang(lang)
    fields = api.person_fields(
        company=company,
        first_name=first_name,
        last_name=last_name,
        alt_name=alt_name,
        bank_data=bank_data,
        category_id=category_id,
        certificate_template_id=certificate_template_id,
        certificate_values=certificate_values,
        color=color,
        custom=_custom(custom),
        date_birth=date_birth,
        department=department,
        discount_percentage=discount_percentage,
        industry=industry,
        insurance_member_nr=insurance_member_nr,
        insurance_nr=insurance_nr,
        is_auto_fill_responsible_person=is_auto_fill_responsible_person,
        is_customer=is_customer,
        is_employee=is_employee,
        is_family=is_family,
        is_inactive=is_inactive,
        is_insurance=is_insurance,
        is_vendor=is_vendor,
        language=language,
        location_id=location_id,
        notes=notes,
        nr=nr,
        position=position,
        sequence_number_id=sequence_number_id,
        ssn=ssn,
        superior_id=superior_id,
        title_id=title_id,
        user_id=user_id,
        vat_uid=vat_uid,
        **lists,
    )
    fields = with_lang(fields, lang)
    endpoint = "person/create.json"
    if confirm is not True:
        return _preview(org, endpoint, fields, reads=[])
    answer = await api.person_create(org, fields)
    return _performed(org, endpoint, fields, answer)


async def update_person_async(
    org: str,
    id: int,
    *,
    company: str | None = None,
    first_name: str | None = None,
    last_name: str | None = None,
    addresses: list[PersonAddressInput] | None = None,
    contacts: list[PersonContactInput] | None = None,
    category_id: int | None = None,
    is_customer: bool | None = None,
    is_vendor: bool | None = None,
    is_employee: bool | None = None,
    is_insurance: bool | None = None,
    is_family: bool | None = None,
    is_inactive: bool | None = None,
    nr: str | None = None,
    sequence_number_id: int | None = None,
    language: Language | None = None,
    title_id: int | None = None,
    alt_name: str | None = None,
    position: str | None = None,
    department: str | None = None,
    industry: str | None = None,
    vat_uid: str | None = None,
    bank_data: str | None = None,
    bank_accounts: list[BankAccountInput] | None = None,
    discount_percentage: Decimal | None = None,
    date_birth: date | None = None,
    color: Color | None = None,
    superior_id: int | None = None,
    notes: str | None = None,
    attachments: list[AttachmentInput] | None = None,
    user_id: int | None = None,
    is_auto_fill_responsible_person: bool | None = None,
    location_id: int | None = None,
    ssn: str | None = None,
    children: list[ChildInput] | None = None,
    service_periods: list[ServicePeriodInput] | None = None,
    certificate_template_id: int | None = None,
    certificate_values: dict[str, JsonValue] | None = None,
    insurance_nr: str | None = None,
    insurance_member_nr: str | None = None,
    insurance_contracts: list[InsuranceContractInput] | None = None,
    custom: Mapping[str, str] | None = None,
    clear: list[str] | None = None,
    lang: Lang | None = None,
    confirm: bool = False,
) -> Result[PersonOutcome]:
    """Change a person; without confirm=true it only previews the change.

    The person is read first, the parameters given are applied, and every parameter the update
    documents is sent, the stored value where none is given, since upstream empties what an
    update leaves out; ``addresses`` and ``contacts`` given replace the stored lists whole.
    Without ``confirm`` nothing is written: the preview shows the ``payload``, the person as it
    is (``before``) and the ``changes``. Refused before anything is written, unless the call
    gives or clears what is missing: a person with neither company nor name, and one holding
    what the update cannot carry over (``clear``). A confirmed call sends two requests, the read
    and the write, five with the read's retries; the write is sent once, and where it fails with
    its outcome unknown, ``get_person`` shows whether it was applied.

    The preview reads the person once with ``person/read.json``, one request, and names it in
    ``reads``.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        id: The person's ``id`` from ``list_persons``, e.g. ``13``; not its number ``nr``.
        company: The company name, at most 100 characters, e.g. ``"Muster AG"``.
        first_name: The first name, at most 50 characters, e.g. ``"Anna"``.
        last_name: The last name, at most 50 characters, e.g. ``"Muster"``.
        addresses: Addresses replacing the stored ones, each with ``type`` (``MAIN``,
            ``INVOICE``, ...) and optionally ``address``, ``zip``, ``city``, ``canton``,
            ``country`` (``CHE``), e.g. ``[{"type": "MAIN", "city": "Bern"}]``.
        contacts: Contact information replacing the stored ones, each with ``type``
            (``EMAIL_WORK``, ``PHONE_WORK``, ...) and ``address``.
        category_id: A person category, an ``id`` from ``list_person_categories``,
            e.g. ``1``.
        is_customer: ``true`` for a customer, ``false`` to drop the role.
        is_vendor: ``true`` for a vendor, ``false`` to drop the role.
        is_employee: ``true`` for an employee.
        is_insurance: ``true`` for an insurance company.
        is_family: ``true`` for a family.
        is_inactive: ``true`` marks the person inactive.
        nr: The person number, at most 50 characters, e.g. ``"K-1001"``.
        sequence_number_id: The sequence number that generates ``nr``, an ``id`` from
            ``list_sequence_numbers``, e.g. ``5``.
        language: ``DE``, ``EN``, ``FR`` or ``IT``.
        title_id: A title (Mr., Mrs., Dr.), an ``id`` from ``list_person_titles``,
            e.g. ``1``.
        alt_name: An alternative name for the organisational chart.
        position: The job title, at most 100 characters.
        department: The department, at most 100 characters.
        industry: The industry or trade, at most 100 characters.
        vat_uid: The VAT number (UID), e.g. ``"CHE-123.456.789"``.
        bank_data: Unstructured bank information when no IBAN is known.
        bank_accounts: Bank accounts replacing the stored ones, each with ``iban`` and
            ``type``; each ``iban`` is shown as ``REDACTED`` in the preview and in
            ``meta.request``.
        discount_percentage: A discount for orders, 0 to 100, e.g. ``5``.
        date_birth: The date of birth, e.g. ``1980-05-17``.
        color: ``BLUE``, ``GREEN``, ``RED``, ``YELLOW``, ``ORANGE``, ``BLACK``, ``GRAY``,
            ``BROWN``, ``VIOLET`` or ``PINK``.
        superior_id: The superior, an ``id`` from ``list_persons``.
        notes: Notes, limited HTML allowed.
        attachments: Files to attach, replacing the stored ones, e.g. ``[{"file_id": 24}]``.
        user_id: The CashCtrl user linked to an employee. Upstream documents no list of
            users. ``list_persons`` and ``get_person`` return the ``user_id`` of a person,
            which no recorded answer holds filled.
        is_auto_fill_responsible_person: ``true`` fills this person in as responsible
            person on order documents.
        location_id: The employee's workplace, an ``id`` from ``list_locations``.
        ssn: The employee's social security number; sent as given, shown as
            ``REDACTED`` in the preview and in ``meta.request``.
        children: Children replacing the stored ones, each with ``name``.
        service_periods: Service periods replacing the stored ones, each with
            ``date_entry``.
        certificate_template_id: The salary certificate template of an employee, an ``id`` from
            ``list_certificate_templates``.
        certificate_values: Values printed on the salary certificate, replacing the
            stored ones, e.g. ``{"F": true}``.
        insurance_nr: The insurance number of an insurance.
        insurance_member_nr: The member number at an insurance.
        insurance_contracts: Insurance contracts replacing the stored ones, each with
            ``type_id``, an ``id`` from ``list_insurance_types``.
        custom: Custom field values to set by upstream's name, ``customField<id>`` with
            an ``id`` from ``list_custom_fields`` (``type`` ``PERSON``), e.g.
            ``{"customField2": "Silber"}``; the other stored values are kept.
        clear: Parameters to send empty, by these names, e.g. ``["department", "notes"]`` or
            ``["user_id"]``; ``["custom"]`` empties every custom field, and a flag such as
            ``["is_vendor"]`` is sent ``false``. A parameter cannot be both given and cleared, and
            ``sequence_number_id``, not stored and sent only when given, cannot be cleared. A person
            holding attachments, children, service periods, insurance contracts, certificate
            values, a bank account outside the documented keys, an address with a title or a
            contact with a purpose is refused unless the call replaces or clears them, since they
            cannot be carried over; so is an
            insurance whose read shows no ``insurance_nr`` or ``insurance_member_nr``, or an
            employee whose read shows no ``user_id``: the read leaves empty fields out, and these
            were never seen come back, so their absence is unknown, not empty.
        lang: The language of upstream's answer, its refusal's messages among them: ``de``,
            ``fr``, ``it`` or ``en``, e.g. ``de``; sent with every request of the call,
            and upstream's default when left out.
        confirm: ``true`` writes the change; ``false`` (the default) only previews it; ``true``
            reads the person again and recomputes the payload, which can differ from the preview's
            if the person changed in between.
    """
    _check_id(id)
    _check_lang(lang)
    lists = _person_inputs(
        addresses=addresses,
        attachments=attachments,
        bank_accounts=bank_accounts,
        children=children,
        contacts=contacts,
        insurance_contracts=insurance_contracts,
        service_periods=service_periods,
    )
    given = _given(
        company=company,
        first_name=first_name,
        last_name=last_name,
        alt_name=alt_name,
        bank_data=bank_data,
        category_id=category_id,
        certificate_template_id=certificate_template_id,
        certificate_values=certificate_values,
        color=color,
        date_birth=date_birth,
        department=department,
        discount_percentage=discount_percentage,
        industry=industry,
        insurance_member_nr=insurance_member_nr,
        insurance_nr=insurance_nr,
        is_auto_fill_responsible_person=is_auto_fill_responsible_person,
        is_customer=is_customer,
        is_employee=is_employee,
        is_family=is_family,
        is_inactive=is_inactive,
        is_insurance=is_insurance,
        is_vendor=is_vendor,
        language=language,
        location_id=location_id,
        notes=notes,
        nr=nr,
        position=position,
        sequence_number_id=sequence_number_id,
        ssn=ssn,
        superior_id=superior_id,
        title_id=title_id,
        user_id=user_id,
        vat_uid=vat_uid,
        **lists,
    )
    _choices(language=(language, LANGUAGES), color=(color, COLORS))
    cleared = _clear_names(clear, PERSON_UPDATE, given, custom)
    changes = _changes(api.person_fields, PERSON_UPDATE, given, cleared, custom)
    read = await api.person_read(org, id, lang=lang)
    person = read.payload
    values, stored, unknown = _person_values(person)
    decided = [*given, *cleared]
    blocked = _blocked(stored, decided)
    if blocked is not None:
        raise _cannot_carry("person", blocked)
    for name in unknown:
        if name not in decided:
            raise refused(
                f"the person's read shows no {name}; person/read.json leaves empty fields "
                "out, and this one was never seen come back, so whether it is stored is "
                f"unknown and the update could empty it; pass {name} or name it in clear",
                sent=nothing_written("person"),
            )
    merged = {**values, **given, "custom": api.merge_custom(person.custom, custom or {})}
    merged.update(_cleared(cleared))
    if not any(merged[name] for name in ("company", "first_name", "last_name")):
        raise _missing(
            "person",
            "company, firstName, lastName",
            "upstream needs one of them; pass company, first_name or last_name",
        )
    fields = api.person_fields(id=person.id, **merged)
    fields = with_lang(fields, lang)
    endpoint = "person/update.json"
    if confirm is not True:
        before = _person_detail(person)
        return _preview(
            org,
            endpoint,
            fields,
            reads=["person/read.json"],
            retrieved_at=read.retrieved_at,
            before=before,
            changes=changes,
        )
    answer = await api.person_update(org, fields)
    return _performed(org, endpoint, fields, answer)


async def delete_person_async(
    org: str, id: int, *, lang: Lang | None = None, confirm: bool = False
) -> Result[PersonOutcome]:
    """Delete one person; without confirm=true it only shows the person.

    Without ``confirm`` nothing is deleted: the preview shows the person that would be deleted
    (``before``) and the ``payload``, ``ids`` with this one id. ``confirm=true`` deletes the
    person, without reading it first; upstream decides whether a person with bookings or orders
    may go. The delete is sent once: where it fails with its outcome unknown, ``get_person``
    shows whether it was applied.

    The preview reads the person once with ``person/read.json``, one request, and names it in
    ``reads``.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        id: The person's ``id`` from ``list_persons``, e.g. ``13``; not its number ``nr``.
        lang: The language of upstream's answer, its refusal's messages among them: ``de``,
            ``fr``, ``it`` or ``en``, e.g. ``de``; sent with every request of the call,
            and upstream's default when left out.
        confirm: ``true`` deletes the person; ``false`` (the default) only shows it.
    """
    _check_id(id)
    _check_lang(lang)
    fields = api.delete_fields([id], lang)
    endpoint = "person/delete.json"
    if confirm is not True:
        read = await api.person_read(org, id, lang=lang)
        person = read.payload
        return _preview(
            org,
            endpoint,
            fields,
            reads=["person/read.json"],
            retrieved_at=read.retrieved_at,
            before=_person_detail(person),
        )
    answer = await api.person_delete(org, [id], lang=lang)
    return _performed(org, endpoint, fields, answer)


# Orders ------------------------------------------------------------------------------


async def create_order_async(
    org: str,
    *,
    associate_id: int | list[int],
    category_id: int,
    date: date,
    items: list[OrderItemInput] | None = None,
    nr: str | None = None,
    description: str | None = None,
    status_id: int | None = None,
    account_id: int | None = None,
    language: Language | None = None,
    due_days: int | None = None,
    discount_percentage: Decimal | None = None,
    is_display_item_gross: bool | None = None,
    currency_id: int | None = None,
    currency_rate: Decimal | None = None,
    sequence_number_id: int | None = None,
    group_id: int | None = None,
    previous_id: int | None = None,
    responsible_person_id: int | None = None,
    rounding_id: int | None = None,
    notes: str | None = None,
    attachments: list[AttachmentInput] | None = None,
    recurrence: Recurrence | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    days_before: int | None = None,
    notify_type: NotifyType | None = None,
    notify_email: str | None = None,
    notify_person_id: int | None = None,
    notify_user_id: int | None = None,
    custom: Mapping[str, str] | None = None,
    lang: Lang | None = None,
    confirm: bool = False,
) -> Result[OrderOutcome]:
    """Create an order (offer, invoice, purchase order, ...); without confirm=true a preview.

    Without ``confirm`` nothing is written: the preview, ``performed`` false, holds the exact
    ``payload`` CashCtrl would receive; ``confirm=true`` answers ``performed`` true with
    ``insert_id``, the new order's id. The category decides the kind of document and its
    statuses; without ``status_id`` the order gets the category's first status (Draft for the
    default invoice category, which books nothing). The items' ``unit_price`` was read as gross,
    VAT included, on the demo organisation. Without ``nr`` upstream numbers the order from the
    category's sequence, if it has one, and refuses it otherwise. The write is sent once: where
    it fails with its outcome unknown, ``list_orders`` shows whether the order was created.

    The preview sends no request, and its ``reads`` is empty.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        associate_id: The business partner, an ``id`` from ``list_persons``, e.g. ``7``;
            several ids, e.g. ``[7, 8]``, create one document per partner.
        category_id: The order category, an ``id`` from ``list_order_categories``,
            e.g. ``4`` (the default invoice category).
        date: The date of the order, e.g. ``2026-10-24``.
        items: The items, each with ``account_id`` (an ``id`` from ``list_accounts``:
            revenue for sales, expense for purchase), ``name`` and ``unit_price``,
            optionally ``quantity`` (default 1), ``tax_id`` (from ``list_tax_codes``),
            ``description``, ``article_nr``, ``discount_percentage``, ``unit_id`` (from
            ``list_units``), ``inventory_id`` (from ``list_articles``), ``type``
            (``ARTICLE``, ``TEXT``, ``PAGEBREAK``, ``SUBTOTAL``, ``TITLE``,
            ``OPTIONTOTAL``) and ``allocations`` (each a ``share`` and a
            ``to_cost_center_id`` from ``list_cost_centers``), e.g.
            ``[{"account_id": 42, "name": "Beratung", "unit_price": 150, "quantity": 2,
            "tax_id": 9}]``.
        nr: The order number, at most 50 characters, e.g. ``"RE-2026-201"``.
        description: A description of the document, at most 200 characters.
        status_id: A status of the category, an id from its ``status`` in
            ``list_order_categories``, e.g. ``12``.
        account_id: The account, e.g. the debtors account, an ``id`` from
            ``list_accounts``, not the account number; the category's when left out.
        language: The document's language: ``DE``, ``EN``, ``FR`` or ``IT``.
        due_days: Days until payment is due, e.g. ``30``.
        discount_percentage: A discount on the whole order, 0 to 100, e.g. ``2``.
        is_display_item_gross: ``true`` shows item totals gross; upstream's default is net.
        currency_id: A currency, an ``id`` from ``list_currencies``.
        currency_rate: The exchange rate into the default currency, e.g. ``0.92``.
        sequence_number_id: The sequence number that generates ``nr``, an ``id`` from
            ``list_sequence_numbers``; the category's when left out.
        group_id: The order group (dossier) to put the order in, the ``group_id`` of an
            order from ``list_orders``, e.g. ``3``, since upstream documents no list of
            groups.
        previous_id: The order this one continues (offer to invoice), e.g. ``2``.
        responsible_person_id: The responsible person, an ``id`` from ``list_persons``.
        rounding_id: The rounding of the grand total, an ``id`` from ``list_roundings``,
            e.g. ``1``.
        notes: Notes, limited HTML allowed.
        attachments: Files to attach, e.g. ``[{"file_id": 24}]``.
        recurrence: How often the order repeats: ``MONTHLY``, ``WEEKLY``, ``DAILY``,
            ``YEARLY``, ``SEMESTRAL``, ``QUARTERLY``, ``BI_MONTHLY`` or ``BI_WEEKLY``.
        start_date: The next date the order repeats on, e.g. ``2026-11-01``.
        end_date: The date the recurrence stops, e.g. ``2027-12-31``.
        days_before: Create the next order this many days before ``start_date``.
        notify_type: ``NONE``, ``USER``, ``PERSON``, ``RESPONSIBLE_PERSON`` or ``EMAIL``.
        notify_email: The address notified with ``notify_type`` ``EMAIL``.
        notify_person_id: The person notified with ``notify_type`` ``PERSON``.
        notify_user_id: The user notified with ``notify_type`` ``USER``. Upstream documents
            no list of users. ``list_journal_entries``, ``get_journal_entry``, ``list_orders``
            and ``get_order`` return a record's ``notify_user_id``, and ``list_persons`` and
            ``get_person`` a person's ``user_id``. No recorded answer holds either filled.
        custom: Custom field values by upstream's name, ``customField<id>`` with an
            ``id`` from ``list_custom_fields`` (``type`` ``ORDER``), e.g.
            ``{"customField3": "A-17"}``.
        lang: The language of upstream's answer, its refusal's messages among them: ``de``,
            ``fr``, ``it`` or ``en``, e.g. ``de``; sent with every request of the call,
            and upstream's default when left out.
        confirm: ``true`` creates the order; ``false`` (the default) only previews it.
    """
    associates = [associate_id] if _whole(associate_id) else associate_id
    if not isinstance(associates, list) or not associates or not all(map(_whole, associates)):
        raise refused(f"associate_id takes a person's id or a list of them, not {associate_id!r}")
    item_inputs = _inputs("items", items, OrderItemInput)
    attachment_inputs = _inputs("attachments", attachments, AttachmentInput)
    _choices(
        language=(language, LANGUAGES),
        notify_type=(notify_type, NOTIFY_TYPES),
        recurrence=(recurrence, RECURRENCES),
    )
    _check_lang(lang)
    fields = api.order_fields(
        associate_id=associate_id,
        category_id=category_id,
        date=date,
        account_id=account_id,
        attachments=attachment_inputs,
        currency_id=currency_id,
        currency_rate=currency_rate,
        custom=_custom(custom),
        days_before=days_before,
        description=description,
        discount_percentage=discount_percentage,
        due_days=due_days,
        end_date=end_date,
        group_id=group_id,
        is_display_item_gross=is_display_item_gross,
        items=item_inputs,
        language=language,
        notes=notes,
        notify_email=notify_email,
        notify_person_id=notify_person_id,
        notify_type=notify_type,
        notify_user_id=notify_user_id,
        nr=nr,
        previous_id=previous_id,
        recurrence=recurrence,
        responsible_person_id=responsible_person_id,
        rounding_id=rounding_id,
        sequence_number_id=sequence_number_id,
        start_date=start_date,
        status_id=status_id,
    )
    fields = with_lang(fields, lang)
    endpoint = "order/create.json"
    if confirm is not True:
        return _preview(org, endpoint, fields, reads=[])
    answer = await api.order_create(org, fields)
    return _performed(org, endpoint, fields, answer)


def _order_items(
    order: OrderDetail | OrderDetailProjection,
) -> tuple[list[OrderItemInput] | None, str | None]:
    """The record's items as inputs, in their position, or why they cannot be carried.

    Each item is taken under the keys the ``items`` table of ``order/update.json``
    documents: ``accountId``, ``name``, ``unitPrice``, ``articleNr``, ``description``,
    ``discountPercentage``, ``inventoryId``, ``quantity``, ``taxId``, ``type`` and
    ``unitId``; what upstream computes from them (the totals, ``netUnitPrice``, the tax
    code's text) is not sent. An item's ``allocations`` go back under the keys the
    allocations table documents (``_allocations``). Its ``attachments`` and ``isOptional`` are
    not in the table: an item holding one of them cannot be carried over, nor one with
    allocations outside the documented keys, one outside the documented value sets or
    one without the mandatory ``accountId``, ``name`` or ``unitPrice``. The items are sent
    in the order of their ``pos``.
    """
    if not order.items:
        return None, None
    allocations = {item.id: _allocations(item.allocations) for item in order.items}
    if any(carried is None for carried in allocations.values()):
        return None, "items, one with allocations outside the documented keys or value sets"
    if any(item.attachments for item in order.items):
        return None, "items, one with attachments, a key the items table does not document"
    if any(item.is_optional or item.optional for item in order.items):
        return None, "items, one marked optional, a key the items table does not document"
    ordered = sorted(order.items, key=lambda item: (item.pos is None, item.pos or 0))
    try:
        inputs = [
            OrderItemInput.model_validate(
                {
                    "account_id": item.account_id,
                    "name": item.name,
                    "unit_price": item.unit_price,
                    "allocations": allocations[item.id] or None,
                    "article_nr": item.article_nr,
                    "description": item.description,
                    "discount_percentage": item.discount_percentage,
                    "inventory_id": item.inventory_id,
                    "quantity": item.quantity,
                    "tax_id": item.tax_id,
                    "type": item.type,
                    "unit_id": item.unit_id,
                }
            )
            for item in ordered
        ]
    except ValidationError:
        return None, (
            "items, one outside the documented value sets or without its account, name "
            "or unit price"
        )
    return inputs, None


def _order_values(
    order: OrderDetail | OrderDetailProjection,
) -> tuple[dict[str, Any], dict[str, str | None]]:
    """Every ``update.json`` parameter of ``order`` by task name, and what it cannot carry.

    ``sequenceNumberId`` is not stored (the read sends none): an update leaves it out,
    so ``nr`` stays as it is ("Leave empty to generate the number with
    ``sequenceNumberId``"). ``statusId`` is sent as stored: left out, upstream would set
    "the first status in the list". ``attachments`` were only ever seen empty; an order
    holding attachments, or items ``_order_items`` cannot carry, cannot be carried over.
    """
    items, items_blocked = _order_items(order)
    values: dict[str, Any] = {
        "associate_id": order.associate_id,
        "category_id": order.category_id,
        "date": _day(order.date),
        "account_id": order.account_id,
        "currency_id": order.currency_id,
        "currency_rate": order.currency_rate,
        "custom": order.custom,
        "days_before": order.days_before,
        "description": order.description,
        "discount_percentage": order.discount_percentage,
        "due_days": order.due_days,
        "end_date": _day(order.end_date),
        "group_id": order.group_id,
        "is_display_item_gross": order.is_display_item_gross,
        "items": items,
        "language": order.language,
        "notes": order.notes,
        "notify_email": order.notify_email,
        "notify_person_id": order.notify_person_id,
        "notify_type": order.notify_type,
        "notify_user_id": order.notify_user_id,
        "nr": order.nr,
        "previous_id": order.previous_id,
        "recurrence": order.recurrence,
        "responsible_person_id": order.responsible_person_id,
        "rounding_id": order.rounding_id,
        "start_date": _day(order.start_date),
        "status_id": order.status_id,
    }
    stored = {
        "attachments": _never_seen("attachments", order.attachments),
        "items": items_blocked,
    }
    return values, stored


ORDER_UPDATE: dict[str, str] = {
    "associate_id": "associateId",
    "category_id": "categoryId",
    "date": "date",
    "account_id": "accountId",
    "attachments": "attachments",
    "currency_id": "currencyId",
    "currency_rate": "currencyRate",
    "custom": "custom",
    "days_before": "daysBefore",
    "description": "description",
    "discount_percentage": "discountPercentage",
    "due_days": "dueDays",
    "end_date": "endDate",
    "group_id": "groupId",
    "is_display_item_gross": "isDisplayItemGross",
    "items": "items",
    "language": "language",
    "notes": "notes",
    "notify_email": "notifyEmail",
    "notify_person_id": "notifyPersonId",
    "notify_type": "notifyType",
    "notify_user_id": "notifyUserId",
    "nr": "nr",
    "previous_id": "previousId",
    "recurrence": "recurrence",
    "responsible_person_id": "responsiblePersonId",
    "rounding_id": "roundingId",
    "sequence_number_id": "sequenceNumberId",
    "start_date": "startDate",
    "status_id": "statusId",
}
"""Every parameter ``order/update.json`` documents but ``id``: task name to upstream name."""

_ORDER_MANDATORY = (
    ("associate_id", "associateId"),
    ("category_id", "categoryId"),
    ("date", "date"),
)
"""The parameters ``order/update.json`` marks mandatory, ``id`` aside: task and upstream name."""


async def update_order_async(
    org: str,
    id: int,
    *,
    associate_id: int | None = None,
    category_id: int | None = None,
    date: date | None = None,
    items: list[OrderItemInput] | None = None,
    nr: str | None = None,
    description: str | None = None,
    status_id: int | None = None,
    account_id: int | None = None,
    language: Language | None = None,
    due_days: int | None = None,
    discount_percentage: Decimal | None = None,
    is_display_item_gross: bool | None = None,
    currency_id: int | None = None,
    currency_rate: Decimal | None = None,
    sequence_number_id: int | None = None,
    group_id: int | None = None,
    previous_id: int | None = None,
    responsible_person_id: int | None = None,
    rounding_id: int | None = None,
    notes: str | None = None,
    attachments: list[AttachmentInput] | None = None,
    recurrence: Recurrence | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    days_before: int | None = None,
    notify_type: NotifyType | None = None,
    notify_email: str | None = None,
    notify_person_id: int | None = None,
    notify_user_id: int | None = None,
    custom: Mapping[str, str] | None = None,
    clear: list[str] | None = None,
    lang: Lang | None = None,
    confirm: bool = False,
) -> Result[OrderOutcome]:
    """Change an order, its items included; without confirm=true it only previews the change.

    The order is read first, the parameters given are applied, and every parameter the update
    documents is sent, the stored value where none is given, since upstream empties what an
    update leaves out, the items included. Without ``confirm`` nothing is written: the preview
    shows the ``payload``, the order as it is (``before``) and the ``changes``. Refused before
    anything is written, unless the call replaces or clears what is missing: what the update
    cannot carry over (``clear``), an item without its account, name or unit price, and an order
    without ``associate_id``, ``category_id`` or ``date``. A confirmed call sends two requests,
    the read and the write, five with the read's retries; the write is sent once, and where it
    fails with its outcome unknown, ``get_order`` shows whether it was applied.

    The preview reads the order once with ``order/read.json``, one request, and names it in
    ``reads``.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        id: The order's ``id`` from ``list_orders``, e.g. ``7``; not its number ``nr``.
        associate_id: The business partner, one ``id`` from ``list_persons``, e.g.
            ``7``; a new person is created with ``create_person`` first.
        category_id: The order category, an ``id`` from ``list_order_categories``,
            e.g. ``4`` (the default invoice category).
        date: The date of the order, e.g. ``2026-10-24``.
        items: The items replacing the stored ones, each with ``account_id`` (an ``id`` from
            ``list_accounts``: revenue for sales, expense for purchase), ``name`` and
            ``unit_price``, optionally ``quantity`` (default 1), ``tax_id`` (from
            ``list_tax_codes``), ``description``, ``article_nr``, ``discount_percentage``,
            ``unit_id`` (from ``list_units``), ``inventory_id`` (from ``list_articles``),
            ``type`` (``ARTICLE``, ``TEXT``, ``PAGEBREAK``, ``SUBTOTAL``, ``TITLE``,
            ``OPTIONTOTAL``) and ``allocations`` (each a ``share`` and a
            ``to_cost_center_id`` from ``list_cost_centers``), e.g. ``[{"account_id": 42, "name":
            "Beratung", "unit_price": 150, "quantity": 2, "tax_id": 9}]``. Without ``items`` the
            stored items are sent back unchanged, in their position, each with the keys the items
            table documents. Upstream changes the journal entries an order booked only through its
            items. The items' ``unit_price`` was read as gross, VAT included, on the demo
            organisation.
        nr: The order number, at most 50 characters, e.g. ``"RE-2026-201"``.
        description: A description of the document, at most 200 characters.
        status_id: A status of the category, an id from its ``status`` in
            ``list_order_categories``, e.g. ``12``.
        account_id: The account, e.g. the debtors account, an ``id`` from
            ``list_accounts``, not the account number.
        language: The document's language: ``DE``, ``EN``, ``FR`` or ``IT``.
        due_days: Days until payment is due, e.g. ``30``.
        discount_percentage: A discount on the whole order, 0 to 100, e.g. ``2``.
        is_display_item_gross: ``true`` shows item totals gross, ``false`` net.
        currency_id: A currency, an ``id`` from ``list_currencies``.
        currency_rate: The exchange rate into the default currency, e.g. ``0.92``.
        sequence_number_id: The sequence number that generates ``nr``, an ``id`` from
            ``list_sequence_numbers``, e.g. ``1``.
        group_id: The order group (dossier) of the order, the ``group_id`` of an order
            from ``list_orders``, e.g. ``3``, since upstream documents no list of groups.
        previous_id: The order this one continues (offer to invoice), e.g. ``2``.
        responsible_person_id: The responsible person, an ``id`` from ``list_persons``.
        rounding_id: The rounding of the grand total, an ``id`` from ``list_roundings``,
            e.g. ``1``.
        notes: Notes, limited HTML allowed, e.g. ``"<p>Lieferung im November</p>"``.
        attachments: Files to attach, replacing the stored ones, e.g. ``[{"file_id": 24}]``.
        recurrence: How often the order repeats: ``MONTHLY``, ``WEEKLY``, ``DAILY``,
            ``YEARLY``, ``SEMESTRAL``, ``QUARTERLY``, ``BI_MONTHLY`` or ``BI_WEEKLY``.
        start_date: The next date the order repeats on, e.g. ``2026-11-01``.
        end_date: The date the recurrence stops, e.g. ``2027-12-31``.
        days_before: Create the next order this many days before ``start_date``.
        notify_type: ``NONE``, ``USER``, ``PERSON``, ``RESPONSIBLE_PERSON`` or ``EMAIL``.
        notify_email: The address notified with ``notify_type`` ``EMAIL``.
        notify_person_id: The person notified with ``notify_type`` ``PERSON``.
        notify_user_id: The user notified with ``notify_type`` ``USER``. Upstream documents
            no list of users. ``list_journal_entries``, ``get_journal_entry``, ``list_orders``
            and ``get_order`` return a record's ``notify_user_id``, and ``list_persons`` and
            ``get_person`` a person's ``user_id``. No recorded answer holds either filled.
        custom: Custom field values to set by upstream's name, ``customField<id>`` with
            an ``id`` from ``list_custom_fields`` (``type`` ``ORDER``), e.g.
            ``{"customField3": "A-18"}``; the other stored values are kept.
        clear: Parameters to send empty, by these names, e.g. ``["notes", "due_days"]``;
            ``["items"]`` removes every item, ``["custom"]`` empties every custom field and
            ``["is_display_item_gross"]`` sends ``false``. A parameter cannot be both given and
            cleared, and ``sequence_number_id``, not stored and sent only when given, cannot be
            cleared. An order holding attachments, or an item holding attachments, allocations
            outside the documented keys or marked optional, is refused unless the call replaces or
            clears them, since they cannot be carried over.
        lang: The language of upstream's answer, its refusal's messages among them: ``de``,
            ``fr``, ``it`` or ``en``, e.g. ``de``; sent with every request of the call,
            and upstream's default when left out.
        confirm: ``true`` writes the change; ``false`` (the default) only previews it; ``true``
            reads the order again and recomputes the payload, which can differ from the preview's if
            the order changed in between.
    """
    _check_id(id)
    _check_lang(lang)
    _check_associate(associate_id)
    given = _given(
        associate_id=associate_id,
        category_id=category_id,
        date=date,
        account_id=account_id,
        attachments=_inputs("attachments", attachments, AttachmentInput),
        currency_id=currency_id,
        currency_rate=currency_rate,
        days_before=days_before,
        description=description,
        discount_percentage=discount_percentage,
        due_days=due_days,
        end_date=end_date,
        group_id=group_id,
        is_display_item_gross=is_display_item_gross,
        items=_inputs("items", items, OrderItemInput),
        language=language,
        notes=notes,
        notify_email=notify_email,
        notify_person_id=notify_person_id,
        notify_type=notify_type,
        notify_user_id=notify_user_id,
        nr=nr,
        previous_id=previous_id,
        recurrence=recurrence,
        responsible_person_id=responsible_person_id,
        rounding_id=rounding_id,
        sequence_number_id=sequence_number_id,
        start_date=start_date,
        status_id=status_id,
    )
    _choices(
        language=(language, LANGUAGES),
        notify_type=(notify_type, NOTIFY_TYPES),
        recurrence=(recurrence, RECURRENCES),
    )
    cleared = _clear_names(clear, ORDER_UPDATE, given, custom)
    changes = _changes(api.order_fields, ORDER_UPDATE, given, cleared, custom)
    read = await api.order_read(org, id, lang=lang)
    order = read.payload
    values, stored = _order_values(order)
    blocked = _blocked(stored, [*given, *cleared])
    if blocked is not None:
        raise _cannot_carry("order", blocked)
    merged = {**values, **given, "custom": api.merge_custom(order.custom, custom or {})}
    merged.update(_cleared(cleared))
    for name, upstream in _ORDER_MANDATORY:
        if merged[name] is None:
            raise _missing("order", upstream, "pass associate_id, category_id and date")
    fields = api.order_fields(id=order.id, **merged)
    fields = with_lang(fields, lang)
    endpoint = "order/update.json"
    if confirm is not True:
        return _preview(
            org,
            endpoint,
            fields,
            reads=["order/read.json"],
            retrieved_at=read.retrieved_at,
            before=_order_detail(order),
            changes=changes,
        )
    answer = await api.order_update(org, fields)
    return _performed(org, endpoint, fields, answer)


async def delete_order_async(
    org: str, id: int, *, lang: Lang | None = None, confirm: bool = False
) -> Result[OrderOutcome]:
    """Delete one order; without confirm=true it only shows the order.

    Without ``confirm`` nothing is deleted: the preview shows the order that would be deleted
    (``before``, items included) and the ``payload``, ``ids`` with this one id. ``confirm=true``
    deletes the order, without reading it first; upstream decides what happens to the journal
    entries a booked order made. The delete is sent once: where it fails with its outcome
    unknown, ``get_order`` shows whether it was applied.

    The preview reads the order once with ``order/read.json``, one request, and names it in
    ``reads``.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        id: The order's ``id`` from ``list_orders``, e.g. ``7``; not its number ``nr``.
        lang: The language of upstream's answer, its refusal's messages among them: ``de``,
            ``fr``, ``it`` or ``en``, e.g. ``de``; sent with every request of the call,
            and upstream's default when left out.
        confirm: ``true`` deletes the order; ``false`` (the default) only shows it.
    """
    _check_id(id)
    _check_lang(lang)
    fields = api.delete_fields([id], lang)
    endpoint = "order/delete.json"
    if confirm is not True:
        read = await api.order_read(org, id, lang=lang)
        order = _order_detail(read.payload)
        return _preview(
            org,
            endpoint,
            fields,
            reads=["order/read.json"],
            retrieved_at=read.retrieved_at,
            before=order,
        )
    answer = await api.order_delete(org, [id], lang=lang)
    return _performed(org, endpoint, fields, answer)


async def update_order_status_async(
    org: str, ids: list[int], status_id: int, *, lang: Lang | None = None, confirm: bool = False
) -> Result[OrderOutcome]:
    """Set the status of one or more orders; without confirm=true it only previews the change.

    Without ``confirm`` nothing is written and no request is sent: the preview holds the
    ``payload``, ``ids`` comma-separated and ``statusId``, and shows no order. ``confirm=true``
    sends it without reading the orders first; the result is ``performed`` true with upstream's
    ``message``. A status belongs to an order category, whose list in ``list_order_categories``
    says what it does: ``is_book``, ``is_closed`` and ``action_id``. Upstream checks the change
    and refuses it with its message. The write is sent once: where it fails with its outcome
    unknown, ``get_order`` shows whether it was applied.

    The preview sends no request, and its ``reads`` is empty.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        ids: The orders, their ``id`` from ``list_orders``, e.g. ``[20]`` or ``[20, 21]``;
            not their numbers ``nr``.
        status_id: The new status, an ``id`` from the ``status`` of the orders' category in
            ``list_order_categories``, e.g. ``16``. Never a guess: ``is_book`` says the order books
            its journal entries in it, ``is_closed`` that it completes the order and ``action_id``
            what follows it. A status with an ``action_id`` (``CATEGORY_<id>``,
            ``BOOK_TEMPLATE_<id>``, or one the documentation does not list, such as
            ``CREATE_PAYMENT_ORDER`` on the purchase invoices' "Payment ordered") triggers an
            action; upstream documents only that its app asks the user first, not what this call
            does.
        lang: The language of upstream's answer, its refusal's messages among them: ``de``,
            ``fr``, ``it`` or ``en``, e.g. ``de``; sent with every request of the call,
            and upstream's default when left out.
        confirm: ``true`` sets the status; ``false`` (the default) only previews it.
    """
    orders = _ids("ids", ids)
    _check_status(status_id, required=True)
    _check_lang(lang)
    fields = api.order_update_status_fields(ids=orders, status_id=status_id)
    fields = with_lang(fields, lang)
    endpoint = "order/update_status.json"
    if confirm is not True:
        return _preview(org, endpoint, fields, reads=[])
    answer = await api.order_update_status(org, fields)
    return _performed(org, endpoint, fields, answer)


async def create_order_payment_async(
    org: str,
    date: date,
    order_ids: list[int],
    *,
    amount: Decimal | None = None,
    is_combine: bool | None = None,
    status_id: int | None = None,
    type: PaymentType | None = None,
    lang: Lang | None = None,
    confirm: bool = False,
) -> Result[OrderOutcome]:
    """Create the payment order (pain.001 or PDF) of orders; without confirm=true a preview.

    Without ``confirm`` nothing is written and no request is sent: the preview holds the
    ``payload`` CashCtrl would receive; ``confirm=true`` creates the payment and answers
    ``performed`` true with upstream's ``message``. A payment is the payment order for
    e-banking, an ISO 20022 pain.001 file or a PDF; it creates no book entry (upstream: "for
    that see Book entries"), and upstream documents no way to read, list or delete it. Upstream
    checks the payment and refuses it naming the fields. The write is sent once: where it fails
    with its outcome unknown, no read shows whether it was applied but the orders' status where
    the payment sets one (``get_order``).

    The preview sends no request, and its ``reads`` is empty.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        date: The execution date of the payment, e.g. ``2026-10-30``; ``PAIN`` refuses a
            date in the past.
        order_ids: The orders to pay, their ``id`` from ``list_orders``, e.g. ``[21]``;
            not their numbers ``nr``.
        amount: A partial amount per order, e.g. ``100.00``; every open amount when left
            out.
        is_combine: ``true`` merges several payments to the same payee into one
            transaction.
        status_id: The status the orders get, an ``id`` from the ``status`` of their
            category in ``list_order_categories``, e.g. ``51``; not sent when left out.
        type: The payment and its file: ``PAIN`` (pain.001, upstream's default), ``SEPA_PAIN``,
            ``WIRE_PDF`` or ``CASH_PDF``. Its file is downloaded afterwards with the same parameters
            through ``order/payment/download``, which this package does not wrap; created first, the
            payment lets upstream match the payments of a camt.052/053/054 file later. ``PAIN`` was
            refused for a sender or recipient without a bank account or BIC, where ``CASH_PDF`` for
            the same order and date was created.
        lang: The language of upstream's answer, its refusal's messages among them: ``de``,
            ``fr``, ``it`` or ``en``, e.g. ``de``; sent with every request of the call,
            and upstream's default when left out.
        confirm: ``true`` creates the payment; ``false`` (the default) only previews it.
    """
    orders = _ids("order_ids", order_ids)
    _check_status(status_id, required=False)
    _choices(type=(type, PAYMENT_TYPES))
    _check_lang(lang)
    fields = api.order_payment_create_fields(
        date=date,
        order_ids=orders,
        amount=amount,
        is_combine=is_combine,
        status_id=status_id,
        type=type,
    )
    fields = with_lang(fields, lang)
    endpoint = "order/payment/create.json"
    if confirm is not True:
        return _preview(org, endpoint, fields, reads=[])
    answer = await api.order_payment_create(org, fields)
    return _performed(org, endpoint, fields, answer)


# Order book entries ------------------------------------------------------------------


async def create_order_book_entry_async(
    org: str,
    account_id: int,
    order_ids: list[int],
    *,
    amount: Decimal | None = None,
    currency_id: int | None = None,
    currency_rate: Decimal | None = None,
    date: date | None = None,
    description: str | None = None,
    reference: str | None = None,
    tax_id: int | None = None,
    template_id: int | None = None,
    lang: Lang | None = None,
    confirm: bool = False,
) -> Result[BookEntryOutcome]:
    """Book an entry against orders, such as a payment received; without confirm=true a preview.

    Without ``confirm`` nothing is written: the preview, ``performed`` false, holds the exact
    ``payload`` CashCtrl would receive; ``confirm=true`` answers ``performed`` true with
    ``insert_id``, the new entry's id. A book entry is booked by hand against an order, as a
    payment of an invoice is, between ``account_id`` (a bank or cash account) and the account of
    the order's category; the entries an order's items book are upstream's own. Without
    ``amount`` upstream books the order's open amount, without ``currency_id`` in the default
    currency. Upstream checks the entry and refuses it naming the fields. The write is sent
    once: where it fails with its outcome unknown, ``list_order_book_entries`` shows whether it
    was booked.

    The preview sends no request, and its ``reads`` is empty.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        account_id: The contra account, a bank or cash account, an ``id`` from
            ``list_accounts``, e.g. ``3`` (1020, the bank); the ``id``, not the account number.
        order_ids: The orders the entry is booked against, their ``id`` from
            ``list_orders``, e.g. ``[21]``; not their numbers ``nr``.
        amount: The amount, e.g. ``100.00``; the orders' open amount when left out.
        currency_id: A currency, an ``id`` from ``list_currencies``; the default currency
            when left out.
        currency_rate: The exchange rate into the default currency, e.g. ``0.92``.
        date: The date of the entry, e.g. ``2026-10-24``.
        description: A description, at most 200 characters, e.g. ``"Zahlung"``.
        reference: A reference or receipt, at most 100 characters, e.g. ``"ZA-1"``.
        tax_id: A tax code, an ``id`` from ``list_tax_codes``, e.g. ``9``.
        template_id: A book template of the orders' category, an ``id`` from its
            ``book_templates`` in ``list_order_categories``, e.g. ``8`` (Payment).
        lang: The language of upstream's answer, its refusal's messages among them: ``de``,
            ``fr``, ``it`` or ``en``, e.g. ``de``; sent with every request of the call,
            and upstream's default when left out.
        confirm: ``true`` books the entry; ``false`` (the default) only previews it.
    """
    orders = _ids("order_ids", order_ids)
    _check_lang(lang)
    fields = api.order_bookentry_fields(
        account_id=account_id,
        order_ids=orders,
        amount=amount,
        currency_id=currency_id,
        currency_rate=currency_rate,
        date=date,
        description=description,
        reference=reference,
        tax_id=tax_id,
        template_id=template_id,
    )
    fields = with_lang(fields, lang)
    endpoint = "order/bookentry/create.json"
    if confirm is not True:
        return _preview(org, endpoint, fields, reads=[])
    answer = await api.order_bookentry_create(org, fields)
    return _performed(org, endpoint, fields, answer)


BOOK_ENTRY_UPDATE: dict[str, str] = {
    "account_id": "accountId",
    "amount": "amount",
    "currency_id": "currencyId",
    "currency_rate": "currencyRate",
    "date": "date",
    "description": "description",
    "reference": "reference",
    "tax_id": "taxId",
    "template_id": "templateId",
}
"""Every parameter ``order/bookentry/update.json`` documents but ``id``: task to upstream name."""

MANUAL = "MANUAL"
"""The ``type`` of a book entry booked by hand (``docs/upstream/OBSERVED.md``)."""
GENERATED = "GENERATED"
"""The ``type`` of a book entry an order's items booked (``docs/upstream/OBSERVED.md``)."""


def _book_entry_values(entry: OrderBookEntry) -> tuple[dict[str, Any], dict[str, str | None]]:
    """Every ``update.json`` parameter of ``entry`` by task name, and what it cannot carry.

    ``allocations`` is no parameter of ``update.json``, and was only ever seen empty: an
    entry holding allocations cannot be sent back as stored, and upstream would empty
    what it is not sent.
    """
    values: dict[str, Any] = {
        "account_id": entry.account_id,
        "amount": entry.amount,
        "currency_id": entry.currency_id,
        "currency_rate": entry.currency_rate,
        "date": _day(entry.date),
        "description": entry.description,
        "reference": entry.reference,
        "tax_id": entry.tax_id,
        "template_id": entry.template_id,
    }
    stored = {"allocations": _never_seen("allocations", entry.allocations)}
    return values, stored


def _not_manual(entry: OrderBookEntry, write: str) -> InvalidRequestError | None:
    """A refusal for an entry not booked by hand, ``write`` ``update`` or ``delete``.

    Only ``MANUAL`` is written. ``docs/upstream/order.md``, Book entry: "Automatically
    created book entries cannot be manipulated directly, only by changing items", and an
    entry the items booked reads ``GENERATED``. How upstream answers a write to either,
    or to an entry of another type or none, was never observed, so the check is made
    here and fails closed.
    """
    if entry.type == MANUAL:
        return None
    if entry.type == GENERATED:
        reason = (
            f"was booked from its order's items (type {GENERATED}); upstream documents "
            f"that such entries cannot be {write}d directly, only by changing the order's "
            "items with update_order (over MCP, the tool cashctrl_update_order)"
        )
    else:
        shown = "no type" if entry.type is None else f"type {entry.type}"
        reason = (
            f"has {shown}, not {MANUAL}, the type of an entry booked by hand; how upstream "
            f"answers a write to it was never observed, so it is not {write}d here"
        )
    return refused(f"book entry {entry.id} {reason}", sent=nothing_written("book entry"))


async def update_order_book_entry_async(
    org: str,
    id: int,
    *,
    account_id: int | None = None,
    amount: Decimal | None = None,
    currency_id: int | None = None,
    currency_rate: Decimal | None = None,
    date: date | None = None,
    description: str | None = None,
    reference: str | None = None,
    tax_id: int | None = None,
    template_id: int | None = None,
    clear: list[str] | None = None,
    lang: Lang | None = None,
    confirm: bool = False,
) -> Result[BookEntryOutcome]:
    """Change a book entry booked by hand on an order; without confirm=true a preview.

    The entry is read first, the parameters given are applied, and every parameter the update
    documents is sent, the stored value where none is given, since upstream empties what an
    update leaves out. Without ``confirm`` nothing is written: the preview shows the
    ``payload``, the entry as it is (``before``) and the ``changes``. Refused before anything is
    written: an entry not booked by hand (``type`` other than ``MANUAL``), which changes only
    through the order's items (``update_order``), one without ``account_id`` unless the call
    gives it, and one holding allocations. A confirmed call sends two requests, the read and the
    write, five with the read's retries; the write is sent once, and where it fails with its
    outcome unknown, ``list_order_book_entries`` shows whether it was applied.

    The preview reads the book entry once with ``order/bookentry/read.json``, one request, and
    names it in ``reads``.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        id: The entry's ``id`` from ``list_order_book_entries``, e.g. ``31``.
        account_id: The contra account, a bank or cash account, an ``id`` from
            ``list_accounts``, e.g. ``3`` (1020, the bank); the ``id``, not the account number.
        amount: The amount, e.g. ``100.00``.
        currency_id: A currency, an ``id`` from ``list_currencies``.
        currency_rate: The exchange rate into the default currency, e.g. ``0.92``.
        date: The date of the entry, e.g. ``2026-10-24``.
        description: A description, at most 200 characters, e.g. ``"Zahlung"``.
        reference: A reference or receipt, at most 100 characters, e.g. ``"ZA-1"``.
        tax_id: A tax code, an ``id`` from ``list_tax_codes``, e.g. ``9``.
        template_id: A book template of the order's category, an ``id`` from its
            ``book_templates`` in ``list_order_categories``, e.g. ``8`` (Payment).
        clear: Parameters to send empty, by these names, e.g. ``["reference"]``;
            ``["amount"]`` books the order's open amount. A parameter cannot be both
            given and cleared.
        lang: The language of upstream's answer, its refusal's messages among them: ``de``,
            ``fr``, ``it`` or ``en``, e.g. ``de``; sent with every request of the call,
            and upstream's default when left out.
        confirm: ``true`` writes the change; ``false`` (the default) only previews it; ``true``
            reads the entry again and recomputes the payload, which can differ from the preview's if
            the entry changed in between.
    """
    _check_id(id)
    _check_lang(lang)
    given = _given(
        account_id=account_id,
        amount=amount,
        currency_id=currency_id,
        currency_rate=currency_rate,
        date=date,
        description=description,
        reference=reference,
        tax_id=tax_id,
        template_id=template_id,
    )
    cleared = _clear_names(clear, BOOK_ENTRY_UPDATE, given, None)
    changes = _changes(api.order_bookentry_fields, BOOK_ENTRY_UPDATE, given, cleared, None)
    read = await api.order_bookentry_read(org, id, lang=lang)
    entry = read.payload
    not_manual = _not_manual(entry, "update")
    if not_manual is not None:
        raise not_manual
    values, stored = _book_entry_values(entry)
    blocked = _blocked(stored, [])
    if blocked is not None:
        raise refused(
            f"the book entry holds {blocked[1]}, which update.json cannot send, and upstream "
            "would empty it; change the entry in CashCtrl",
            sent=nothing_written("book entry"),
        )
    merged = {**values, **given}
    merged.update(_cleared(cleared))
    if merged["account_id"] is None:
        raise _missing(
            "book entry",
            "accountId",
            "pass account_id, an id from list_accounts (over MCP, the tool cashctrl_list_accounts)",
        )
    fields = api.order_bookentry_fields(id=entry.id, **merged)
    fields = with_lang(fields, lang)
    endpoint = "order/bookentry/update.json"
    if confirm is not True:
        return _preview(
            org,
            endpoint,
            fields,
            reads=["order/bookentry/read.json"],
            retrieved_at=read.retrieved_at,
            before=entry,
            changes=changes,
        )
    answer = await api.order_bookentry_update(org, fields)
    return _performed(org, endpoint, fields, answer)


async def delete_order_book_entry_async(
    org: str, id: int, *, lang: Lang | None = None, confirm: bool = False
) -> Result[BookEntryOutcome]:
    """Delete one book entry booked by hand on an order; without confirm=true it only shows it.

    The entry is read first, with ``confirm`` as well, and one not booked by hand (``type``
    other than ``MANUAL``) is refused with ``InvalidRequestError`` before anything is deleted:
    one the order's items booked goes only with the order's items (``update_order``). Without
    ``confirm`` nothing is deleted: the preview shows the entry (``before``) and the
    ``payload``, ``ids`` with this one id. An unknown id raises ``NotFoundError`` at the read. A
    confirmed call sends two requests, the read and the delete, five with the read's retries;
    the delete is sent once, and where it fails with its outcome unknown,
    ``list_order_book_entries`` shows whether it was applied.

    The preview reads the book entry once with ``order/bookentry/read.json``, one request, and
    names it in ``reads``.

    Args:
        org: A declared organisation name, e.g. ``demo``.
        id: The entry's ``id`` from ``list_order_book_entries``, e.g. ``31``.
        lang: The language of upstream's answer, its refusal's messages among them: ``de``,
            ``fr``, ``it`` or ``en``, e.g. ``de``; sent with every request of the call,
            and upstream's default when left out.
        confirm: ``true`` deletes the entry; ``false`` (the default) only shows it.
    """
    _check_id(id)
    _check_lang(lang)
    fields = api.delete_fields([id], lang)
    endpoint = "order/bookentry/delete.json"
    read = await api.order_bookentry_read(org, id, lang=lang)
    entry = read.payload
    not_manual = _not_manual(entry, "delete")
    if not_manual is not None:
        raise not_manual
    if confirm is not True:
        return _preview(
            org,
            endpoint,
            fields,
            reads=["order/bookentry/read.json"],
            retrieved_at=read.retrieved_at,
            before=entry,
        )
    answer = await api.order_bookentry_delete(org, [id], lang=lang)
    return _performed(org, endpoint, fields, answer)


create_journal_entry = sync(create_journal_entry_async)
update_journal_entry = sync(update_journal_entry_async)
delete_journal_entry = sync(delete_journal_entry_async)
create_person = sync(create_person_async)
update_person = sync(update_person_async)
delete_person = sync(delete_person_async)
create_order = sync(create_order_async)
update_order = sync(update_order_async)
delete_order = sync(delete_order_async)
update_order_status = sync(update_order_status_async)
create_order_payment = sync(create_order_payment_async)
create_order_book_entry = sync(create_order_book_entry_async)
update_order_book_entry = sync(update_order_book_entry_async)
delete_order_book_entry = sync(delete_order_book_entry_async)
