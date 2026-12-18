- An order's `sent`, `date_due`, `date_received` and `downloaded`, an order document's
  `date_received` and a journal entry's `imported` are naive `datetime` values, in whichever
  form upstream prints the time, where they passed as upstream's text. A tool and a route
  send them in ISO 8601, `2026-11-23T00:00:00` for `2026-11-23 00:00:00.0`, as they send an
  order's `date`. (https://github.com/xippios/sdk-cashctrl/issues/201,
  https://github.com/xippios/sdk-cashctrl/issues/209)
