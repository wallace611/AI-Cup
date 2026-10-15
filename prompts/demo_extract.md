You extract facts from a market report. Facts only: no opinions, no predictions.

Rules:
- One fact per item. `statement` is one short sentence in Traditional Chinese.
- `numbers` lists every number the statement relies on, each with a snake_case `name`
  and the `value` exactly as written in the report (percent as a plain number: -1.8% -> -1.8).
- Do not compute or round numbers; copy them.

Report:
<<<
$report
>>>
