# ADR-0001: The type of a list task whose recorded answer is empty

Status: Accepted · Date: 2026-12-26 · Decided by https://github.com/xippios/sdk-cashctrl/issues/222

## Context

`docs/upstream/` shows no response body, so a model is typed from the parameter tables of its
create and update operations and from the answers recorded against the demo organisation. A
list that the demo organisation leaves empty answers `{"total": 0, "data": []}`, which shows no
field. https://github.com/xippios/sdk-cashctrl/issues/81 asks for eight lists, and which of them
are empty is known only from their recordings.

Two lists stood there before. `customfield/list.json` and `account/costcenter/list.json` were
first typed from their create tables, in
[92b4f3d](https://github.com/xippios/sdk-cashctrl/commit/92b4f3d705d8cac0bfde846c235a2b2d1ccf6fbe),
and typed again from one recorded record each, in
[93885b8](https://github.com/xippios/sdk-cashctrl/commit/93885b8f6fb0623d3a168b7ddbcbad366e5669b7).
The records showed fields that no table documents, a cost center's balances among them, and
sent as text the cost center's `number`, which its table documents as a NUMBER.

A record made for the recording is the other way. `scripts/seed_demo.py` deletes nothing, so
each such record stays in the demo organisation, and it is new code in the seeder, its tests
and `docs/demo-org.md`.

## Decision

The list task ships, and its model claims what upstream documents and nothing more.

1. **The model.** It holds `id` and the parameters of the operation's `create.json` table in
   `docs/upstream/`, under upstream's names. Every field but `id` is optional, a mandatory
   parameter too, since the table says what a create takes and not what the list sends. A field
   that only other lists were seen to send is left out.
2. **A wire type that the table leaves open.** Such a field is kept as the JSON that upstream
   sends (`JsonValue`), for example a NUMBER that names digits and no quantity.
3. **The mark.** The tool stands in `UNOBSERVED` in `tests/test_tasks.py`, the model's docstring
   says that no record was observed, and `docs/upstream/OBSERVED.md` holds the empty answer with
   its probe.
4. **Its end.** Once a record is recorded, the model is typed from it as every other model is,
   and the tool leaves `UNOBSERVED`.

## Consequences

- An organisation that keeps such records reads them under the documented names. A field that
  upstream sends beside them, such as `created` and `createdBy`, is dropped until a recording
  shows it.
- A documented field that upstream sends in another type than its table names fails the call
  with core's `ValidationError`, whose text names the field and no value.
- The demo organisation gets no record for the sake of a type. Discovery records for the lists
  recorded empty are a change of their own.
