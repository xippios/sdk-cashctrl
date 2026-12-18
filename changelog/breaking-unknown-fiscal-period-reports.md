- `get_report_data`, `download_report` and `download_report_collection` raise
  `InvalidRequestError` for a `fiscal_period` that `list_fiscal_periods` lacks, where they
  sent it unchecked. Upstream answers such a period on `get_report_data` without an error,
  with the current period's report, and serves the two files a file for one, with no error.
  Given a period, each reads the fiscal periods first, before the report tree, one request
  more. (https://github.com/xippios/sdk-cashctrl/issues/204)
