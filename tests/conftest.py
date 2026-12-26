import os

# Unit tests never touch a real service; live tests read the real .env themselves
for name in ("SESSION_SECRET", "PLATFORM_SHARED_SECRET", "ORG_CREDENTIAL_SECRET"):
    os.environ.setdefault(name, name.lower() + "-for-unit-tests-only-0123456789")
