- `update_person` sends a person's stored bank accounts back, and `update_journal_entry` and
  `update_order` the stored allocations of an entry, of a collective entry's lines and of an
  order's items, where each update refused the record before. Each item goes back under the
  keys its table documents, a collective entry's allocations with their lines and under the
  entry as well, and one the table cannot send as stored is still refused, as attachments
  are. The reads type these lists as recorded, and `get_person`, `get_journal_entry` and
  `get_order` return their items with snake_case keys, where they returned them as upstream
  sent them, while `PersonDetail` carries the `iban` of each bank account and the one that a
  person's read sends beside them, both of which `get_person` leaves out.
  (https://github.com/xippios/sdk-cashctrl/issues/77)
