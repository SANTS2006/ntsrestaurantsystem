"""Subscriptions, invoices and subscription payments of the restaurants on this platform.

Money rules: invoice and payment records are never deleted, and a payment can no longer change once it has a final outcome.
A subscription only becomes (or stays) active because a payment was CONFIRMED by the payment provider, never because a screen said so.
"""
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q


class SubStatus(models.TextChoices):
    TRIALING = "trialing", "Trialing"
    ACTIVE = "active", "Active"
    PAST_DUE = "past_due", "Past due"
    SUSPENDED = "suspended", "Suspended"
    EXPIRED = "expired", "Expired"
    CANCELLED = "cancelled", "Cancelled"


# which status may follow which: a trial can never be started again
TRANSITIONS = {
    SubStatus.TRIALING: {SubStatus.ACTIVE, SubStatus.EXPIRED, SubStatus.SUSPENDED, SubStatus.CANCELLED},
    SubStatus.ACTIVE: {SubStatus.ACTIVE, SubStatus.PAST_DUE, SubStatus.SUSPENDED, SubStatus.CANCELLED},
    SubStatus.PAST_DUE: {SubStatus.ACTIVE, SubStatus.SUSPENDED, SubStatus.CANCELLED},
    SubStatus.SUSPENDED: {SubStatus.ACTIVE, SubStatus.TRIALING, SubStatus.CANCELLED},
    SubStatus.EXPIRED: {SubStatus.ACTIVE, SubStatus.CANCELLED},
    SubStatus.CANCELLED: {SubStatus.ACTIVE},
}


class TenantSubscription(models.Model):
    restaurant = models.OneToOneField("tenants.Restaurant", on_delete=models.CASCADE, related_name="subscription")
    plan = models.ForeignKey("tenants.SubscriptionPlan", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    pending_plan = models.ForeignKey("tenants.SubscriptionPlan", null=True, blank=True, on_delete=models.PROTECT, related_name="+")  # a downgrade waiting for the next period
    interval = models.CharField(max_length=5, choices=[("month", "Monthly"), ("year", "Yearly")], default="month")
    status = models.CharField(max_length=10, choices=SubStatus.choices, default=SubStatus.TRIALING, db_index=True)
    billing_exempt = models.BooleanField(default=False)  # complimentary: restaurants that existed before billing, or granted by the platform
    trial_started_at = models.DateTimeField(null=True, blank=True)
    trial_ends_at = models.DateTimeField(null=True, blank=True)
    current_period_start = models.DateTimeField(null=True, blank=True)
    current_period_end = models.DateTimeField(null=True, blank=True)
    last_paid_at = models.DateTimeField(null=True, blank=True)
    # the price this restaurant agreed to for its interval: a later plan price change does not touch it unless the platform says so
    agreed_price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    agreed_interval = models.CharField(max_length=5, blank=True)
    status_reason = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["status", "current_period_end"]), models.Index(fields=["status", "trial_ends_at"])]

    def __str__(self):
        return f"{self.restaurant.slug}: {self.status}"


class SubscriptionHistory(models.Model):
    """Everything that happened to a subscription, oldest first. Append-only."""

    restaurant = models.ForeignKey("tenants.Restaurant", on_delete=models.CASCADE, related_name="+")
    event = models.CharField(max_length=40)  # trial_started, payment_confirmed, plan_upgraded, suspended...
    from_status = models.CharField(max_length=10, blank=True)
    to_status = models.CharField(max_length=10, blank=True)
    from_plan = models.CharField(max_length=80, blank=True)
    to_plan = models.CharField(max_length=80, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    note = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["created_at", "id"]

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise PermissionError("Subscription history is append-only.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionError("Subscription history cannot be deleted.")


class SubscriptionInvoice(models.Model):
    class Kind(models.TextChoices):
        INITIAL = "initial", "Subscription start"
        RENEWAL = "renewal", "Renewal"
        UPGRADE = "upgrade", "Upgrade"

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        PAID = "paid", "Paid"
        VOID = "void", "Void"

    restaurant = models.ForeignKey("tenants.Restaurant", on_delete=models.PROTECT, related_name="subscription_invoices")
    subscription = models.ForeignKey(TenantSubscription, on_delete=models.PROTECT, related_name="invoices")
    number = models.CharField(max_length=30)
    kind = models.CharField(max_length=10, choices=Kind.choices)
    plan = models.ForeignKey("tenants.SubscriptionPlan", on_delete=models.PROTECT, related_name="+")
    interval = models.CharField(max_length=5)
    period_start = models.DateTimeField(null=True, blank=True)
    period_end = models.DateTimeField(null=True, blank=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, default="SLE")
    status = models.CharField(max_length=6, choices=Status.choices, default=Status.OPEN, db_index=True)
    due_date = models.DateTimeField()
    issued_at = models.DateTimeField(auto_now_add=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["-issued_at", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["restaurant", "number"], name="uniq_subscription_invoice_number"),
            # one renewal invoice per billing period, however often the billing job runs
            models.UniqueConstraint(fields=["subscription", "period_start"], condition=Q(kind="renewal") & ~Q(status="void"), name="uniq_renewal_invoice_period"),
            models.CheckConstraint(condition=Q(amount__gte=0), name="subscription_invoice_amount_non_negative"),
        ]

    def delete(self, *args, **kwargs):
        raise PermissionError("Invoices cannot be deleted; void them.")


class SubscriptionPayment(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        SUCCEEDED = "succeeded", "Successful"
        FAILED = "failed", "Failed"
        CANCELLED = "cancelled", "Cancelled"
        REFUNDED = "refunded", "Refunded"

    restaurant = models.ForeignKey("tenants.Restaurant", on_delete=models.PROTECT, related_name="subscription_payments")
    invoice = models.ForeignKey(SubscriptionInvoice, on_delete=models.PROTECT, related_name="payments")
    reference = models.CharField(max_length=64, unique=True)
    provider = models.CharField(max_length=20)
    provider_ref = models.CharField(max_length=120, blank=True, db_index=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, default="SLE")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True)
    redirect_url = models.CharField(max_length=500, blank=True)
    ussd_code = models.CharField(max_length=40, blank=True)
    failure_reason = models.CharField(max_length=200, blank=True)
    initiated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [models.CheckConstraint(condition=Q(amount__gt=Decimal("0")), name="subscription_payment_amount_positive")]
        indexes = [models.Index(fields=["provider", "provider_ref"])]

    def save(self, *args, **kwargs):
        if self.pk is not None:
            was = SubscriptionPayment.objects.filter(pk=self.pk).values_list("status", flat=True).first()
            if was and was != self.Status.PENDING and not (was == self.Status.SUCCEEDED and self.status == self.Status.REFUNDED):
                raise PermissionError("A payment with a final outcome cannot be changed.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionError("Payments cannot be deleted.")


class PlanPriceChange(models.Model):
    """One version of a plan's prices: kept forever, never edited except to record that it took effect or was cancelled."""

    plan = models.ForeignKey("tenants.SubscriptionPlan", on_delete=models.PROTECT, related_name="price_changes")
    old_price = models.DecimalField(max_digits=12, decimal_places=2)
    new_price = models.DecimalField(max_digits=12, decimal_places=2)
    old_annual_price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    new_annual_price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    currency = models.CharField(max_length=3, default="SLE")
    interval = models.CharField(max_length=5)  # the plan's own interval, for reference
    effective_at = models.DateTimeField()
    apply_to_existing = models.BooleanField(default=False)  # existing subscribers move to the new price at their next renewal
    reason = models.CharField(max_length=300)
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    applied_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def delete(self, *args, **kwargs):
        raise PermissionError("Price history cannot be deleted.")


class PlanMigration(models.Model):
    """A record of moving subscribers from a retired plan to another."""

    from_plan = models.ForeignKey("tenants.SubscriptionPlan", on_delete=models.PROTECT, related_name="+")
    to_plan = models.ForeignKey("tenants.SubscriptionPlan", on_delete=models.PROTECT, related_name="+")
    mode = models.CharField(max_length=10)  # now | at_renewal
    moved = models.PositiveIntegerField(default=0)
    skipped = models.JSONField(default=list)  # [{restaurant, reason}]
    reason = models.CharField(max_length=300)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def delete(self, *args, **kwargs):
        raise PermissionError("Plan migrations cannot be deleted.")
