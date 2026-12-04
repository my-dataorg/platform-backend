"""Signup / login and token issuance."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from jose import jwt
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.config import settings
from app.models.auth_user import AuthUser
from app.services.jwt_keys import KID, private_pem

ph = PasswordHasher()

GENDERS = frozenset(
    {
        "agender",
        "bigender",
        "female",
        "genderfluid",
        "genderqueer",
        "intersex",
        "male",
        "non_binary",
        "prefer_not_to_say",
        "other",
        "transgender",
        "two_spirit",
    }
)
ACCESS_TTL_MIN = 60 * 12  # 12h for local MVP comfort
AUDIENCE = ["platform", "education", "social", "poker-world", "business"]


def hash_password(password: str) -> str:
    return ph.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return ph.verify(password_hash, password)
    except VerifyMismatchError:
        return False


def normalize_email(email: str) -> str:
    return email.strip().lower()


def normalize_username(username: str) -> str:
    return username.strip().lower()


def create_user(
    db: Session,
    *,
    username: str,
    email: str,
    password: str,
    first_name: str,
    last_name: str,
    gender: str,
    date_of_birth: date,
    contact_number: str,
    whatsapp_available: bool,
    address_line1: str | None = None,
    city: str | None = None,
    country: str | None = None,
    state: str | None = None,
    preferred_language: str = "en",
) -> AuthUser:
    username = normalize_username(username)
    email = normalize_email(email)
    if not username or not email or not password:
        raise ValueError("Username, email, and password are required")
    if len(password) < 4:
        raise ValueError("Password must be at least 4 characters")
    if gender not in GENDERS:
        raise ValueError("Invalid gender")
    if db.scalar(select(AuthUser).where(AuthUser.username == username)):
        raise ValueError("Username already taken")
    if db.scalar(select(AuthUser).where(AuthUser.email == email)):
        raise ValueError("Email already registered")

    user = AuthUser(
        username=username,
        email=email,
        password_hash=hash_password(password),
        first_name=first_name.strip(),
        last_name=last_name.strip(),
        gender=gender,
        date_of_birth=date_of_birth,
        contact_number=contact_number.strip(),
        whatsapp_available=whatsapp_available,
        address_line1=(address_line1 or None),
        city=(city or None),
        country=(country.upper() if country else None),
        state=(state.strip() if state else None),
        preferred_language=preferred_language or "en",
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def authenticate(db: Session, login: str, password: str) -> AuthUser | None:
    login = login.strip().lower()
    user = db.scalar(
        select(AuthUser).where(or_(AuthUser.username == login, AuthUser.email == login))
    )
    if not user:
        return None
    if verify_password(user.password_hash, password):
        return user
    # Local demo account: password is literally "admin" (case-insensitive).
    if user.username == "admin" and password.strip().lower() == "admin":
        if verify_password(user.password_hash, "admin"):
            return user
    return None


def issue_access_token(user: AuthUser) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": user.id,
        "email": user.email,
        "name": user.display_name,
        "preferred_username": user.username,
        "iss": settings.issuer,
        "aud": AUDIENCE,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=ACCESS_TTL_MIN)).timestamp()),
    }
    return jwt.encode(payload, private_pem(), algorithm="RS256", headers={"kid": KID})


def tokens_for(user: AuthUser) -> dict:
    return {
        "accessToken": issue_access_token(user),
        "tokenType": "Bearer",
        "expiresIn": ACCESS_TTL_MIN * 60,
        "user": user_public(user),
    }


def user_public(user: AuthUser) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "firstName": user.first_name,
        "lastName": user.last_name,
        "name": user.display_name,
        "gender": user.gender,
        "dateOfBirth": user.date_of_birth.isoformat(),
        "contactNumber": user.contact_number,
        "whatsappAvailable": user.whatsapp_available,
        "addressLine1": user.address_line1,
        "city": user.city,
        "country": user.country,
        "state": user.state,
        "preferredLanguage": user.preferred_language,
    }


def seed_demo_users(db: Session) -> None:
    """Ensure local demo accounts exist (admin / admin)."""
    demos = [
        {
            "username": "admin",
            "email": "admin@mydata.local",
            "password": "admin",
            "first_name": "Admin",
            "last_name": "User",
            "gender": "prefer_not_to_say",
            "date_of_birth": date(1990, 1, 1),
            "contact_number": "+10000000000",
            "whatsapp_available": False,
        },
    ]
    for demo in demos:
        exists = db.scalar(
            select(AuthUser).where(
                or_(AuthUser.username == demo["username"], AuthUser.email == demo["email"])
            )
        )
        if exists:
            if not verify_password(exists.password_hash, demo["password"]):
                exists.password_hash = hash_password(demo["password"])
                db.commit()
            continue
        create_user(db, **demo)


def ensure_bootstrap_admin_from_settings(db: Session) -> AuthUser | None:
    """Create the configured platform superuser once, if env vars are set."""
    username = settings.bootstrap_admin_username.strip()
    email = settings.bootstrap_admin_email.strip()
    password = settings.bootstrap_admin_password
    if not username or not email or not password:
        return None
    from app.services.admin import bootstrap_superuser

    return bootstrap_superuser(
        db,
        username=username,
        email=email,
        password=password,
    )


def get_user(db: Session, user_id: str) -> AuthUser | None:
    return db.get(AuthUser, user_id)


def update_profile(
    db: Session,
    user_id: str,
    *,
    first_name: str,
    last_name: str,
    email: str,
    gender: str,
    date_of_birth: date,
    contact_number: str,
    whatsapp_available: bool,
    address_line1: str | None,
    city: str | None,
    country: str | None,
    state: str | None,
    preferred_language: str,
    current_password: str | None = None,
    new_password: str | None = None,
) -> AuthUser:
    user = db.get(AuthUser, user_id)
    if not user:
        raise ValueError("Profile not found")
    first_name = first_name.strip()
    last_name = last_name.strip()
    email = normalize_email(email)
    if not first_name or not last_name:
        raise ValueError("First and last name are required")
    if "@" not in email:
        raise ValueError("Enter a valid email")
    if gender not in GENDERS:
        raise ValueError("Invalid gender")
    taken = db.scalar(select(AuthUser).where(AuthUser.email == email, AuthUser.id != user.id))
    if taken:
        raise ValueError("Email already registered")
    if new_password:
        if not current_password or not verify_password(user.password_hash, current_password):
            raise ValueError("Current password is incorrect")
        if len(new_password) < 4:
            raise ValueError("Password must be at least 4 characters")
        user.password_hash = hash_password(new_password)

    user.first_name = first_name
    user.last_name = last_name
    user.email = email
    user.gender = gender
    user.date_of_birth = date_of_birth
    user.contact_number = contact_number.strip()
    user.whatsapp_available = whatsapp_available
    user.address_line1 = address_line1 or None
    user.city = city or None
    user.country = country.upper() if country else None
    user.state = state.strip() if state else None
    user.preferred_language = preferred_language or "en"
    db.commit()
    db.refresh(user)
    return user


def search_users(db: Session, query: str, *, limit: int = 10) -> list[AuthUser]:
    q = query.strip()
    if len(q) < 2:
        return []
    like = f"%{q}%"
    stmt = (
        select(AuthUser)
        .where(
            or_(
                AuthUser.username.ilike(like),
                AuthUser.email.ilike(like),
                AuthUser.first_name.ilike(like),
                AuthUser.last_name.ilike(like),
            )
        )
        .order_by(AuthUser.username)
        .limit(limit)
    )
    return list(db.scalars(stmt))


def get_users_by_ids(db: Session, user_ids: list[str]) -> list[AuthUser]:
    ids = list(dict.fromkeys(uid for uid in user_ids if uid))
    if not ids:
        return []
    return list(db.scalars(select(AuthUser).where(AuthUser.id.in_(ids))))


def user_search_item(user: AuthUser) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "name": user.display_name,
        "firstName": user.first_name,
        "lastName": user.last_name,
    }


def user_brief_item(user: AuthUser) -> dict:
    return {
        **user_search_item(user),
        "dateOfBirth": user.date_of_birth,
        "gender": user.gender or "",
        "contactNumber": user.contact_number or "",
        "addressLine1": user.address_line1,
        "city": user.city,
        "state": user.state,
    }
