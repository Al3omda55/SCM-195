import os
import sys
from datetime import datetime, timedelta, timezone
import jwt


def get_secret() -> str:
    secret = os.getenv("JWT_SECRET", "")
    if len(secret) < 16:
        print(
            "ERROR: Set JWT_SECRET environment variable first (at least 16 chars).",
            file=sys.stderr,
        )
        sys.exit(1)
    return secret


def create_token(
    sub: str,
    role: str,
    secret: str,
    issuer: str = "scm-195-auth",
    audience: str = "scm-195-api",
    expires_minutes: int = 60,
) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": sub,
        "role": role,
        "iss": issuer,
        "aud": audience,
        "iat": now,
        "exp": now + timedelta(minutes=expires_minutes),
    }
    return jwt.encode(payload, secret, algorithm="HS256")


if __name__ == "__main__":
    secret = get_secret()
    issuer = os.getenv("JWT_ISSUER", "scm-195-auth")
    audience = os.getenv("JWT_AUDIENCE", "scm-195-api")

    user_token = create_token("student-194", "user", secret, issuer, audience, 120)
    admin_token = create_token("admin-195", "admin", secret, issuer, audience, 120)
    expired_token = create_token("student-194", "admin", secret, issuer, audience, -10)
    bad_sig_token = create_token("student-194", "admin", "wrong-secret-key-123456", issuer, audience, 60)

    print("=== VALID USER TOKEN (role=user) ===")
    print(user_token)
    print("\n=== VALID ADMIN TOKEN (role=admin) ===")
    print(admin_token)
    print("\n=== EXPIRED TOKEN ===")
    print(expired_token)
    print("\n=== INVALID SIGNATURE TOKEN ===")
    print(bad_sig_token)