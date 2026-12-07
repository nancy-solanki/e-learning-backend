from config.celery import celery_app

from .services import prune_expired


@celery_app.task
def prune_audit_logs() -> int:
    """Delete audit entries older than AUDIT_LOG_RETENTION_DAYS."""
    return prune_expired()
