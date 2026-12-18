- `list_accounts`, `list_orders`, `list_order_categories`, `list_cost_centers`,
  `download_journal_entries`, `download_accounts` and `download_orders` raise
  `InvalidRequestError` for a `fiscal_period_id` that `list_fiscal_periods` lacks, where they
  sent it unchecked. Upstream answers such an id on the four lists without an error, as for
  the current period, `list_orders` with no order, as that period holds none; the three
  files, whose own answer to one no probe showed, take the check as their lists do. Given a
  period, each reads the fiscal periods first, one request more.
  (https://github.com/xippios/sdk-cashctrl/issues/185)
