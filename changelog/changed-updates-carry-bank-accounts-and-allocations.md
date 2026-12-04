- `update_person` sends a person's stored bank accounts back, and `update_journal_entry` and
  `update_order` the stored allocations of an entry, of a collective entry's lines and of an
  order's items, where each update refused the record before. Each item goes back under the
  keys its table documents, and one outside them is still refused, as attachments are.
  (https://github.com/xippios/sdk-cashctrl/issues/77)
