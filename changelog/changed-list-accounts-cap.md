- `cashctrl_list_accounts` returns up to 400 accounts or 384 KB, a chart of 300 accounts
  whole, where the default cap of 200 rows or 64 KB cut it at 60 to 70. A larger chart is
  cut with a note that names the list's filters. (sdk-core ADR-0038,
  https://github.com/xippios/sdk-cashctrl/issues/202)
