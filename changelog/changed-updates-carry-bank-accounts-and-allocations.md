- `update_person` sends a person's stored bank accounts back, and `update_journal_entry` and
  `update_order` the stored allocations of an entry, of a collective entry's lines and of an
  order's items, where each update refused the record before. Each item goes back under the
  keys its table documents, a collective entry's allocations with their lines alone, and one
  the table cannot send as stored is still refused, as attachments are. The reads type these
  lists as recorded: `get_person` returns each bank account with snake_case keys and without
  its `iban`, and `get_journal_entry` and `get_order` each allocation with snake_case keys,
  where all three returned the items as upstream sent them.
  (https://github.com/xippios/sdk-cashctrl/issues/77)
