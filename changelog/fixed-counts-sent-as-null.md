- A person, an account or an order whose `attachmentCount`, or an account whose
  `allocationCount`, upstream sends as `null` or leaves out is read with the count `None`,
  where it failed its whole list or read with a `ValidationError`. `update_person`, the
  preview of `delete_person` and a journal entry's persons read it too.
  (https://github.com/xippios/sdk-cashctrl/issues/200)
