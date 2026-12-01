"""Weighted length for standard X posts."""

import re
import unicodedata


X_POST_LIMIT = 280
URL_WEIGHT = 23
_SINGLE_WEIGHT_RANGES = ((0, 4351), (8192, 8205), (8208, 8223), (8242, 8247))
_DOMAIN_LABEL = r"[^\W_](?:[\w-]*[^\W_])?"
_TOP_LEVEL_DOMAIN = r"(?:xn--[a-z0-9-]+|[^\W\d_]{2,63})"
_URL = re.compile(
    rf"(?<![\w@\uFF20.])(?:https?://)?(?:{_DOMAIN_LABEL}\.)+{_TOP_LEVEL_DOMAIN}"
    r"(?![\w-])(?::\d+)?(?:[/?#][^\s<>]*)?",
    re.IGNORECASE,
)
_PICTOGRAPH = (
    r"(?:[\U0001F300-\U0001FAFF\u2194-\u27BF\u2B00-\u2BFF\U0001F170-\U0001F251]|"
    r"[\u00A9\u00AE\u203C\u2049\u2122\u2139\u3030\u303D\u3297\u3299\U0001F004\U0001F0CF])"
)
_PICTOGRAPH_UNIT = rf"{_PICTOGRAPH}[\uFE0F]?[\U0001F3FB-\U0001F3FF]?"
_EMOJI_SEQUENCE = re.compile(
    rf"{_PICTOGRAPH_UNIT}(?:\u200D{_PICTOGRAPH_UNIT})+|"
    rf"{_PICTOGRAPH}\uFE0F[\U0001F3FB-\U0001F3FF]?|"
    rf"{_PICTOGRAPH}[\U0001F3FB-\U0001F3FF]|"
    r"[\U0001F1E6-\U0001F1FF]{2}|[#*0-9]\uFE0F?\u20E3|"
    r"\U0001F3F4[\U000E0020-\U000E007E]+\U000E007F"
)


def _unicode_weight(text: str) -> int:
    weight = 0
    offset = 0
    for match in _EMOJI_SEQUENCE.finditer(text):
        weight += _codepoint_weight(text[offset:match.start()]) + 2
        offset = match.end()
    return weight + _codepoint_weight(text[offset:])


def _codepoint_weight(text: str) -> int:
    return sum(1 if any(start <= ord(char) <= end for start, end in _SINGLE_WEIGHT_RANGES) else 2 for char in text)


def weighted_post_length(text: str) -> int:
    normalized = unicodedata.normalize("NFC", text)
    offset = 0
    weight = 0
    for match in _URL.finditer(normalized):
        url = match.group().rstrip(".,!?;:'\"…")
        for opening, closing in (("(", ")"), ("[", "]"), ("{", "}")):
            while url.endswith(closing) and url.count(closing) > url.count(opening):
                url = url[:-1]
        weight += _unicode_weight(normalized[offset:match.start()]) + URL_WEIGHT
        offset = match.start() + len(url)
    return weight + _unicode_weight(normalized[offset:])
