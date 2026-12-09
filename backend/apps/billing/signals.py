def trial_for_new_restaurant(sender, instance, created, raw=False, **kwargs):
    """Every restaurant gets its subscription, with the 14-day trial, the moment it exists, however it was created."""
    if created and not raw:
        from . import services

        services.start_trial(instance)
