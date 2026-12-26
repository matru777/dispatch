from uuid import uuid4

from app.core.auth import PASSWORD_HASHER, auth_settings, issue_token
from app.core.db import connect


def disposable_account_headers(role, record_id):
    """Create a role-linked identity in an experiment's disposable database."""
    with connect() as connection:
        (account_id,) = connection.execute(
            """
            INSERT INTO user_accounts (email, password_hash, role, customer_id, restaurant_id, delivery_partner_id)
            VALUES (%s, %s, %s, %s, %s, %s) RETURNING id
            """,
            (f"experiment-{uuid4().hex}@example.com", PASSWORD_HASHER.hash(uuid4().hex), role,
             record_id if role == "CUSTOMER" else None, record_id if role == "RESTAURANT" else None,
             record_id if role == "DELIVERY_PARTNER" else None),
        ).fetchone()
    token, _ = issue_token(auth_settings(), account_id)
    return {"Authorization": f"Bearer {token}"}
