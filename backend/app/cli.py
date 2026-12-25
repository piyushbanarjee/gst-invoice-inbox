"""Small administrative commands for a new GST Invoice Inbox installation."""

import argparse
import getpass

from sqlmodel import Session, select

from app.core.security import hash_password
from app.db.session import create_db_and_tables, engine
from app.models.entities import User, UserRole


def create_admin() -> int:
    create_db_and_tables()
    with Session(engine) as session:
        if session.exec(select(User)).first() is not None:
            print("Cannot bootstrap an administrator: the user table is not empty.")
            return 1

        email = input("Administrator email: ").strip().lower()
        full_name = input("Administrator name: ").strip()
        password = getpass.getpass("Password (10–72 UTF-8 bytes): ")
        confirmation = getpass.getpass("Confirm password: ")
        if not email or "@" not in email or not full_name:
            print("Enter a valid email address and a name.")
            return 2
        if password != confirmation:
            print("Passwords did not match.")
            return 2
        if len(password) < 10 or len(password.encode("utf-8")) > 72:
            print("Password must be 10 or more characters and at most 72 UTF-8 bytes.")
            return 2

        session.add(
            User(
                email=email,
                full_name=full_name,
                password_hash=hash_password(password),
                role=UserRole.ADMIN,
                is_active=True,
                must_change_password=False,
            )
        )
        session.commit()
    print("Administrator created.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    parser.add_argument("command", choices=("create-admin",))
    args = parser.parse_args()
    if args.command == "create-admin":
        return create_admin()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
