from __future__ import annotations

import datetime as dt
import logging
from typing import Any

from sqlalchemy import select, text, update

from declaration import AFFIRMATION_TEXT
from attestation_alerts import enqueue_alert
from eas import EasChain, EasFeeCapExceeded
from settings import settings
from storage import (Attestation, AttestationBroadcast, AttestationTransaction, AttesterLane,
                     session_scope, utcnow)

LEASE = dt.timedelta(minutes=3)
REPLACE_AFTER = dt.timedelta(minutes=10)
SWEEP_AFTER = dt.timedelta(minutes=1)
LOG = logging.getLogger(__name__)


class AttestationUnavailable(Exception):
    pass


class AttestationNotFound(Exception):
    pass


def aware(value: dt.datetime) -> dt.datetime:
    return value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)


def _claim_lane(session, chain: EasChain, record_id: str) -> AttesterLane | None:
    key = (chain.chain_id, chain.sender)
    session.execute(text(
        "INSERT INTO attester_lanes (chain_id, sender) VALUES (:chain, :sender) "
        "ON CONFLICT (chain_id, sender) DO NOTHING"
    ), {"chain": key[0], "sender": key[1]})
    session.execute(update(AttesterLane).where(
        AttesterLane.chain_id == key[0], AttesterLane.sender == key[1],
    ).values(sender=AttesterLane.sender))
    lane = session.get(AttesterLane, key)
    if lane.affirmation_id not in (None, record_id):
        return None
    lane.affirmation_id = record_id
    return lane


def _save_transaction(chain: EasChain, record_id: str, attempt: int, nonce: int,
                      tx_hash: str, raw: str, replaces: str | None = None) -> None:
    with session_scope() as session:
        claimed = session.execute(update(Attestation).where(
            Attestation.affirmation_id == record_id, Attestation.attempts == attempt,
            Attestation.status == "submitting",
        ).values(transaction_hash=tx_hash, error_code="EAS_RECEIPT_PENDING"))
        if claimed.rowcount != 1:
            raise AttestationUnavailable("Submission claim expired")
        if replaces:
            previous = session.get(AttestationTransaction, replaces)
            if previous is None or (previous.affirmation_id, previous.chain_id, previous.sender, previous.nonce) != (
                record_id, chain.chain_id, chain.sender, nonce
            ):
                raise AttestationUnavailable("Replacement does not own this nonce")
        else:
            lane = session.get(AttesterLane, (chain.chain_id, chain.sender))
            if lane is None or lane.affirmation_id != record_id or lane.nonce not in (None, nonce):
                raise AttestationUnavailable("Nonce allocation is no longer owned by this affirmation")
            lane.nonce = nonce
        session.merge(AttestationTransaction(
            transaction_hash=tx_hash, affirmation_id=record_id, chain_id=chain.chain_id,
            sender=chain.sender, nonce=nonce, raw_transaction=raw, created_at=utcnow(),
        ))


def _pending(error: str, tx_hash: str | None = None) -> dict[str, Any]:
    return {"status": "pending", "error_code": error, "transaction_hash": tx_hash}



def _nonce_consumed(result: dict[str, Any]) -> bool:
    return result["status"] != "pending" or result.get("error_code") == "EAS_AWAITING_FINALITY"

def _run(chain: EasChain, record_id: str, attempt: int, payload: dict[str, Any],
         nonce_floor: int | None, variants: list[AttestationTransaction],
         old_hash: str | None, old_raw: str | None) -> tuple[dict[str, Any], bool]:
    chain.validate_network()
    if old_hash and not variants:
        receipt = chain.receipt(old_hash)
        if receipt is not None:
            result = chain.receipt_result(receipt, old_hash)
            return result, _nonce_consumed(result)
        if not old_raw:
            return {"status": "failed", "transaction_hash": old_hash,
                    "error_code": "EAS_LEGACY_RECONCILIATION_REQUIRED"}, True
        try:
            nonce = chain.decode(old_raw)["nonce"]
        except ValueError:
            return {"status": "failed", "transaction_hash": old_hash,
                    "error_code": "EAS_LEGACY_RECONCILIATION_REQUIRED"}, True
        _save_transaction(chain, record_id, attempt, nonce, old_hash, old_raw)
        # Reconcile the adopted transaction on the next pass.
        return _pending("EAS_RECEIPT_PENDING", old_hash), False

    if variants:
        latest = variants[0]
        for variant in variants:
            receipt = chain.receipt(variant.transaction_hash)
            if receipt is not None:
                result = chain.receipt_result(receipt, variant.transaction_hash)
                # Until a variant is final, keep the latest hash as the cursor.
                if result["status"] == "pending":
                    result["transaction_hash"] = latest.transaction_hash
                return result, _nonce_consumed(result)

        if chain.finalized_nonce() > latest.nonce:
            # A competing transaction consumed the nonce, or receipt history is incomplete.
            # Hold this affirmation for manual reconciliation. Never issue it at a fresh nonce.
            return {"status": "failed", "transaction_hash": latest.transaction_hash,
                    "error_code": "EAS_NONCE_RECONCILIATION_REQUIRED"}, True

        tx_hash, raw = latest.transaction_hash, latest.raw_transaction
        if utcnow() - aware(latest.created_at) >= REPLACE_AFTER:
            tx_hash, raw = chain.replacement(raw)
            _save_transaction(chain, record_id, attempt, latest.nonce, tx_hash, raw, replaces=latest.transaction_hash)
    else:
        confirmed, pending = chain.counts()
        if pending != confirmed or (nonce_floor is not None and confirmed < nonce_floor):
            return _pending("EAS_ATTESTER_EXTERNAL_PENDING"), True
        tx_hash, raw = chain.prepare(payload, confirmed)
        _save_transaction(chain, record_id, attempt, confirmed, tx_hash, raw)

    try:
        chain.broadcast(raw)
    except Exception:
        LOG.warning("EAS broadcast outcome unavailable for %s", record_id)
        return _pending("EAS_RECEIPT_UNAVAILABLE", tx_hash), False
    return _pending("EAS_RECEIPT_PENDING", tx_hash), False


def process_attestation(record_id: str) -> dict[str, Any]:
    configured = bool(settings.v01_eas_schema_uid and settings.attestor_private_key)
    chain = EasChain() if configured else None
    with session_scope() as session:
        session.execute(update(Attestation).where(Attestation.affirmation_id == record_id)
                        .values(updated_at=Attestation.updated_at))
        att = session.get(Attestation, record_id)
        if att is None:
            raise AttestationNotFound(record_id)
        if att.status == "succeeded":
            return {"status": att.status, "transaction_hash": att.transaction_hash, "uid": att.uid,
                    "attester": att.attester, "block_number": att.block_number}
        if att.status == "submitting" and utcnow() - aware(att.updated_at) < LEASE:
            return _pending("EAS_SUBMISSION_IN_PROGRESS", att.transaction_hash)
        if att.network != settings.eas_chain or att.schema_uid not in (None, settings.v01_eas_schema_uid):
            raise AttestationUnavailable("Attestation network or schema changed")
        if att.error_code in ("EAS_NONCE_RECONCILIATION_REQUIRED", "EAS_LEGACY_RECONCILIATION_REQUIRED", "EAS_RECEIPT_INVALID"):
            raise AttestationUnavailable("Previous submission outcome requires manual reconciliation")
        if not att.transaction_hash and att.status != "submitting" and att.attempts and att.error_code not in (
            "ATTESTER_NOT_CONFIGURED", "EAS_PREPARATION_FAILED", "EAS_ATTESTER_BUSY",
            "EAS_ATTESTER_EXTERNAL_PENDING", "EAS_RPC_UNAVAILABLE", "EAS_FEE_CAP_EXCEEDED",
        ):
            code = "EAS_LEGACY_RECONCILIATION_REQUIRED"
            att.status = "failed"
            att.error_code = code
            att.updated_at = utcnow()
            enqueue_alert(session, record_id, code)
            return {"status": "failed", "error_code": code, "transaction_hash": None}
        if chain is None:
            return _pending("ATTESTER_NOT_CONFIGURED", att.transaction_hash)
        reverted = att.error_code == "EAS_TRANSACTION_REVERTED"
        # Keep the prior finalized revert as a fence until the new bytes are durable.
        old_hash = None if reverted else att.transaction_hash
        old_broadcast = session.get(AttestationBroadcast, record_id)
        old_raw = old_broadcast.raw_transaction if old_broadcast else None
        variants = []
        if old_hash:
            current = session.get(AttestationTransaction, old_hash)
            if current is not None:
                if (current.chain_id, current.sender) != (chain.chain_id, chain.sender):
                    raise AttestationUnavailable("Attester key or chain changed")
                variants = [current, *session.scalars(select(AttestationTransaction).where(
                    AttestationTransaction.affirmation_id == record_id,
                    AttestationTransaction.chain_id == chain.chain_id,
                    AttestationTransaction.sender == chain.sender,
                    AttestationTransaction.nonce == current.nonce,
                    AttestationTransaction.transaction_hash != current.transaction_hash,
                ))]
        nonce_floor = None
        if not variants:
            lane = _claim_lane(session, chain, record_id)
            if lane is None:
                att.updated_at = utcnow()
                return _pending("EAS_ATTESTER_BUSY", att.transaction_hash)
            nonce_floor = lane.next_nonce
        record = att.affirmation
        payload = {"agent_id": record.agent_id, "identity_type": record.identity_type,
                   "declaration_version": record.declaration_version, "declaration_hash": record.declaration_hash,
                   "statement": AFFIRMATION_TEXT, "evidence_digest": record.evidence_digest,
                   "affirmed_at": int(aware(record.affirmed_at).timestamp())}
        att.status = "submitting"
        att.schema_uid = settings.v01_eas_schema_uid
        att.attempts += 1
        att.updated_at = utcnow()
        attempt = att.attempts

    try:
        result, release = _run(chain, record_id, attempt, payload, nonce_floor, variants, old_hash, old_raw)
    except AttestationUnavailable:
        raise
    except EasFeeCapExceeded:
        result, release = _pending("EAS_FEE_CAP_EXCEEDED", old_hash), not old_hash
    except Exception:
        LOG.warning("EAS recovery RPC or preparation unavailable for %s", record_id)
        result, release = _pending("EAS_RPC_UNAVAILABLE", old_hash), not old_hash

    with session_scope() as session:
        session.execute(update(Attestation).where(Attestation.affirmation_id == record_id)
                        .values(updated_at=Attestation.updated_at))
        att = session.get(Attestation, record_id)
        if att.attempts != attempt:
            raise AttestationUnavailable("Submission claim expired")
        if reverted and result["transaction_hash"] is None and att.error_code == "EAS_TRANSACTION_REVERTED":
            # Retain the known revert for the next automatic attempt.
            att.status = "failed"
        else:
            att.status = result["status"]
            att.error_code = result.get("error_code")
            att.transaction_hash = result.get("transaction_hash")
            att.uid = result.get("uid")
            att.attester = result.get("attester")
            att.block_number = result.get("block_number")
        att.updated_at = utcnow()
        error = result.get("error_code")
        if error and (result["status"] == "failed" or error == "EAS_FEE_CAP_EXCEEDED"):
            enqueue_alert(session, record_id, error)
        if release:
            lane = session.get(AttesterLane, (chain.chain_id, chain.sender))
            if lane and lane.affirmation_id == record_id:
                if lane.nonce is not None:
                    lane.next_nonce = max(lane.next_nonce or 0, lane.nonce + 1)
                lane.affirmation_id = None
                lane.nonce = None
    return result


def sweep_attestations() -> None:
    if not (settings.v01_eas_schema_uid and settings.attestor_private_key):
        return
    with session_scope() as session:
        records = session.scalars(select(Attestation.affirmation_id).where(
            Attestation.updated_at <= utcnow() - SWEEP_AFTER,
            (Attestation.status.in_(("pending", "submitting"))) |
            (Attestation.error_code == "EAS_TRANSACTION_REVERTED"),
        ).order_by(Attestation.updated_at).limit(25)).all()
    for record_id in records:
        try:
            process_attestation(record_id)
        except AttestationUnavailable:
            # Quarantine ambiguous historical rows so they cannot starve the queue.
            with session_scope() as session:
                session.execute(update(Attestation).where(
                    Attestation.affirmation_id == record_id,
                    Attestation.updated_at <= utcnow() - SWEEP_AFTER,
                ).values(updated_at=utcnow()))
        except Exception:
            LOG.exception("Unexpected error recovering attestation %s", record_id)
