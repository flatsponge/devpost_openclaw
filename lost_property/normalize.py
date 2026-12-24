"""Private answers follow this one normalization path at seed and comparison."""
import unicodedata


def proof(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())
