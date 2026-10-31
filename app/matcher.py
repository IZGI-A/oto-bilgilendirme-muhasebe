"""Klasör adı ile firma ünvanı eşleştirmesi."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from rapidfuzz import fuzz, process

_ASCII = str.maketrans("çğıöşüâîû", "cgiosuaiu")
_NON_ALNUM = re.compile(r"[^0-9a-z]+")

# Şirket türü ekleri farklı yazılabildiği için tek forma indirilir.
_TOKEN_MAP = {
    "limited": "ltd",
    "ltd": "ltd",
    "sirketi": "sti",
    "sirket": "sti",
    "sti": "sti",
    "anonim": "as",
    "ticaret": "tic",
    "tic": "tic",
    "sanayi": "san",
    "san": "san",
}


def tr_lower(text: str) -> str:
    return text.replace("I", "ı").replace("İ", "i").lower()


def normalize(text: str) -> str:
    """Türkçe büyük/küçük harf, Türkçe karakter, noktalama ve şirket eki farklarını yok sayan anahtar."""
    # NFC: bazı dosya sistemleri "İ"yi "I" + birleşik nokta olarak döndürür
    text = unicodedata.normalize("NFC", text)
    tokens = _NON_ALNUM.sub(" ", tr_lower(text).translate(_ASCII)).split()
    out: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        # "A.Ş." noktalama silinince "a s" olur
        if tok == "a" and i + 1 < len(tokens) and tokens[i + 1] == "s":
            out.append("as")
            i += 2
            continue
        mapped = _TOKEN_MAP.get(tok, tok)
        # "Anonim Şirketi" -> "as sti" yerine "as"
        if mapped == "sti" and out and out[-1] == "as":
            i += 1
            continue
        out.append(mapped)
        i += 1
    return " ".join(out)


@dataclass(frozen=True)
class Candidate:
    id: int
    firma_unvani: str


class Matcher:
    """Tarama başında bir kez kurulur; eşleşme sözlük aramasıyla O(1)."""

    def __init__(self, mukellefler: list[tuple[int, str, str]], manual: dict[str, int]):
        # mukellefler: (id, firma_unvani, firma_norm)
        self._by_id = {mid: Candidate(mid, unvan) for mid, unvan, _ in mukellefler}
        self._by_norm: dict[str, list[int]] = {}
        for mid, _, norm in mukellefler:
            self._by_norm.setdefault(norm, []).append(mid)
        self._manual = manual
        self._norm_keys = list(self._by_norm)

    def match(self, folder_name: str) -> tuple[int | None, str]:
        """(mukellef_id, açıklama). Aynı ünvana sahip birden fazla mükellef varsa eşleşme yapılmaz."""
        key = normalize(folder_name)
        mid = self._manual.get(key)
        if mid is not None and mid in self._by_id:
            return mid, "manuel"
        ids = self._by_norm.get(key, [])
        if len(ids) == 1:
            return ids[0], "otomatik"
        if len(ids) > 1:
            return None, "aynı ünvanlı birden fazla mükellef"
        return None, "eşleşmedi"

    def suggestions(self, folder_name: str, limit: int = 3) -> list[tuple[Candidate, int]]:
        if not self._norm_keys:
            return []
        results = process.extract(
            normalize(folder_name), self._norm_keys, scorer=fuzz.token_sort_ratio, limit=limit
        )
        out = []
        for norm, score, _ in results:
            for mid in self._by_norm[norm]:
                out.append((self._by_id[mid], int(score)))
        return out[:limit]
