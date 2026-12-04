- The list tools say that a filter's `field`, `sort` and a list file's `columns` name fields
  of the list's own `list.json` as upstream spells them, and that upstream ignores a name it
  does not know. `list_orders` and `list_journal_entries` say what an id no record has
  answers in their id filters: no record, the current period for `fiscal_period_id`, and a
  refusal for the journal's `account_id`.
  (https://github.com/xippios/sdk-cashctrl/issues/80,
  https://github.com/xippios/sdk-cashctrl/issues/148)
