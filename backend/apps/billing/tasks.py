from celery import shared_task


@shared_task
def run_billing():
    from .services import run_cycle

    return run_cycle()
