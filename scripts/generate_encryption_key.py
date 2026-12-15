"""One-time setup tool: print a fresh Fernet key for PII_ENCRYPTION_KEY.

Usage:  python scripts/generate_encryption_key.py
Then paste the printed line into your local .env (which is gitignored).

This script only prints the key; it never writes it to disk. Keep the key safe:
if it is lost, the encrypted emails cannot be recovered; if it changes, the
database must be rebuilt.
"""
from cryptography.fernet import Fernet


def main() -> None:
    key = Fernet.generate_key().decode("ascii")
    print("Add this line to your .env file (do NOT commit .env or share the key in chat):\n")
    print(f"PII_ENCRYPTION_KEY={key}")


if __name__ == "__main__":
    main()
