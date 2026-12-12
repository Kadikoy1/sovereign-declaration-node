from __future__ import annotations

from typing import Any, Callable

from eth_abi import encode as abi_encode
from eth_account import Account
from web3 import Web3
from web3.exceptions import TransactionNotFound

from settings import settings

V01_EAS_SCHEMA = "string agentId,string identityType,string declarationVersion,bytes32 declarationHash,string statement,bytes32 evidenceDigest,uint64 affirmedAt,string verificationLevel"
SUPERSEDED_UNUSED_SCHEMA_UID = "0x49bfac24c4c280729c3e8d17838a2121e06710067e4968ef0b362482b1662f61"
EAS_ABI = [
    {"inputs":[{"components":[{"name":"schema","type":"bytes32"},{"components":[{"name":"recipient","type":"address"},{"name":"expirationTime","type":"uint64"},{"name":"revocable","type":"bool"},{"name":"refUID","type":"bytes32"},{"name":"data","type":"bytes"},{"name":"value","type":"uint256"}],"name":"data","type":"tuple"}],"name":"request","type":"tuple"}],"name":"attest","outputs":[{"name":"","type":"bytes32"}],"stateMutability":"payable","type":"function"},
    {"anonymous":False,"inputs":[{"indexed":True,"name":"recipient","type":"address"},{"indexed":True,"name":"attester","type":"address"},{"indexed":False,"name":"uid","type":"bytes32"},{"indexed":True,"name":"schemaUID","type":"bytes32"}],"name":"Attested","type":"event"},
]


def encode_evidence_data(data: dict[str, Any]) -> bytes:
    return abi_encode(
        ["string","string","string","bytes32","string","bytes32","uint64","string"],
        [data["agent_id"], data["identity_type"], data["declaration_version"],
         bytes.fromhex(data["declaration_hash"][2:]), data["statement"],
         bytes.fromhex(data["evidence_digest"][2:]), data["affirmed_at"], "AUTHENTICATED"],
    )


def _client() -> Web3:
    return Web3(Web3.HTTPProvider(settings.base_rpc_url, request_kwargs={"timeout": 30}))


def _receipt_result(w3: Web3, receipt: Any, tx_hash: str) -> dict[str, Any]:
    if receipt.status == 0:
        return {"status": "failed", "transaction_hash": tx_hash, "error_code": "EAS_TRANSACTION_REVERTED"}
    contract = w3.eth.contract(address=Web3.to_checksum_address(settings.eas_contract), abi=EAS_ABI)
    events = contract.events.Attested().process_receipt(receipt)
    if receipt.status != 1 or len(events) != 1:
        return {"status": "failed", "transaction_hash": tx_hash, "error_code": "EAS_RECEIPT_INVALID"}
    args = events[0]["args"]
    return {"status": "succeeded", "transaction_hash": tx_hash, "uid": args["uid"].hex(),
            "attester": args["attester"], "block_number": receipt.blockNumber}


def reconcile_evidence(tx_hash: str, raw_transaction: str | None) -> dict[str, Any]:
    w3 = _client()
    try:
        receipt = w3.eth.get_transaction_receipt(Web3.to_bytes(hexstr=tx_hash))
        return _receipt_result(w3, receipt, tx_hash)
    except TransactionNotFound:
        if raw_transaction:
            try:
                w3.eth.send_raw_transaction(Web3.to_bytes(hexstr=raw_transaction))
            except Exception:
                # The same bytes may already be pending or the RPC outcome may be unknown.
                return {"status": "pending", "transaction_hash": tx_hash, "error_code": "EAS_RECEIPT_UNAVAILABLE"}
        return {"status": "pending", "transaction_hash": tx_hash, "error_code": "EAS_RECEIPT_PENDING"}
    except Exception:
        return {"status": "pending", "transaction_hash": tx_hash, "error_code": "EAS_RECEIPT_UNAVAILABLE"}


def submit_evidence(data: dict[str, Any], record_transaction: Callable[[str, str], None]) -> dict[str, Any]:
    if not settings.v01_eas_schema_uid or not settings.attestor_private_key:
        return {"status": "pending", "error_code": "ATTESTER_NOT_CONFIGURED"}
    try:
        w3 = _client()
        account = Account.from_key(settings.attestor_private_key)
        contract = w3.eth.contract(address=Web3.to_checksum_address(settings.eas_contract), abi=EAS_ABI)
        request = (Web3.to_bytes(hexstr=settings.v01_eas_schema_uid),
                   ("0x0000000000000000000000000000000000000000", 0, True, b"\x00"*32,
                    encode_evidence_data(data), 0))
        attest = contract.functions.attest(request)
        tx = attest.build_transaction({
            "from": account.address, "nonce": w3.eth.get_transaction_count(account.address, "pending"),
            "chainId": settings.eas_chain_id, "gas": int(attest.estimate_gas({"from": account.address})*1.25),
            "maxFeePerGas": w3.eth.gas_price*2, "maxPriorityFeePerGas": w3.to_wei(0.001, "gwei"),
        })
        signed = account.sign_transaction(tx)
    except Exception:
        return {"status": "failed", "error_code": "EAS_PREPARATION_FAILED"}

    # Commit the hash before any network call that could broadcast a transaction.
    tx_hash = signed.hash.hex()
    record_transaction(tx_hash, signed.raw_transaction.hex())
    try:
        w3.eth.send_raw_transaction(signed.raw_transaction)
        receipt = w3.eth.wait_for_transaction_receipt(signed.hash, timeout=90)
        return _receipt_result(w3, receipt, tx_hash)
    except Exception:
        return {"status": "pending", "transaction_hash": tx_hash, "error_code": "EAS_RECEIPT_UNAVAILABLE"}
