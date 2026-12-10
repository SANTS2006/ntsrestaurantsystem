from django.urls import include, path
from rest_framework.routers import DefaultRouter

from . import account_views, views

router = DefaultRouter()
router.register("manage", views.StaffPaymentViewSet, basename="staff-payment")

urlpatterns = [
    path("initiate/", views.InitiateView.as_view()),
    path("my/<int:pk>/", views.MyPaymentStatusView.as_view()),
    path("cash/", views.CashView.as_view()),
    path("mobile-money/", views.StaffMobileMoneyView.as_view()),
    path("<int:pk>/status/", views.StaffPaymentStatusView.as_view()),
    path("<int:pk>/refund/", views.RefundView.as_view()),
    path("receipts/<int:pk>/", views.ReceiptView.as_view()),
    path("receipts/<int:pk>/pdf/", views.ReceiptPdfView.as_view()),
    path("webhooks/<slug:provider_name>/<slug:token>/", views.WebhookView.as_view()),
    path("webhooks/<slug:provider_name>/", views.WebhookView.as_view()),
    path("account/", account_views.AccountView.as_view()),
    path("withdrawals/", account_views.WithdrawalsView.as_view()),
    path("withdrawals/<int:pk>/refresh/", account_views.WithdrawalRefreshView.as_view()),
    path("platform/withdrawals/", account_views.PlatformWithdrawalsView.as_view()),
    path("platform/withdrawals/<int:pk>/refresh/", account_views.PlatformWithdrawalRefreshView.as_view()),
    path("dev/simulate/", views.SimulateView.as_view()),
    path("", include(router.urls)),
]
