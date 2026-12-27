# What CashCtrl does but never documents

Notes, written by hand, on what CashCtrl's API was seen doing that no page of this snapshot
states (sdk-core's conventions §3, sdk-core ADR-0028). The pages beside this file are the
reference for names, parameters and semantics; they give no response schema for most
operations, document a refusal only as "either a success or multiple error messages", and
say of an HTTP 404 only "The requested endpoint doesn't exist." The answers' shapes, the
refusals and the writes' effects below come from the wire, from the demo organisation,
whose books are synthetic (`docs/demo-org.md`), and `models.py`, `_client.classify`, the
tasks and `tests/fixtures/` follow them. `scripts/refresh_upstream.py` neither writes nor
checks this file, and `FETCHED.md` lists it in a row of its own.

Each note ends with its probe: the date, the operation as the snapshot's Endpoint block
writes it, and the sample. A sample recorded as a fixture is named by its path under
`tests/fixtures/`, whose `recorded_at` gives the UTC time of the request. A probe that kept
no answer says so and names its request and its date, as the text that held the note gave
them. The notes moved here on 2026-11-21 from `CLAUDE.md`, `README.md`, `docs/demo-org.md`
and the docstrings of `src/xippios/cashctrl/`; the five recordings of 2026-11-21 below were
the only requests sent to write this file.

## The answers' shapes

### A list answers `total` and `data`, without `success`

Every `list.json` answers `{"total": <int>, "data": [...]}` with no `success` key, `total`
counting every record the request matches. A list that documents no `start` or `limit`
answers every record at once, `total` equal to the records sent. A page past the end of a
paged list answers an empty `data` and the same `total`.

Probe: 2026-10-23, `GET currency/list.json`, `GET tax/list.json`,
`GET fiscalperiod/list.json` and `GET journal/list.json`; samples
`tests/fixtures/currency_list/default.json`, `tests/fixtures/tax_list/default.json`,
`tests/fixtures/fiscalperiod_list/default.json` and
`tests/fixtures/journal_list/fp2025_start_15_limit_5.json`, the page past the end, `total`
12 and no record.

### A read answers `success` and `data`, and leaves out what is empty

Every `read.json` answers `{"success": true, "data": {...}}`. The read sends another set of
fields than the list: an account's read has no balances, no `categoryDisplay`, `taxCode` or
`targetDisplay`; a person's, a journal entry's and an order's add structured lists and
derived names and drop some of the list's fields. A person's read leaves out every field
whose value is `null`, which the list sends as `null`.

Probe: 2026-10-23, `GET account/read.json`, `GET person/read.json`,
`GET journal/read.json` and `GET order/read.json`, beside the lists of the same day;
samples `tests/fixtures/account_read/by_id.json`, `tests/fixtures/person_read/by_id.json`,
`tests/fixtures/journal_read/by_id.json` and `tests/fixtures/order_read/by_id.json`.

### Timestamps and dates come without a zone

A timestamp comes as `YYYY-MM-DD HH:MM:SS.f` without a zone (`2026-10-23 07:06:40.0`), and a
date in the same form (`2025-12-31 23:59:59.0` for the end of a fiscal period). The
undocumented `lastEntryDate` comes with a time of day.

Probe: 2026-10-23, `GET fiscalperiod/list.json` and `GET journal/list.json`; samples
`tests/fixtures/fiscalperiod_list/default.json` and
`tests/fixtures/journal_list/fp2025_start_0_limit_5.json`.

### An order's due date is its date and its `dueDays`

An order created on `2026-10-24` with `dueDays` 30 lists `dateDue` as
`2026-11-23 00:00:00.0`: the date and the days, in the form of every other time recorded.
`order/read.json` sends the order's `dueDays` and neither `dateDue` nor `dateReceived`. A
seeded order, created without `dueDays`, lists `dueDays` and `dateDue` as `null` and
`hasDueDays` as `true`. Each of these answers sends `sent`, `downloaded` and their users as
`null`, and the list `dateReceived` too. Every time they send, `date`, `dateDue`,
`dateLastBooked`, `created` and `lastUpdated`, comes in the one form
`YYYY-MM-DD HH:MM:SS.f`.

Probe: 2026-12-18, `POST order/create.json`, `GET order/list.json`, `GET order/read.json`
and `POST order/delete.json` of a marked order, and `GET order/list.json` of the seeded
sales orders of 2026; samples `tests/fixtures/order_create/due_days.json`,
`tests/fixtures/order_list/due_days.json`, `tests/fixtures/order_read/due_days.json`,
`tests/fixtures/order_delete/due_days.json` and
`tests/fixtures/order_list/fp2026_sales_again.json`.

### An API user signs its records with its key's first characters

A record an API user wrote names it in `createdBy` and `lastUpdatedBy` as `API:` and the
first four characters of its key. The recorder writes `API:REDACTED` in its place, so the
fixtures show where the tag stood.

Probe: 2026-10-23, `GET person/list.json` and `GET journal/list.json`, the records
`scripts/seed_demo.py` wrote that day; samples `tests/fixtures/person_list/default.json` and
`tests/fixtures/journal_list/fp2026_start_0_limit_5.json`, each tag scrubbed.

### Every answer carries `x-cashctrl-requests-left`

Every answer carries the header `x-cashctrl-requests-left`, `299` on each one recorded, a
401 included; its window and scope are not documented. It stayed at `299` over forty
requests sent within 41 seconds, about one a second, the last a 401: it did not count
down.

Probe: 2026-10-23, 2026-11-21 and 2026-12-04, `GET account/list.json` with a wrong key,
`GET report/element/download.pdf` and `GET location/list.json` with a wrong key; samples
`tests/fixtures/account_list/wrong_key.json`, the 401 of 2026-10-23,
`tests/fixtures/report_element_download_pdf/unknown_id.json`, recorded 2026-11-21, and
`tests/fixtures/location_list/wrong_key.json`, the last of the forty requests of 2026-12-04,
whose other recordings the notes on reports, lists and unknown ids below name.

### A `.json` answer is `application/json;charset=utf-8`

Every answer of HTTP 200 of a `.json` operation recorded so far, a refusal included, is
`application/json;charset=utf-8`; the 401 of a wrong key is `text/plain;charset=utf-8`. `api/_download.py` reads a file operation's JSON answer as
a refusal.

Probe: 2026-10-23, `GET currency/list.json` and `GET account/read.json`, and `GET account/list.json`
with a wrong key; samples `tests/fixtures/currency_list/default.json`,
`tests/fixtures/account_read/missing_id.json` and `tests/fixtures/account_list/wrong_key.json`.

### Fields no table describes

The models type the fields no parameter table describes from the recorded answers, as each
model's docstring names them: the balances of `account/list.json` and its `accountClass`, a
tax code's components and rates, a journal entry's `rows` with their `fc*`, `ac*` and `dc*`
amounts, an order's items with `baseValue` and `taxCalcType`, a person's derived names, the
order categories with their statuses and book templates, the discovery lists' records, a
sequence number's `currentValue` and `lastIncrement`, a certificate template's `systemId` and
`elementCount` with the `pos`, `fieldLabel` and `rowLabel` of its elements, an insurance type's
`codesCsv`, and an order document's fields. A field only ever seen as `null` or `[]` is kept
as upstream sends it, but for five times, only seen `null` too: an order's `sent`,
`downloaded` and `dateReceived`, an order document's `dateReceived` and a journal entry's
`imported` are read as a time where upstream's text reads as one, and kept as sent where it
does not, a number or a text of one included.

Probe: 2026-10-23, 2026-10-24, 2026-10-27, 2026-10-28, 2026-10-29, 2026-12-26 and 2026-12-27,
`GET account/list.json`, `GET tax/list.json`, `GET journal/read.json`, `GET order/read.json`,
`GET order/category/list.json`, `GET person/category/list.json`,
`GET sequencenumber/list.json`, `GET salary/certificate/template/list.json`,
`GET salary/insurance/type/list.json` and `GET order/document/read.json`; samples
`tests/fixtures/account_list/only_active_finanz.json`, `tests/fixtures/tax_list/default.json`,
`tests/fixtures/journal_read/collective.json`, `tests/fixtures/order_read/by_id.json`,
`tests/fixtures/order_category_list/default.json`, recorded 2026-10-24,
`tests/fixtures/person_category_list/default.json`,
`tests/fixtures/sequencenumber_list/default.json`, recorded 2026-12-26,
`tests/fixtures/salary_certificate_template_list/default.json` and
`tests/fixtures/salary_insurance_type_list/default.json`, recorded 2026-12-27, and
`tests/fixtures/order_document_read/by_id.json`, recorded 2026-10-28 UTC, 2026-10-29 CET.

### The default lists of a new organisation

The lists of an organisation's defaults answer every record at once:
`account/category/list.json` 38 categories, CashCtrl's default chart, flat, each with its
`parentId`; `person/category/list.json` the four default categories and
`person/title/list.json` the three default titles; `order/category/list.json` without `type`
the six default sales categories, `total` equal to the records; `rounding/list.json` two
roundings, to 0.05 and to 1.00, and `sequencenumber/list.json` 17 sequences, each
`createdBy` `SYSTEM` in the minute of the person categories; `inventory/unit/list.json` five
units, `salary/certificate/template/list.json` five certificate templates and
`salary/insurance/type/list.json` seven insurance types, all `createdBy` `SYSTEM` too; and
`location/list.json` the one location created in the app. `account/category/tree.json`
answers the same 38 categories nested, with display fields alone and without the list's
`accountClass` and `fullName`.

Probe: 2026-10-24, 2026-10-27, 2026-12-26 and 2026-12-27, `GET account/category/list.json`,
`GET person/category/list.json`, `GET person/title/list.json`,
`GET order/category/list.json`, `GET location/list.json`, `GET rounding/list.json`,
`GET sequencenumber/list.json`, `GET inventory/unit/list.json`,
`GET salary/certificate/template/list.json` and `GET salary/insurance/type/list.json`;
samples `tests/fixtures/account_category_list/default.json`,
`tests/fixtures/person_category_list/default.json`,
`tests/fixtures/person_title_list/default.json`,
`tests/fixtures/order_category_list/default.json`, recorded 2026-10-24,
`tests/fixtures/location_list/default.json`, `tests/fixtures/rounding_list/default.json` and
`tests/fixtures/sequencenumber_list/default.json`, recorded 2026-12-26, and
`tests/fixtures/inventory_unit_list/default.json`,
`tests/fixtures/salary_certificate_template_list/default.json` and
`tests/fixtures/salary_insurance_type_list/default.json`, recorded 2026-12-27. The tree, of
`GET account/category/tree.json` on 2026-10-27, kept no answer.

### Certificate templates inherit, and an insurance type's codes are an array

`salary/certificate/template/list.json` sends five templates of Form 11. The first, `id` 1,
has no parent, no `systemId` and 43 `elements`; the other four have `parentId` 1, a
`systemId` such as `FORM11_LEFT_DFE` and one element each, the recipient's address, so an
answer holds a template's own elements and not those it inherits. `elementCount` is the
number of `elements` sent. An element's `text` and `calculation` hold variables
(`$employeeSsn`, `$grossSalarySum`) and no person's value.

`salary/insurance/type/list.json` sends an insurance type's `codes` as an array of objects,
which the create table documents as a TEXT holding a JSON array, each object with an `id`, a
`typeId` and a `pos` beside its `name` and `description`; five of the seven types hold none.
`codesCsv` is their names, `A1, A2, B1`, and empty without codes.

Probe: 2026-12-27, `GET salary/certificate/template/list.json` and
`GET salary/insurance/type/list.json`; samples
`tests/fixtures/salary_certificate_template_list/default.json` and
`tests/fixtures/salary_insurance_type_list/default.json`.

### A sequence number's `currentValue` is its pattern filled in

`sequencenumber/list.json` sends `currentValue`, `value` and `text` alike, the `pattern` filled
in for the day of the request: `RE-2612261` for `RE-$y$m$d$nd` on 2026-12-26, `yearDigits` 2.
The persons' sequence, `P-$nn`, stood at `P-00011` with `currentInfiniteNumber` 11, while the
persons listed held `P-00001` to `P-00010`, so the value reads as the number given next.
`skipExisting` and `isSkipExisting` come in every record, equal.

Probe: 2026-12-26, `GET sequencenumber/list.json`; sample
`tests/fixtures/sequencenumber_list/default.json`, beside the persons of
`GET person/list.json`, `tests/fixtures/person_list/default.json`, recorded 2026-10-23.

### An order's read sends `hash`

`order/read.json` sends `hash`, an undocumented text of 32 characters that may be the token
of a public link to the order's document; that was not verified. The recorder writes
`REDACTED` in its place.

Probe: 2026-10-23, `GET order/read.json?id=3`; sample `tests/fixtures/order_read/by_id.json`,
its `hash` scrubbed.

### A download of an order's document leaves `downloaded` empty

The live tests download the document of the newest sales order of 2026 each night, as a PDF
and as a ZIP (`test_download_order_document` in `tests/test_live.py`). That order still lists
and reads `downloaded` and `downloadedBy` as `null`, and `sent` and `sentBy` as well: a
download through the API fills neither, and what fills them was not found, so no recording
shows their form. Its list answers as it did when it was first recorded, field for field.

Probe: 2026-12-18, `GET order/list.json` of the seeded sales orders of 2026 and
`GET order/read.json?id=4`, after that night's live run had sent `GET order/document/read.pdf`
and `GET order/document/read.zip` for the order; samples
`tests/fixtures/order_list/fp2026_sales_again.json` and
`tests/fixtures/order_read/downloaded.json`, and `tests/fixtures/order_list/fp2026_sales.json`,
recorded 2026-10-23, which the first answers alike.

### A book entry is `MANUAL` or `GENERATED`

An order's book entry booked by hand has `type` `MANUAL`; the one its items book has
`GENERATED`. The entry's read names its order in `orderId`, but not the order's
description.

Probe: 2026-10-27 and 2026-11-17, `GET order/bookentry/list.json` and
`GET order/bookentry/read.json`; samples `tests/fixtures/order_bookentry_list/booked.json`,
`tests/fixtures/order_bookentry_read/generated.json` and
`tests/fixtures/order_bookentry_read/for_update.json`.

### The history

`history/list.json` lists a record's changes newest first, `changeType` `CREATE` and
`STATUS` in the recording, and `UPDATE` in a recording of the same day that a later one
overwrote. An order deleted a minute before has no history left: `total` 0.

Probe: 2026-10-27, `GET history/list.json`; samples
`tests/fixtures/history_list/order.json` and `tests/fixtures/history_list/deleted_order.json`.
The answer with `UPDATE`, of `GET history/list.json` on 2026-10-27, kept no answer.

### The report tree and a report's data

`report/tree.json` answers eight top-level nodes, each collection's elements nested under
`data`, and marks one collection `isSystem`, `Jahresbericht`. `report/element/data.json`
answers `total`, counting the top-level rows, and `data`, the rows nested under upstream's
camelCase names with amounts as JSON numbers; the rows differ by report type. Each of the
twenty reports of the demo organisation's tree that `get_report_data` reads answers in one
of four envelopes:

- `properties` with `columns`: `BALANCE`, `PLS`, `KEY_FIGURES`, `OPEN_DEBTORS`,
  `OPEN_CREDITORS`, `TARGET`, `STATEMENTS`, `CHART_OF_ACCOUNTS`, `VAT_SETTLEMENT`,
  `VAT_EVALUATION` and `VAT_JOURNAL`;
- `properties` with `columns`, and `summary`, a totals row beside `data` (`cls` `summary`,
  `text` `Total`), sent where `data` is empty too: `BALANCE_LIST` and `RESULT_BY_ARTICLE`;
- `properties` with `chartConfig`, a chart's axes and series: `BALANCE_PROG_CHART`, one row
  a month;
- no `properties`: `BALANCE_SHARE_CHART`, `CASH_FLOW_CHART` and `RESULT_BY_ARTICLE_CHART`.

Probe: 2026-10-27 and 2026-12-04, `GET report/tree.json`,
`GET report/element/data.json?elementId=1&fiscalPeriod=2` and each of the other nineteen
reports with `fiscalPeriod=2`; samples `tests/fixtures/report_tree/default.json` and
`tests/fixtures/report_element_data/balance_fp2025.json`, recorded 2026-10-27, and one
for each other envelope, `tests/fixtures/report_element_data/balance_list_11_fp2025.json`,
`tests/fixtures/report_element_data/balance_prog_chart_16_fp2025.json` and
`tests/fixtures/report_element_data/cash_flow_chart_21_fp2025.json`. The sixteen other
answers for 2025, and the statements' and the chart of accounts' for January 2025, sent
again since their answers for 2025 were over 40 KB, of `GET report/element/data.json` on
2026-12-04, kept no answer: one fixture stands for each envelope.

## Reads

### `fiscalperiod/read.json` sends `isCurrent` false

The read of a fiscal period, the current one read without `id` included, sends `current`
and `isCurrent` false and `lastEntryDate` `null`; `fiscalperiod/list.json` marks the
current period.

Probe: 2026-11-17, `GET fiscalperiod/read.json` and `GET fiscalperiod/read.json?id=1`;
samples `tests/fixtures/fiscalperiod_read/current.json` and
`tests/fixtures/fiscalperiod_read/by_id.json`.

### The journal and order lists answer for the current period

Without `fiscalPeriodId`, `journal/list.json` and `order/list.json` answer for the API
user's current fiscal period, server-side state that `fiscalperiod/switch.json` changes,
and `account/list.json` gives that period's balances. Without `type`, `order/list.json`
lists both types.

Probe: 2026-10-23, after the seed run of the same day left 2025 the current period, as
`GET fiscalperiod/list.json` marks it, and `GET account/list.json` without `fiscalPeriodId`;
samples `tests/fixtures/fiscalperiod_list/default.json`,
`tests/fixtures/account_list/filter_number_eq.json`, account 1020 with `endAmount` 101230,
its balance at the end of 2025, and `tests/fixtures/account_list/only_active_finanz.json`.
The journal's and the order's lists without `fiscalPeriodId`, and the order list without
`type`, of `GET journal/list.json` and `GET order/list.json` on 2026-10-23, kept no answer:
their recordings send both.

### A report without a period answers the current fiscal period

`report/element/data.json` without `fiscalPeriod`, `startDate` and `endDate` answers for
the API user's current fiscal period, as the journal list does: the balance sheet's columns
are titled `01/01/2025` and `31/12/2025 (II)`, as for `fiscalPeriod=2`, 2025, which the
seed run left the current period.

Probe: 2026-10-27 and 2026-12-04, `GET report/element/data.json?elementId=1` and
`GET report/element/data.json?elementId=1&fiscalPeriod=2`; samples
`tests/fixtures/report_element_data/balance_no_period.json`, recorded 2026-12-04, and
`tests/fixtures/report_element_data/balance_fp2025.json`, recorded 2026-10-27.

### A report's reversed range is answered as sent

`report/element/data.json` with a `startDate` after its `endDate` answers with the dates as
sent, without a refusal: the balance sheet's opening column on the start, `30/09/2025`, its
closing column on the end, `01/04/2025 (II)`.

Probe: 2026-12-04, `GET report/element/data.json?elementId=1&startDate=2025-09-30&endDate=2025-04-01`;
sample `tests/fixtures/report_element_data/balance_reversed_range.json`.

### A report's one date alone is answered for that one day

`report/element/data.json` with `startDate` alone or `endDate` alone answers for that one
day, the opening and the closing column both on it, `01/07/2025` and `01/07/2025 (II)` for
the start alone, `30/06/2025` and `30/06/2025 (II)` for the end alone, where a caller would
expect a period open at its other end. `get_report_data` and the report files refuse one
date without the other.

Probe: 2026-12-04, `GET report/element/data.json?elementId=1&startDate=2025-07-01` and
`GET report/element/data.json?elementId=1&endDate=2025-06-30`; samples
`tests/fixtures/report_element_data/balance_start_date_only.json` and
`tests/fixtures/report_element_data/balance_end_date_only.json`.

### An unknown filter field, sort or column is left out

`journal/list.json` answers a `filter` on a field it does not know (`noSuchField`) and a
`sort` by one (`noSuchColumn`) as if neither were given: `total` 12, the year's entries, and
the first page in the default order. `journal/list.csv` leaves a column it does not know
out of the file: `columns` `title,noSuchColumn` wrote one column, `Description`, the label
of `title`. The file held the twelve entries of 2025, with `limit` 5 sent. The other lists
and files are assumed to answer alike.

Probe: 2026-12-04, `GET journal/list.json` with `filter` and with `sort`, and
`GET journal/list.csv`; samples `tests/fixtures/journal_list/unknown_filter_field.json` and
`tests/fixtures/journal_list/unknown_sort.json`. The file, of
`GET journal/list.csv?fiscalPeriodId=2&limit=5&columns=title,noSuchColumn` on 2026-12-04,
kept no answer: the recorder writes no file.

### An unknown id in a list's filter answers no record

`order/list.json` answers an id no record has in `categoryId`, `statusId`, `personId` or
`groupId` with `total` 0 and no record, and `journal/list.json` one in `associateId` alike.
`journal/list.json` refuses an `accountId` no account has with HTTP 200, `success` false
and `message` "This account does not exist.", and answers a `fiscalPeriodId` no period has
for the current period, `total` 12 and the first page as for 2025. `list_journal_entries`
reads the fiscal periods first and refuses such an id, as `download_annual_report` does for
`report/collection/download_annualreport.pdf`, which answers one alike (the annual report's
note below). The other lists and a report's data answer one for the current period too, and
a report's files serve a file for one (the next note); every other task that takes a fiscal
period refuses it alike.

Probe: 2026-12-04, `GET order/list.json` with `fiscalPeriodId=1` and each of the four ids
`999999999`, `GET journal/list.json` with `fiscalPeriodId=2` and `accountId` or
`associateId` `999999999`, and `GET journal/list.json?fiscalPeriodId=999999999`; samples
`tests/fixtures/order_list/unknown_category_id.json`,
`tests/fixtures/order_list/unknown_status_id.json`,
`tests/fixtures/order_list/unknown_person_id.json`,
`tests/fixtures/order_list/unknown_group_id.json`,
`tests/fixtures/journal_list/unknown_account_id.json`,
`tests/fixtures/journal_list/unknown_associate_id.json` and
`tests/fixtures/journal_list/unknown_fiscal_period_id.json`.

### The other lists and a report's data answer an unknown period for the current one

`account/list.json`, `order/list.json`, `order/category/list.json` and
`account/costcenter/list.json` answer a `fiscalPeriodId` no period has, and
`report/element/data.json` a `fiscalPeriod` no period has, without a refusal, each as
without a period, for the API user's current one: account 1020 with `endAmount` 101230, its
balance at the end of 2025; no order, as 2025 holds none; the categories and the cost centre
as listed without a period; the balance sheet with its columns titled `01/01/2025` and
`31/12/2025 (II)`. `report/element/download.pdf` and `report/collection/download.pdf` serve
one a PDF at HTTP 200, with no error, which does not show its period. So every task that
takes a fiscal period reads the fiscal periods first and refuses an id they lack. The list
files, `journal/list.csv`, `account/list.csv` and `order/list.csv`, were not sent one, since
the recorder records no list file: no probe showed the files' own answer, and their tasks
refuse such an id as their lists do. Nor was `account/bank/list.json`, whose task refuses
such an id likewise.

Probe: 2026-12-18, `GET account/list.json?fiscalPeriodId=999999999` with `filter` on number
1020, `GET order/list.json?fiscalPeriodId=999999999&start=0&limit=5`,
`GET order/category/list.json?fiscalPeriodId=999999999`,
`GET account/costcenter/list.json?fiscalPeriodId=999999999` and
`GET report/element/data.json?elementId=1&fiscalPeriod=999999999`; samples
`tests/fixtures/account_list/unknown_fiscal_period_id.json`,
`tests/fixtures/order_list/unknown_fiscal_period_id.json`,
`tests/fixtures/order_category_list/unknown_fiscal_period_id.json`,
`tests/fixtures/account_costcenter_list/unknown_fiscal_period_id.json` and
`tests/fixtures/report_element_data/unknown_fiscal_period.json`, beside the recordings without
a period, `tests/fixtures/account_list/filter_number_eq.json` of 2026-10-23,
`tests/fixtures/order_category_list/default.json` of 2026-10-24,
`tests/fixtures/account_costcenter_list/default.json` of 2026-10-28 and
`tests/fixtures/report_element_data/balance_no_period.json` of 2026-12-04. The files, of
`GET report/element/download.pdf?elementId=1&fiscalPeriod=999999999` and
`GET report/collection/download.pdf?collectionId=1&fiscalPeriod=999999999` on 2026-12-18,
each served at HTTP 200 as `application/pdf;charset=UTF-8`, kept no answer: the recorder
writes no file.

### `lang` leaves an account's name as stored

`account/list.json` with `lang=fr` answers account 1020 as without `lang`, field for field:
its `name` and its `categoryDisplay` are the XML of every language,
`<values><de>Bank</de><en>Bank account</en><fr>Compte courant</fr><it>Conto corrente</it></values>`
for the name, not the French text alone. The same account's name in the balance sheet's row
does come in one language (the next note). Whether another list or a record's read changes
with `lang` was not seen.

Probe: 2026-12-18, `GET account/list.json?lang=fr` with `filter` on number 1020; sample
`tests/fixtures/account_list/lang_fr.json`, beside
`tests/fixtures/account_list/filter_number_eq.json`, recorded 2026-10-23 without `lang`.

### The balance sheet's texts and column titles follow `lang`

`report/element/data.json` answers the balance sheet of 2025 in German with `lang` `de` and
in English without `lang`. The `text` of each of its 25 rows differs, an account's name among
them, "1020 Bank" for "1020 Bank account" and "Aktiven" for "Assets", and so do the `title`,
`defaultTitle` and `menuTitle` of three of its four columns, "Bezeichnung" for "Label", a
date in a title written `01.01.2025` for `01/01/2025`. Every other value is the same, each
key, id and amount. Not seen: `fr`, `it` and `en`, any other report, and the report's own
`language`, alone or beside `lang`.

Probe: 2026-12-26, `GET report/element/data.json?elementId=1&fiscalPeriod=2&lang=de`; sample
`tests/fixtures/report_element_data/balance_fp2025_lang_de.json`, beside
`tests/fixtures/report_element_data/balance_fp2025.json`, recorded 2026-10-27 without `lang`.

### The discovery lists

`account/costcenter/list.json` and `customfield/list.json` answered `total` 0 on the new
demo organisation, and one record each after `scripts/seed_demo.py --discovery` created
one.

Probe: 2026-10-27 and 2026-10-28, `GET account/costcenter/list.json` and
`GET customfield/list.json?type=PERSON`; samples
`tests/fixtures/account_costcenter_list/default.json` and
`tests/fixtures/customfield_list/person.json`, each with its one record. The empty answers,
of `GET account/costcenter/list.json` and `GET customfield/list.json?type=PERSON` on
2026-10-27, kept no answer.

### The lists the demo organisation leaves empty

`account/costcenter/category/list.json`, `account/bank/list.json` and
`inventory/article/list.json` answer `{"total": 0, "data": []}`: the demo organisation holds
no cost center category, no bank account of its own and no article. So no answer shows the
fields of the three, and their models hold those of the create tables
(`docs/adr/0001-the-type-of-a-list-task-whose-recorded-answer-is-empty.md`).

Probe: 2026-12-26 and 2026-12-27, `GET account/costcenter/category/list.json`,
`GET account/bank/list.json` and `GET inventory/article/list.json`; samples
`tests/fixtures/account_costcenter_category_list/default.json` and
`tests/fixtures/account_bank_list/default.json`, recorded 2026-12-26, and
`tests/fixtures/inventory_article_list/default.json`, recorded 2026-12-27.

## Refusals

### A refusal with one message is a top-level `errorMessage`

An operation documented to return "a success or error message" refuses with HTTP 200 and
`{"success": false, "errorMessage": "...", "data": null}`; a write with a field list sends
`message` `null` beside it, and a delete of an id that no longer exists sends its text under
`message`.

Probe: 2026-10-23 and 2026-10-24, `GET account/read.json` without `id`,
`POST journal/create.json` without `debitId` and `POST journal/delete.json` for a deleted
entry; samples `tests/fixtures/account_read/missing_id.json`,
`tests/fixtures/journal_create/rejected.json` and
`tests/fixtures/journal_delete/already_deleted.json`.

### A refusal's messages come in `lang`, in English without it

A write's field errors come in the language `lang` names: a journal entry's create without
`debitId` answers "This field cannot be empty." with `lang` `en` and "Dieses Feld darf
nicht leer sein." with `de`, and without `lang` the English text, the same answer as the
create that sent none on 2026-10-24: HTTP 200, `success` false, `message` `null` and the
one error under `debitId`, whatever the language. A read's refusal does the same:
`account/read.json` by an id no account has answers "Dieses Konto existiert nicht." with
`lang` `de` and "This account does not exist." without `lang`, HTTP 200, `success` false and
`data` `null` in both. `fr` and `it` were not sent, `en` with no read, and no other read's
refusal was asked with `lang`.

Probe: 2026-12-04, `POST journal/create.json` without `debitId`, sent with `lang` `en`,
with `de` and without `lang`, one request each, and 2026-12-26,
`GET account/read.json?id=999999999&lang=de`; samples
`tests/fixtures/journal_create/rejected_lang_en.json`,
`tests/fixtures/journal_create/rejected_lang_de.json`,
`tests/fixtures/journal_create/rejected_no_lang.json` and
`tests/fixtures/account_read/unknown_id_lang_de.json`, beside
`tests/fixtures/account_read/unknown_id.json`, recorded 2026-10-23 without `lang`.

### An unknown id on a read is a refusal at HTTP 200

A `read.json` by an id no record has answers HTTP 200, `success` false and an `errorMessage`
that names the record: "This account does not exist.", "This book entry does not exist.",
"This fiscal period does not exist.", "This person does not exist.", and for an order "This
document does not exist.", each asked without `lang`, which the account's text follows (the
note above). A book entry's read after its order's delete answers the same.
`order/document/read.json` sends the text under `message`, without `data`, and
`order/bookentry/list.json`, which reads one order's book entries by the order's `id`,
answers an id no order has as the document's read does.

Probe: 2026-10-23, 2026-11-17 and 2026-12-04, `GET account/read.json?id=999999999`,
`GET journal/read.json?id=999999999`, `GET fiscalperiod/read.json?id=999999999`,
`GET order/bookentry/read.json`, `GET person/read.json?id=999999999`,
`GET order/read.json?id=999999999`, `GET order/document/read.json?id=999999999` and
`GET order/bookentry/list.json?id=999999999`; samples
`tests/fixtures/account_read/unknown_id.json`, `tests/fixtures/journal_read/unknown_id.json`,
`tests/fixtures/fiscalperiod_read/unknown_id.json`,
`tests/fixtures/order_bookentry_read/order_deleted.json`,
`tests/fixtures/person_read/unknown_id.json`, `tests/fixtures/order_read/unknown_id.json`,
`tests/fixtures/order_document_read/unknown_id.json` and
`tests/fixtures/order_bookentry_list/unknown_order.json`. The currency's, of
`GET currency/read.json?id=999999999` on 2026-10-23, kept no answer.

### An unknown id on a file operation is HTTP 404

`order/document/read.pdf` by `ids`, a report element's `download.pdf`, `download.xlsx`,
`download.csv` and `download.xml` by `elementId`, and a report collection's
`download.pdf`, `download.xlsx` and `download.csv` by `collectionId` answer an id no record
has with HTTP 404, `text/plain;charset=utf-8`, `CashCtrl - 404 Not Found`, where the
existing record's file is served. `_client.classify` raises `NotFoundError` there, the one
404 that is no unknown endpoint. `order/document/read.zip` does not: see the next note.

Probe: 2026-10-29, 2026-11-17 and 2026-11-21, `GET order/document/read.pdf`,
`GET report/element/download.pdf`, `GET report/element/download.xlsx`,
`GET report/collection/download.pdf` and `GET report/collection/download.xlsx`. The order
document's 404 was seen in the live run of 2026-10-29, beside the existing order's PDF in
the same run, and the element's PDF and the collection's Excel file in the live run of
2026-11-17; samples, recorded 2026-11-21 for an id no record has, `999999999`:
`tests/fixtures/order_document_read_pdf/unknown_id.json`,
`tests/fixtures/report_element_download_pdf/unknown_id.json`,
`tests/fixtures/report_element_download_xlsx/unknown_id.json`,
`tests/fixtures/report_collection_download_pdf/unknown_id.json` and
`tests/fixtures/report_collection_download_xlsx/unknown_id.json`. The CSV and XML files
were asked on 2026-12-04 for the same id, `GET report/element/download.csv`,
`GET report/element/download.xml` and `GET report/collection/download.csv`; samples,
recorded 2026-12-04: `tests/fixtures/report_element_download_csv/unknown_id.json`,
`tests/fixtures/report_element_download_xml/unknown_id.json` and
`tests/fixtures/report_collection_download_csv/unknown_id.json`.

### An unknown order's ZIP is a ZIP at HTTP 200

`order/document/read.zip` answers `ids` that name no order with HTTP 200 and
`application/zip;charset=UTF-8`, a file like the one an existing order's documents come
in, where `read.pdf` answers HTTP 404. No status tells the unknown id apart, so
`download_order_document` writes the ZIP to `dest` and raises no `NotFoundError` for it;
its entries were not read.

Probe: 2026-12-04, `GET order/document/read.zip?ids=999999999`, one request,
answered HTTP 200 with `application/zip;charset=UTF-8`, kept no answer: the recorder
writes no file.

### The VAT settlement's XML answered a server error

`report/element/download.xml` for the VAT settlement of 2025, element 37 of the demo
organisation's tree, fiscal period 2, answered HTTP 500 with a `text/html` error page,
`HTTP Status 500 – Internal Server Error`, where the documentation describes a validation
that refuses an XML file it cannot build. `download_report` raises the server error as
`UpstreamError` and writes no file; whether the synthetic books or upstream caused it was
not seen.

Probe: 2026-12-04, `GET report/element/download.xml?elementId=37&fiscalPeriod=2`, one
request; sample, recorded 2026-12-04:
`tests/fixtures/report_element_download_xml/vat_settlement_2025.json`.

## Writes

### A create answers its `insertId`

`journal/create.json`, `person/create.json` and `order/create.json` answer `success`,
`message` and `insertId`, the new record's id as a JSON integer; an update answers the
record's own id. `fiscalperiod/create.json` answers `success` and `message` alone, and
`order/update_status.json` and `order/payment/create.json` answer `"Status changed"` and
`"Payment order created"` without an `insertId`.

Probe: 2026-10-23, 2026-10-24, 2026-10-27 and 2026-10-28, `POST journal/create.json`,
`POST journal/update.json`,
`POST person/create.json`, `POST order/create.json`, `POST order/update.json`,
`POST order/update_status.json` and `POST order/payment/create.json`; samples `tests/fixtures/journal_create/ok.json`, `tests/fixtures/journal_update/ok.json`,
`tests/fixtures/person_create/ok.json`,
`tests/fixtures/order_create/ok.json`, `tests/fixtures/order_update/ok.json`,
`tests/fixtures/order_update_status/ok.json` and
`tests/fixtures/order_payment_create/cash_pdf.json`. The fiscal period's, of
`POST fiscalperiod/create.json` in the seed run of 2026-10-23, kept no answer.

### An amount with a tax code is gross

A journal entry's `amount` with a `taxId` is the gross amount, VAT included, and an
order's items' `unitPrice` was read as gross, `baseValue` `GROSS`, although the components
of the two tax codes the seed run used, `UN1` and `VN1`, read `calcType` `NET`: the balance of account 1100 after seeding was `0.00` at
2025-12-31 and `4850.00` at 2026-09-30, the gross reading of the seeded entries exactly.

Probe: 2026-10-23, `GET account/balance` for account 1100 after the seed run,
`GET tax/list.json` and `GET order/read.json`; samples `tests/fixtures/tax_list/default.json`,
the components of `UN1` and `VN1`, and `tests/fixtures/order_read/by_id.json`, every item
`GROSS` and `NET`. The balances, of `GET account/balance` on 2026-10-23, kept no answer.

### Writes are form-encoded UTF-8

A write sent `application/x-www-form-urlencoded; charset=UTF-8` is read as UTF-8: the
company `Muster Büro AG`, written by the seed run's 65 writes, came back byte for byte.

Probe: 2026-10-23, `POST person/create.json` and `GET person/read.json`; sample
`tests/fixtures/person_list/default.json`, which lists the company as written.

### A person's read returns what was stored

`person/read.json` returns every stored documented field under its own name and leaves
the empty ones out. An address's `titleId` sent with a create is stored and read back with
`titleName`, a key the addresses tables do not document; a contact's `purpose` sent is not
stored and reads `null`. The insurance numbers of a person who is no insurance do not come
back. A create with all five roles is refused: "Invalid role combination." and "At least
one insurance contract must be set."

Probe: 2026-10-24, `POST person/create.json`, `GET person/read.json` and
`POST person/delete.json`, four requests of the live verification that day, a refused
create among them, kept no answer. The read the update tests start from is
`tests/fixtures/person_read/for_update.json`, recorded 2026-10-24.

### Bank accounts and allocations come back with keys of their own

A bank account a create sent with `iban` and `type` is read back by `person/read.json` with
`id`, `personId`, `currencyId` (`null`), `type`, `iban`, `bic` and `notes` (`null`, not
sent) and `pos`, and the person with an `iban` of its own beside `bankAccounts`, a key
that no person table documents and that no read of a person without a bank account held.
An allocation sent with `share` and `toCostCenterId` is read back with `id`,
`toCostCenterId`, `share`, `dimension` (`1`), `pos`, `fullName` (the cost center's number and
name) and the record it belongs to: `fromJournalId` for an entry's, `fromJournalId` and
`fromJournalItemId` for a collective entry's line's, `fromOrderItemId` for an order item's.
A collective entry whose create sent the allocation with its line alone lists it under the
line and under the entry, one id at both places. An update that sends each list back under
the keys its table documents is answered `Person saved`, `Book entry saved` and
`Rechnung saved`; the live tests of the same day read the bank account, its IBAN as created,
and the entry's and the order item's allocation back after their updates. Whether an entry's
`allocations` sent beside its lines' adds an allocation of the whole entry was not read back:
the recorded update of the collective entry sent both, as the update tasks do.

Probe: 2026-12-04, `POST person/create.json`, `GET person/read.json`,
`POST person/update.json`, `POST journal/create.json`, `GET journal/read.json`,
`POST journal/update.json`, `POST order/create.json`, `GET order/read.json`,
`POST order/update.json` and their deletes; samples
`tests/fixtures/person_read/bank_account.json`, `tests/fixtures/journal_read/allocations.json`,
`tests/fixtures/journal_read/line_allocations.json`,
`tests/fixtures/order_read/item_allocations.json`,
`tests/fixtures/person_update/bank_account.json`,
`tests/fixtures/journal_update/line_allocations.json` and
`tests/fixtures/order_update/item_allocations.json`. The read-backs of the live tests of
2026-12-04, `GET person/read.json`, `GET journal/read.json` and `GET order/read.json`, kept
no answer.

### An update stores an order's items anew

`order/update.json` stores the items it is sent anew: each comes back with a new id.

Probe: 2026-10-27, `GET order/read.json` before and after `POST order/update.json`; samples
`tests/fixtures/order_read/for_update.json`, item 26, and
`tests/fixtures/order_read/after_update.json`, item 27.

### An order that books creates journal entries of its own

A purchase order in a status that books creates a journal entry of `type` `ORDER` with its
`orderId`; the list and the read of such an entry send `attachmentCount` `null`. The sales
invoices seeded in Draft book nothing.

Probe: 2026-10-26, `GET journal/list.json?onlyPurchase=true` and
`GET journal/read.json?id=50`; samples `tests/fixtures/journal_list/order_booked.json` and
`tests/fixtures/journal_read/order_booked.json`.

### Deleting an order deletes its book entries

`order/delete.json` deletes the order's book entries with it, those booked by hand
included, and the journal entries its items booked.

Probe: 2026-11-17, `POST order/delete.json` and `GET order/bookentry/read.json` for the
entry booked to the deleted order; sample
`tests/fixtures/order_bookentry_read/order_deleted.json`.

### A payment by pain.001 needs bank details, a cash payment none

`order/payment/create.json` with `type` `PAIN` refuses a date in the past and an order whose
sender or recipient holds no bank account or whose sender has no BIC; `CASH_PDF` for the
same order and the same past date is created. The order with a payment is deleted like any
other, "1 document deleted". After the order's delete,
`order/payment/download` answers HTTP 400 with `text/plain`: no file for the payment of a
deleted order.

Probe: 2026-10-28 UTC, 2026-10-29 CET, `POST order/payment/create.json` for the marked order
26 and `POST order/delete.json`; samples `tests/fixtures/order_payment_create/pain.json` and
`tests/fixtures/order_payment_create/cash_pdf.json`, and `tests/fixtures/order_delete/ok.json`,
an order's delete of 2026-10-27 with the same answer. The download after the delete, of
`GET order/payment/download` in the live run of 2026-10-29, kept no answer.

## A new organisation

### What a new organisation holds

A new organisation holds the fiscal period it was created with, CHF and the currencies EUR
and USD with CashCtrl's automatic rates (`createdBy` `SYSTEM`), two insurance persons
`SYSTEM` created, and the accounts 6950, 6960 and 6961; `location/list.json` lists no
location until one is created in the app, whatever the setup wizard asked. After
`fiscalperiod/create.json` with `type` `EARLIEST` created 2025, the API user's current
period was 2025, the period the run created.

Probe: 2026-10-23, `GET currency/list.json`, `GET person/list.json` and
`GET fiscalperiod/list.json` after the seed run; samples
`tests/fixtures/currency_list/default.json`, `tests/fixtures/person_list/default.json`,
`total` 12, and `tests/fixtures/fiscalperiod_list/default.json`, 2025 current. The empty
`GET location/list.json` and the three accounts of `GET account/list.json`, seen while the
organisation was set up in October 2026, before the seed run of 2026-10-23, kept no answer;
the one location created then is `tests/fixtures/location_list/default.json`, recorded
2026-10-27.

## Files

### The person file's default columns are ten labels

Without `columns`, `person/list.csv` writes upstream's own default columns: ten, named
by their labels and not by field names, separated by semicolons,
`No.;Name;E-Mail Work;Phone Work;Address;Zip;Location;Country;Attachments;Notes`, under
`text/csv;charset=UTF-8`. None of them is `ssn` or an `iban`. The demo organisation's
labels came in English; their language was not varied, and no `lang` was sent.

Probe: 2026-11-24, `GET person/list.csv?limit=1` with no `columns`, the one request
under the demo organisation's key, of which the header row alone was read, kept no
answer: a file is not recorded, and the one person the file held was not read.

### A list file holds more records than `limit`

`journal/list.xlsx` held the twelve entries of 2025 with `limit` 2 sent, as
`journal/list.csv` held them with `limit` 5; `person/list.xlsx` and `person/list.vcf` held
twelve persons with `limit` 2, and `order/list.csv` and `order/list.xlsx` six orders of
2026 with `limit` 2. The documentation gives `limit` as the records a file holds; the files
held more. The PDFs' rows were not counted. Whether a file without `limit` stops at 100,
the documented default, was not seen, since no list of the demo organisation that takes
`limit` holds 100 records; `account/list.csv` and `account/list.xlsx`, whose list takes no
`limit`, held 139 accounts.

Probe: 2026-12-04, `GET journal/list.xlsx`, `GET person/list.xlsx`, `GET person/list.vcf`,
`GET order/list.csv` and `GET order/list.xlsx` with `limit=2`, `GET journal/list.csv` with
`limit=5`, and `GET account/list.csv` and `GET account/list.xlsx`, in the live run that
day, kept no answer: a file is not recorded, and its rows were counted, never read.

### A list file's labels follow `lang`

`journal/list.csv` wrote its header in English with `lang` `en`,
`Date;Description;Business partner;Reference / Receipt;Debit;Credit;Tax code;Currency;Amount;Attachments;Notes`,
and in German with `de`,
`Datum;Beschreibung;Geschäftspartner;Referenz / Beleg;Soll;Haben;Steuercode;Währung;Betrag;Anhänge;Notizen`,
the twelve entries of 2025 in each.

Probe: 2026-12-04, `GET journal/list.csv?lang=en` and `GET journal/list.csv?lang=de`,
each with `fiscalPeriodId` and `limit=5`, in the live run that day, kept no answer: the
header row alone was read.

### The media types of the CSV, vCard and ZIP files

A list file came as `text/csv`, as the spreadsheet media type or as `application/pdf`, a
report element's CSV as `text/csv`, a report collection's CSV as `application/zip`, a ZIP
archive, and an order's documents with `format` `zip` as `application/zip`, one file in it
for one order. The persons' vCards came as `text/vcard;charset=UTF-8`, named `People` and
the day's date, `.vcf`. The live run kept each media type without its parameters, so their
charset was not seen but the vCards'.

Probe: 2026-12-04, `GET report/element/download.csv`, `GET report/collection/download.csv`,
`GET order/document/read.zip`, `GET journal/list.xlsx`, `GET person/list.xlsx`,
`GET order/list.csv` and `GET account/list.csv`, in the live run that day, and
`GET person/list.vcf?query=vcardprobe` beside it, kept no answer: a file is not recorded.

### A person's vCard carries the IBAN, not the AHV number

`person/create.json` took a marked employee holding an example AHV number of the published
form as `ssn` and the example IBAN for Switzerland that SWIFT's IBAN Registry publishes in
one bank account, and `person/read.json` answered both as given. `person/list.vcf` with
`query` the person's last name held one card, with the properties `N`, `FN`, `VERSION`,
`PRODID`, `X-CASHCTRL-NR`, `X-CASHCTRL-ROLES` and `X-CASHCTRL-IBAN`: the IBAN once, under
`X-CASHCTRL-IBAN`, and the AHV number nowhere in the file. The person was deleted in the
same run.

Probe: 2026-12-04, `POST person/create.json`, `GET person/read.json`,
`GET person/list.vcf?query=vcardprobe` and `POST person/delete.json`, one request each,
kept no answer: the card was counted, never kept.

### A report file's type and name

A report element's PDF comes as `application/pdf;charset=UTF-8` named after the report and
its period (`Balance 2025.pdf`), its Excel file as the spreadsheet media type with
`charset=UTF-8` (`Balance 2025.xlsx`), for a fiscal period and for two dates alike;
collection 1 came as `Annual report 2025.pdf` and `.xlsx`.

Probe: 2026-11-17, `GET report/element/download.pdf`, `GET report/element/download.xlsx`,
`GET report/collection/download.pdf` and `GET report/collection/download.xlsx` for the
balance sheet and collection 1 of 2025, in the live run that day, kept no answer: a file is
not recorded.

### The annual report is the system collection's PDF

`report/collection/download_annualreport.pdf` answers the PDF of the one collection the
report tree marks `isSystem`, `Jahresbericht`, the same file as that collection's
`download.pdf` but for its creation time and document id. Without `fiscalPeriodId`, and for
an id no fiscal period has, it answers the API user's current period's report.

Probe: 2026-11-17, `GET report/collection/download_annualreport.pdf` beside
`GET report/collection/download.pdf?collectionId=1`, in the live run that day, kept no
answer: a file is not recorded.
