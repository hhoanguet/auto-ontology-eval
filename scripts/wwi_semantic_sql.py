"""Postgres translations of the WWI semantic layer's metrics and calculated fields.

The layer (7 OSSIE models, datasets/wwi_vn200/semantic/source) writes every
metric and calculated field in dmp-expr/1, a DAX-like language. These are the
same definitions as SQL over the gold schema, so an agent that writes SQL can
follow them without translating DAX per question.

Conventions:
- ``base`` is the gold table the metric aggregates; it is aliased ``f``.
- ``sql`` is an aggregate expression over ``f`` (and ``join`` aliases).
- ``date`` is the column a period filter applies to. The layer does not mark
  a default date per table; these follow the field descriptions and the
  metrics that name their date (on_time_rate: expected delivery date;
  revenue_by_order_date: order date). DATE_DEFAULTS lists the inferred ones.
- ``query`` replaces the single-aggregate form for metrics that compare
  periods or two facts; :start, :end and :as_of are the parameters.
- The DAX wrapper KEEPFILTERS(dim_stock_item IN VALUES(bridge_stock_item_stock_group))
  only restricts items to those in some stock group. All 227 items are, so
  totals are unaffected; to filter by stock group, restrict f.stock_item_id
  through gold.bridge_stock_item_stock_group (STOCK_GROUP_NOTE).
"""

STOCK_GROUP_NOTE = (
    "Lọc theo nhóm hàng: f.stock_item_id IN (SELECT b.stock_item_id FROM gold.bridge_stock_item_stock_group b "
    "JOIN gold.dim_stock_group g ON g.stock_group_id = b.stock_group_id WHERE g.stock_group_name = '...'); "
    "một mặt hàng có thể thuộc nhiều nhóm."
)

# Date a period filter applies to, per base table, when the metric names none.
DATE_DEFAULTS = {
    "fact_invoice_line": "invoice_date",
    "fact_promoted_sale": "invoice_date",
    "fact_order": "order_date",
    "fact_order_line": "order_date",
    "fact_customer_txn": "transaction_date",
    "fact_supplier_txn": "transaction_date",
    "fact_delivery": "invoice_date",
    "fact_delivery_event": "event_at::date",
    "fact_stock_movement": "movement_date",
    "fact_purchase_order_line": "order_date",
    "snap_stock_holding": "snapshot_date",
}

CUSTOMER_JOIN = "JOIN gold.dim_customer c ON c.customer_id = f.customer_id"
ITEM_JOIN = "JOIN gold.dim_stock_item s ON s.stock_item_id = f.stock_item_id"


def m(base, sql, date=None, join="", note="", query=None):
    return {"base": base, "sql": sql, "date": date or DATE_DEFAULTS[base], "join": join, "note": note, "query": query}


THIS_RANGE = "invoice_date BETWEEN :start AND :end"
LAST_YEAR_RANGE = "invoice_date BETWEEN (:start::date - interval '1 year')::date AND (:end::date - interval '1 year')::date"
THIS_MONTH = ":month_start::date <= invoice_date AND invoice_date < (:month_start::date + interval '1 month')::date"
PREV_MONTH = "(:month_start::date - interval '1 month')::date <= invoice_date AND invoice_date < :month_start::date"


def rev_period(where):
    return f"(SELECT SUM(revenue_ex_tax) FROM gold.fact_invoice_line WHERE {where})"


METRICS = {
    # star_congno: receivables and payables
    "ap_invoiced_amount_inc_tax": m("fact_supplier_txn", "SUM(f.transaction_amount) FILTER (WHERE f.transaction_type_id = 5)"),
    "ap_open_balance": m("fact_supplier_txn", "SUM(f.outstanding_balance) FILTER (WHERE NOT f.is_finalized)"),
    "ap_payment_issued": m("fact_supplier_txn", "SUM(f.payment_issued_amount)"),
    "ap_purchase_amount_ex_tax": m("fact_supplier_txn", "SUM(f.purchase_amount_ex_tax)"),
    "ar_invoiced_amount": m("fact_customer_txn", "SUM(f.invoiced_amount)",
                            note="Gắn với khách nhận hóa đơn: fact_customer_txn.customer_id là khách nhận hóa đơn (bill-to)."),
    "ar_net_movement": m("fact_customer_txn", "SUM(f.transaction_amount)"),
    "ar_open_balance": m("fact_customer_txn", "SUM(f.outstanding_balance) FILTER (WHERE NOT f.is_finalized)"),
    "ar_payment_received": m("fact_customer_txn", "SUM(f.payment_received_amount)"),
    "collection_rate": m("fact_customer_txn", "100.0 * SUM(f.payment_received_amount) / NULLIF(SUM(f.invoiced_amount), 0)"),
    "overdue_balance": m("fact_customer_txn",
                         "COALESCE(SUM(f.outstanding_balance) FILTER (WHERE NOT f.is_finalized AND DATE '2016-05-31' > f.transaction_date + c.payment_days), 0)",
                         join=CUSTOMER_JOIN, note="Tính tại 31/05/2016: chưa tất toán và đã qua hạn (ngày bút toán + số ngày được nợ)."),
    # star_doanhthu: revenue and profit (invoiced, by invoice date)
    "active_customer_count": m("fact_invoice_line", "COUNT(DISTINCT f.customer_id)"),
    "avg_promo_discount_rate": m("fact_promoted_sale", "100.0 * SUM(f.nominal_discount) / NULLIF(SUM(f.revenue_ex_tax), 0)"),
    "avg_selling_price": m("fact_invoice_line", "SUM(f.revenue_ex_tax) / NULLIF(SUM(f.quantity), 0)"),
    "cost_of_sales": m("fact_invoice_line", "SUM(f.cost_of_sales)"),
    "gross_margin": m("fact_invoice_line", "100.0 * SUM(f.gross_profit) / NULLIF(SUM(f.revenue_ex_tax), 0)"),
    "gross_profit": m("fact_invoice_line", "SUM(f.gross_profit)"),
    "invoice_count": m("fact_invoice_line", "COUNT(DISTINCT f.invoice_id)"),
    "item_sold_count": m("fact_invoice_line", "COUNT(DISTINCT f.stock_item_id)"),
    "nominal_discount": m("fact_promoted_sale", "SUM(f.nominal_discount)"),
    "promoted_revenue": m("fact_promoted_sale", "SUM(f.revenue_ex_tax)"),
    "promoted_revenue_share": m(
        "fact_promoted_sale", "", query=(
            "SELECT 100.0 * (SELECT SUM(revenue_ex_tax) FROM gold.fact_promoted_sale WHERE invoice_date BETWEEN :start AND :end)"
            " / NULLIF((SELECT SUM(revenue_ex_tax) FROM gold.fact_invoice_line WHERE invoice_date BETWEEN :start AND :end), 0)"),
        note="Hai fact: tổng từng bảng riêng rồi chia, không join."),
    "quantity_sold": m("fact_invoice_line", "SUM(f.quantity)"),
    "revenue": m("fact_invoice_line", "SUM(f.revenue_ex_tax)",
                 note="Measure mặc định khi hỏi doanh thu: trước thuế, theo ngày hóa đơn. Không dùng giá trị đơn đặt (fact_order)."),
    "revenue_bill_to": m("fact_invoice_line", "SUM(f.revenue_ex_tax)",
                         note="Theo khách nhận hóa đơn: nhóm hoặc lọc theo f.bill_to_customer_id thay vì f.customer_id. Trước thuế."),
    "revenue_by_order_date": m("fact_invoice_line", "SUM(f.revenue_ex_tax)", date="order_date",
                               note="Doanh thu (đã xuất hóa đơn, trước thuế) của các đơn đặt trong kỳ: lọc theo f.order_date."),
    "revenue_inc_tax": m("fact_invoice_line", "SUM(f.revenue_inc_tax)"),
    "revenue_mom": m("fact_invoice_line", "", query=(
        f"SELECT 100.0 * ({rev_period(THIS_MONTH)} - {rev_period(PREV_MONTH)}) / NULLIF({rev_period(PREV_MONTH)}, 0)"),
        note="So với tháng liền trước; :month_start là ngày đầu tháng đang xem."),
    "revenue_per_customer": m("fact_invoice_line", "SUM(f.revenue_ex_tax) / NULLIF(COUNT(DISTINCT f.customer_id), 0)"),
    "revenue_per_invoice": m("fact_invoice_line", "SUM(f.revenue_ex_tax) / NULLIF(COUNT(DISTINCT f.invoice_id), 0)"),
    "revenue_pm": m("fact_invoice_line", "", query=(
        "SELECT SUM(revenue_ex_tax) FROM gold.fact_invoice_line"
        " WHERE invoice_date BETWEEN (:start::date - interval '1 month')::date AND (:end::date - interval '1 month')::date"),
        note="Doanh thu cùng khoảng ngày lùi một tháng."),
    "revenue_py": m("fact_invoice_line", "", query=(
        "SELECT SUM(revenue_ex_tax) FROM gold.fact_invoice_line"
        " WHERE invoice_date BETWEEN (:start::date - interval '1 year')::date AND (:end::date - interval '1 year')::date"),
        note="Cùng kỳ năm trước."),
    "revenue_share": m("fact_invoice_line", "100.0 * SUM(f.revenue_ex_tax) FILTER (WHERE <điều kiện mặt hàng>) / NULLIF(SUM(f.revenue_ex_tax), 0)",
                       note="Tỷ trọng của các mặt hàng đang xét trên doanh thu mọi mặt hàng cùng kỳ, cùng các bộ lọc khác."),
    "revenue_yoy": m("fact_invoice_line", "", query=(
        f"SELECT 100.0 * ({rev_period(THIS_RANGE)} - {rev_period(LAST_YEAR_RANGE)}) / NULLIF({rev_period(LAST_YEAR_RANGE)}, 0)"),
        note="So cùng kỳ năm trước, cùng số ngày; năm 2016 chỉ có dữ liệu đến 31/05/2016."),
    "revenue_ytd": m("fact_invoice_line", "", query=(
        "SELECT SUM(revenue_ex_tax) FROM gold.fact_invoice_line"
        " WHERE invoice_date BETWEEN date_trunc('year', :as_of::date)::date AND :as_of"),
        note="Lũy kế từ đầu năm đến :as_of."),
    "tax_amount": m("fact_invoice_line", "SUM(f.tax_amount)"),
    # star_giaohang: deliveries (one row per invoice in fact_delivery)
    "attempt_count": m("fact_delivery", "SUM(f.attempt_count)"),
    "attempts_per_shipment": m("fact_delivery", "SUM(f.attempt_count)::numeric / NULLIF(COUNT(DISTINCT f.invoice_id), 0)"),
    "avg_ready_to_delivered_hours": m("fact_delivery", "AVG(EXTRACT(EPOCH FROM (f.delivered_at - f.ready_at)) / 3600)"),
    "delivered_count": m("fact_delivery", "COUNT(*) FILTER (WHERE f.is_delivered)"),
    "delivered_with_status_count": m("fact_delivery", "COUNT(*) FILTER (WHERE f.has_delivered_status)"),
    "delivered_within_1day_rate": m(
        "fact_delivery",
        "100.0 * COUNT(*) FILTER (WHERE f.delivered_at::date - f.invoice_date <= 1) / NULLIF(COUNT(*) FILTER (WHERE f.is_delivered), 0)",
        note="Chỉ tính hóa đơn đã giao (DAX coi ô trống <= 1 là đúng; ở đây bỏ hóa đơn chưa giao khỏi tử số)."),
    "delivery_success_rate": m("fact_delivery", "100.0 * COUNT(*) FILTER (WHERE f.is_delivered) / NULLIF(COUNT(DISTINCT f.invoice_id), 0)"),
    "driver_attempt_count": m("fact_delivery_event", "COUNT(*) FILTER (WHERE f.event_name = 'DeliveryAttempt')",
                              note="Lần giao hàng của tài xế (f.driver_person_id); «chuyến giao» là lần giao này."),
    "shipment_count": m("fact_delivery", "COUNT(DISTINCT f.invoice_id)"),
    "status_recorded_rate": m("fact_delivery", "100.0 * COUNT(*) FILTER (WHERE f.has_delivered_status) / NULLIF(COUNT(DISTINCT f.invoice_id), 0)"),
    # star_kho: stock (snap_stock_holding is one snapshot, 2016-05-31; do not add across time)
    "avg_daily_out": m("fact_stock_movement", "SUM(f.quantity_out)::numeric / NULLIF(MAX(f.movement_date) - MIN(f.movement_date) + 1, 0)"),
    "below_reorder_rate": m("snap_stock_holding", "100.0 * COUNT(*) FILTER (WHERE f.is_below_reorder_level) / NULLIF(COUNT(*), 0)"),
    "items_below_reorder": m("snap_stock_holding", "COUNT(*) FILTER (WHERE f.is_below_reorder_level)"),
    "movement_count": m("fact_stock_movement", "COUNT(*)"),
    "net_movement": m("fact_stock_movement", "SUM(f.quantity)"),
    "quantity_in": m("fact_stock_movement", "SUM(f.quantity_in)"),
    "quantity_on_hand": m("snap_stock_holding", "SUM(f.quantity_on_hand)", note="Chỉ có ảnh chụp ngày 31/05/2016."),
    "quantity_out": m("fact_stock_movement", "SUM(f.quantity_out)", note="Gồm mọi loại xuất, kể cả điều chỉnh giảm; xuất để bán là transaction_type_name = 'Stock Issue'."),
    "quantity_to_target": m("snap_stock_holding", "SUM(f.quantity_to_target)"),
    "stock_value_at_cost": m("snap_stock_holding", "SUM(f.stock_value_at_cost)", note="Theo giá vốn; chỉ có ảnh chụp ngày 31/05/2016."),
    # star_muahang: purchase orders (by order date)
    "avg_po_value": m("fact_purchase_order_line", "SUM(f.expected_amount_ex_tax) / NULLIF(COUNT(DISTINCT f.purchase_order_id), 0)"),
    "avg_receipt_lead_days": m("fact_purchase_order_line", "AVG(f.last_receipt_date - f.order_date)"),
    "expected_amount_ex_tax": m("fact_purchase_order_line", "SUM(f.expected_amount_ex_tax)",
                                note="Giá trị đặt mua trước thuế, theo ngày đặt mua; khác giá trị hóa đơn NCC (ap_purchase_amount_ex_tax) và tiền đã trả."),
    "lines_per_po": m("fact_purchase_order_line", "COUNT(*)::numeric / NULLIF(COUNT(DISTINCT f.purchase_order_id), 0)"),
    "on_time_receipt_rate": m("fact_purchase_order_line",
                              "100.0 * COUNT(*) FILTER (WHERE f.last_receipt_date <= f.expected_delivery_date) / NULLIF(COUNT(f.last_receipt_date), 0)"),
    "ordered_outers": m("fact_purchase_order_line", "SUM(f.ordered_outers)"),
    "ordered_units_total": m("fact_purchase_order_line", "SUM(f.ordered_outers * s.quantity_per_outer)", join=ITEM_JOIN),
    "outstanding_outers": m("fact_purchase_order_line", "SUM(f.ordered_outers - f.received_outers)"),
    "po_count": m("fact_purchase_order_line", "COUNT(DISTINCT f.purchase_order_id)"),
    "po_fill_rate": m("fact_purchase_order_line", "100.0 * SUM(f.received_outers) / NULLIF(SUM(f.ordered_outers), 0)"),
    "po_line_count": m("fact_purchase_order_line", "COUNT(*)"),
    "received_outers": m("fact_purchase_order_line", "SUM(f.received_outers)"),
    "supplier_share": m("fact_purchase_order_line",
                        "100.0 * SUM(f.expected_amount_ex_tax) FILTER (WHERE <điều kiện nhà cung cấp>) / NULLIF(SUM(f.expected_amount_ex_tax), 0)",
                        note="Tỷ trọng giá trị đặt mua của NCC đang xét trên mọi NCC cùng kỳ."),
    # star_dathang: sales orders (by order date)
    "aov": m("fact_order", "SUM(f.order_value_ex_tax) / NULLIF(COUNT(DISTINCT f.order_id), 0)", note="Giá trị đặt bình quân mỗi đơn, trước thuế."),
    "avg_delay_days": m("fact_order", "AVG(f.delivery_delay_days)"),
    "backorder_rate": m("fact_order", "100.0 * COUNT(*) FILTER (WHERE f.has_backorder) / NULLIF(COUNT(DISTINCT f.order_id), 0)"),
    "backordered_order_count": m("fact_order", "COUNT(*) FILTER (WHERE f.has_backorder)"),
    "invoiced_order_count": m("fact_order", "COUNT(*) FILTER (WHERE f.is_invoiced)"),
    "invoiced_rate": m("fact_order", "100.0 * COUNT(*) FILTER (WHERE f.is_invoiced) / NULLIF(COUNT(DISTINCT f.order_id), 0)"),
    "lines_per_order": m("fact_order_line", "COUNT(*)::numeric / NULLIF(COUNT(DISTINCT f.order_id), 0)"),
    "median_delay_days": m("fact_order", "PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY f.delivery_delay_days)"),
    "on_time_rate": m("fact_order", "100.0 * COUNT(*) FILTER (WHERE f.delivery_delay_days <= 0) / NULLIF(COUNT(f.delivery_delay_days), 0)",
                      date="expected_delivery_date", note="Mẫu số chỉ gồm đơn đã giao; kỳ tính theo ngày hẹn giao."),
    "order_count": m("fact_order", "COUNT(DISTINCT f.order_id)", note="Gồm cả đơn bù."),
    "order_line_count": m("fact_order_line", "COUNT(*)"),
    "order_value_ex_tax": m("fact_order", "SUM(f.order_value_ex_tax)", note="Giá trị đặt hàng, không phải doanh thu."),
    "order_value_inc_tax": m("fact_order", "SUM(f.order_value_inc_tax)"),
    "ordered_quantity": m("fact_order_line", "SUM(f.quantity)"),
    "original_order_count": m("fact_order", "COUNT(*) FILTER (WHERE NOT f.is_backorder_order)", note="Đơn khách tự đặt, không tính đơn bù."),
    "pick_fill_rate": m("fact_order_line", "100.0 * SUM(f.picked_quantity) / NULLIF(SUM(f.quantity), 0)"),
    "picked_quantity": m("fact_order_line", "SUM(f.picked_quantity)"),
    "short_pick_line_rate": m("fact_order_line", "100.0 * COUNT(*) FILTER (WHERE f.is_short_picked) / NULLIF(COUNT(*), 0)"),
    "short_picked_line_count": m("fact_order_line", "COUNT(*) FILTER (WHERE f.is_short_picked)"),
}

# Calculated fields: row-level expressions over their table (alias f).
FIELDS = {
    "fact_customer_txn.aging_bucket": (
        "CASE WHEN f.is_finalized THEN 'Đã tất toán' WHEN DATE '2016-05-31' - f.transaction_date <= 30 THEN '0–30 ngày'"
        " WHEN DATE '2016-05-31' - f.transaction_date <= 60 THEN '31–60 ngày' WHEN DATE '2016-05-31' - f.transaction_date <= 90 THEN '61–90 ngày'"
        " ELSE 'Trên 90 ngày' END", ""),
    "fact_customer_txn.days_outstanding": ("CASE WHEN f.is_finalized THEN NULL ELSE DATE '2016-05-31' - f.transaction_date END", ""),
    "fact_customer_txn.days_to_finalize": ("f.finalization_date - f.transaction_date", ""),
    "fact_customer_txn.due_date": ("f.transaction_date + c.payment_days", CUSTOMER_JOIN),
    "fact_customer_txn.is_overdue": ("NOT f.is_finalized AND DATE '2016-05-31' > f.transaction_date + c.payment_days", CUSTOMER_JOIN),
    "fact_invoice_line.is_chiller_item": ("s.is_chiller_stock", ITEM_JOIN),
    "fact_invoice_line.unit_margin": ("f.gross_profit / NULLIF(f.quantity, 0)", ""),
    "fact_delivery.days_invoice_to_delivery": ("f.delivered_at::date - f.invoice_date", ""),
    "fact_delivery.delivery_hour": ("EXTRACT(HOUR FROM f.delivered_at)", ""),
    "fact_delivery.ready_to_delivered_hours": ("EXTRACT(EPOCH FROM (f.delivered_at - f.ready_at)) / 3600", ""),
    "fact_delivery_event.is_failed_attempt": ("f.event_name = 'DeliveryAttempt' AND f.status IS NULL", ""),
    "fact_stock_movement.movement_kind": ("f.transaction_type_name", ""),
    "snap_stock_holding.stock_status": (
        "CASE WHEN f.quantity_on_hand < f.reorder_level THEN 'Dưới mức đặt lại'"
        " WHEN f.quantity_on_hand < f.target_stock_level THEN 'Giữa mức đặt lại và mục tiêu' ELSE 'Trên mục tiêu' END", ""),
    "fact_purchase_order_line.is_fully_received": ("f.received_outers >= f.ordered_outers", ""),
    "fact_purchase_order_line.is_received_on_time": ("CASE WHEN f.last_receipt_date IS NULL THEN NULL ELSE f.last_receipt_date <= f.expected_delivery_date END", ""),
    "fact_purchase_order_line.ordered_units": ("f.ordered_outers * s.quantity_per_outer", ITEM_JOIN),
    "fact_purchase_order_line.receipt_lead_days": ("f.last_receipt_date - f.order_date", ""),
    "fact_order.delay_bucket": (
        "CASE WHEN f.delivery_delay_days IS NULL THEN 'Chưa giao' WHEN f.delivery_delay_days <= 0 THEN 'Đúng hẹn'"
        " WHEN f.delivery_delay_days <= 2 THEN 'Trễ 1–2 ngày' WHEN f.delivery_delay_days <= 7 THEN 'Trễ 3–7 ngày'"
        " WHEN f.delivery_delay_days <= 30 THEN 'Trễ 8–30 ngày' ELSE 'Trễ trên 30 ngày' END", ""),
    "fact_order.is_on_time": ("CASE WHEN f.delivery_delay_days IS NULL THEN NULL ELSE f.delivery_delay_days <= 0 END", ""),
    "fact_order.order_size_bucket": (
        "CASE WHEN f.order_value_ex_tax < 500 THEN 'Dưới 500' WHEN f.order_value_ex_tax < 2000 THEN '500–2.000'"
        " WHEN f.order_value_ex_tax < 5000 THEN '2.000–5.000' ELSE 'Từ 5.000' END", ""),
    "fact_order.order_weekday": ("d.weekday_name", "JOIN gold.dim_date d ON d.date_key = f.order_date"),
}
