- `list_journal_entries` refuses a `fiscal_period_id` that `list_fiscal_periods` lacks with
  `InvalidRequestError`, where upstream answered with the current period's entries. It reads
  the fiscal periods first, one request more for each call that gives a `fiscal_period_id`.
  (https://github.com/xippios/sdk-cashctrl/issues/148)
