from django.apps import AppConfig


class BillingConfig(AppConfig):
    name = "apps.billing"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        from django.db.models.signals import post_save

        from apps.tenants.models import Restaurant

        from .signals import trial_for_new_restaurant

        post_save.connect(trial_for_new_restaurant, sender=Restaurant, dispatch_uid="billing-trial")
