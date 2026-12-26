from uuid import uuid4

from app.core.auth import PASSWORD_HASHER, auth_settings, issue_token
from app.core.db import connect


TEST_PASSWORD_HASH = PASSWORD_HASHER.hash(uuid4().hex)


def account_headers(account_id):
    token, _ = issue_token(auth_settings(), account_id)
    return {"Authorization": f"Bearer {token}"}


def create_account(role, record_id=None):
    with connect() as connection:
        account_id = connection.execute(
            """
            INSERT INTO user_accounts (email, password_hash, role, customer_id, restaurant_id, delivery_partner_id)
            VALUES (%s, %s, %s, %s, %s, %s) RETURNING id
            """,
            (f"fixture-{uuid4().hex}@example.com", TEST_PASSWORD_HASH, role,
             record_id if role == "CUSTOMER" else None, record_id if role == "RESTAURANT" else None,
             record_id if role == "DELIVERY_PARTNER" else None),
        ).fetchone()[0]
    return account_id, account_headers(account_id)


def delete_account(account_id):
    with connect() as connection:
        connection.execute("DELETE FROM user_accounts WHERE id = %s", (account_id,))
