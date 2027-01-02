"""Words in the scripts of India, in the signs the speech model knows. These scripts are written as they sound, and Unicode lays them out alike (the same letter stands at the same place of each block), so one table does for
Hindi, Marathi, Bengali, Gujarati, Punjabi, Tamil, Telugu, Kannada and Malayalam. What is special: Hindi and its neighbours do not say the "a" at the end of a word and often not in its middle; Tamil writes one letter for k and g."""
from __future__ import annotations

import re

LETTERS = re.compile(r"[\u0900-\u0963\u0966-\u0D7F\u200c\u200d]+")
FIRST, WIDE, TAMIL = 0x0900, 0x80, 0x0B80
DROPS = {0x0900, 0x0980, 0x0A00, 0x0A80}                     # blocks of languages that leave out the "a"
VOWELS = {0x05: "ə", 0x06: "aː", 0x07: "ɪ", 0x08: "iː", 0x09: "ʊ", 0x0A: "uː", 0x0B: "ɾɪ", 0x0D: "æ", 0x0E: "e", 0x0F: "eː", 0x10: "ɛː", 0x11: "ɔ", 0x12: "o", 0x13: "oː", 0x14: "ɔː"}
SIGNS = {0x3E: "aː", 0x3F: "ɪ", 0x40: "iː", 0x41: "ʊ", 0x42: "uː", 0x43: "ɾɪ", 0x45: "æ", 0x46: "e", 0x47: "eː", 0x48: "ɛː", 0x49: "ɔ", 0x4A: "o", 0x4B: "oː", 0x4C: "ɔː"}
SOUNDS = {0x15: "k", 0x16: "kʰ", 0x17: "ɡ", 0x18: "ɡʰ", 0x19: "ŋ", 0x1A: "ʧ", 0x1B: "ʧʰ", 0x1C: "ʤ", 0x1D: "ʤʰ", 0x1E: "ɲ", 0x1F: "ʈ", 0x20: "ʈʰ", 0x21: "ɖ", 0x22: "ɖʰ", 0x23: "ɳ", 0x24: "t", 0x25: "tʰ", 0x26: "d",
          0x27: "dʰ", 0x28: "n", 0x29: "n", 0x2A: "p", 0x2B: "pʰ", 0x2C: "b", 0x2D: "bʰ", 0x2E: "m", 0x2F: "j", 0x30: "ɾ", 0x31: "ɾ", 0x32: "l", 0x33: "l", 0x34: "ɻ", 0x35: "ʋ", 0x36: "ʃ", 0x37: "ʃ", 0x38: "s", 0x39: "h",
          0x58: "k", 0x59: "kʰ", 0x5A: "ɡ", 0x5B: "z", 0x5C: "ɽ", 0x5D: "ɽʰ", 0x5E: "f", 0x5F: "j"}
DOTTED = {0x15: 0x58, 0x16: 0x59, 0x17: 0x5A, 0x1C: 0x5B, 0x21: 0x5C, 0x22: 0x5D, 0x2B: 0x5E}
HALT, DOT, NASAL, RING, BREATH = 0x4D, 0x3C, 0x01, 0x02, 0x03
LIPS, PALATE, CURLED, BACK = "pbm", "ʧʤ", "ʈɖɳ", "kɡ"


def _parts(word: str) -> list[list[str]]:
    """[sound, vowel, nasal] for each letter; the vowel is "ə" where none is written, and empty where the writing stops it."""
    out: list[list[str]] = []
    at = [ord(c) - FIRST for c in word if c not in "\u200c\u200d"]
    for i, n in enumerate(at):
        n %= WIDE
        if n in SOUNDS:
            if i + 1 < len(at) and at[i + 1] % WIDE == DOT:
                n = DOTTED.get(n, n)
            out.append([SOUNDS[n], "ə", ""])
        elif n in VOWELS:
            out.append(["", VOWELS[n], ""])
        elif out and n in SIGNS:
            out[-1][1] = SIGNS[n]
        elif out and n == HALT:
            out[-1][1] = ""
        elif out and n in (NASAL, RING):
            out[-1][2] = "~" if n == NASAL else "n"
        elif out and n == BREATH:
            out.append(["h", "", ""])
    return out


def word(word: str) -> tuple[str, ...]:
    block = (ord(next((c for c in word if c not in "\u200c\u200d"), "\u0900")) - FIRST) // WIDE * WIDE + FIRST
    parts = _parts(word)
    if block in DROPS and len(parts) > 1:
        if parts[-1][1] == "ə" and not parts[-1][2] and parts[-1][0]:
            parts[-1][1] = ""
        for i in range(len(parts) - 2, 0, -1):              # between two spoken vowels it falls away: "kərəna" is "kərna"
            sound, vowel, nasal = parts[i]
            if sound and vowel == "ə" and not nasal and parts[i - 1][1] and not parts[i - 1][2] and parts[i + 1][1] and parts[i + 1][0]:
                parts[i][1] = ""
    if block == TAMIL:
        for i, p in enumerate(parts):                       # one letter for both: voiced between vowels and after a nasal
            before = parts[i - 1] if i else None
            if before and (before[1] or before[0] in ("ŋ", "ɲ", "n", "ɳ", "m")) and (p[1] or i == len(parts) - 1):
                p[0] = {"k": "ɡ", "ʧ": "s", "ʈ": "ɖ", "t": "d", "p": "b"}.get(p[0], p[0])
    # The stress stands before its vowel: on the last long one that does not end the word, else on the first. At the head of the word, as it was first, a quarter of the letters was heard wrongly, so 2 of 100 (2027-01-02).
    spoken = [i for i, p in enumerate(parts) if p[1]]
    long = [i for i in spoken if "ː" in parts[i][1]] if block in DROPS else []
    main = next((i for i in reversed(long) if i != len(parts) - 1), long[-1] if long else spoken[0] if spoken else -1)
    out = []
    for i, (sound, vowel, nasal) in enumerate(parts):
        if nasal == "~" and vowel.endswith("ː"):
            vowel, nasal = vowel[:-1] + "̃ː", ""
        out.append(sound + ("ˈ" if i == main else "") + vowel)
        if nasal:
            after = parts[i + 1][0][:1] if i + 1 < len(parts) else ""
            out.append("̃" if nasal == "~" or not after and block in DROPS else "m" if not after else "m" if after in LIPS else "ŋ" if after in BACK else "ɳ" if after in CURLED else "ɲ" if after in PALATE else "n")
    return tuple("".join(out))
