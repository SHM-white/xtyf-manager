"""Read the original tavern scrypt format until the first internal login."""
import hmac

from werkzeug.security import check_password_hash

from modules.association import server


def check_member_password(stored, password):
    if not stored.startswith("guild-scrypt$"):
        return check_password_hash(stored, password)
    _, salt, digest = stored.split("$")
    return hmac.compare_digest(server.password_hash(password, salt), digest)
