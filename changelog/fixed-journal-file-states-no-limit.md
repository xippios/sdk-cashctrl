- `download_journal_entries` no longer says that its file holds at most `limit` entries,
  since upstream's CSV file held every entry of 2025 with `limit` 5 sent. `limit` is still
  sent as given. (https://github.com/xippios/sdk-cashctrl/issues/183)
