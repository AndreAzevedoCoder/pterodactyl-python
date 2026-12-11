"""Minimal activity logger mirroring the PHP panel's Activity facade."""

from panel.core.models import ActivityLog, ActivityLogSubject


def log(
    event: str,
    *,
    actor=None,
    api_key=None,
    ip: str = "",
    subjects: list | None = None,
    properties: dict | None = None,
    description: str | None = None,
) -> ActivityLog:
    entry = ActivityLog.objects.create(
        event=event,
        ip=ip or "",
        description=description,
        actor_type="user" if actor is not None else None,
        actor_id=actor.id if actor is not None else None,
        api_key_id=api_key.id if api_key is not None else None,
        properties=properties or {},
    )
    for subject in subjects or []:
        ActivityLogSubject.objects.create(
            activity_log=entry,
            subject_type=subject.__class__.__name__.lower(),
            subject_id=subject.id,
        )
    return entry


def log_request(request, event: str, subjects: list | None = None,
                properties: dict | None = None, description: str | None = None):
    api_key = request.auth if hasattr(request, "auth") else None
    from panel.core.models import ApiKey

    return log(
        event,
        actor=request.user if request.user.is_authenticated else None,
        api_key=api_key if isinstance(api_key, ApiKey) else None,
        ip=request.META.get("REMOTE_ADDR", ""),
        subjects=subjects,
        properties=properties,
        description=description,
    )
