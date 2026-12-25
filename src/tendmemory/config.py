"""Store configuration, module toggles and loosening (docs/MODULES.md section 1).

The effective configuration lives in config.yaml. A change is classified by
comparing the configuration it would produce with the current one. Only a
change that can be positively identified as adding protection, or as touching
nothing but feature modules, applies at once. Anything else, including any
difference this module does not know how to rank, is loosening: it is written
as a pending request and takes effect only when a person confirms it
(decision 42). Pending requests are stored beside the effective values and
never read as configuration.
"""
from __future__ import annotations

import copy

from . import SPEC_VERSION

PROFILES = ("minimal", "standard", "strict")
PROFILE_RANK = {"minimal": 0, "standard": 1, "strict": 2}

# docs/MODULES.md section 3: name -> (kind, depends on)
MODULES = {
    "authority": ("safety", ()),
    "source-registry": ("safety", ("authority",)),
    "remote-readers": ("feature", ("source-registry",)),
    "sensitive-sidecar": ("safety", ()),
    "subject-registry": ("safety", ()),
    "shared-scope": ("risk", ("authority",)),
    "access-inheritance": ("safety", ()),
    "import-restore": ("feature", ()),
    "model-reviewers": ("risk", ("authority",)),
    "scheduled-passes": ("risk", ()),
    "hybrid-index": ("feature", ()),
    "extra-curators": ("feature", ()),
    "cost-ledger": ("feature", ()),
    "mcp-server": ("feature", ()),
    "ui": ("feature", ()),
    "db-backend": ("feature", ("access-inheritance",)),
    "read-receipts": ("feature", ()),
    "ci": ("feature", ()),
    "dependencies": ("feature", ()),
    "context-drift": ("feature", ("source-registry",)),
    "abstain-notices": ("risk", ()),
    "eval-adapters": ("feature", ()),
    "ablation": ("feature", ("read-receipts",)),
}

_STANDARD = (
    "authority", "source-registry", "remote-readers", "sensitive-sidecar", "import-restore",
    "read-receipts", "cost-ledger", "mcp-server", "ui",
)
PRESETS = {
    "minimal": (),
    "standard": _STANDARD,
    "strict": _STANDARD + ("subject-registry", "access-inheritance"),
}

# Modules whose behaviour this version of the kernel provides. Every other
# module that is on is listed by lint and doctor as on but not provided, so
# that being on is never mistaken for being enforced.
PROVIDED = ("authority", "source-registry", "remote-readers", "ci", "context-drift", "sensitive-sidecar",
            "extra-curators", "ui", "mcp-server", "read-receipts", "dependencies", "subject-registry",
            "import-restore", "cost-ledger", "access-inheritance", "hybrid-index")

# The extra-curators module's curators, each toggled on its own (MODULES
# section 14). Every one is off in every preset.
CURATORS = ("contradiction", "pattern", "lineage")
CURATORS_BUILT = ("contradiction", "pattern", "lineage")
DEFAULT_CURATORS = {name: False for name in CURATORS}

# The pass budget (DESIGN section 12): records reviewed, source reads and
# proposals per pass, and a token cap on what a pass hands a runtime's model.
DEFAULT_CURATION = {"records": 40, "source_reads": 60, "proposals": 20, "tokens": 20000}
_CAPS = tuple(DEFAULT_CURATION)
# The old accept_floor setting became inert. Keep the CLI spelling but
# persist new opt-ins under a distinct key so an upgrade cannot activate it.
_OPTIONAL_CURATION = {"flag_only_floor"}


def without_retired(config):
    """The configuration as loaded, without unusable legacy curation values."""
    if isinstance(config, dict) and isinstance(config.get("curation"), dict):
        curation_map = {k: v for k, v in config["curation"].items() if k != "accept_floor"}
        config = dict(config, curation=curation_map)
    return config

VOLATILITY = ("static", "slow", "fast")
CONSEQUENCE = ("low", "medium", "high")
# Days from capture to review.next_review. Starting values, like every
# default in DESIGN section 12. Shorter for faster change and higher cost.
DEFAULT_REVIEW_DAYS = {
    "static": {"low": 365, "medium": 180, "high": 90},
    "slow": {"low": 90, "medium": 60, "high": 30},
    "fast": {"low": 30, "medium": 14, "high": 7},
}

IMPORT_MODES = ("propose", "active_labeled")
WRITERS = ("one", "several")
SCOPE_LEVELS = ("private", "project")


class ConfigError(ValueError):
    pass


def preset_modules(profile: str) -> dict:
    on = set(PRESETS[profile])
    return {name: name in on for name in MODULES}


def default_config(profile="standard", scope_level="private", scope_name="owner",
                   principal="owner", writers="one", source_root=None) -> dict:
    if profile not in PROFILES:
        raise ConfigError("unknown profile: %s" % profile)
    if scope_level not in SCOPE_LEVELS:
        raise ConfigError("unknown scope level: %s" % scope_level)
    if writers not in WRITERS:
        raise ConfigError("writers must be one of %s" % ", ".join(WRITERS))
    config = {
        "spec_version": SPEC_VERSION,
        "profile": profile,
        "scope": {"level": scope_level, "name": scope_name},
        "principal": principal,
        "writers": writers,
        "import": {"mode": "propose"},
        "modules": preset_modules(profile),
        "review_days": copy.deepcopy(DEFAULT_REVIEW_DAYS),
        "curation": dict(DEFAULT_CURATION),
        "curators": dict(DEFAULT_CURATORS),
        "pending": [],
    }
    if source_root is not None:
        if not isinstance(source_root, str) or not source_root.strip():
            raise ConfigError("source_root must be a path")
        config["source_root"] = source_root
    return config


def shape_problems(config) -> list:
    """Why a loaded config.yaml cannot be run on. Empty when its shape is sound."""
    if not isinstance(config, dict):
        return ["config.yaml is not a mapping"]
    problems = []
    if config.get("profile") not in PROFILES:
        problems.append("unknown profile")
    scope = config.get("scope")
    if not (isinstance(scope, dict) and scope.get("level") in SCOPE_LEVELS and isinstance(scope.get("name"), str)):
        problems.append("scope must have a known level and a name")
    if not isinstance(config.get("principal"), str):
        problems.append("principal must be a string")
    if config.get("writers") not in WRITERS:
        problems.append("unknown writers value")
    if not (isinstance(config.get("import"), dict) and config["import"].get("mode") in IMPORT_MODES):
        problems.append("unknown import.mode")
    mods = config.get("modules")
    if not (isinstance(mods, dict) and set(mods) == set(MODULES) and all(isinstance(v, bool) for v in mods.values())):
        problems.append("modules must list every module as true or false")
    days = config.get("review_days")
    if not (isinstance(days, dict) and all(
            isinstance(days.get(v), dict) and all(
                isinstance(days[v].get(c), int) and not isinstance(days[v].get(c), bool) and days[v][c] >= 1
                for c in CONSEQUENCE) for v in VOLATILITY)):
        problems.append("review_days must give whole days for every volatility and consequence")
    if not isinstance(config.get("pending", []), list):
        problems.append("pending must be a list")
    root = config.get("source_root")
    if root is not None and not (isinstance(root, str) and root.strip()):
        problems.append("source_root must be a path")
    problems += _curation_problems(config)
    for key in (REGISTRY_KEY, SUBJECT_KEY):
        digest = config.get(key)
        if digest is not None and not _is_digest(digest):
            problems.append("%s must be a sha256 hex digest" % key)
    if not isinstance(config.get(CHAT_KEY, False), bool):
        problems.append("chat_approval must be true or false")
    if config.get(ORIGIN_KEY, None) not in (None, EVAL_ORIGIN):
        problems.append("origin, when present, is %s" % EVAL_ORIGIN)
    return problems


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _curation_problems(config: dict) -> list:
    """Both keys are optional: a store written before them runs on the defaults."""
    problems = []
    if "curation" in config:
        c = config["curation"]
        if not (isinstance(c, dict) and set(c) - _OPTIONAL_CURATION == set(DEFAULT_CURATION)
                and all(_is_int(c[k]) and c[k] >= 1 for k in _CAPS)
                and ("flag_only_floor" not in c or accept_floor(config) > 0)):
            problems.append("curation must give whole-number records, source_reads, proposals and tokens "
                            "of at least 1")
    if "curators" in config:
        c = config["curators"]
        if not (isinstance(c, dict) and set(c) == set(CURATORS) and all(isinstance(v, bool) for v in c.values())):
            problems.append("curators must list contradiction, pattern and lineage as true or false")
    return problems


def chat_approval(config) -> bool:
    """Whether a line typed in the chat may record a review decision
    (DESIGN decision 56). Absent is off, and only true itself is on."""
    return config.get(CHAT_KEY) is True


def accept_floor(config):
    value = config.get("curation", {}).get("flag_only_floor")
    return value if type(value) in (float, int) and 0 < value <= 1 else 0


def curation(config: dict) -> dict:
    """The pass budget in force: each stored cap that is a whole number of at
    least 1. Missing caps use their defaults. A malformed explicit cap
    cannot silently raise a previously restricted budget."""
    c = config.get("curation") if isinstance(config, dict) else None
    c = c if isinstance(c, dict) else {}
    caps = dict(DEFAULT_CURATION)
    for key in _CAPS:
        if key in c:
            caps[key] = c[key] if _is_int(c[key]) and c[key] >= 1 else 1
    return caps


def curators(config: dict) -> dict:
    """The per-curator toggles in force: stored, or all off when absent."""
    c = config.get("curators") if isinstance(config, dict) else None
    return dict(c) if isinstance(c, dict) and set(c) == set(CURATORS) else dict(DEFAULT_CURATORS)


def curator_enabled(config: dict, name: str) -> bool:
    """An extra curator runs only with the module on and its own toggle on."""
    return bool(config["modules"].get("extra-curators")) and curators(config).get(name) is True


# The digest of the store's sources.yaml a person approved (docs/MODULES.md
# section 5: the registry decides what counts as ground truth, so adding or
# changing an entry needs a person). Any change to it needs a person.
REGISTRY_KEY = "source_registry_sha256"
SUBJECT_KEY = "subject_registry_sha256"

# A store made by the eval support module to hold a fixture (choice 65). Set
# only at init, by that module; no config change or accepted hand edit can
# add, change or drop it, and an unapproved config.yaml never carries it.
ORIGIN_KEY = "origin"
CHAT_KEY = "chat_approval"
EVAL_ORIGIN = "eval-fixture"


def _is_digest(value) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def safest(config) -> dict:
    """The safest value of every field, for a configuration nobody approved.

    The strict preset (every safety module on, every risk module off),
    import.mode propose, captures through the inbox, and the shorter of each
    review interval. Only the scope and principal names are kept from the
    file, because they name the store rather than protect it. No source_root
    is kept: an unapproved one could point read-time checks at any tree, so
    every source reads as unverifiable until a person accepts the file.
    """
    out = default_config("strict", writers="several")
    if not isinstance(config, dict):
        return out
    scope = config.get("scope")
    if isinstance(scope, dict) and scope.get("level") in SCOPE_LEVELS and isinstance(scope.get("name"), str):
        out["scope"] = {"level": scope["level"], "name": scope["name"]}
    if isinstance(config.get("principal"), str):
        out["principal"] = config["principal"]
    days = config.get("review_days")
    if isinstance(days, dict):
        for v in VOLATILITY:
            for c in CONSEQUENCE:
                given = days.get(v, {}).get(c) if isinstance(days.get(v), dict) else None
                if isinstance(given, int) and not isinstance(given, bool) and given >= 1:
                    out["review_days"][v][c] = min(given, out["review_days"][v][c])
    return out


def effective(config: dict) -> dict:
    """The configuration without the pending list."""
    return {k: v for k, v in config.items() if k != "pending"}


def check_dependencies(modules: dict) -> list:
    """Messages for every module that is on while something it needs is off."""
    problems = []
    for name, on in modules.items():
        if on:
            for dep in MODULES[name][1]:
                if not modules.get(dep):
                    problems.append("%s needs %s" % (name, dep))
    return problems


def _dependents(modules: dict, name: str) -> list:
    return sorted(m for m, on in modules.items() if on and name in MODULES[m][1])


def _closure(name: str) -> list:
    out, todo = [], [name]
    while todo:
        n = todo.pop()
        if n not in out:
            out.append(n)
            todo.extend(MODULES[n][1])
    return out


def _parse_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    v = str(value).strip().lower()
    if v in ("on", "true", "yes", "1"):
        return True
    if v in ("off", "false", "no", "0"):
        return False
    raise ConfigError("expected on or off, got %r" % (value,))


def apply_change(config: dict, key: str, value) -> tuple:
    """Return (new effective config, notes). Raises ConfigError if refused.

    Turning a module on turns on what it depends on, and the notes list them.
    Turning one off is refused while a module that depends on it is on.
    """
    new = copy.deepcopy(effective(config))
    notes = []
    if key == "profile":
        if value not in PROFILES:
            raise ConfigError("unknown profile: %s" % value)
        new["profile"] = value
        new["modules"] = preset_modules(value)
    elif key.startswith("modules."):
        name = key[len("modules."):]
        if name not in MODULES:
            raise ConfigError("unknown module: %s" % name)
        on = _parse_bool(value)
        if on:
            for dep in _closure(name):
                if not new["modules"].get(dep):
                    if dep != name:
                        notes.append("also turns on %s, which %s depends on" % (dep, name))
                    new["modules"][dep] = True
        else:
            deps = _dependents(new["modules"], name)
            if deps:
                raise ConfigError(
                    "cannot turn %s off while %s depends on it" % (name, ", ".join(deps))
                )
            new["modules"][name] = False
    elif key == "import.mode":
        if value not in IMPORT_MODES:
            raise ConfigError("import.mode must be one of %s" % ", ".join(IMPORT_MODES))
        new["import"]["mode"] = value
    elif key == "writers":
        if value not in WRITERS:
            raise ConfigError("writers must be one of %s" % ", ".join(WRITERS))
        new["writers"] = value
    elif key.startswith("review_days."):
        parts = key.split(".")
        if len(parts) != 3 or parts[1] not in VOLATILITY or parts[2] not in CONSEQUENCE:
            raise ConfigError("review_days keys are review_days.<volatility>.<consequence>")
        try:
            days = int(value)
        except (TypeError, ValueError):
            raise ConfigError("review_days values are whole days") from None
        if days < 1:
            raise ConfigError("review_days values are at least 1")
        new["review_days"][parts[1]][parts[2]] = days
    elif key.startswith("curators."):
        name = key[len("curators."):]
        if name not in CURATORS:
            raise ConfigError("unknown curator: %s" % name)
        on = _parse_bool(value)
        if on and name not in CURATORS_BUILT:
            raise ConfigError("the %s curator is not provided by this version" % name)
        new["curators"] = curators(new)
        new["curators"][name] = on
        if on and not new["modules"].get("extra-curators"):
            notes.append("also turns on extra-curators, which the %s curator runs in" % name)
            new["modules"]["extra-curators"] = True
    elif key == "curation.accept_floor":
        try:
            floor = float(value)
        except (ValueError, TypeError, OverflowError):
            floor = -1
        if isinstance(value, bool) or not 0 <= floor <= 1:
            raise ConfigError("curation.accept_floor is a fraction from 0 to 1")
        new.setdefault("curation", dict(DEFAULT_CURATION))
        if floor:
            new["curation"]["flag_only_floor"] = floor
        else:
            new["curation"].pop("flag_only_floor", None)
    elif key.startswith("curation."):
        name = key[len("curation."):]
        if name not in DEFAULT_CURATION:
            raise ConfigError("curation keys are %s" % ", ".join("curation." + k for k in DEFAULT_CURATION))
        new.setdefault("curation", dict(DEFAULT_CURATION))
        try:
            n = int(value)
        except (TypeError, ValueError):
            raise ConfigError("curation.%s is a whole number" % name) from None
        if n < 1:
            raise ConfigError("curation.%s is at least 1" % name)
        new["curation"][name] = n
    elif key in (REGISTRY_KEY, SUBJECT_KEY):
        if value is None or str(value).strip().lower() in ("", "none", "null"):
            new.pop(key, None)
        elif _is_digest(str(value).strip()):
            if key == SUBJECT_KEY and not new["modules"].get("subject-registry"):
                raise ConfigError("enable modules.subject-registry before requesting a subject registry")
            new[key] = str(value).strip()
        else:
            raise ConfigError("%s must be a sha256 hex digest" % key)
    elif key == CHAT_KEY:
        if _parse_bool(value):
            new[CHAT_KEY] = True
        else:
            new.pop(CHAT_KEY, None)
    elif key == "source_root":
        if value is None or str(value).strip().lower() in ("", "none", "null"):
            new.pop("source_root", None)
        else:
            new["source_root"] = str(value)
    else:
        raise ConfigError("not a settable key: %s" % key)
    problems = check_dependencies(new["modules"])
    if not new["modules"].get("extra-curators"):
        problems += ["%s curator needs extra-curators" % n for n, on in curators(new).items() if on]
    if problems:
        raise ConfigError("dependency check failed: " + "; ".join(problems))
    return new, notes


def loosening_reasons(old: dict, new: dict) -> list:
    """Why going from old to new lowers protection. Empty means it does not.

    Fail closed: any difference not positively ranked below is a reason.
    """
    old, new = effective(old), effective(new)
    reasons = []
    if PROFILE_RANK[new["profile"]] < PROFILE_RANK[old["profile"]]:
        reasons.append("moves to the looser profile %s" % new["profile"])
    for name, (kind, _) in MODULES.items():
        was, now = bool(old["modules"].get(name)), bool(new["modules"].get(name))
        if was and not now and kind == "safety":
            reasons.append("turns the safety module %s off" % name)
        if now and not was and kind == "risk":
            reasons.append("turns the risk module %s on" % name)
    if old["import"]["mode"] != "active_labeled" and new["import"]["mode"] == "active_labeled":
        reasons.append("sets import.mode to active_labeled")
    if old["writers"] == "several" and new["writers"] == "one":
        reasons.append("lets captures skip the inbox")
    for vol in VOLATILITY:
        for con in CONSEQUENCE:
            if new["review_days"][vol][con] > old["review_days"][vol][con]:
                reasons.append("lengthens review_days.%s.%s" % (vol, con))
    # The pass budget: a higher cap lets more through a pass, so it needs a
    # person. The curators are feature toggles either way. Absent keys are
    # compared as their defaults.
    if chat_approval(new) and not chat_approval(old):
        reasons.append("lets a line typed in the chat record a review decision")
    if accept_floor(new) < accept_floor(old):
        reasons.append("lowers curation.accept_floor")
    was, now = curation(old), curation(new)
    for k in _CAPS:
        if now[k] > was[k]:
            reasons.append("raises curation.%s" % k)
    known = {"spec_version", "profile", "scope", "principal", "writers", "import", "modules", "review_days",
             "source_root", "curation", "curators", REGISTRY_KEY, SUBJECT_KEY, CHAT_KEY}
    for k in set(old) | set(new):
        if k not in known and old.get(k) != new.get(k):
            reasons.append("changes %s, which has no protection ranking" % k)
    # source_root decides which tree read-time checks and renewal read, so a
    # change to it can turn a record verified or renew its review date. Any
    # change to it needs a person.
    # The registry digest decides which locations can make a source a system
    # of record, so any change to it needs a person too.
    for k in ("spec_version", "scope", "principal", "source_root", REGISTRY_KEY, SUBJECT_KEY):
        if old.get(k) != new.get(k):
            reasons.append("changes %s" % k)
    return reasons


def protections_off(config: dict) -> list:
    mods = config["modules"]
    return sorted(n for n, (kind, _) in MODULES.items() if kind == "safety" and not mods.get(n))


def risks_on(config: dict) -> list:
    out = sorted(n for n, (kind, _) in MODULES.items() if kind == "risk" and config["modules"].get(n))
    if config["import"]["mode"] == "active_labeled":
        out.append("import.mode=active_labeled")
    if chat_approval(config):
        out.append(CHAT_KEY)
    return out


def on_but_not_provided(config: dict) -> list:
    return sorted(n for n, on in config["modules"].items() if on and n not in PROVIDED)


def get_key(config: dict, key: str):
    value = dict(effective(config), **{CHAT_KEY: chat_approval(config)})
    for part in key.split("."):
        if not isinstance(value, dict) or part not in value:
            raise ConfigError("no such key: %s" % key)
        value = value[part]
    return value
