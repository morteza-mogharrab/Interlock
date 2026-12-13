"""Temporal connection shared by the control plane and the worker (ADR 0006).

Workflow history holds the agent's conversation: document text, tool results, model
output. When ``INTERLOCK_TEMPORAL_PAYLOAD_KEY`` is set, every payload is encrypted with
AES-256-GCM before it leaves the process, so the Temporal server (and anyone with its
database) sees only ciphertext.
"""

from __future__ import annotations

import dataclasses
import os
from collections.abc import Sequence

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from temporalio.api.common.v1 import Payload
from temporalio.client import Client
from temporalio.converter import DataConverter, PayloadCodec

from interlock_core.config import Settings

WORKFLOW_NAME = "AgentRunWorkflow"
ASSESSMENT_WORKFLOW_NAME = "StatusAssessmentWorkflow"
APPROVAL_SIGNAL = "approval_decided"
_ENCODING = b"binary/interlock-aesgcm"


class AesGcmCodec(PayloadCodec):
    def __init__(self, key_hex: str) -> None:
        key = bytes.fromhex(key_hex)
        if len(key) != 32:
            raise ValueError("INTERLOCK_TEMPORAL_PAYLOAD_KEY must be 32 bytes, hex encoded")
        self._aead = AESGCM(key)

    async def encode(self, payloads: Sequence[Payload]) -> list[Payload]:
        out = []
        for p in payloads:
            nonce = os.urandom(12)
            sealed = self._aead.encrypt(nonce, p.SerializeToString(), None)
            out.append(Payload(metadata={"encoding": _ENCODING}, data=nonce + sealed))
        return out

    async def decode(self, payloads: Sequence[Payload]) -> list[Payload]:
        out = []
        for p in payloads:
            if p.metadata.get("encoding") != _ENCODING:
                out.append(p)
                continue
            plain = self._aead.decrypt(p.data[:12], p.data[12:], None)
            inner = Payload()
            inner.ParseFromString(plain)
            out.append(inner)
        return out


def data_converter(settings: Settings) -> DataConverter:
    if not settings.temporal_payload_key:
        return DataConverter.default
    return dataclasses.replace(
        DataConverter.default, payload_codec=AesGcmCodec(settings.temporal_payload_key)
    )


async def connect(settings: Settings) -> Client:
    if not settings.temporal_address:
        raise RuntimeError("durable runs need INTERLOCK_TEMPORAL_ADDRESS")
    if settings.temporal_api_key:
        # Temporal Cloud: API key over TLS (ADR 0022).
        return await Client.connect(
            settings.temporal_address,
            namespace=settings.temporal_namespace,
            data_converter=data_converter(settings),
            api_key=settings.temporal_api_key,
            tls=True,
        )
    return await Client.connect(
        settings.temporal_address,
        namespace=settings.temporal_namespace,
        data_converter=data_converter(settings),
        tls=settings.temporal_tls,
    )


def workflow_id(run_id: str) -> str:
    return f"run-{run_id}"
