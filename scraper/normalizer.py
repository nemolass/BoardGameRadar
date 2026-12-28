import re
import unicodedata

NOISE_SUFFIXES = [
    r"\bpre-?venta\b",
    r"\bpreventa\b",
    r"\bnueva edici[oó]n\b",
    r"\b2da edici[oó]n\b",
    r"\b2a edici[oó]n\b",
    r"\bedici[oó]n espa[ñn]ol\b",
    r"\ben espa[ñn]ol\b",
    r"\bingles\b",
    r"\bingl[eé]s\b",
]


def slugify_game(title: str) -> str:
    text = unicodedata.normalize("NFKD", title.lower())
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    for pattern in NOISE_SUFFIXES:
        text = re.sub(pattern, " ", text)
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return text or "juego-sin-titulo"
