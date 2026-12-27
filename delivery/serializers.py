from __future__ import annotations

from decimal import Decimal, InvalidOperation

from rest_framework import serializers

from core.geo import is_valid_lat_lng
from delivery.models import OrderStatus


class LatLngSerializer(serializers.Serializer):
    lat = serializers.FloatField(min_value=-90.0, max_value=90.0)
    lng = serializers.FloatField(min_value=-180.0, max_value=180.0)

    def validate(self, attrs):
        if not is_valid_lat_lng(attrs["lat"], attrs["lng"]):
            raise serializers.ValidationError("Coordinates must be finite lat in [-90, 90] and lng in [-180, 180].")
        return attrs


class EvalActorsRequestSerializer(serializers.Serializer):
    riders = serializers.IntegerField(min_value=0, max_value=500, default=1)
    restaurants = serializers.IntegerField(min_value=0, max_value=100, default=1)
    customers = serializers.IntegerField(min_value=0, max_value=500, default=1)
    near = LatLngSerializer()
    rider_capacity = serializers.IntegerField(min_value=1, max_value=10, default=2)


class OrderItemSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=120, required=False, default="item")
    quantity = serializers.IntegerField(min_value=1, max_value=100, required=False)
    qty = serializers.IntegerField(min_value=1, max_value=100, required=False)
    price = serializers.DecimalField(max_digits=10, decimal_places=2, required=False)
    unit_price = serializers.DecimalField(max_digits=10, decimal_places=2, required=False)


class CreateOrderRequestSerializer(serializers.Serializer):
    restaurant_id = serializers.CharField(max_length=64)
    customer_id = serializers.CharField(max_length=64, required=False)
    items = OrderItemSerializer(many=True, required=False, default=list)
    total = serializers.DecimalField(max_digits=10, decimal_places=2, required=False)
    currency = serializers.CharField(max_length=8, required=False, default="INR")
    delivery_lat = serializers.FloatField(required=False)
    delivery_lng = serializers.FloatField(required=False)
    dropoff = LatLngSerializer(required=False)
    delivery_location = LatLngSerializer(required=False)
    pickup_lat = serializers.FloatField(required=False)
    pickup_lng = serializers.FloatField(required=False)
    pickup = LatLngSerializer(required=False)
    notes = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")

    def validate(self, attrs):
        items = attrs.get("items") or []
        normalized_items: list[dict[str, object]] = []
        computed_total = Decimal("0.00")
        has_item_prices = False

        for item in items:
            qty = item.get("quantity") or item.get("qty") or 1
            raw_price = item.get("unit_price") if item.get("unit_price") is not None else item.get("price")
            entry: dict[str, object] = {
                "name": str(item.get("name") or "item"),
                "quantity": int(qty),
            }
            if raw_price is not None:
                try:
                    price = Decimal(str(raw_price)).quantize(Decimal("0.01"))
                except (InvalidOperation, ValueError) as exc:
                    raise serializers.ValidationError({"items": "Invalid item price."}) from exc
                if price < 0:
                    raise serializers.ValidationError({"items": "Item price cannot be negative."})
                entry["unit_price"] = str(price)
                computed_total += price * int(qty)
                has_item_prices = True
            normalized_items.append(entry)

        raw_total = attrs.get("total")
        if raw_total is not None:
            try:
                total = Decimal(str(raw_total)).quantize(Decimal("0.01"))
            except (InvalidOperation, ValueError) as exc:
                raise serializers.ValidationError({"total": "Invalid order total."}) from exc
            if total <= 0:
                raise serializers.ValidationError({"total": "Order total must be greater than zero."})
        elif has_item_prices and computed_total > 0:
            total = computed_total.quantize(Decimal("0.01"))
        else:
            raise serializers.ValidationError(
                {"total": "Provide a positive 'total' or items with positive unit_price/price."}
            )

        attrs["normalized_items"] = normalized_items
        attrs["resolved_total"] = total

        if "delivery_lat" in attrs or "delivery_lng" in attrs:
            if "delivery_lat" not in attrs or "delivery_lng" not in attrs:
                raise serializers.ValidationError("Both delivery_lat and delivery_lng must be provided together.")
            if not is_valid_lat_lng(attrs["delivery_lat"], attrs["delivery_lng"]):
                raise serializers.ValidationError("Invalid delivery_lat/delivery_lng coordinates.")

        if "pickup_lat" in attrs or "pickup_lng" in attrs:
            if "pickup_lat" not in attrs or "pickup_lng" not in attrs:
                raise serializers.ValidationError("Both pickup_lat and pickup_lng must be provided together.")
            if not is_valid_lat_lng(attrs["pickup_lat"], attrs["pickup_lng"]):
                raise serializers.ValidationError("Invalid pickup_lat/pickup_lng coordinates.")

        return attrs


class UpdateOrderStatusRequestSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=OrderStatus.values)
    reason = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")


class RiderLocationRequestSerializer(serializers.Serializer):
    lat = serializers.FloatField(min_value=-90.0, max_value=90.0)
    lng = serializers.FloatField(min_value=-180.0, max_value=180.0)
    ts = serializers.FloatField(required=False)
    timestamp = serializers.FloatField(required=False)
    accuracy_m = serializers.FloatField(min_value=0.0, max_value=10000.0, required=False)
    heading = serializers.FloatField(min_value=0.0, max_value=360.0, required=False)
    speed_mps = serializers.FloatField(min_value=0.0, max_value=150.0, required=False)

    def validate(self, attrs):
        if not is_valid_lat_lng(attrs["lat"], attrs["lng"]):
            raise serializers.ValidationError("Coordinates must be finite lat in [-90, 90] and lng in [-180, 180].")
        if attrs.get("ts") is None and attrs.get("timestamp") is not None:
            attrs["ts"] = attrs["timestamp"]
        return attrs


class SupportAskRequestSerializer(serializers.Serializer):
    order_id = serializers.CharField(max_length=64)
    question = serializers.CharField(max_length=1000, required=False)
    message = serializers.CharField(max_length=1000, required=False)

    def validate(self, attrs):
        q = (attrs.get("question") or attrs.get("message") or "").strip()
        if not q:
            raise serializers.ValidationError({"question": "Provide a non-empty 'question' (or 'message')."})
        attrs["resolved_question"] = q
        return attrs


class PaymentWebhookSchemaSerializer(serializers.Serializer):
    id = serializers.CharField()
    type = serializers.ChoiceField(choices=["payment.succeeded", "payment.failed"])
    data = serializers.DictField()
