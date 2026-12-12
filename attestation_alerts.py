from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import urllib.request
from urllib.error import HTTPError
from urllib.parse import quote

from sqlalchemy import func, or_, select, text, update
from sqlalchemy.orm import Session

from settings import settings
from storage import Affirmation, Attestation, AttestationAlert, AttestationHeartbeat, session_scope, utcnow

LOG = logging.getLogger(__name__)
RETRY_AFTER = dt.timedelta(minutes=10)


def enqueue_alert(session: Session, record_id: str, error: str) -> None:
    session.execute(text(
        "INSERT INTO attestation_alerts (id, affirmation_id, error_code, created_at) "
        "VALUES (:id, :record, :error, :created) ON CONFLICT (id) DO NOTHING"
    ), {"id": f"{record_id}:{error}", "record": record_id, "error": error, "created": utcnow()})


OVERDUE = "EAS_UNRESOLVED_2H"
HEARTBEAT_GRACE = dt.timedelta(hours=2)


def enqueue_overdue_attestations(now: dt.datetime) -> None:
    with session_scope() as session:
        queued = select(AttestationAlert.id).where(
            AttestationAlert.affirmation_id == Attestation.affirmation_id,
            AttestationAlert.error_code == OVERDUE,
        ).exists()
        records = session.scalars(select(Attestation.affirmation_id).join(Affirmation).where(
            Attestation.status != "succeeded",
            Affirmation.affirmed_at <= now - dt.timedelta(hours=2), ~queued,
        ).order_by(Affirmation.affirmed_at).limit(100)).all()
        for record_id in records:
            enqueue_alert(session, record_id, OVERDUE)


def heartbeat_id(day: dt.date) -> str:
    return f"heartbeat:{day.isoformat()}"


def alert_health(now: dt.datetime) -> dict:
    expected = (now - HEARTBEAT_GRACE).date()
    with session_scope() as session:
        beat = session.get(AttestationHeartbeat, heartbeat_id(expected))
        today = session.get(AttestationHeartbeat, heartbeat_id(now.date()))
        unsent = session.scalar(select(func.count()).select_from(AttestationAlert)
                                 .where(AttestationAlert.delivered_at.is_(None)))
    # A successful current-day heartbeat also establishes that delivery is live.
    latest = next((item for item in (today, beat) if item and item.delivered_at), None)
    return {
        "status": "disabled" if not settings.alert_delivery_configured else "ok" if latest else "overdue",
        "expected_utc_day": expected.isoformat(),
        "last_heartbeat_delivered_at": latest.delivered_at if latest else None,
        "queued_alerts": unsent,
    }


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def post_event(event_id: str, payload: dict) -> None:
    headers = {"Content-Type": "application/json", "Idempotency-Key": event_id}
    url = settings.attestation_alert_url
    if settings.agentmail_configured:
        sender = quote(settings.attestation_alert_sender, safe="")
        url = f"https://api.agentmail.to/v0/inboxes/{sender}/messages/send"
        headers["Authorization"] = f"Bearer {settings.agentmail_api_key}"
        # AgentMail only accepts a restricted alphabet, and keys are organization-wide.
        identity = f"{settings.public_base_url}\n{settings.attestation_alert_sender}\n{event_id}"
        headers["Idempotency-Key"] = "sa-" + hashlib.sha256(identity.encode()).hexdigest()
        subject = ("Sovereign Agents attestation operations heartbeat" if payload["event"] == "attestation.heartbeat"
                   else f"Sovereign Agents attestation alert: {payload['error_code']}")
        payload = {"to": [settings.attestation_alert_recipient], "subject": subject,
                   "text": json.dumps(payload, indent=2)}
    elif settings.attestation_alert_token:
        headers["Authorization"] = f"Bearer {settings.attestation_alert_token}"
    request = urllib.request.Request(url, json.dumps(payload).encode(),
                                     headers=headers, method="POST")
    with urllib.request.build_opener(NoRedirect()).open(request, timeout=10) as response:
        if not 200 <= response.status < 300:
            raise OSError("Alert webhook did not accept event")


def send_alert(alert: AttestationAlert) -> None:
    post_event(alert.id, {
        "event": "attestation.issue",
        "id": alert.id,
        "affirmation_id": alert.affirmation_id,
        "error_code": alert.error_code,
        "network": settings.eas_chain,
    })


def send_heartbeat(beat: AttestationHeartbeat) -> None:
    post_event(beat.id, {
        "event": "attestation.heartbeat",
        "id": beat.id,
        "network": settings.eas_chain,
    })


def deliver_outbox(model, send, now: dt.datetime) -> None:
    due = (model.delivered_at.is_(None), or_(
        model.last_attempt.is_(None), model.last_attempt <= now - RETRY_AFTER,
    ))
    with session_scope() as session:
        ids = session.scalars(select(model.id).where(*due).order_by(model.created_at).limit(20)).all()
    for event_id in ids:
        with session_scope() as session:
            claim = session.execute(update(model).where(model.id == event_id, *due).values(last_attempt=now))
            if claim.rowcount != 1:
                continue
            event = session.get(model, event_id)
        try:
            send(event)
        except HTTPError as exc:
            LOG.warning("Attestation notification delivery deferred for %s (HTTP %s)", event.id, exc.code)
            continue
        except Exception:
            LOG.warning("Attestation notification delivery deferred for %s", event.id)
            continue
        with session_scope() as session:
            session.execute(update(model).where(
                model.id == event_id, model.delivered_at.is_(None),
            ).values(delivered_at=now))


def deliver_alerts() -> None:
    now = utcnow()
    enqueue_overdue_attestations(now)
    if not settings.alert_delivery_configured:
        return
    with session_scope() as session:
        session.execute(text(
            "INSERT INTO attestation_heartbeats (id, created_at) VALUES (:id, :created) "
            "ON CONFLICT (id) DO NOTHING"
        ), {"id": heartbeat_id(now.date()), "created": now})
    deliver_outbox(AttestationHeartbeat, send_heartbeat, now)
    deliver_outbox(AttestationAlert, send_alert, now)
