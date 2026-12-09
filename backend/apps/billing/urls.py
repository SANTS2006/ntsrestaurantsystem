from django.urls import path

from . import views as v

urlpatterns = [
    path("subscription/", v.SubscriptionView.as_view()),
    path("invoices/", v.InvoicesView.as_view()),
    path("payments/", v.PaymentsView.as_view()),
    path("payments/<int:pk>/", v.PaymentView.as_view()),
    path("pay/", v.PayView.as_view()),
    path("change-plan/", v.ChangePlanView.as_view()),
    path("cancel-downgrade/", v.CancelDowngradeView.as_view()),
    path("features/", v.FeaturesView.as_view()),
    path("platform/subscriptions/", v.PlatformSubscriptions.as_view()),
    path("platform/subscriptions/<int:restaurant_id>/", v.PlatformSubscriptionAction.as_view()),
    path("platform/payments/", v.PlatformPayments.as_view()),
]
