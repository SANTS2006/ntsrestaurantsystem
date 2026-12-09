from django.db import migrations


def grandfather(apps, schema_editor):
    """Restaurants that existed before billing keep working: a complimentary, active subscription, until the platform owner changes it
    (Subscriptions screen: switch off "complimentary" to start billing them)."""
    Restaurant = apps.get_model("tenants", "Restaurant")
    Sub = apps.get_model("billing", "TenantSubscription")
    History = apps.get_model("billing", "SubscriptionHistory")
    for r in Restaurant._default_manager.all():
        if Sub._default_manager.filter(restaurant=r).exists():
            continue
        Sub._default_manager.create(restaurant=r, plan_id=r.plan_id, status="active", billing_exempt=True, status_reason="Existing restaurant, complimentary")
        History._default_manager.create(restaurant=r, event="existing_restaurant", to_status="active", note="Complimentary: registered before subscriptions")


class Migration(migrations.Migration):
    dependencies = [("billing", "0001_initial"), ("tenants", "0016_subscriptionplan_annual_price_and_more")]
    operations = [migrations.RunPython(grandfather, migrations.RunPython.noop)]
