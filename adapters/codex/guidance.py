"""Load bounded, content-pinned text from the operator's installed Home bundle."""

from hashlib import sha256
from pathlib import Path


def role_guidance(bundle, routes, states, role):
    guidance = {}
    for feature, roles in routes.items():
        if feature not in states:
            raise ValueError("unknown guidance feature: " + feature)
        if states[feature] != "enabled" or role not in roles:
            continue
        entry = roles[role]
        root = bundle.resolve(strict=True)
        path = (root / entry["path"]).resolve(strict=True)
        if not path.is_relative_to(root) or path.name != "SKILL.md":
            raise ValueError("guidance must be an installed skill")
        with path.open("rb") as stream:
            content = stream.read(16385)
        digest = sha256(content).hexdigest()
        if len(content) > 16384 or not content or digest != entry["sha256"]:
            raise ValueError("installed skill differs from its registration")
        guidance[feature] = {
            "skill": path.parent.name,
            "sha256": digest,
            "instructions": content.decode("utf-8"),
        }
    return guidance
