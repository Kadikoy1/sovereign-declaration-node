from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import datetime as dt
from threading import Event

import pytest
from sqlalchemy import update
from storage import Attestation, AttestationTransaction, session_scope, utcnow
from auth import canonical_json
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import attestations
from test_protocol import b64, consider_ed


class FakeChain:
    sender = "0x" + "11" * 20
    chain_id = 84532

    def __init__(self):
        self.nonce = 5
        self.receipts = {}
        self.prepared = []
        self.broadcasts = []
        self.reject_broadcast = False

    def validate_network(self):
        pass

    def counts(self):
        return self.nonce, self.nonce

    def finalized_nonce(self):
        return self.nonce

    def prepare(self, payload, nonce):
        self.prepared.append((payload["evidence_digest"], nonce))
        return f"{nonce:064x}", f"{nonce:02x}"

    def receipt(self, tx_hash):
        return self.receipts.get(tx_hash)

    def receipt_result(self, receipt, tx_hash):
        return {"transaction_hash": tx_hash, **receipt}

    def replacement(self, raw):
        return "a" * 64, raw + "01"

    def broadcast(self, raw):
        self.broadcasts.append(raw)
        if self.reject_broadcast:
            raise ValueError("replacement underpriced")


@pytest.fixture
def chain(monkeypatch):
    chain = FakeChain()
    monkeypatch.setattr(attestations, "EasChain", lambda: chain)
    return chain


def enable_chain(monkeypatch):
    monkeypatch.setattr(attestations, "settings", replace(
        attestations.settings, v01_eas_schema_uid="0x" + "aa" * 32, attestor_private_key="mock",
    ))


def affirm(client, agent):
    key = Ed25519PrivateKey.generate()
    challenge, public = consider_ed(client, key, agent)
    payload = challenge["canonical_payload"]
    response = client.post("/api/affirm", json={
        "payload": payload, "signature_scheme": "ED25519_RFC8785",
        "public_key_or_wallet": public, "signature": b64(key.sign(canonical_json(payload))),
    })
    assert response.status_code == 201
    return response.json()["affirmation_id"]


def age_record(record_id, **values):
    with session_scope() as session:
        session.execute(update(Attestation).where(Attestation.affirmation_id == record_id).values(
            updated_at=utcnow() - dt.timedelta(minutes=15), **values,
        ))


def test_attester_lane_serializes_different_affirmations(client, monkeypatch, chain):
    first = affirm(client, "did:test:nonce-first")
    second = affirm(client, "did:test:nonce-second")
    enable_chain(monkeypatch)
    started, release = Event(), Event()
    prepare = chain.prepare

    def gated_prepare(payload, nonce):
        started.set()
        assert release.wait(5)
        return prepare(payload, nonce)

    monkeypatch.setattr(chain, "prepare", gated_prepare)
    with ThreadPoolExecutor() as pool:
        submission = pool.submit(attestations.process_attestation, first)
        try:
            assert started.wait(5)
            assert attestations.process_attestation(first)["error_code"] == "EAS_SUBMISSION_IN_PROGRESS"
            assert attestations.process_attestation(second)["error_code"] == "EAS_ATTESTER_BUSY"
        finally:
            release.set()
        original = submission.result()["transaction_hash"]

    chain.receipts[original] = {"status": "succeeded", "uid": "b" * 64}
    assert attestations.process_attestation(first)["status"] == "succeeded"
    assert attestations.process_attestation(second)["error_code"] == "EAS_ATTESTER_EXTERNAL_PENDING"
    chain.nonce += 1
    attestations.process_attestation(second)
    assert [nonce for _, nonce in chain.prepared] == [5, 6]


def test_underpriced_replacement_keeps_nonce_and_tracks_original(client, monkeypatch, chain):
    record_id = affirm(client, "did:test:replacement")
    # Keep test state separate from other mocked attester lanes and hashes.
    chain.sender = "0x" + "22" * 20
    chain.nonce = 10
    enable_chain(monkeypatch)
    chain.reject_broadcast = True
    pending = attestations.process_attestation(record_id)
    assert pending["error_code"] == "EAS_RECEIPT_UNAVAILABLE"
    original = pending["transaction_hash"]
    with session_scope() as session:
        session.get(AttestationTransaction, original).created_at = utcnow() - dt.timedelta(minutes=15)

    chain.reject_broadcast = False
    replacement = attestations.process_attestation(record_id)
    assert replacement["transaction_hash"] != original
    with session_scope() as session:
        assert session.get(AttestationTransaction, replacement["transaction_hash"]).nonce == 10
    chain.receipts[original] = {"status": "succeeded", "uid": "c" * 64}
    assert attestations.process_attestation(record_id)["transaction_hash"] == original
    assert chain.broadcasts == ["0a", "0a01"]
    assert len(chain.prepared) == 1


def test_nonce_advance_without_receipt_requires_manual_reconciliation(client, monkeypatch, chain):
    record_id = affirm(client, "did:test:missing-receipt")
    chain.sender = "0x" + "33" * 20
    chain.nonce = 20
    enable_chain(monkeypatch)
    attestations.process_attestation(record_id)
    chain.nonce += 1
    result = attestations.process_attestation(record_id)
    assert result["error_code"] == "EAS_NONCE_RECONCILIATION_REQUIRED"
    with pytest.raises(attestations.AttestationUnavailable):
        attestations.process_attestation(record_id)
    assert len(chain.prepared) == len(chain.broadcasts) == 1


def test_sweep_recovers_expired_claim_and_persisted_transaction(client, monkeypatch, chain):
    record_id = affirm(client, "did:test:recovery")
    chain.sender = "0x" + "44" * 20
    chain.nonce = 30
    enable_chain(monkeypatch)
    age_record(record_id, status="submitting", attempts=1)
    attestations.sweep_attestations()
    with session_scope() as session:
        tx_hash = session.get(Attestation, record_id).transaction_hash
        assert session.get(AttestationTransaction, tx_hash).raw_transaction == "1e"
    age_record(record_id, status="submitting")
    chain.receipts[tx_hash] = {"status": "succeeded", "uid": "d" * 64}
    attestations.sweep_attestations()
    assert attestations.process_attestation(record_id)["status"] == "succeeded"
    assert chain.broadcasts == ["1e"]


def test_retry_requires_operator_token(client, monkeypatch):
    import main

    record_id = affirm(client, "did:test:operator")
    route = f"/api/admin/attestations/{record_id}/retry"
    assert client.post(route).status_code == 503
    monkeypatch.setattr(main, "settings", replace(main.settings, attestation_retry_token="test-operator"))
    assert client.post(route).status_code == 401
    assert client.post(route, headers={"Authorization": "Bearer test-operator"}).status_code == 200


def test_replacement_preserves_signed_nonce_and_call_data(monkeypatch):
    from types import SimpleNamespace

    from eth_account import Account
    from web3 import Web3
    import eas

    monkeypatch.setattr(eas, "settings", replace(
        eas.settings, attestor_private_key=Account.create().key.hex(),
    ))
    chain = eas.EasChain()
    chain.web3 = SimpleNamespace(
        eth=SimpleNamespace(gas_price=2000000), to_wei=Web3.to_wei,
    )
    tx = {
        "type": 2, "chainId": chain.chain_id, "nonce": 17, "to": chain.contract.address,
        "value": 0, "data": "0x1234", "gas": 120000, "accessList": [],
        "maxFeePerGas": 1000000, "maxPriorityFeePerGas": 100000,
    }
    initial_hash, initial_raw = chain._sign(tx)
    replacement_hash, replacement_raw = chain.replacement(initial_raw)
    assert initial_hash != replacement_hash
    first = chain.decode(initial_raw)
    replacement = chain.decode(replacement_raw)
    for field in ("nonce", "chainId", "to", "value", "data", "gas", "accessList"):
        assert first[field] == replacement[field]
    assert replacement["maxFeePerGas"] > first["maxFeePerGas"]
    assert replacement["maxPriorityFeePerGas"] > first["maxPriorityFeePerGas"]


def test_finalized_revert_allows_fresh_nonce(client, monkeypatch, chain):
    record_id = affirm(client, "did:test:revert")
    chain.sender = "0x" + "55" * 20
    chain.nonce = 40
    enable_chain(monkeypatch)
    original = attestations.process_attestation(record_id)["transaction_hash"]
    chain.receipts[original] = {"status": "pending", "error_code": "EAS_AWAITING_FINALITY"}
    assert attestations.process_attestation(record_id)["status"] == "pending"
    assert len(chain.prepared) == 1
    chain.receipts[original] = {"status": "failed", "error_code": "EAS_TRANSACTION_REVERTED"}
    chain.nonce = 41
    assert attestations.process_attestation(record_id)["error_code"] == "EAS_TRANSACTION_REVERTED"
    attestations.process_attestation(record_id)
    assert [nonce for _, nonce in chain.prepared] == [40, 41]


def test_inclusion_advances_allocation_without_ending_finality_tracking(client, monkeypatch, chain):
    first = affirm(client, "did:test:included")
    second = affirm(client, "did:test:after-inclusion")
    chain.sender = "0x" + "66" * 20
    chain.nonce = 50
    enable_chain(monkeypatch)
    original = attestations.process_attestation(first)["transaction_hash"]
    chain.receipts[original] = {"status": "pending", "error_code": "EAS_AWAITING_FINALITY"}
    chain.nonce = 51
    assert attestations.process_attestation(first)["status"] == "pending"
    next_hash = attestations.process_attestation(second)["transaction_hash"]
    assert next_hash != original
    assert [nonce for _, nonce in chain.prepared] == [50, 51]

    # Simulate a non-finalized reorg while the later nonce owns the allocation.
    del chain.receipts[original]
    chain.nonce = 50
    with session_scope() as session:
        session.get(AttestationTransaction, original).created_at = utcnow() - dt.timedelta(minutes=15)
    monkeypatch.setattr(chain, "replacement", lambda raw: ("e" * 64, raw + "01"))
    replacement = attestations.process_attestation(first)
    with session_scope() as session:
        assert session.get(AttestationTransaction, replacement["transaction_hash"]).nonce == 50
        assert session.get(AttestationTransaction, next_hash).nonce == 51
    assert [nonce for _, nonce in chain.prepared] == [50, 51]


def test_fee_cap_alert_is_durable_and_delivered_once(client, monkeypatch, chain):
    import attestation_alerts
    from eas import EasFeeCapExceeded
    from storage import AttestationAlert

    record_id = affirm(client, "did:test:fee-cap-alert")
    chain.sender = "0x" + "77" * 20
    chain.nonce = 60
    enable_chain(monkeypatch)

    def blocked(*args):
        raise EasFeeCapExceeded()

    monkeypatch.setattr(chain, "prepare", blocked)
    for _ in range(2):
        assert attestations.process_attestation(record_id)["error_code"] == "EAS_FEE_CAP_EXCEEDED"
    alert_id = f"{record_id}:EAS_FEE_CAP_EXCEEDED"
    with session_scope() as session:
        assert session.get(AttestationAlert, alert_id).delivered_at is None

    monkeypatch.setattr(attestation_alerts, "settings", replace(
        attestation_alerts.settings, attestation_alert_url="https://alerts.example/test",
    ))
    successes = []

    def relay(alert):
        if alert.id == alert_id:
            successes.append(alert.id)

    monkeypatch.setattr(attestation_alerts, "send_alert", relay)
    monkeypatch.setattr(attestation_alerts, "send_heartbeat", lambda beat: None)
    attestation_alerts.deliver_alerts()
    attestation_alerts.deliver_alerts()
    assert successes == [alert_id]


def test_unresolved_alert_uses_age_and_is_deduplicated(client, monkeypatch):
    import attestation_alerts
    from storage import Affirmation, AttestationAlert

    old = affirm(client, "did:test:overdue")
    young = affirm(client, "did:test:not-yet-overdue")
    done = affirm(client, "did:test:old-succeeded")
    now = utcnow()
    with session_scope() as session:
        for identifier in (old, done):
            session.get(Affirmation, identifier).affirmed_at = now - dt.timedelta(hours=3)
        session.get(Attestation, done).status = "succeeded"
    for _ in range(2):
        attestation_alerts.enqueue_overdue_attestations(now)
    with session_scope() as session:
        suffix = attestation_alerts.OVERDUE
        assert session.get(AttestationAlert, f"{old}:{suffix}")
        assert not session.get(AttestationAlert, f"{young}:{suffix}")
        assert not session.get(AttestationAlert, f"{done}:{suffix}")


def test_heartbeat_detects_missed_delivery_and_retries(client, monkeypatch):
    import attestation_alerts
    import main

    now = utcnow().replace(hour=3, minute=0, second=0, microsecond=0) - dt.timedelta(days=5)
    monkeypatch.setattr(attestation_alerts, "utcnow", lambda: now)
    monkeypatch.setattr(main, "utcnow", lambda: now)
    monkeypatch.setattr(main, "settings", replace(
        main.settings, attestation_retry_token="op", attestation_health_token="health",
    ))
    monkeypatch.setattr(attestation_alerts, "settings", replace(
        attestation_alerts.settings, attestation_alert_url="https://alerts.example/health",
    ))
    sent = []
    def heartbeat(event):
        sent.append(event.id)
        if len(sent) == 1:
            raise OSError("temporary failure")

    monkeypatch.setattr(attestation_alerts, "send_heartbeat", heartbeat)
    monkeypatch.setattr(attestation_alerts, "send_alert", lambda event: None)
    headers = {"Authorization": "Bearer op"}
    path = "/api/admin/attestations/alert-health"
    assert client.get(path).status_code == 401
    attestation_alerts.deliver_alerts()
    assert client.get(path, headers=headers).status_code == 503
    attestation_alerts.deliver_alerts()
    assert len(sent) == 1
    now += dt.timedelta(minutes=11)
    attestation_alerts.deliver_alerts()
    response = client.get(path, headers=headers)
    assert response.status_code == 200 and response.json()["status"] == "ok"
    health_headers = {"Authorization": "Bearer health"}
    assert client.get(path, headers=health_headers).status_code == 200
    assert client.post("/api/admin/attestations/example/retry", headers=health_headers).status_code == 401
    assert sent[0] == sent[1]
    now += dt.timedelta(days=1)
    assert client.get(path, headers=headers).status_code == 503


def test_agentmail_transport_uses_same_idempotency_key(monkeypatch):
    import json
    import attestation_alerts

    monkeypatch.setattr(attestation_alerts, "settings", replace(
        attestation_alerts.settings, agentmail_api_key="test-key",
        attestation_alert_sender="ops@agentmail.to", attestation_alert_recipient="operator@example.test",
    ))
    requests = []

    class Receiver:
        status = 200

        def open(self, request, timeout):
            requests.append(request)
            if len(requests) == 1:
                raise OSError("receiver temporarily unavailable")
            return self

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    receiver = Receiver()
    monkeypatch.setattr(attestation_alerts.urllib.request, "build_opener", lambda *_: receiver)
    payload = {"event": "attestation.heartbeat", "network": "base-sepolia"}
    with pytest.raises(OSError):
        attestation_alerts.post_event("heartbeat:2026-12-12", payload)
    attestation_alerts.post_event("heartbeat:2026-12-12", payload)
    first, retry = requests
    assert first.full_url == retry.full_url == "https://api.agentmail.to/v0/inboxes/ops%40agentmail.to/messages/send"
    import re
    header = first.get_header("Idempotency-key")
    assert re.fullmatch(r"sa-[0-9a-f]{64}", header)
    assert header == retry.get_header("Idempotency-key")
    monkeypatch.setattr(attestation_alerts, "settings", replace(
        attestation_alerts.settings, public_base_url="https://other-environment.test",
    ))
    attestation_alerts.post_event("heartbeat:2026-12-12", payload)
    assert requests[-1].get_header("Idempotency-key") != header
    assert json.loads(first.data) == json.loads(retry.data)
    assert json.loads(retry.data)["to"] == ["operator@example.test"]
