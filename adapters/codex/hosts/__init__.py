"""Explicit host allowlist. Policy selects data, never an executable or module path."""

import re

from . import codex

LEGACY = {"host": "codex", "provider": "openai", "model": None}
TOKEN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_./:-]{0,127}\Z")
PROVIDERS = {
    "codex": {"openai"},
    "claude": {"anthropic"},
    "hermes": {"zai", "loopback"},
}


def valid_profile(profile):
    if not isinstance(profile, dict) or profile.keys() != {"host", "provider", "model"}:
        raise ValueError("invalid runtime profile fields")
    if (
        not all(isinstance(profile[k], str) for k in ("host", "provider"))
        or profile["host"] not in PROVIDERS
        or profile["provider"] not in PROVIDERS[profile["host"]]
    ):
        raise ValueError("unsupported host/provider pair")
    model = profile["model"]
    if model is None and profile["host"] == "codex":
        return
    if not isinstance(model, str) or not TOKEN.fullmatch(model) or ".." in model:
        raise ValueError("explicit valid model required for this host")


def validate(runtime, principals):
    if not isinstance(runtime, dict) or runtime.keys() != {
        "profiles",
        "roles",
        "grants",
    }:
        raise ValueError("invalid runtime routing configuration")
    profiles = runtime["profiles"]
    if not isinstance(profiles, dict) or not 1 <= len(profiles) <= 16:
        raise ValueError("configure between one and sixteen named profiles")
    for name, profile in profiles.items():
        if not re.fullmatch("[a-z][a-z0-9-]{0,62}", name):
            raise ValueError("invalid profile name")
        valid_profile(profile)
    if (
        not isinstance(runtime["roles"], dict)
        or runtime["roles"].keys() != {"plan", "review"}
        or set(runtime["roles"].values()) - profiles.keys()
    ):
        raise ValueError("plan and review must select configured profiles")
    grants = runtime["grants"]
    if not isinstance(grants, dict) or grants.keys() - principals.keys():
        raise ValueError("unknown runtime principal")
    for permitted in grants.values():
        if type(permitted) is not list or set(permitted) - profiles.keys():
            raise ValueError("invalid profile grant")


def select(policy, principal, role):
    if "runtime" not in policy:
        return "codex-default", LEGACY.copy()
    runtime = policy["runtime"]
    validate(runtime, policy["principals"])
    name = runtime["roles"][role]
    if name not in runtime["grants"].get(principal, []):
        raise ValueError("principal lacks permission to route this project to " + name)
    return name, runtime["profiles"][name]


def adapter(host):
    if host == "codex":
        return codex
    if host == "claude":
        from . import claude

        return claude
    if host == "hermes":
        from . import hermes

        return hermes
    raise ValueError("unsupported host")
