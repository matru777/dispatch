import os
import secrets


os.environ.setdefault("AUTH_JWT_SECRET", secrets.token_urlsafe(32))
