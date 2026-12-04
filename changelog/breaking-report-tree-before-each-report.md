- `get_report_data` reads the report tree before each report, one request more per call, so
  a report retyped to a payroll or people type since an earlier call is refused, where the
  tree kept from that call let it through. Each such refusal says that the report tree was
  read, and `get_report_tree` keeps no types for a later report.
  (https://github.com/xippios/sdk-cashctrl/issues/83)
