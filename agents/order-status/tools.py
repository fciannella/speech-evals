"""Mock tools for the order-status agent. All data is invented. State lasts for one session."""

_ORDERS = {
    "W1234567": {"status": "shipped", "carrier": "UPS", "eta": "December 6", "items": ["wireless headphones"]},
    "W7654321": {"status": "processing", "eta": "December 10", "items": ["standing desk"]},
    "W1111111": {"status": "delivered", "delivered_on": "November 30", "items": ["phone case"]},
}


def _key(order_id):
    return str(order_id).strip().upper().replace(" ", "").replace("-", "")


def get_order_status(order_id):
    order = _ORDERS.get(_key(order_id))
    if order is None:
        return {"found": False, "order_id": order_id, "message": "No order with that number."}
    return {"found": True, "order_id": _key(order_id), **order}


def cancel_order(order_id):
    order = _ORDERS.get(_key(order_id))
    if order is None:
        return {"cancelled": False, "reason": "No order with that number."}
    if order["status"] != "processing":
        return {"cancelled": False, "reason": f"Order is already {order['status']} and cannot be cancelled."}
    order["status"] = "cancelled"
    order.pop("eta", None)
    return {"cancelled": True, "order_id": _key(order_id), "refund": "Refund issued to the original payment method."}
