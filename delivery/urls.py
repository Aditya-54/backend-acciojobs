from django.urls import path

from delivery.sse_views import order_track_sse_view
from delivery.views import (
    EvalActorsView,
    OrderDetailView,
    OrdersCreateView,
    OrderStatusView,
    PaymentWebhookView,
    RiderLocationView,
    RiderOfferAcceptView,
    RiderOfferRejectView,
    RiderOffersListView,
    SupportAskView,
)

urlpatterns = [
    # Automated eval test hook (gated by ENABLE_EVAL_HOOKS env flag)
    path("eval/actors", EvalActorsView.as_view(), name="eval-actors"),
    # Orders
    path("orders", OrdersCreateView.as_view(), name="orders-create"),
    path("orders/<str:order_id>", OrderDetailView.as_view(), name="order-detail"),
    path("orders/<str:order_id>/status", OrderStatusView.as_view(), name="order-status"),
    path("orders/<str:order_id>/track", order_track_sse_view, name="order-track-sse"),
    # Riders
    path("riders/<str:rider_id>/location", RiderLocationView.as_view(), name="rider-location"),
    path("riders/<str:rider_id>/offers", RiderOffersListView.as_view(), name="rider-offers"),
    path("riders/<str:rider_id>/offers/<str:offer_id>/accept", RiderOfferAcceptView.as_view(), name="rider-offer-accept"),
    path("riders/<str:rider_id>/offers/<str:offer_id>/reject", RiderOfferRejectView.as_view(), name="rider-offer-reject"),
    # Payments
    path("payments/webhook", PaymentWebhookView.as_view(), name="payment-webhook"),
    # AI Support
    path("support/ask", SupportAskView.as_view(), name="support-ask"),
]
