"""Labels that are not a species or genus, and how to recognise them."""
import re
import unicodedata
from pathlib import Path

UNKNOWN = "Unknown (not in library)"
NOT_A_BAT = "Not a bat"
_NOISE_WORDS = {"not a bat", "no bat", "noise", "noises", "insect", "insects", "cricket", "crickets", "cicada", "cicadas", "katydid",
                "katydids", "rain", "wind", "electronic noise", "electrical noise", "interference", "no id noise", "nem denevér", "zaj",
                "rovar", "eső", "bukan kelelawar", "bukan kelawar", "không phải dơi", "ไม่ใช่ค้างคาว", "hindi paniki"}   # and what the button says in every language
# The genera of the world's bats. The file says where they come from; behind a name there may be a remark.
_BAT_GENERA = {line.split()[0] for line in (Path(__file__).parent / "bat_genera.txt").read_text(encoding="utf8").splitlines()
               if line.strip() and not line.startswith("#")}


def clean(label: str | None) -> str | None:
    """A typed label, tidied. Words for noise all become the one 'Not a bat' label."""
    label = unicodedata.normalize("NFC", " ".join((label or "").split())) or None   # some keyboards send an accent as a letter of its own
    if label and label.lower() in _NOISE_WORDS:
        return NOT_A_BAT
    m = re.fullmatch(r"([A-Z][a-z]+) (?:sp|spp|spec)\.?", label or "")   # "Myotis sp." is the genus Myotis
    return m[1] if m else label


def is_noise(label: str | None) -> bool:
    return label == NOT_A_BAT


def is_taxon(label: str | None) -> bool:
    """True for a species or genus name: the only labels that may leave Listen as an identification."""
    return bool(label) and not is_noise(label) and not label.lower().startswith("unknown")


def genus(label: str) -> str:
    """The first word of a binomial. 'Unknown' and 'Not a bat' stand for themselves."""
    return label.split()[0] if is_taxon(label) else label


def is_bat_genus(name: str | None) -> bool:
    """True for a genus of bats, not for a word that only looks like one ("Horseshoe", "Vespertilionidae")."""
    return name in _BAT_GENERA


def scientific(label: str | None) -> bool:
    """True when a label is the scientific name of a bat: Myotis, Myotis muricola, Myotis cf. muricola, Ia io.
    Only these go into files for other databases; "Horseshoe bat", "Not sure" or "myotis" stay in the survey."""
    return is_taxon(label) and is_bat_genus(label.split(" ")[0]) and bool(re.fullmatch(r"[A-Z][a-z]+(?: (?:cf\. |aff\. )?(?:[a-zë-]{3,}|io)){0,2}", label))
