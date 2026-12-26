"""Creates an administrator of the portal from the server. Usage: python scripts/create_admin.py <username>"""
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from api.routes_admin import create_account

if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    try:
        create_account(sys.argv[1], getpass.getpass("Password (10 characters or more): "), None, "", "admin")
    except Exception as error:
        raise SystemExit(f"Not created: {error}")
    print("Administrator created")
