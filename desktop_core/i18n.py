"""GUI language selection and UTF-8 translation catalogs."""
import ctypes
import json
import locale
from functools import lru_cache
from importlib.resources import files
from .settings import read_setting


LANGUAGES = {"zh-CN": "简体中文", "zh-TW": "繁體中文", "en": "English", "ru": "Русский", "fr": "Français"}
CHOICES = ("auto", *LANGUAGES)


def match_language(tag):
    parts = tag.split(".")[0].replace("_", "-").lower().split("-")
    if parts[0] == "zh":
        if "hant" in parts or ("hans" not in parts and set(parts) & {"tw", "hk", "mo"}):
            return "zh-TW"
        return "zh-CN"
    return parts[0] if parts[0] in LANGUAGES else "en"


def system_language():
    try:
        kernel = ctypes.windll.kernel32
        tag = ctypes.create_unicode_buffer(85)
        if kernel.LCIDToLocaleName(kernel.GetUserDefaultUILanguage(), tag, len(tag), 0):
            return match_language(tag.value)
    except AttributeError:
        pass
    return match_language(locale.getlocale()[0] or "en")


def preferred_language():
    preference = read_setting("language")
    return preference if preference in LANGUAGES else system_language()


@lru_cache(maxsize=len(LANGUAGES))
def catalog(language):
    path = files("desktop_core").joinpath("locales").joinpath(language + ".json")
    return json.loads(path.read_text(encoding="utf-8"))
