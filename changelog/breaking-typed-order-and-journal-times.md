- An order's `sent`, `date_due`, `date_received` and `downloaded`, an order document's
  `date_received` and a journal entry's `imported` are read as naive `datetime` values,
  where they passed as upstream's text, and a tool and a route send each in ISO 8601,
  `2026-11-23T00:00:00` for `2026-11-23 00:00:00.0`, as they send an order's `date`. In
  each of these but `date_due`, whose form a recording shows, a number, a text of one and
  any other value that does not read as a time stay as upstream sent them, in Python, from
  a tool and from a route alike.
  (https://github.com/xippios/sdk-cashctrl/issues/201,
  https://github.com/xippios/sdk-cashctrl/issues/209,
  https://github.com/xippios/sdk-cashctrl/issues/214)
