"""Room filter vocabulary and normalization policies."""

PROGRESSION_FILTER_ORDER = ("normal", "progression", "useful", "trap")
PROGRESSION_FILTER_LABELS = {
    "normal": "Normal",
    "progression": "Progression",
    "useful": "Useful",
    "trap": "Trap",
}
PROGRESSION_FILTER_ALIASES = {"0": "normal", "1": "progression", "2": "useful", "4": "trap"}
COLLECTED_SLOT_MATCH_MODES = ("finder", "receiver", "both")
MAX_SPHERE_FILTER = 2147483647
LOGIC_FILTERS = ("all", "in", "out")


def normalize_logic_filter(value: object, *, admin: bool) -> str:
    if value == "in" or (admin and value == "out"):
        return str(value)
    return "all"


def parse_sphere_filter(raw_value: str) -> int | None:
    """Parse an optional sphere filter within the database integer range."""
    if not isinstance(raw_value, str) or len(raw_value) > 32:
        raise ValueError("Invalid sphere filter.")
    clean = raw_value.strip()
    if not clean:
        return None
    if not clean.isascii() or not clean.isdigit():
        raise ValueError("Invalid sphere filter.")
    value = int(clean)
    if value > MAX_SPHERE_FILTER:
        raise ValueError("Invalid sphere filter.")
    return value


def normalize_progression_values(raw_value: object, *, reject_unknown: bool = False) -> list[str] | None:
    """Normalize UI selections or reject unsupported textual query categories."""
    if not reject_unknown:
        if not isinstance(raw_value, list):
            return []
        values = [str(value) for value in raw_value]
    else:
        values = raw_value
    normalized: set[str] = set()
    for value in values:
        clean = (value or "").strip().lower()
        if not clean:
            continue
        mapped = PROGRESSION_FILTER_ALIASES.get(clean, clean)
        if mapped in PROGRESSION_FILTER_ORDER:
            normalized.add(mapped)
        elif reject_unknown and not clean.isdigit():
            return None
    return [value for value in PROGRESSION_FILTER_ORDER if value in normalized]


def normalize_slot_match(raw_value: object) -> str:
    normalized = str(raw_value or "").strip().lower()
    if normalized == "sender":
        return "finder"
    return normalized if normalized in COLLECTED_SLOT_MATCH_MODES else "both"
