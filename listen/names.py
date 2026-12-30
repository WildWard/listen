"""Labels that are not a species or genus, and how to recognise them."""
UNKNOWN = "Unknown (not in library)"
NOT_A_BAT = "Not a bat"
_NOISE_WORDS = {"not a bat", "no bat", "noise", "noises", "insect", "insects", "cricket", "crickets", "cicada", "cicadas", "katydid",
                "katydids", "rain", "wind", "electronic noise", "electrical noise", "interference", "no id noise", "nem denevér", "zaj",
                "rovar", "eső"}


def clean(label: str | None) -> str | None:
    """A typed label, tidied. Words for noise all become the one 'Not a bat' label."""
    label = " ".join((label or "").split()) or None
    return NOT_A_BAT if label and label.lower() in _NOISE_WORDS else label


def is_noise(label: str | None) -> bool:
    return label == NOT_A_BAT


def is_taxon(label: str | None) -> bool:
    """True for a species or genus name: the only labels that may leave Listen as an identification."""
    return bool(label) and not is_noise(label) and not label.lower().startswith("unknown")


def genus(label: str) -> str:
    """The first word of a binomial. 'Unknown' and 'Not a bat' stand for themselves."""
    return label.split()[0] if is_taxon(label) else label
