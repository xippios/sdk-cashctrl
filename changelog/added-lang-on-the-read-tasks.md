- Every read task that sends a request takes `lang`, one of `de`, `fr`, `it` and `en`, as the
  write tasks do, and so does its MCP tool and its HTTP route. It is sent with the task's own
  request and recorded in `meta.request`, and another value is refused before anything is
  sent. With `de` CashCtrl refuses an unknown account in German and writes the balance sheet's
  texts and column titles in German, and no other read is known to change.
  (https://github.com/xippios/sdk-cashctrl/issues/188)
