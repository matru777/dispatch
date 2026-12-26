import json
from dataclasses import dataclass
from hashlib import sha256

from psycopg import AsyncCursor
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb
from pydantic import BaseModel


KeyScope = tuple[int, str, str]
CREATED = 201


@dataclass(frozen=True)
class SavedResponse:
    body: DictRow
    status: int


class IdempotencyError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


async def reserve_or_replay(
    cursor: AsyncCursor[DictRow], scope: KeyScope, request_inputs: dict,
) -> SavedResponse | None:
    fingerprint = sha256(json.dumps(request_inputs, sort_keys=True).encode()).hexdigest()
    # A competing insert waits for the owner to commit or roll back.
    await cursor.execute(
        """
        INSERT INTO api_idempotency (customer_id, operation, idempotency_key, request_fingerprint)
        SELECT id, %s, %s, %s
        FROM customers
        WHERE id = %s
        ON CONFLICT (customer_id, operation, idempotency_key) DO NOTHING
        RETURNING customer_id
        """,
        (scope[1], scope[2], fingerprint, scope[0]),
    )
    if await cursor.fetchone() is not None:
        return None

    # A fresh statement sees the committed winner under READ COMMITTED.
    await cursor.execute(
        """
        SELECT request_fingerprint, response_body, response_status
        FROM api_idempotency
        WHERE customer_id = %s AND operation = %s AND idempotency_key = %s
        """,
        scope,
    )
    saved = await cursor.fetchone()
    if saved is None:
        raise IdempotencyError(404, "Customer not found")
    if saved["request_fingerprint"] != fingerprint:
        raise IdempotencyError(409, "Idempotency-Key was already used for a different request")
    return SavedResponse(saved["response_body"], saved["response_status"])


async def save_response(
    cursor: AsyncCursor[DictRow], scope: KeyScope, response: BaseModel,
) -> None:
    await cursor.execute(
        """
        UPDATE api_idempotency
        SET response_body = %s, response_status = %s
        WHERE customer_id = %s AND operation = %s AND idempotency_key = %s
        """,
        (Jsonb(response.model_dump(mode="json")), CREATED, *scope),
    )


async def discard_reservation(cursor: AsyncCursor[DictRow], scope: KeyScope) -> None:
    await cursor.execute(
        """
        DELETE FROM api_idempotency
        WHERE customer_id = %s AND operation = %s AND idempotency_key = %s
        """,
        scope,
    )
