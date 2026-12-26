import argparse
import sys
from getpass import getpass

from psycopg.errors import ForeignKeyViolation, UniqueViolation
from pydantic import EmailStr, TypeAdapter, ValidationError

from app.core.auth import PASSWORD_HASHER
from app.core.db import connect


def main() -> None:
    parser = argparse.ArgumentParser(description="Link a Dispatch account from a trusted local terminal")
    parser.add_argument("role", choices=("CUSTOMER", "RESTAURANT", "DELIVERY_PARTNER", "ADMIN"))
    parser.add_argument("email")
    parser.add_argument("--record-id", type=int, help="existing business record ID, except for ADMIN")
    args = parser.parse_args()
    if args.role == "ADMIN" and args.record_id is not None:
        parser.error("ADMIN accounts have no business record")
    if args.role != "ADMIN" and (args.record_id is None or args.record_id <= 0 or args.record_id > 2**63 - 1):
        parser.error("Use --record-id with a valid existing record ID")
    try:
        email = TypeAdapter(EmailStr).validate_python(args.email).lower()
    except ValidationError:
        parser.error("Provide a valid email address")
    if not sys.stdin.isatty():
        parser.error("Run provisioning in an interactive terminal")
    password = getpass("Account password: ")
    if not 12 <= len(password) <= 128 or password != getpass("Confirm password: "):
        parser.error("Passwords must match and contain 12 to 128 characters")
    encoded = PASSWORD_HASHER.hash(password)
    try:
        with connect() as connection:
            connection.execute(
                """
                INSERT INTO user_accounts (
                    email, password_hash, role, customer_id, restaurant_id, delivery_partner_id
                )
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (email, encoded, args.role, args.record_id if args.role == "CUSTOMER" else None,
                 args.record_id if args.role == "RESTAURANT" else None,
                 args.record_id if args.role == "DELIVERY_PARTNER" else None),
            )
    except (UniqueViolation, ForeignKeyViolation):
        parser.error("Email or business record already linked, or business record missing")
    print(f"Created {args.role} account.")


if __name__ == "__main__":
    main()
