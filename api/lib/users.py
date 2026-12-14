from api.models import AppUser

from .serial import iso


def safe_user(u: AppUser) -> dict:
    """Everything except password/MFA secrets (Express pickSafeUser)."""
    return {
        "id": u.id,
        "email": u.email,
        "firstName": u.first_name,
        "lastName": u.last_name,
        "profileImageUrl": u.profile_image_url,
        "signature": u.signature,
        "position": u.position,
        "mfaEnabled": u.mfa_enabled,
        "role": u.role,
        "createdAt": iso(u.created_at),
        "updatedAt": iso(u.updated_at),
    }


def resolve_prepared_by(user, requested=None):
    """
    Who an invoice/debit note is "prepared by", plus their position and a
    snapshot of their signature URL.

    - No name sent  -> logged-in user's name, position and signature.
    - Name sent     -> that name. Logged-in user's details if it is them;
                       else the one platform user with that exact full name;
                       none (name only) if no match or several matches.
    """
    own = user.full_name if user else ""
    name = (requested or "").strip() or own
    if not name:
        return {"prepared_by": None, "prepared_by_position": None, "prepared_by_signature": None}

    if user and name.lower() == own.lower():
        return {
            "prepared_by": name,
            "prepared_by_position": user.position,
            "prepared_by_signature": user.signature,
        }

    target = name.lower()
    matches = [
        u
        for u in AppUser.objects.only("first_name", "last_name", "email", "signature", "position")
        if " ".join(p for p in [u.first_name, u.last_name] if p).strip().lower() == target
    ][:2]
    one = matches[0] if len(matches) == 1 else None
    return {
        "prepared_by": name,
        "prepared_by_position": one.position if one else None,
        "prepared_by_signature": one.signature if one else None,
    }
