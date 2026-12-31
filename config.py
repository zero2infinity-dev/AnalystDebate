"""Reads config.ini. Whatever is filled in there wins over the same setting in the terminal."""
import configparser

import models

PROVIDERS = {
    "claude": None,
    "openai": "https://api.openai.com/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/",
    "nvidia": models.NVIDIA_URL,
    "ollama": "http://localhost:11434/v1",
}
SETTINGS = ("provider", "base_url", "model", "key", "sec_contact", "price_input", "price_output", "budget")


def read(path):
    """{setting: value} for the settings that are filled in. Errors never repeat a line, because it could hold the key."""
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string(path.read_text(encoding="utf-8-sig"))
        found = dict(parser["debate"])
    except (configparser.Error, KeyError, UnicodeDecodeError) as e:
        line = getattr(e, "lineno", None) or next((n for n, _ in getattr(e, "errors", [])), None)
        where = f"line {line} of {path.name}" if line else path.name
        raise RuntimeError(f"Could not read {where}. Compare it with config.example.ini.") from None
    unknown = sorted(set(found) - set(SETTINGS))
    if unknown:
        raise RuntimeError(f"{path.name} has settings the app doesn't know: {', '.join(unknown)}. It knows: {', '.join(SETTINGS)}.")
    # Text editors can add quotes, straight or curly.
    values = {name: value.strip().strip("\"'\u201c\u201d\u2018\u2019").strip() for name, value in found.items()}
    return {name: value for name, value in values.items() if value}


def apply(path, env):
    """Put the settings from `path` into `env`, where the rest of the app looks for them. No file, no change."""
    if not path.exists():
        return
    given = read(path)
    if "sec_contact" in given:
        env["SEC_CONTACT"] = given["sec_contact"]
    env.pop("DEBATE_BUDGET", None)
    if "budget" in given:
        env["DEBATE_BUDGET"] = given["budget"]
    if not set(given) - {"sec_contact", "budget"}:
        return
    provider = given.get("provider", "claude")
    base_url = provider if provider.startswith(("https://", "http://")) else PROVIDERS.get(provider.lower(), "")
    if "base_url" in given:
        if base_url is None:
            raise RuntimeError(f"{path.name}: base_url is for other providers. Leave it empty for claude.")
        base_url = given["base_url"]
        if not base_url.startswith(("https://", "http://")):
            raise RuntimeError(f"{path.name}: base_url must start with https://.")
    if base_url == "":
        raise RuntimeError(f"{path.name}: provider is {provider!r}. Use one of {', '.join(PROVIDERS)}, or fill in base_url.")
    key = given.get("key") or ("ollama" if provider.lower() == "ollama" else None)
    if base_url:
        for name, value in (("model", given.get("model")), ("key", key)):
            if not value:
                raise RuntimeError(f"{path.name}: fill in {name} for {provider}.")

    # Clear old terminal settings first, so that one provider's key is never sent to another.
    for name in ("BASE_URL", "MODEL", "API_KEY", "PRICE_INPUT", "PRICE_OUTPUT"):
        env.pop(f"DEBATE_{name}", None)
    new = {"DEBATE_BASE_URL": base_url, "DEBATE_MODEL": given.get("model"), "DEBATE_PRICE_INPUT": given.get("price_input"),
           "DEBATE_PRICE_OUTPUT": given.get("price_output"), "DEBATE_API_KEY" if base_url else "ANTHROPIC_API_KEY": key}
    env.update({name: value for name, value in new.items() if value})
    print(f"Using {given.get('model') or models.DEFAULT_MODEL} from {provider}, as set in {path.name}")
