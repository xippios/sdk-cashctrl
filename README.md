# xippios-cashctrl

Typed Python client, MCP server and FastAPI routes for
[CashCtrl](https://cashctrl.com), part of the
[xippios SDK family](https://github.com/xippios). Names and semantics follow the
upstream documentation; every response carries its metadata (source, endpoint,
retrieved_at, request).

## Install

```bash
uv add xippios-cashctrl            # client only
uv add "xippios-cashctrl[mcp]"     # + MCP server
uv add "xippios-cashctrl[http]"    # + FastAPI router
```

## Configuration

CashCtrl serves every organisation from its own subdomain
(`https://<subdomain>.cashctrl.com/api/v1`) and gives every organisation its own API
user. The package therefore works with named organisations, declared in the environment;
nothing is read from files.

| Variable | Meaning |
| --- | --- |
| `CASHCTRL_ORGS` | the organisations, comma-separated, lower-case letters, digits and `_`: `acme,acme_test` |
| `CASHCTRL_<NAME>_SUBDOMAIN` | per organisation, the subdomain: `CASHCTRL_ACME_SUBDOMAIN=acme` |
| `CASHCTRL_<NAME>_API_KEY` | per organisation, the API user's key (Settings → Users & Roles) |
| `CASHCTRL_DEMO_SUBDOMAIN`, `CASHCTRL_DEMO_API_KEY` | the reserved organisation `demo`, used by this repository's tests; never listed in `CASHCTRL_ORGS` |

Every task and tool takes `org`, the name of one declared organisation, as its first
parameter, and every result names it as `meta.tenant`. `list_organisations()` (the tool
`cashctrl_list_organisations`) returns the declared names, nothing else. Each
organisation gets its own client, key and rate limit (60 requests per minute,
self-imposed); nothing spans organisations. A deployment reaches exactly the
organisations its environment declares. An unknown name is refused with the declared
ones; a malformed `CASHCTRL_ORGS` or a missing or malformed subdomain is a configuration
error naming the variable, never its value.

## 30-second example

```python
from xippios.cashctrl import tasks
from xippios.cashctrl.models import Filter

print(tasks.list_organisations().data)  # the declared organisations, e.g. ["acme", "demo"]

# "demo" stands for any declared organisation; the first argument is always org.
periods = tasks.list_fiscal_periods("demo")
current = next(period for period in periods.data if period.is_current)

accounts = tasks.list_accounts("demo", fiscal_period_id=current.id, only_active=True)
for account in accounts.data:
    print(account.number, account.name, account.end_amount)  # a Decimal, or None

bank = tasks.list_accounts("demo", filter=[Filter(comparison="eq", field="number", value="1020")])
record = tasks.get_account("demo", bank.data[0].id)
print(record.meta.endpoint, record.meta.request, record.meta.retrieved_at)

# The journal, persons, orders, history and articles page by offset: limit gives one page, and
# meta.total says how many match; without limit every page is collected, and a list of
# more than 24 pages is refused after its first request.
page = tasks.list_journal_entries("demo", fiscal_period_id=current.id, limit=20)
print(len(page.data), "of", page.meta.total)
entry = tasks.get_journal_entry("demo", page.data[0].id)  # with lines and bookings
invoices = tasks.list_orders("demo", type="SALES", fiscal_period_id=current.id)
```

Every task returns `Result[T]`: `data` holds models that mirror CashCtrl's payloads
under upstream's names in snake_case (`is_current`, `end_amount`), in Python and in
every tool and route result alike (the report rows of `get_report_data` excepted, which
come as upstream sends them, and the file tasks' `Downloaded`, which describes a file;
Files below), `meta` the upstream operation, the parameters as sent under upstream's
names (`onlyActive`), the organisation as `tenant`, when they were fetched and, for a
list, `total`, upstream's count of the matching records. Async twins are named
`<task>_async` (`list_organisations` has none). The tasks are listed in the status table
below. Persons come back without the personal identifiers `ssn` and `iban`
(`list_persons`, `get_person`, the persons `get_journal_entry` names; sdk-core ADR-0017),
locations, the organisation's bank accounts and an order's document without their bank
account numbers (`iban` and `qr_iban`, `list_locations` and `list_bank_accounts`; `orgIban`,
`orgQrIban` and `recipientIban`, `get_order_document`), an order without its `hash`, an
undocumented text that the fixture recorder treats as a token (`get_order` and an order's
write preview), and report rows without any key named `ssn` or ending in `iban`
(`get_report_data`, which refuses payroll and people reports outright). An API user that
wrote or changed a record shows as `API:REDACTED` in `created_by` and `last_updated_by`,
as in the fixtures, and one that sent or downloaded an order or imported a journal entry
in `sent_by`, `downloaded_by` and `imported_by`; CashCtrl writes `API:` and the first four
characters of its key there. An order's `sent`, `downloaded` and `date_received`, an order
document's `date_received` and a journal entry's `imported`, which no recording shows
filled, come as a naive `datetime` where upstream's text reads as a time, sent in ISO 8601
by a tool and a route, and as upstream sent it where it does not, a number or a text of one
included.

## MCP

Two servers serve the tools: `xippios-cashctrl-mcp-read` the read tools, and
`xippios-cashctrl-mcp-write` the write tools (Write tools below). The read server:

```json
{
  "mcpServers": {
    "cashctrl": {
      "command": "uvx",
      "args": ["--from", "xippios-cashctrl[mcp]", "xippios-cashctrl-mcp-read", "--org", "acme"],
      "env": {
        "CASHCTRL_ORGS": "acme",
        "CASHCTRL_ACME_SUBDOMAIN": "acme",
        "CASHCTRL_ACME_API_KEY": "..."
      }
    }
  }
}
```

`--org acme` binds the server to one organisation: it stops at startup unless `acme` is
declared with a well-formed subdomain and its key is set, its instructions name the
organisation, and every tool acts on `acme` and takes no `org`, so no call reaches another
organisation;
`cashctrl_list_organisations` then lists `acme` only. Without
`--org`, a server serves every declared organisation and the agent picks one per call,
after `cashctrl_list_organisations` has named them. Its tools are read-only and named
`cashctrl_<verb>_<noun>`. Results are capped at 200 rows or 64 KB with a note on how to
narrow the query (`cashctrl_list_articles`, `cashctrl_list_bank_accounts`,
`cashctrl_list_cost_centers` and `cashctrl_list_history` name their filters, and a paged
list says where to resume);
`cashctrl_list_custom_fields` at 500 rows or 128 KB, `cashctrl_get_report_data` at 128 KB
and `cashctrl_list_accounts` at 400 rows or 384 KB, a chart of 300 accounts, since an agent
needs them whole. `--http` serves streamable HTTP instead of stdio.

Write tools run in a separate server, `xippios-cashctrl-mcp-write` (see Write tools
below); every write tool previews its change unless called with `confirm=true`. It
takes `--org` too. It carries no authentication, so `--http` serves it on a loopback
`--host` (`127.0.0.1`, `localhost`, `::1`) only; `--allow-remote` serves it beyond,
behind a gateway that authenticates.

```json
{
  "mcpServers": {
    "cashctrl-write": {
      "command": "uvx",
      "args": ["--from", "xippios-cashctrl[mcp]", "xippios-cashctrl-mcp-write", "--org", "acme"],
      "env": {
        "CASHCTRL_ORGS": "acme",
        "CASHCTRL_ACME_SUBDOMAIN": "acme",
        "CASHCTRL_ACME_API_KEY": "..."
      }
    }
  }
}
```

## Write tools

Fourteen tools create, change and delete journal entries, persons and orders, set the
status of orders, create the payment of orders and book, change and delete the book
entries of orders. They are tasks in
`xippios.cashctrl.tasks_write` (re-exported from `xippios.cashctrl`), served by the
write server only: never by the read server, never as an HTTP route.

| Upstream operation | Task function | MCP tool |
| --- | --- | --- |
| `POST journal/create.json` (Create journal entry) | `create_journal_entry` | `cashctrl_create_journal_entry` |
| `POST journal/update.json` (Update journal entry) | `update_journal_entry` | `cashctrl_update_journal_entry` |
| `POST journal/delete.json` (Delete journal entries) | `delete_journal_entry` | `cashctrl_delete_journal_entry` |
| `POST person/create.json` (Create person) | `create_person` | `cashctrl_create_person` |
| `POST person/update.json` (Update person) | `update_person` | `cashctrl_update_person` |
| `POST person/delete.json` (Delete people) | `delete_person` | `cashctrl_delete_person` |
| `POST order/create.json` (Create order) | `create_order` | `cashctrl_create_order` |
| `POST order/update.json` (Update order) | `update_order` | `cashctrl_update_order` |
| `POST order/delete.json` (Delete orders) | `delete_order` | `cashctrl_delete_order` |
| `POST order/update_status.json` (Update status) | `update_order_status` | `cashctrl_update_order_status` |
| `POST order/payment/create.json` (Create payment) | `create_order_payment` | `cashctrl_create_order_payment` |
| `POST order/bookentry/create.json` (Create book entry) | `create_order_book_entry` | `cashctrl_create_order_book_entry` |
| `POST order/bookentry/update.json` (Update book entry) | `update_order_book_entry` | `cashctrl_update_order_book_entry` |
| `POST order/bookentry/delete.json` (Delete book entries) | `delete_order_book_entry` | `cashctrl_delete_order_book_entry` |

- **The confirm gate.** Every write tool takes `confirm`, last, `false` by default.
  Without it nothing is written: the result is a preview, `performed: false`, with
  `endpoint`, `payload` (the exact form fields CashCtrl would receive, under upstream's
  names: booleans `true`/`false`, dates `YYYY-MM-DD`, lists as JSON, custom fields as
  XML; `ssn` and an `iban` as `REDACTED`, as in `meta.request` after a write), `before`
  (for an update or a delete, the record as it is now, as the read tools show it) and
  `changes` (for an update). A create's preview sends no request, nor does a status's
  or a payment's; an update's or a delete's sends one read and never a write. With
  `confirm=true` the write is sent and the result is `performed: true` with `insert_id`
  (the new record's id; an update answers the record's own) and upstream's `message`. Call once without `confirm`, show
  the preview, then confirm. Only `confirm=True` writes: from Python anything else
  (`"false"`, `1`) previews; over MCP the schema turns `"true"`, `"yes"`, `"1"`, `1`
  into true and `"false"`, `"no"`, `"0"`, `0` into false, and refuses anything else.
  In Python the result is `Result[WritePreview[<record>] | WriteResult]`; narrow it
  with `isinstance` or `if result.data.performed:`.
- **Updates send the whole record.** CashCtrl empties every parameter an update leaves
  out. `update_journal_entry`, `update_person`, `update_order` and
  `update_order_book_entry` therefore read the record, apply the parameters given, and
  send every parameter `update.json` documents,
  the rest taken from the record. A parameter left out keeps its value: an order's
  items, too, are sent back as stored, each under the keys the items table documents
  (`account_id`, `name`, `unit_price`, `quantity`, `tax_id`, ...), and `items` given
  replace them whole; upstream stores the items it is sent anew, so their ids change. A
  person's bank accounts and the allocations of an entry, of a collective entry's lines
  and of an order's items go back as stored too, under the keys their tables document,
  each `iban` shown as `REDACTED`; a collective entry's allocations go back with their
  lines and under the entry, as the recorded update sent them. `clear` names parameters to send empty (`clear=["tax_id", "notes"]`; a
  flag such as `is_vendor` or `is_display_item_gross` is sent `false`),
  and a parameter both given and cleared is refused, as is `sequence_number_id`, which
  an update sends only when given. Refused with `InvalidRequestError` before anything is
  written, unless the call gives or clears what is missing: a record that gives no value
  for a mandatory parameter; one holding a list whose shape was never observed
  (attachments, children, service periods, insurance contracts, certificate values), a
  bank account or an allocation outside the keys and value sets its table documents (a
  bank account with a currency, an allocation in a dimension other than `1`), an
  address with a `titleId`, a contact with a `purpose` or an order item with attachments
  or marked optional (keys the tables do not document); an insurance whose read shows no
  insurance numbers or an employee whose read shows no `user_id` (the read leaves empty
  fields out, and these were never seen come back); a journal entry an order or a
  salary run booked; and a book entry not booked by hand (`type` other than
  `MANUAL`), or one holding allocations, which its `update.json` cannot send. A confirmed update reads the record
  again and recomputes the
  payload, so it can differ from the preview if the record changed in between.
- **Deletes** take one id; the preview shows the record that would go.
  `delete_journal_entry` reads the entry with `confirm=true` as well and refuses, with
  `InvalidRequestError` before anything is deleted, an entry an order or a salary run
  booked; an unknown id is `NotFoundError` there. `delete_order_book_entry` reads the
  entry likewise and refuses one not booked by hand. A person or an order that no
  longer exists, or an entry deleted between that read and the delete, is refused by
  upstream (`RequestRejected`).
- **Statuses and payments.** `update_order_status` sets the status `status_id` on the
  orders `ids` names; `create_order_payment` creates the payment of the orders
  `order_ids` names, dated `date`, for `amount` per order or, without it, every open
  amount. CashCtrl documents a payment as the payment order for e-banking, a pain.001
  file (`type` `PAIN`, its default, or `SEPA_PAIN`) or a PDF (`WIRE_PDF`, `CASH_PDF`),
  which its `order/payment/download` delivers afterwards (not wrapped here). Both send
  what they are given, nothing read first. A payment creates no book entry, and
  CashCtrl documents no way to read, list or delete one. `PAIN` needs the sender's and
  the recipient's bank accounts and the sender's BIC and refuses a date in the past;
  `CASH_PDF` needs none of them. A status id comes from the
  `status` of the orders' category in `cashctrl_list_order_categories`.
- **Book entries.** `create_order_book_entry` books an entry against the orders
  `order_ids` names, such as a payment received for an invoice, between `account_id`
  (a bank or cash account) and the account of the orders' category (its debtors or
  creditors account); without `amount` CashCtrl books the orders' open amount.
  `update_order_book_entry` and `delete_order_book_entry` change and delete such an
  entry by its id from `cashctrl_list_order_book_entries`. Both write only an entry
  booked by hand (`type` `MANUAL`) and refuse any other before anything is sent: the
  entries an order's items book (`GENERATED`) change only with the items
  (`update_order`). Deleting an order deletes its book entries with it.
- **Custom fields**: `custom` maps upstream's names (`customField1`, `customField<ID>`,
  the ids from `cashctrl_list_custom_fields`) to text, sent as
  `<values><customField1>...</customField1></values>`, values escaped. An update keeps
  every stored value it is not given.
- **Amounts.** A journal `amount` with a `tax_id` is the gross amount, VAT included, and
  order items' `unit_price` was read as gross too, although the tax codes' calculation type reads NET.
- **Ids** come from the read tools: account ids from `cashctrl_list_accounts` (the
  `id`, not the account number), tax codes from `cashctrl_list_tax_codes`, persons from
  `cashctrl_list_persons`, order categories and their statuses from
  `cashctrl_list_order_categories`, currencies from `cashctrl_list_currencies`, a
  person's `category_id` from `cashctrl_list_person_categories`, its `title_id` from
  `cashctrl_list_person_titles`, an employee's `location_id` from
  `cashctrl_list_locations`, its `certificate_template_id` from
  `cashctrl_list_certificate_templates` and the `type_id` of its insurance contracts from
  `cashctrl_list_insurance_types`, an order item's `unit_id` from `cashctrl_list_units` and
  its `inventory_id` from `cashctrl_list_articles`, an allocation's `to_cost_center_id` from
  `cashctrl_list_cost_centers`, a `sequence_number_id` from
  `cashctrl_list_sequence_numbers`, an order's `rounding_id` from
  `cashctrl_list_roundings`, a book entry's `template_id` from the `book_templates`
  of `cashctrl_list_order_categories`; the record to update or delete from
  `cashctrl_list_journal_entries`, `cashctrl_list_persons`, `cashctrl_list_orders` or
  `cashctrl_list_order_book_entries` (the `id`, not the `nr`). A journal `associate_id` is a person's id; create a new
  person with `cashctrl_create_person` first (upstream would create one from a name,
  which the tools do not send).
- CashCtrl checks every write and refuses with the fields it objects to, e.g. `error:
  RequestRejected: CashCtrl rejected the request: debitId: This field cannot be empty.
  (POST /api/v1/journal/create.json)`; a refused write changed nothing. A write is sent once
  and never repeated, after a 429, a server error or a timeout alike (sdk-core ADR-0011): its
  error says that its outcome is unknown, and the read its tool's description names shows
  whether it was applied before it is sent again.
- **The language of the answer.** Every write tool takes `lang`, one of `de`, `fr`, `it`
  and `en`, before `confirm`, and sends it with each request of the call, the read an
  update or a delete starts from included, so that upstream's messages, a refusal's
  among them, come in that language; the preview's `payload` shows it last. Left out,
  nothing is sent and upstream answers in its default, as before. Another value is
  refused before anything is sent.

```python
from datetime import date
from decimal import Decimal

from xippios.cashctrl import tasks_write
from xippios.cashctrl.models import WritePreview, WriteResult

entry = dict(
    date_added=date(2026, 10, 24),
    amount=Decimal("100.00"),  # gross, VAT included, with a tax_id
    debit_id=3,  # account ids from list_accounts, not account numbers
    credit_id=42,
    tax_id=9,  # from list_tax_codes
    title="xippios-live README example",  # marked, should it ever run against demo
)
preview = tasks_write.create_journal_entry("demo", **entry)
assert isinstance(preview.data, WritePreview)
print(preview.data.payload)  # what CashCtrl would receive; nothing was written
done = tasks_write.create_journal_entry("demo", **entry, confirm=True)
assert isinstance(done.data, WriteResult)
print(done.data.insert_id)  # the new entry's id
```

## Files

Eight tasks write a file instead of returning records: `download_order_document`, the
documents of orders as one PDF, or with `format` `zip` one PDF per order in a ZIP; the
list files `download_journal_entries`, `download_accounts`, `download_persons` and
`download_orders`, upstream's exports of the lists, each with `format` (`csv`, `xlsx` or
`pdf`, and for the persons `vcf`, their vCards), the filters of the `list_` task it stands
beside and `columns`; and the report files `download_report`, one report of
`get_report_tree`, with `format` `pdf`, `xlsx`, `csv` or `xml`,
`download_report_collection`, a collection of them as one document, with `format` `pdf`,
`xlsx` or `csv`, a ZIP of one CSV file per report, each with the period
`get_report_data` takes, and `download_annual_report`, a PDF. Upstream serves XML only
for a report that has an XML form, such as the VAT settlement, and validates it first: a
report that fails the validation is refused with `RequestRejected` and its errors. The
demo organisation's VAT settlement was answered with a server error instead, which raises
`UpstreamError` (`docs/upstream/OBSERVED.md`). The
order documents, the list files and the annual report take `lang`, `de`, `fr`, `it` or
`en`, the language of the labels and texts upstream writes into the file; left out,
nothing is sent and upstream writes its default. The report files take upstream's own
`language` instead. They are Python
only: no MCP tool and no HTTP route serves them, since no tool hands an agent a file
path (`BULK_TASKS`, sdk-core ADR-0040, decision 4). Each streams the file to `dest`, the path the caller
gives by keyword; nothing is read into the result, kept in memory or cached, and `data` describes
the file (`path`, `bytes`, `content_type`, `filename`, `retrieved_at`). A refusal
raises and writes nothing, and a file already at `dest` stays as it was:
`RequestRejected` for one CashCtrl sends as HTTP 200, `NotFoundError` for an unknown
report id or an unknown order's PDF, which CashCtrl answers with HTTP 404. An unknown
order's ZIP is no refusal: CashCtrl answers it with a ZIP at HTTP 200, which is written,
so the ids come from `list_orders` (`docs/upstream/OBSERVED.md`).

- **No bound by `limit`.** Upstream documents `limit` as the records a file holds, 100
  when it is left out (the account export, like its list, takes no `limit`), but its files
  held more: the journal's CSV and Excel file every entry of 2025, the person file and the
  vCards twelve persons and the order file six orders, each with a smaller `limit` sent.
  `limit` is sent as given, and no file states a bound, in its docstring or in
  `meta.notes` (`docs/upstream/OBSERVED.md`,
  https://github.com/xippios/sdk-cashctrl/issues/183).
- **Personal identifiers.** Without `columns`, `download_persons` sends none, and the
  file holds upstream's default columns, ten labels such as `Name` and `E-Mail Work`,
  none of them `ssn` or an `iban` (`docs/upstream/OBSERVED.md`); `tasks.PERSON_COLUMNS`
  names the fields `list_persons` returns. A caller that names `ssn` or `iban` in
  `columns` gets them, deliberately (sdk-core ADR-0017). The vCards are served whatever
  they hold: a vCard carries the IBAN of a person's bank account, as `X-CASHCTRL-IBAN`,
  which no `columns` keeps out, though not the AHV number (`docs/upstream/OBSERVED.md`).
  An order document is what its recipient gets: an invoice's QR-bill may carry the
  organisation's IBAN or QR-IBAN and the recipient's name and address. Where a file goes
  is the caller's choice.
- **Reports.** A report file that holds a payroll or people report is refused before
  its download, by `get_report_data`'s rule (Status below) on the types the report tree
  shows right then, one request, after the fiscal periods' read where a `fiscal_period` is
  given; a collection holding one is refused whole. Anything
  else in the file is upstream's rendering: no key is dropped from a file. The annual
  report is the PDF of the collection the tree marks `is_system` (`Jahresbericht`, the
  balance sheet and the profit and loss by default), refused when none is marked. Its
  `fiscal_period_id` is looked up in `list_fiscal_periods` first, one request, and an id
  the list lacks is refused, since upstream answers it with the current period's report.

```python
from pathlib import Path

from xippios.cashctrl import tasks

count = tasks.list_journal_entries("demo", fiscal_period_id=2, limit=1).meta.total or 1
journal = tasks.download_journal_entries(
    "demo", "csv", dest=Path("journal-2025.csv"), fiscal_period_id=2, limit=count
)
print(journal.data.path, journal.data.bytes, journal.data.content_type)
invoice = tasks.download_order_document("demo", [3], dest=Path("RE-2026-103.pdf"))
balance = tasks.download_report("demo", 1, "xlsx", dest=Path("balance-2025.xlsx"), fiscal_period=2)
annual = tasks.download_annual_report(
    "demo", dest=Path("annual-report-2025.pdf"), fiscal_period_id=2
)
```

## HTTP

`xippios.cashctrl.http.router` is a FastAPI router the consumer mounts. It has no lock:
every route but `GET /cashctrl/list_organisations` takes `org`, and the consumer passes
it explicitly on each request. A deployment that must reach one organisation only
declares only that one. A task whose
parameters are all scalars is a `GET /cashctrl/<task>` with query parameters; the list
tasks that take a `filter`, a list (`list_accounts`, `list_articles`,
`list_bank_accounts`, `list_cost_centers`, `list_journal_entries`, `list_persons`,
`list_orders`, `list_history`), are a `POST` with a JSON body keyed by parameter name.
The records of the `httpx` and `httpcore` loggers name `cashctrl.com` in place of an
organisation's host, so a consumer that logs at INFO logs httpx's request lines without
the organisation's subdomain.

## Scope

CashCtrl documents 376 operations in ten groups, of which `docs/upstream/` keeps a page
each: account, common, file, inventory, journal, meta, order, person, report and salary.
The package wraps 70 of them, from nine of the groups: the journal, the accounts with
their categories, the cost centers with theirs, the organisation's bank accounts, the
fiscal periods, currencies, tax codes, roundings, sequence numbers, locations, custom fields
and history, the persons with their categories and titles, the orders with
their categories, documents, book entries, statuses and payments, the reports, as data
and as files, and the lists of articles, units, salary certificate templates and insurance
types. The table under Status below lists 69, and the 70th,
`order/bookentry/read.json`, has no task of its own: `update_order_book_entry` and
`delete_order_book_entry` read the entry through it
(https://github.com/xippios/sdk-cashctrl/issues/150). It leaves out the rest of salary, 88
operations, since a payroll record holds personal data beyond `ssn` and `iban` and no policy
yet says what a task may return of it, which is why `get_report_data` refuses payroll
reports, while the two lists it takes from there are settings; the rest of inventory, 40
operations, its reads by id, writes, exports, categories, fixed assets and imports,
which no order needs, since an order item's `inventory_id` is optional; the file module
and the journal and person imports, 39 operations, since a file is binary, which the
fixture recorder does not record, and an import reads an uploaded
file; the fiscal period writes and tasks, 15 operations, since fiscal periods stay
read-only: a switch or a completed period would change what every later call reads; an
organisation's configuration, which every record shares, 42 operations of its settings,
text templates, order layouts, custom field groups and logo, and of its sequence numbers,
roundings, bank accounts and cost center categories all but their lists; and 82 further
operations of the controllers it wraps: reads by id, whose list returns the whole record already, the writes of accounts, lookups,
categories, titles and reports, a balance, a period's result or an exchange rate at a date,
an order's continuation, dossiers, mail and recurrence, attachments, and further exports.
Each part left out is an open issue of this repository, except
`account/category/tree.json`, which nests the categories of `list_account_categories` with
display fields only. `lang` (`de`, `fr`, `it`, `en`), which upstream documents on every
request, for the language of its error messages and of its PDF, Excel and CSV files, is
taken by every read tool but `cashctrl_list_organisations`, which sends no request, by the
write tools and by the files but the report files, which take `language`; `get_report_data`
takes both (https://github.com/xippios/sdk-cashctrl/issues/188). With `de` the refusal of an
unknown account and the balance sheet's row texts and column titles come in German, where
they come in English without `lang`, the sheet's amounts the same. With `fr`
`list_accounts` answers an account's name as without `lang`, the XML of every language. No
other language of these three reads was tried, nor `lang` on any other read
(`docs/upstream/OBSERVED.md`).

## Status

| Upstream operation | Task function | MCP tool | Status |
| --- | --- | --- | --- |
| none: the declared organisations | `list_organisations` | `cashctrl_list_organisations` | available; names only, no request |
| `GET fiscalperiod/list.json` (List fiscal periods) | `list_fiscal_periods` | `cashctrl_list_fiscal_periods` | available |
| `GET fiscalperiod/read.json` (Read fiscal period) | `get_fiscal_period` | `cashctrl_get_fiscal_period` | available; the current period without `id` |
| `GET currency/list.json` (List currencies) | `list_currencies` | `cashctrl_list_currencies` | available |
| `GET tax/list.json` (List tax codes) | `list_tax_codes` | `cashctrl_list_tax_codes` | available |
| `GET account/list.json` (List accounts) | `list_accounts` | `cashctrl_list_accounts` | available; HTTP route is `POST` |
| `GET account/read.json` (Read account) | `get_account` | `cashctrl_get_account` | available |
| `GET journal/list.json` (List journal entries) | `list_journal_entries` | `cashctrl_list_journal_entries` | available; paged; HTTP route is `POST` |
| `GET journal/read.json` (Read journal entry) | `get_journal_entry` | `cashctrl_get_journal_entry` | available |
| `GET person/list.json` (List people) | `list_persons` | `cashctrl_list_persons` | available; paged; HTTP route is `POST` |
| `GET person/read.json` (Read person) | `get_person` | `cashctrl_get_person` | available |
| `GET order/list.json` (List orders) | `list_orders` | `cashctrl_list_orders` | available; paged; HTTP route is `POST` |
| `GET order/read.json` (Read order) | `get_order` | `cashctrl_get_order` | available; without `hash` |
| `GET order/document/read.json` (Read document) | `get_order_document` | `cashctrl_get_order_document` | available; layout, sender, recipient, payment references; without `orgIban`, `orgQrIban` and `recipientIban`; the PDF from `download_order_document` |
| `GET order/bookentry/list.json` (List book entries) | `list_order_book_entries` | `cashctrl_list_order_book_entries` | available; one order's (`id`, the order's) |
| `GET order/category/list.json` (List categories) | `list_order_categories` | `cashctrl_list_order_categories` | available |
| `GET customfield/list.json` (List custom fields) | `list_custom_fields` | `cashctrl_list_custom_fields` | available; one module (`type`) a call |
| `GET person/category/list.json` (List categories) | `list_person_categories` | `cashctrl_list_person_categories` | available |
| `GET person/title/list.json` (List titles) | `list_person_titles` | `cashctrl_list_person_titles` | available |
| `GET account/category/list.json` (List categories) | `list_account_categories` | `cashctrl_list_account_categories` | available; flat, linked by `parent_id` |
| `GET account/costcenter/list.json` (List cost centers) | `list_cost_centers` | `cashctrl_list_cost_centers` | available; HTTP route is `POST`; balances of `fiscal_period_id`, assumed of the current fiscal period without it |
| `GET account/costcenter/category/list.json` (List categories) | `list_cost_center_categories` | `cashctrl_list_cost_center_categories` | available; linked by `parent_id`; no record observed, so the fields are those of upstream's create table |
| `GET account/bank/list.json` (List bank accounts) | `list_bank_accounts` | `cashctrl_list_bank_accounts` | available; HTTP route is `POST`; without `iban` and `qr_iban`; no record observed, so the fields are those of upstream's create table |
| `GET rounding/list.json` (List roundings) | `list_roundings` | `cashctrl_list_roundings` | available |
| `GET sequencenumber/list.json` (List sequence numbers) | `list_sequence_numbers` | `cashctrl_list_sequence_numbers` | available |
| `GET inventory/unit/list.json` (List units) | `list_units` | `cashctrl_list_units` | available |
| `GET inventory/article/list.json` (List articles) | `list_articles` | `cashctrl_list_articles` | available; paged; HTTP route is `POST`; no record observed, so the fields are those of upstream's create table |
| `GET salary/certificate/template/list.json` (List templates) | `list_certificate_templates` | `cashctrl_list_certificate_templates` | available; settings, no employee's certificate; each with its `elements` |
| `GET salary/insurance/type/list.json` (List insurance types) | `list_insurance_types` | `cashctrl_list_insurance_types` | available; settings, no person's insurance; each with its `codes` |
| `GET location/list.json` (List locations) | `list_locations` | `cashctrl_list_locations` | available; without `iban` and `qr_iban` |
| `GET report/tree.json` (Get tree of reports) | `get_report_tree` | `cashctrl_get_report_tree` | available |
| `GET report/element/data.json` (Read JSON data) | `get_report_data` | `cashctrl_get_report_data` | available; rows as upstream sends them; payroll and people reports refused |
| `GET history/list.json` (List history) | `list_history` | `cashctrl_list_history` | available; paged; HTTP route is `POST` |
| `GET order/document/read.pdf`, `read.zip` (Download PDF, ZIP) | `download_order_document` | none, Python only | available; one PDF, or a ZIP of one PDF per order, to `dest`; a ZIP is served for an id no order has; an invoice's QR-bill may carry the organisation's IBAN or QR-IBAN and the recipient's address |
| `GET journal/list.csv`, `list.xlsx`, `list.pdf` (Export to CSV, Excel, PDF) | `download_journal_entries` | none, Python only | available; a file to `dest`; `limit` sent as given, which the files did not keep to |
| `GET account/list.csv`, `list.xlsx`, `list.pdf` (Export to CSV, Excel, PDF) | `download_accounts` | none, Python only | available; a file to `dest`; every matching account |
| `GET person/list.csv`, `list.xlsx`, `list.pdf`, `list.vcf` (Export to CSV, Excel, PDF, vCard) | `download_persons` | none, Python only | available; a file to `dest`; `limit` sent as given, which the files did not keep to; upstream's default columns, without `ssn` and `iban`, unless `columns` names them; a vCard served whatever it holds, the IBAN in it |
| `GET order/list.csv`, `list.xlsx`, `list.pdf` (Export to CSV, Excel, PDF) | `download_orders` | none, Python only | available; a file to `dest`; `limit` sent as given, which the files did not keep to |
| `GET report/element/download.pdf`, `download.xlsx`, `download.csv`, `download.xml` (Download PDF, Excel, CSV, XML) | `download_report` | none, Python only | available; a file to `dest`; payroll and people reports refused; XML only where upstream's validation passes |
| `GET report/collection/download.pdf`, `download.xlsx`, `download.csv` (Download PDF, Excel, CSV) | `download_report_collection` | none, Python only | available; a file to `dest`, the CSV files in a ZIP; refused whole when it holds a payroll or people report |
| `GET report/collection/download_annualreport.pdf` (Download annual report) | `download_annual_report` | none, Python only | available; a PDF to `dest`; refused as its collection would be |
| `POST journal/create.json`, `update.json`, `delete.json` | `create_journal_entry`, `update_journal_entry`, `delete_journal_entry` | `cashctrl_create_journal_entry`, ... | available on the write server only |
| `POST person/create.json`, `update.json`, `delete.json` | `create_person`, `update_person`, `delete_person` | `cashctrl_create_person`, ... | available on the write server only |
| `POST order/create.json`, `update.json`, `delete.json` | `create_order`, `update_order`, `delete_order` | `cashctrl_create_order`, ... | available on the write server only |
| `POST order/update_status.json` (Update status) | `update_order_status` | `cashctrl_update_order_status` | available on the write server only |
| `POST order/payment/create.json` (Create payment) | `create_order_payment` | `cashctrl_create_order_payment` | available on the write server only; no book entry, no delete documented |
| `POST order/bookentry/create.json`, `update.json`, `delete.json` | `create_order_book_entry`, `update_order_book_entry`, `delete_order_book_entry` | `cashctrl_create_order_book_entry`, ... | available on the write server only; the entries booked by hand (`MANUAL`) only |

`list_accounts` checks `dir` (`ASC`, `DESC`) and each filter's `comparison` (`eq`, `like`,
`gt`, `lt`) before anything is sent, since upstream silently ignores values it does not
know; both are typed as these value sets, so the tool schema lists them. A filter is a
`Filter` or, from Python, a mapping with the same keys. A filter's `field`, `sort` and a
list file's `columns` name fields of the list's own `list.json` as upstream spells them
(`dateAdded`, not `date_added`), which the documentation does not list, so they are not
checked: upstream answers a filter or a sort by a name it does not know as if it were not
given, and leaves the name out of a file (`docs/upstream/OBSERVED.md`).

The paged lists (`list_journal_entries`, `list_persons`, `list_orders`, `list_history`,
`list_articles`) take `start` (default 0) and `limit`. With `limit` they return one page
of at most `limit` records from `start`; without it, every record from `start` on,
fetched 100 at a time (upstream's documented page size, about 1 s per 100 at the
self-imposed pace) and 24 pages at most, for Python and MCP alike. Where upstream counts
more records from `start` than 24 pages hold, the call is refused after its first request
with `InvalidRequestError` and returns nothing, naming the count, the bound, the paging
arguments, the page reached and the total of pages.
`meta.total` is upstream's count of every record the request matches. The next page
starts at `start` plus the number of records received: over MCP the result cap (200 rows
or 64 KB) may return fewer than `limit`, so never advance by `limit`. MCP agents should
always pass a `limit` of about 20. Offset pages over a list that changes meanwhile can
repeat or skip records. Every other list returns its whole answer in one request and
reports upstream's `total` too.

The journal and order lists answer for the API user's current fiscal period unless
`fiscal_period_id` is given; that period is server-side state that
`fiscalperiod/switch.json` changes, and `meta.request` does not show which period
answered, so pass `fiscal_period_id` (an id from `list_fiscal_periods`) for a
reproducible answer. Every task that takes a fiscal period, `fiscal_period_id` or a
report's `fiscal_period`, looks a given one up in `list_fiscal_periods` first, one request,
and refuses an id the list lacks. Upstream answers one without an error: the lists and
`get_report_data` as they answer no period, for the current one, and a report's file with a
file; a list file and `list_bank_accounts`, whose own answers to one no probe showed, take
the check as the other lists do (`docs/upstream/OBSERVED.md`). Every task that takes
`fiscal_period_id`, called without it, says so in `meta.notes`. `list_accounts` and
`list_cost_centers` take `fiscal_period_id` for their balances likewise, and
`list_bank_accounts` takes it as upstream documents it, though no field for a balance is
documented or was observed there. `get_fiscal_period` without an `id` reads that current
period, and its `id` names the period an answer without `fiscal_period_id` came from, as its
`meta.notes` says. The read itself sends `is_current` false, the current period's too;
`list_fiscal_periods` marks the current one. Without `type` (`SALES`, `PURCHASE`), `list_orders` returns both;
`list_order_categories` lists `SALES` (upstream's default) unless given `PURCHASE`.

`list_order_book_entries` lists one order's book entries (`id`, the order's, as upstream
names it): the journal entries its items booked (`type` `GENERATED`) and those booked to it
by hand, such as payments, each with its `rows`; an order in a status that books nothing
has none. `list_history` is the audit log, newest first: who changed what and when
(`created_by`, `change_type`, `message`), narrowed with `order_id`, `person_id` or
`statement_id`; the history of a deleted order is no longer listed.

`get_report_tree` lists the organisation's reports, collections of report elements;
`get_report_data` reads one element (`element_id`, a balance sheet, a profit and loss
statement, a VAT settlement, ...) for `fiscal_period` or for `start_date` to
`end_date`, or without either for the API user's current fiscal period. Giving the fiscal
period and a date is refused before anything is sent, since upstream derives the dates
from the period and would ignore the ones given, and so is one date without the other,
which upstream answers for that one day: the same date twice asks for it. The report
comes back as upstream sends it (`data`, the rows, nested; `summary`, the totals row some
reports send; `properties`, the columns shown; `total`), under upstream's camelCase names
and with amounts as JSON numbers: the documentation gives no schema, and the rows differ
by report type, in one of four envelopes (`docs/upstream/OBSERVED.md`). Payroll and people
reports, which carry personal data under undocumented names, are refused before their
data is requested: every report whose type (as `get_report_tree` shows it) starts with
`SALARY_` or contains `PERSON`, or is `SETTLEMENT`, `WITHHOLDING_TAX_SETTLEMENT`,
`PEOPLE` or `ORG_CHART`; `WITHHOLDING_TAX_RATES`, rates without persons, is read. The
type comes from the organisation's report tree, read before each report, one request,
since a report can be retyped; a report the tree does not list is asked of
upstream. Every key named `ssn` or ending in `iban` (`qrIban`, `orgIban`) is dropped from
what comes back, in any letter case and at any depth.
`list_account_categories` is the flat `account/category/list.json`, each category with
its `parent_id`; `account/category/tree.json` nests the same categories with display
fields only. `list_custom_fields` takes the module (`type`: `JOURNAL`, `PERSON`,
`ORDER`, ...) and refuses any other value; `list_cost_centers`, `list_bank_accounts` and
`list_articles` check `dir` and the filters as `list_accounts` does.

## Upstream terms and attribution

Data comes from CashCtrl (https://cashctrl.com) under its own terms of use;
this package adds no rights to it. Documentation snapshot: `docs/upstream/`; what
CashCtrl was seen doing beside it, each note with its probe: `docs/upstream/OBSERVED.md`.

## Workflows

`ci.yml` runs ruff, its format check, mypy, pytest and pre-commit on Python 3.12, 3.13 and
3.14, requires a changelog entry of every pull request but Dependabot's and refuses a
fixture file over 256 KiB that a pull request adds or changes. It runs on every pull request and,
called by `publish.yml`, once for a release, and its job `ci` is the check the
organization's ruleset requires. It is handed no secret, and no variable switches it off.

`publish.yml` is the release train (conventions §12): on a push to `main` whose
`pyproject.toml` names a version that has no tag yet and has its section in `CHANGELOG.md`,
it runs `ci.yml`, refuses a core pinned to git, tags the merge commit, builds the package
and, once a reviewer of the environment `pypi` approves the run, publishes it to PyPI by
trusted publishing. Every push to `main` and a dispatch start it, and a push that brings no
release ends quietly. It is handed no secret: the step that tells a release is handed the
job's token as `GH_TOKEN`, the tag goes with the job's token and PyPI trusts the workflow
itself. Its job `tag` holds the one checkout of the repository that keeps its credentials,
since it pushes the tag with the job's token; every other checkout sets
`persist-credentials: false` (conventions §13). No variable switches it off.

`live.yml` runs every `live` test against the upstream with `--tb=short --assert=plain`, so
its public log holds neither a failing test's arguments nor the values an assertion compared.
It runs every night at 02:36 UTC and on demand, never on a pull request.
Its pytest step alone is handed `XIPPIOS_LIVE_TESTS` and, each from the secret of the same
name, `CASHCTRL_DEMO_API_KEY`, `CASHCTRL_DEMO_SUBDOMAIN`, so the checkout, setup-uv and `uv sync` see none.
A variable `WORKFLOW_LIVE` of `off`, the repository's over the organization's, switches it off.

`conventions.yml` calls the organization's review of a pull request against the documents
listed under Documents below, the check `conventions / conventions`, when a pull request
opens, is pushed to, reopens or is edited, and on a push to `main` or a dispatch the review
of the range of commits, `range / range`. It hands the review the organization's
secret of the model's key, by name. A variable `WORKFLOW_CONVENTIONS` of `off`, the
repository's over the organization's, switches both off.

`adr-index.yml` calls the organization's check of the ADR index, `adr-index / adr-index`,
which runs `scripts/adr_index.py --check`, when a pull request opens, is pushed to or
reopens. It hands over nothing, and the called workflow reads its switch itself: a variable
`WORKFLOW_ADR_INDEX` of `off`, the repository's over the organization's, skips the check.

## Documents

- sdk-core: [docs/conventions.md](https://github.com/xippios/sdk-core/blob/main/docs/conventions.md) — the conventions every xippios source package follows: its layout, names, results, tests and releases.
- sdk-core: [docs/adr.md](https://github.com/xippios/sdk-core/blob/main/docs/adr.md) — the index of the family's architecture decisions, which the conventions cite.
- sdk-core: [docs/definition-of-done.md](https://github.com/xippios/sdk-core/blob/main/docs/definition-of-done.md) — what a change satisfies before its pull request is opened.
- sdk-core: [docs/review-checklist.md](https://github.com/xippios/sdk-core/blob/main/docs/review-checklist.md) — what the review of a pull request checks, in order.
- sdk-cashctrl: [docs/adr.md](https://github.com/xippios/sdk-cashctrl/blob/main/docs/adr.md) — the index of this package's own decisions, generated from the records in `docs/adr/`.
- sdk-cashctrl: [docs/upstream/FETCHED.md](https://github.com/xippios/sdk-cashctrl/blob/main/docs/upstream/FETCHED.md) — the snapshot of the upstream documentation, the reference for names, parameters and semantics.
- sdk-cashctrl: [docs/write-tools.md](https://github.com/xippios/sdk-cashctrl/blob/main/docs/write-tools.md) — how a write tool is built and tested: its endpoint wrapper, its task, its docstring and its tests.

## Licence

Apache-2.0. See [LICENSE](https://github.com/xippios/sdk-cashctrl/blob/main/LICENSE).
