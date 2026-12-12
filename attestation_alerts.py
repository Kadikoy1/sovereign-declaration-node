from __future__ import annotations

import datetime as dt
import json
import logging
import urllib.request

from sqlalchemy import or_, select, text, update
from sqlalchemy.orm import Session

from settings import settings
from storage import AttestationAlert, session_scope, utcnow

LOG = logging.getLogger(__name__)
RETRY_AFTER = dt.timedelta(minutes=10)


def enqueue_alert(session: Session, record_id: str, error: str) -> None:
    session.execute(text(
        "INSERT INTO attestation_alerts (id, affirmation_id, error_code, created_at) "
        "VALUES (:id, :record, :error, :created) ON CONFLICT (id) DO NOTHING"
    ), {"id": f"{record_id}:{error}", "record": record_id, "error": error, "created": utcnow()})


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def send_alert(alert: AttestationAlert) -> None:
    headers = {"Content-Type": "application/json", "Idempotency-Key": alert.id}
    if settings.attestation_alert_token:
        headers["Authorization"] = f"Bearer {settings.attestation_alert_token}"
    payload = {
        "event": "attestation.issue",
        "id": alert.id,
        "affirmation_id": alert.affirmation_id,
        "error_code": alert.error_code,
        "network": settings.eas_chain,
    }
    request = urllib.request.Request(settings.attestation_alert_url, json.dumps(payload).encode(),
                                     headers=headers, method="POST")
    with urllib.request.build_opener(NoRedirect()).open(request, timeout=10) as response:
        if not 200 <= response.status < 300:
            raise OSError("Alert webhook did not accept event")


def deliver_alerts() -> None:
    if not settings.attestation_alert_url:
        return
    cutoff = utcnow() - RETRY_AFTER
    due = (AttestationAlert.delivered_at.is_(None), or_(
        AttestationAlert.last_attempt.is_(None), AttestationAlert.last_attempt <= cutoff,
    ))
    with session_scope() as session:
        ids = session.scalars(select(AttestationAlert.id).where(*due)
                              .order_by(AttestationAlert.created_at).limit(20)).all()
    for alert_id in ids:
        with session_scope() as session:
            claim = session.execute(update(AttestationAlert).where(
                AttestationAlert.id == alert_id, *due,
            ).values(last_attempt=utcnow()))
            if claim.rowcount != 1:
                continue
            alert = session.get(AttestationAlert, alert_id)
        try:
            send_alert(alert)
        except Exception:
            LOG.warning("Attestation alert delivery deferred for %s", alert.id)
            continue
        with session_scope() as session:
            session.execute(update(AttestationAlert).where(
                AttestationAlert.id == alert_id, AttestationAlert.delivered_at.is_(None),
            ).values(delivered_at=utcnow()))
