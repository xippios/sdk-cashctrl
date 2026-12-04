- `get_person`, `get_journal_entry` and `get_order` return a person's bank accounts and the
  allocations of an entry, of its lines and of an order's items with snake_case keys, where
  they returned them as upstream sent them, under its camelCase keys. The reads type these
  lists as recorded, and `PersonDetail` carries the `iban` of each bank account and the one
  that a person's read sends beside them, both of which `get_person` leaves out.
  (https://github.com/xippios/sdk-cashctrl/issues/77)
