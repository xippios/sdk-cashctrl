- `download_annual_report` refuses a `fiscal_period_id` that `list_fiscal_periods` lacks
  with `InvalidRequestError` and writes nothing, where upstream wrote the current period's
  report under HTTP 200. The id is looked up after the report tree, one request more, three
  in all. (https://github.com/xippios/sdk-cashctrl/issues/82)
