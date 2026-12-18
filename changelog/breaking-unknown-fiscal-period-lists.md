- `list_accounts`, `list_orders`, `list_order_categories`, `list_cost_centers`,
  `download_journal_entries`, `download_accounts` and `download_orders` raise
  `InvalidRequestError` for a `fiscal_period_id` that `list_fiscal_periods` lacks, where they
  sent it unchecked and upstream answered it for the current period. Given a period, each
  reads the fiscal periods first, one request more.
  (https://github.com/xippios/sdk-cashctrl/issues/185)
