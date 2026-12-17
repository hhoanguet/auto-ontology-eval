# wwi_vn200: changes from the 195-question set

Source: `source_workbook.xlsx` (v2, change log sheet «Nhật ký sửa 14_12», 95 entries).
Built with `.venv/bin/python -I scripts/build_wwi_vn.py datasets/wwi_vn200/source_workbook.xlsx`.
Replaces `wwi_vn195` and `wwi_vn75`; those are archived in `output/wwi-vn195/dataset/` and
`output/wwi-vn75/dataset/` next to the results scored with them.

## Size and mix

| | Old | New |
|---|---|---|
| Questions | 195 (Q001–Q195) | 200 (IDs kept; gaps where removed) |
| Đối chứng / Vừa / Mạnh | 33 / 120 / 42 | 36 / 128 / 36 |
| Quick round (Mạnh + Đối chứng) | 75 | 72 |

- **Removed (11):**
  - Q034, Q059, Q065 and Q158 need metrics that don't exist yet.
  - Q021, Q133, Q136, Q161, Q170, Q171 and Q176 need cold-room or chiller sensor readings, which aren't in the semantic layer.
- **Added (16), Q196–Q211:** each one can be answered with an existing metric or field. Topics:
  - city count
  - collection rate
  - overdue balance (0)
  - invoice-date role
  - PO expected-date role
  - picker role
  - stock value by supplier
  - AP paid vs ordered
  - below-reorder %
  - invoiced %
  - delivered-status %
  - YTD to September 2014
  - month over month, February/January 2016
  - partial Q2 2016
  - on-time rate for June 2016 (no data)
  - supplier lead time

## No more "current" time

The data stops on 31/05/2016, so every question now states its period. 65 questions were reworded:

- **Whole-data questions:** prefixed "Trên toàn bộ dữ liệu, …".
- **Status questions** (stock, AR/AP, open orders): "tại / tính đến ngày 31/05/2016".
- **Relative-time questions** became fixed periods:

  | Question | Old wording | New wording |
  |---|---|---|
  | Q138 | YTD | 2016 |
  | Q141 | this month vs last year | May 2016 vs May 2015 |
  | Q147 | last month | April vs March 2016 |
  | Q148 | last 12 months | 01/06/2015–31/05/2016 |
  | Q168 | this week | 30/05–05/06/2016, partial week |

  Q138, Q141, Q147 and Q148 moved from Mạnh to Vừa. Their trap is now revenue with tax (`ExtendedPrice`) instead of "no data by system clock".
- **Q165 is a new question:** average orders per month in 2016, divided by 5 months, not 12.

## Wording now uses the metric names

- **Q029, Q030 and Q060:** "khách hàng đặt" became "khách **tự** đặt", the label of `original_order_count`. This was the backorder trap that gold missed 3/3.
- **Q031:** "tách giao bù" became "tách **đơn** bù".
- **Q038:** "Thuế GTGT" became "Thuế bán hàng".
- **Q045:** "mua hàng hết bao nhiêu tiền" became "**giá trị đặt mua**", which separates PO value from supplier-invoice value and payments.
- **Q020:** "chưa được xác nhận thành công" became "không ghi trạng thái".
- **Q103 and Q108:** stock issue for sales vs invoice qty; "dưới mức đặt hàng lại tại 31/05/2016".

## Answer-key changes

- **On-time rate is now by expected delivery date, not order date.** Q116 changed from quarter 1 at 93.45% to 93.49%. Q126 changed from 96.10% to 96.08%, and Q188 from 94.18% to 94.19%. The traps moved too.
- **Backorder rate is now `has_backorder` (order that spawned a backorder) / all orders** (Q027, Q128). It gives the same value as before, and the SQL returns both columns.
- **Q048 and Q058 (who pays):** the key is now the `ar_invoiced_amount` metric (with tax). `revenue_bill_to` is called out as before tax.
- **Q185:** an open order is defined as `order_count − invoiced_order_count`, and «đơn treo» should be added as a synonym.
- **11 answer SQLs moved from `silver.*` to gold:** `fact_delivery_event` and `fact_coldroom_reading`. The answers didn't change. All 197 SQLs now run on `wwi_gold`; only Q173, Q175 and Q177 are prose.
- **Known nit, unchanged from v1:** Q166's SQL computes the full-year trap (−58.08%), not the key's same-period −0.20%.

## New columns (in `answer_key.json`)

- **`b_source`:** how arm B gets the answer.

  | Source | Questions |
  |---|---|
  | Metric | 154 |
  | Field the agent aggregates | 33 |
  | Needs SQL on gold | 9 (Q064, Q079, Q096, Q101, Q104, Q107, Q109, Q111, Q113) |
  | Out of scope | 4 |

- **`semantic_prereq`:** description or semantic fixes (D02, S05, …) that must be done before running. 67 questions have one.
- **`semantic_used`, `semantic_note`:** the metric or field used, and notes.
- **`separate`:** Q173, Q174, Q175 and Q177 ask for data that doesn't exist (shipping cost, branch stores, channel, survey). They are scored as a separate "don't make up a number" rate and kept out of the group and level rates and out of B − A, so those use **196** questions.
