- `get_report_data`, `download_report` and `download_report_collection` refuse `start_date`
  or `end_date` given alone with `InvalidRequestError` before anything is sent, where
  upstream answered one date alone for that one day. The same date twice asks for one day.
  (https://github.com/xippios/sdk-cashctrl/issues/149)
