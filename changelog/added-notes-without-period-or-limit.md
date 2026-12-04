- A task that takes `fiscal_period_id` and is called without it says so in `meta.notes`,
  since upstream then answers for the API user's current fiscal period, which
  `meta.request` does not show. A list file called without `limit` says that upstream
  exported at most 100 records. Neither note costs a request.
  (https://github.com/xippios/sdk-cashctrl/issues/76,
  https://github.com/xippios/sdk-cashctrl/issues/82)
