from django.urls import path

from . import plan_views as pv
from . import analytics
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
    path("platform/analytics/", analytics.AnalyticsView.as_view()),
    path("platform/plans/performance/", pv.PerformanceView.as_view()),
    path("platform/plans/migrations/", pv.MigrationsView.as_view()),
    path("platform/plans/<int:pk>/impact/", pv.ImpactView.as_view()),
    path("platform/plans/<int:pk>/price/", pv.PriceView.as_view()),
    path("platform/plans/<int:pk>/pricing-history/", pv.PricingHistoryView.as_view()),
    path("platform/plans/<int:pk>/price-changes/<int:change_id>/cancel/", pv.CancelChangeView.as_view()),
    path("platform/plans/<int:pk>/subscribers/", pv.SubscribersView.as_view()),
    path("platform/plans/<int:pk>/migrate/", pv.MigrateView.as_view()),
    path("platform/plans/<int:pk>/<str:act>/", pv.StateView.as_view()),
]
