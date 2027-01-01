"""One optional Serper reserve for explicit credit exhaustion only."""
import logging

import requests


_BASE = "https://google.serper.dev"
_exhausted_primary = None


def _candidates(settings, primary):
    # Explicit client overrides must never draw from another account's reserve.
    backup = settings.get("serper_api_key_backup") if primary == settings.get("serper_api_key") else None
    if not primary or not backup or primary == backup:
        return [("primary", primary)]
    if _exhausted_primary == primary:
        return [("backup", backup)]
    return [("primary", primary), ("backup", backup)]


def _switch(primary):
    global _exhausted_primary
    _exhausted_primary = primary
    logging.getLogger("mafc").warning("Serper 主密钥额度不足，本进程切换到备用密钥。")


def _out_of_credits(response):
    if response.status_code not in (400, 402):
        return False
    try:
        body = response.json()
    except ValueError:
        return False
    message = body.get("message") if isinstance(body, dict) else None
    return isinstance(message, str) and message.strip().lower().rstrip(".") in {
        "not enough credits", "insufficient credits", "no credits left",
    }


def post(settings, primary, endpoint, **kwargs):
    """Replay once only if Serper explicitly refused to execute for lack of credits."""
    if endpoint not in {"search", "images", "news", "places", "lens"}:
        raise ValueError("Unsupported Serper endpoint")
    candidates = _candidates(settings, primary)
    for role, key in candidates:
        response = requests.post(f"{_BASE}/{endpoint}", allow_redirects=False,
                                 headers={"X-API-KEY": key, "Content-Type": "application/json"}, **kwargs)
        if not _out_of_credits(response):
            return response
        if role == "primary" and len(candidates) > 1:
            _switch(primary)
    raise requests.HTTPError("Serper 检索额度不足，没有可用的备用额度。")


def balance(settings):
    """Return the active balance and a non-secret label for the batch checkpoint."""
    primary = settings["serper_api_key"]
    candidates = _candidates(settings, primary)
    for role, key in candidates:
        response = requests.get(f"{_BASE}/account", headers={"X-API-KEY": key},
                                timeout=20, allow_redirects=False)
        response.raise_for_status()
        if response.status_code != 200:
            raise RuntimeError("Unexpected Serper account response")
        credits = int(response.json()["balance"])
        if credits > 0:
            return credits, role
        if role == "primary" and len(candidates) > 1:
            _switch(primary)
    raise RuntimeError("No Serper credits")
