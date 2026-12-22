"""Reviewed AGY selectors. Never turn a native thread into a different provider."""
import json
import subprocess

from .llm import LLMError

STANDARD = ("low", "medium", "high")
EXTENDED = (*STANDARD, "xhigh")
MODELS = {
    "gemini-4-neon": EXTENDED,
    "gemini-4-carbon": STANDARD,
    "gemini-4-hydrogen": EXTENDED,
    "gemini-helium": EXTENDED,
    "claude-opus-5-5": STANDARD,
    "claude-sonnet-5-5": STANDARD,
}


def selector(model, effort):
    if not isinstance(model, str) or effort not in MODELS.get(model, ()):
        raise LLMError("Unsupported AGY model/effort pair; see docs/native.md", "config")
    return f"{model}-{effort}"


def fetch(agy):
    """Read subscription availability without starting or resuming a conversation."""
    try:
        result = subprocess.run([agy.command, "usage", "--json"], cwd=agy.home,
                                env={"HOME": str(agy.home), "LANG": "C.UTF-8",
                                     "PATH": f"{agy.home}/bin:/usr/local/bin:/usr/bin:/bin"},
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, check=True, timeout=15, umask=0o077)
        data = json.loads(result.stdout)
        if data["status"] != "SUCCESS":
            raise ValueError
        return data['response'] if isinstance(data['response'],str) else None
    except (OSError, subprocess.SubprocessError, KeyError, ValueError, TypeError, AttributeError):
        return None


def quota(agy):
    from .agy_meter import parse, GROUPS
    pools = parse(fetch(agy))
    return {label: any(w['remaining'] is not None for w in pools[key].values()) and
            all(w['remaining'] != 0 for w in pools[key].values())
            for label,key in GROUPS.items() if key in pools}


def resolve(agy, route):
    model, effort = route["model"], route.get("effort") or "medium"
    selector(model, effort)
    pools = quota(agy)
    if model.startswith("claude-"):
        if pools.get("Claude and GPT models"):
            return model, effort, ""
        reason = "exhausted" if "Claude and GPT models" in pools else "unavailable"
        note = f"Partner quota {reason}; using configured Gemini for this turn."
        model, effort = agy.model, agy.effort
    else:
        note = ""
    if not pools.get("Gemini Models"):
        raise LLMError("Gemini quota exhausted or unavailable; waiting before native execution", "quota")
    return model, effort, note