from __future__ import annotations

from typing import Any

from eth_abi import encode as abi_encode
from eth_account import Account
from eth_account.typed_transactions import TypedTransaction
from hexbytes import HexBytes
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


class EasFeeCapExceeded(Exception):
    pass


class EasChain:
    def __init__(self) -> None:
        self.web3 = Web3(Web3.HTTPProvider(settings.base_rpc_url, request_kwargs={"timeout": 15}))
        self.account = Account.from_key(settings.attestor_private_key)
        self.sender = self.account.address.lower()
        self.chain_id = settings.eas_chain_id
        self.contract = self.web3.eth.contract(address=Web3.to_checksum_address(settings.eas_contract), abi=EAS_ABI)

    def validate_network(self) -> None:
        if self.web3.eth.chain_id != self.chain_id:
            raise RuntimeError("EAS RPC chain ID mismatch")

    def counts(self) -> tuple[int, int]:
        return (self.web3.eth.get_transaction_count(self.account.address, "latest"),
                self.web3.eth.get_transaction_count(self.account.address, "pending"))

    def finalized_nonce(self) -> int:
        return self.web3.eth.get_transaction_count(self.account.address, "finalized")

    def receipt(self, tx_hash: str) -> Any | None:
        try:
            return self.web3.eth.get_transaction_receipt(HexBytes(tx_hash))
        except TransactionNotFound:
            return None

    def receipt_result(self, receipt: Any, tx_hash: str) -> dict[str, Any]:
        if self.web3.eth.get_block(receipt.blockNumber).hash != receipt.blockHash:
            return {"status": "pending", "transaction_hash": tx_hash, "error_code": "EAS_RECEIPT_NONCANONICAL"}
        if receipt.blockNumber > self.web3.eth.get_block("finalized").number:
            return {"status": "pending", "transaction_hash": tx_hash, "error_code": "EAS_AWAITING_FINALITY"}
        if receipt.status == 0:
            return {"status": "failed", "transaction_hash": tx_hash, "error_code": "EAS_TRANSACTION_REVERTED"}
        events = [
            event for event in self.contract.events.Attested().process_receipt(receipt)
            if event["address"].lower() == self.contract.address.lower()
            and event["args"]["attester"].lower() == self.sender
            and event["args"]["schemaUID"] == HexBytes(settings.v01_eas_schema_uid)
        ]
        if receipt.status != 1 or len(events) != 1:
            return {"status": "failed", "transaction_hash": tx_hash, "error_code": "EAS_RECEIPT_INVALID"}
        args = events[0]["args"]
        return {"status": "succeeded", "transaction_hash": tx_hash, "uid": args["uid"].hex(),
                "attester": args["attester"], "block_number": receipt.blockNumber}

    def prepare(self, payload: dict[str, Any], nonce: int) -> tuple[str, str]:
        request = (HexBytes(settings.v01_eas_schema_uid),
                   ("0x0000000000000000000000000000000000000000", 0, True, bytes(32),
                    encode_evidence_data(payload), 0))
        tip = self.web3.to_wei(0.001, "gwei")
        attest = self.contract.functions.attest(request)
        tx = attest.build_transaction({
            "from": self.account.address, "nonce": nonce, "chainId": self.chain_id,
            "gas": int(attest.estimate_gas({"from": self.account.address}) * 1.25),
            "maxFeePerGas": self.web3.eth.gas_price * 2 + tip, "maxPriorityFeePerGas": tip,
        })
        return self._sign(tx)

    def decode(self, raw: str) -> dict[str, Any]:
        encoded = HexBytes(raw)
        tx = TypedTransaction.from_bytes(encoded).as_dict()
        if (Account.recover_transaction(encoded).lower() != self.sender
                or tx["chainId"] != self.chain_id
                or HexBytes(tx["to"]) != HexBytes(self.contract.address) or tx["type"] != 2):
            raise ValueError("Unexpected EAS transaction identity")
        return tx

    def replacement(self, raw: str) -> tuple[str, str]:
        tx = self.decode(raw)
        for field in ("v", "r", "s"):
            tx.pop(field)
        # Preserve nonce and calldata so at most one variant can execute.
        def bump(value: int) -> int:
            return max(value + 1, (value * 9 + 7) // 8)

        tip = bump(tx["maxPriorityFeePerGas"])
        tx["maxPriorityFeePerGas"] = tip
        tx["maxFeePerGas"] = max(bump(tx["maxFeePerGas"]), self.web3.eth.gas_price * 2 + tip)
        return self._sign(tx)

    def _sign(self, tx: dict[str, Any]) -> tuple[str, str]:
        if tx["maxFeePerGas"] > self.web3.to_wei(settings.eas_max_fee_gwei, "gwei"):
            raise EasFeeCapExceeded("EAS fee cap exceeded")
        signed = self.account.sign_transaction(tx)
        return signed.hash.hex(), signed.raw_transaction.hex()

    def broadcast(self, raw: str) -> None:
        self.web3.eth.send_raw_transaction(HexBytes(raw))
