"""The models that hold the four audit fields keep their fields, in their order.

An answer's keys follow a model's field order, over MCP and HTTP too, and so do the columns
of ``tasks.PERSON_COLUMNS``, so a field that moves changes what a caller reads.
``model_fields.json`` beside this file holds each such model as 0.8.0 released it, or as it stood
when it was added since: ``fields``, its field names in order, and for each that ends on the four
``schema``, its JSON schema without the docstrings (``description``). No line of it is written by
hand. A change that means to alter one of these models, or adds one, writes the file again, and
its diff names the fields that changed::

    uv run python tests/test_models.py
"""

import inspect
import json
from pathlib import Path
from typing import Any

import pytest
from xippios.core import UpstreamModel
from xippios.core.testing import fixture_path, load_fixture

from xippios.cashctrl import models, tasks

PINS_PATH = Path(__file__).with_name("model_fields.json")
PINS: dict[str, dict[str, Any]] = json.loads(PINS_PATH.read_text(encoding="utf-8"))

AUDIT_FIELDS = ["created", "created_by", "last_updated", "last_updated_by"]
"""Who created a record and who changed it last, and when, in the order each model holds them."""

RECORDS: dict[str, tuple[str | int, ...]] = {
    "FiscalPeriod": ("fiscalperiod_list", "default", 0),
    "Currency": ("currency_list", "default", 0),
    "TaxCode": ("tax_list", "default", 0),
    "_AccountFields": ("account_list", "filter_number_eq", 0),
    "Account": ("account_list", "filter_number_eq", 0),
    "AccountDetail": ("account_read", "by_id"),
    "_JournalEntryFields": ("journal_list", "fp2025_start_0_limit_5", 0),
    "JournalEntry": ("journal_list", "fp2025_start_0_limit_5", 0),
    "_JournalEntryDetailFields": ("journal_read", "by_id"),
    "JournalEntryDetail": ("journal_read", "by_id"),
    "JournalEntryDetailProjection": ("journal_read", "by_id"),
    "_PersonFields": ("person_list", "default", 0),
    "_PersonEntryFields": ("person_list", "default", 0),
    "Person": ("person_list", "default", 0),
    "PersonProjection": ("person_list", "default", 0),
    "_PersonDetailFields": ("person_read", "by_id"),
    "PersonDetail": ("person_read", "by_id"),
    "PersonDetailProjection": ("person_read", "by_id"),
    "_OrderFields": ("order_list", "fp2026_sales", 0),
    "Order": ("order_list", "fp2026_sales", 0),
    "_OrderDetailFields": ("order_read", "by_id"),
    "OrderDetail": ("order_read", "by_id"),
    "OrderDetailProjection": ("order_read", "by_id"),
    "OrderBookEntry": ("order_bookentry_list", "booked", 0),
    "OrderCategoryStatus": ("order_category_list", "default", 0, "status", 0),
    "OrderBookTemplate": ("order_category_list", "default", 3, "bookTemplates", 0),
    "OrderCategory": ("order_category_list", "default", 0),
    "CustomField": ("customfield_list", "person", 0),
    "PersonCategory": ("person_category_list", "default", 0),
    "PersonTitle": ("person_title_list", "default", 0),
    "AccountCategory": ("account_category_list", "default", 0),
    "CostCenter": ("account_costcenter_list", "default", 0),
    "_LocationFields": ("location_list", "default", 0),
    "Location": ("location_list", "default", 0),
    "LocationProjection": ("location_list", "default", 0),
    "Rounding": ("rounding_list", "default", 0),
    "SequenceNumber": ("sequencenumber_list", "default", 0),
    "Unit": ("inventory_unit_list", "default", 0),
    "CertificateTemplate": ("salary_certificate_template_list", "default", 0),
    "InsuranceType": ("salary_insurance_type_list", "default", 0),
}
"""Where a recorded record of each model stands: the fixture's wrapper and case, then the way
into the answer's ``data``."""


def model_named(name: str) -> type[UpstreamModel]:
    model: type[UpstreamModel] = getattr(models, name)
    return model


def schema_of(model: type[UpstreamModel]) -> dict[str, Any]:
    """The model's JSON schema, and that of each model in it, without the docstrings."""
    schema = model.model_json_schema()
    for part in (schema, *schema.get("$defs", {}).values()):
        part.pop("description", None)
    return schema


def test_the_pins_hold_each_model_that_has_a_record() -> None:
    assert list(PINS) == list(RECORDS)


@pytest.mark.parametrize("name", PINS)
def test_a_model_keeps_its_fields_in_their_order(name: str) -> None:
    assert list(model_named(name).model_fields) == PINS[name]["fields"]


@pytest.mark.parametrize("name", [name for name, pin in PINS.items() if "schema" in pin])
def test_a_model_that_ends_on_the_audit_fields_keeps_its_schema(name: str) -> None:
    schema, pinned = schema_of(model_named(name)), PINS[name]["schema"]
    assert PINS[name]["fields"][-4:] == AUDIT_FIELDS
    assert schema == pinned
    assert list(schema["properties"]) == list(pinned["properties"]), "the order moved"


@pytest.mark.parametrize("name", PINS)
def test_a_record_is_sent_with_its_keys_in_the_order_of_the_fields(
    name: str, fixtures_dir: Path
) -> None:
    """Read from upstream's record, whose keys come in upstream's own order, and dumped as JSON.

    Each record is an input of the test, taken from the recording that ``RECORDS`` names and
    served by no route.
    """
    wrapper, case, *way = RECORDS[name]
    record = json.loads(
        load_fixture(fixture_path(fixtures_dir, str(wrapper), str(case))).response.content
    )["data"]
    for step in way:
        record = record[step]
    sent = json.loads(model_named(name).model_validate(record).model_dump_json())
    assert list(sent) == PINS[name]["fields"]


def test_one_class_declares_the_audit_fields() -> None:
    """A model that holds the four takes them from ``_AuditFields`` and declares none itself.

    ``HistoryEntry`` holds the first two alone, as upstream sends no other, so ``last_updated_by``
    tells the models that hold all four.
    """
    declaring = [
        name
        for name, model in vars(models).items()
        if isinstance(model, type) and "last_updated_by" in inspect.get_annotations(model)
    ]
    assert declaring == ["_AuditFields"]


def test_the_person_files_columns_follow_the_order_of_the_fields() -> None:
    """``PERSON_COLUMNS`` spells ``PersonProjection``'s fields as upstream does, in their order."""
    spelled = [column.lower() for column in tasks.PERSON_COLUMNS]
    assert spelled == [name.replace("_", "") for name in PINS["PersonProjection"]["fields"]]


def _lines(value: object, depth: int, indent: str = "") -> str:
    """``value`` as JSON, an object's entries a line each down to ``depth``."""
    if not depth or not isinstance(value, dict):
        return json.dumps(value)
    inner = f"{indent}  "
    entries = [f"{inner}{json.dumps(k)}: {_lines(v, depth - 1, inner)}" for k, v in value.items()]
    return "{\n" + ",\n".join(entries) + f"\n{indent}}}"


def write_pins() -> None:
    """Write the models that ``RECORDS`` names into ``model_fields.json`` as they stand now."""
    pins: dict[str, dict[str, Any]] = {}
    for name in RECORDS:
        model = model_named(name)
        pins[name] = {"fields": list(model.model_fields)}
        if pins[name]["fields"][-4:] == AUDIT_FIELDS:
            pins[name]["schema"] = schema_of(model)
    PINS_PATH.write_text(_lines(pins, depth=4) + "\n", encoding="utf-8")


if __name__ == "__main__":
    write_pins()
