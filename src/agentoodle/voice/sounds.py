"""How words are pronounced, in the signs the speech model knows.

The dictionary that comes with the model has 178,000 words; the library around it left out every other one without a word ("laptops", and every name). What the dictionary does not hold is put together from
words it does hold, and otherwise read letter by letter the way the dictionary itself spells: the rules are learned from its own entries once (half a minute) and kept beside it."""
from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path

from agentoodle.voice import indic

STRESS = "ˈˌ"
VOWELS = set("aeiouæɑɒɔəɛɜɪʊʌAIOWYᵊᵻ")
RULES = "said-by-letters.json"
WIDTHS = ((0, 0), (1, 1), (2, 1), (2, 2), (3, 3), (4, 4))       # letters before and after: the widest context that is known decides


def load(path: Path) -> dict[str, tuple[str, ...]]:
    out: dict[str, tuple[str, ...]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        word, *signs = line.split()
        if signs and word not in out:
            out[word] = tuple(signs)
    return out


def _units(signs: tuple[str, ...]) -> list[str]:
    """A stress mark belongs to the sound after it."""
    out, held = [], ""
    for s in signs:
        if s in STRESS:
            held = s
        else:
            out.append(held + s)
            held = ""
    return out


def _aligned(word: str, units: list[str], p: dict[tuple[str, tuple[str, ...]], float]) -> list[tuple[str, ...]] | None:
    """Which sounds each letter stands for: none, one or two of them."""
    n, m = len(word), len(units)
    best: list[dict[int, tuple[float, int]]] = [{0: (0.0, 0)}] + [{} for _ in range(n)]
    for i, letter in enumerate(word):
        for j, (score, _) in best[i].items():
            for k in (0, 1, 2):
                if j + k > m or m - j - k > 2 * (n - i - 1):
                    continue
                s = score + math.log(p.get((letter, tuple(units[j:j + k])), 1e-7))
                if j + k not in best[i + 1] or s > best[i + 1][j + k][0]:
                    best[i + 1][j + k] = (s, k)
    if m not in best[n]:
        return None
    out, j = [], m
    for i in range(n, 0, -1):
        k = best[i][j][1]
        out.append(tuple(units[j - k:j]))
        j -= k
    return out[::-1]


def learn(words: dict[str, tuple[str, ...]], rounds: int = 4) -> dict[str, str]:
    """Letter in its context → sounds, from the dictionary. A wide context is only kept where it says something else than the narrower one."""
    rows = [(w, _units(s)) for w, s in words.items() if w.isascii() and w.isalpha() and 2 < len(w) < 18]
    some = rows[:: max(1, len(rows) // 25000)]
    p: dict[tuple[str, tuple[str, ...]], float] = defaultdict(float)
    for w, u in some:                                     # a first guess: what stands at about the same place
        for i, letter in enumerate(w):
            at = int(i * len(u) / len(w))
            p[letter, (u[at],)] += 1.0
            p[letter, ()] += 0.3
            if at + 1 < len(u):
                p[letter, (u[at], u[at + 1])] += 0.1
    for _ in range(rounds):
        total: Counter[str] = Counter()
        for (letter, _u), c in p.items():
            total[letter] += c
        share = {k: c / total[k[0]] for k, c in p.items()}
        p = defaultdict(float)
        for w, u in some:
            for letter, s in zip(w, _aligned(w, u, share) or []):
                p[letter, s] += 1
    total = Counter()
    for (letter, _u), c in p.items():
        total[letter] += c
    share = {k: c / total[k[0]] for k, c in p.items()}
    seen: list[dict[str, Counter[str]]] = [defaultdict(Counter) for _ in WIDTHS]
    for w, u in rows:
        if (got := _aligned(w, u, share)) is None:
            continue
        padded = f"____{w}____"
        for i, s in enumerate(got):
            for n, (a, b) in enumerate(WIDTHS):
                seen[n][f"{padded[4 + i - a:4 + i]}[{w[i]}]{padded[5 + i:5 + i + b]}"][" ".join(s)] += 1
    rules: dict[str, str] = {}
    for n, by in enumerate(seen):
        for context, c in by.items():
            (top, often), all_ = c.most_common(1)[0], sum(c.values())
            if n < 2 or often >= 2 and often / all_ > 0.5 and top != _said(rules, context):
                rules[context] = top
    return rules


def _said(rules: dict[str, str], context: str) -> str:
    before, rest = context.split("[")
    letter, after = rest.split("]")
    for a, b in reversed(WIDTHS):
        if a <= len(before) and b <= len(after) and (got := rules.get(f"{before[len(before) - a:]}[{letter}]{after[:b]}")) is not None:
            return got
    return ""


def by_letters(rules: dict[str, str], word: str) -> list[str]:
    padded, out = f"____{word}____", []
    for i, letter in enumerate(word):
        out += _said(rules, f"{padded[i:4 + i]}[{letter}]{padded[5 + i:9 + i]}").split()
    clean: list[str] = []
    for u in out:
        if not clean or u.strip(STRESS) != clean[-1].strip(STRESS) or u[-1] in VOWELS:
            clean.append(u)
    main = [i for i, u in enumerate(clean) if u[0] == "ˈ"]
    for i in main[1:]:                                    # one main stress in a word
        clean[i] = "ˌ" + clean[i][1:]
    if not main and (v := next((i for i, u in enumerate(clean) if u[-1] in VOWELS), None)) is not None:
        clean[v] = "ˈ" + clean[v].strip(STRESS)
    return [s for u in clean for s in u]


LETTERS = {"a": "ˈA", "b": "bˈi", "c": "sˈi", "d": "dˈi", "e": "ˈi", "f": "ˈɛf", "g": "ʤˈi", "h": "ˈAʧ", "i": "ˈI", "j": "ʤˈA", "k": "kˈA", "l": "ˈɛl", "m": "ˈɛm", "n": "ˈɛn", "o": "ˈO", "p": "pˈi",
           "q": "kjˈu", "r": "ˈɑɹ", "s": "ˈɛs", "t": "tˈi", "u": "jˈu", "v": "vˈi", "w": "dˈʌbᵊljˌu", "x": "ˈɛks", "y": "wˈI", "z": "zˈi"}


class Sounds:
    """`own`: how the person wants a name said, written as it sounds ("vih vake")."""

    def __init__(self, folder: Path, british: bool = False) -> None:
        self.words = load(folder / f"lexicon-{'gb' if british else 'us'}-en.txt")
        self.own: dict[str, str] = {}
        held = folder / (("gb-" if british else "") + RULES)
        if held.exists():
            self.rules = json.loads(held.read_text(encoding="utf-8"))
        else:
            self.rules = learn(self.words)
            held.write_text(json.dumps(self.rules, ensure_ascii=False), encoding="utf-8")
        self.word = lru_cache(maxsize=20000)(self._word)

    def say_it(self, own: dict[str, str]) -> None:
        if own != self.own:
            self.own = own
            self.word.cache_clear()

    def _word(self, word: str) -> tuple[str, ...]:
        if indic.LETTERS.fullmatch(word):
            return indic.word(word)
        w = word.lower().replace("’", "'")
        if (told := self.own.get(w)) and told.lower() != w:
            return tuple(s for part in re.findall(r"[a-z]+", told.lower()) for s in self._word(part))
        if got := self.words.get(w):
            return got
        if word.isupper() and len(word) < 6 or len(w) < 6 and w.isalpha() and not set(w) & set("aeiouy"):        # an abbreviation is spelled
            return tuple(s for c in w if c in LETTERS for s in LETTERS[c])
        for end, rest in (("'s", ""), ("s'", "s"), ("ies", "y"), ("es", ""), ("s", ""), ("ed", ""), ("ed", "e"), ("ing", ""), ("ing", "e"), ("ly", ""), ("er", ""), ("er", "e")):
            if w.endswith(end) and len(w) - len(end) > 2 and (root := self.words.get(w[:len(w) - len(end)] + rest)):
                last = root[-1]
                hiss = last in "szʃʒʧʤ"
                add = {"'s": "ᵻz" if hiss else "s" if last in "ptkfθ" else "z", "ed": "ᵻd" if last in "td" else "t" if last in "pkfθsʃʧ" else "d", "ing": "ɪŋ", "ly": "li", "er": "əɹ"}
                return (*root, *add.get(end, add["'s"]))
        if len(w) > 5 and w.isalpha():                     # two words written as one
            cuts = [(min(k, len(w) - k), k) for k in range(3, len(w) - 2) if w[:k] in self.words and w[k:] in self.words]
            if cuts:
                k = max(cuts)[1]
                second = tuple("ˌ" if s == "ˈ" else s for s in self.words[w[k:]])
                return (*self.words[w[:k]], *second)
        return tuple(by_letters(self.rules, "".join(c for c in w if "a" <= c <= "z")))


_ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen").split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
_BIG = ((10**12, "trillion"), (10**9, "billion"), (10**6, "million"), (1000, "thousand"), (100, "hundred"))


def number(n: int) -> str:
    if n < 0:
        return f"minus {number(-n)}"
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10 - 2] + (f" {_ONES[n % 10]}" if n % 10 else "")
    size, name = next(x for x in _BIG if n >= x[0])
    return f"{number(n // size)} {name}" + (f" {number(n % size)}" if n % size else "")


_ORDINAL = {"one": "first", "two": "second", "three": "third", "five": "fifth", "eight": "eighth", "nine": "ninth", "twelve": "twelfth"}
MONEY = {"$": "dollars", "€": "euros", "£": "pounds", "₹": "rupees"}
SIGNS = {"&": " and ", "%": " percent ", "+": " plus ", "=": " equals ", "@": " at ", "°C": " degrees Celsius ", "°F": " degrees Fahrenheit ", "°": " degrees ", "→": ", ", "~": " about ", "≈": " about ", "×": " times ", "/": " slash "}


def _ordinal(n: int) -> str:
    *front, last = number(n).split()
    return " ".join([*front, _ORDINAL.get(last) or (last[:-1] + "ieth" if last.endswith("y") else last + "th")])


def _digits(m: re.Match[str]) -> str:
    whole, _, part = m.group(0).replace(",", "").partition(".")
    if len(whole) > 15 or len(whole) > 1 and whole[0] == "0":
        said = " ".join(_ONES[int(c)] for c in whole)
    elif len(whole) == 4 and not part and "," not in m.group(0) and 1100 <= int(whole) < 2100 and int(whole) % 1000 > 9:      # a year
        rest = int(whole[2:])
        said = f"{number(int(whole[:2]))} {'hundred' if not rest else ('oh ' if rest < 10 else '') + number(rest)}"
    else:
        said = number(int(whole))
    return said + (f" point {' '.join(_ONES[int(c)] for c in part)}" if part else "")


def plain(text: str) -> str:
    """What stands in an answer as it is read aloud: no marks of formatting, no addresses, numbers as words."""
    t = re.sub(r"```.*?(```|$)", " There is some code in the chat. ", text, flags=re.S)
    t = re.sub(r"(?m)^\s*\|?[\s:|-]*-{3,}[\s:|-]*$", "", t)
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"https?://(?:www\.)?([^\s/)]+)\S*", lambda m: m.group(1).replace(".", " dot "), t)
    t = re.sub(r"(?m)^\s*(?:#{1,6}|>|[-*•]|\d+[.)])\s+", "", t)
    t = re.sub(r"(?<=\w)_+(?=\w)", " ", t)                    # excel_news_writer is three words
    t = re.sub(r"[*_`]{1,3}|</?\w[^>]*>", "", t)
    t = re.sub(r"(?m)^\s*\||\|\s*$", "", t).replace("|", ", ")
    t = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]", "", t)
    t = re.sub(r"([$€£₹])\s?(\d[\d,]*(?:\.\d+)?)(\s?(?:million|billion|trillion|thousand|lakh|crore))?", lambda m: f"{m.group(2)}{m.group(3) or ''} {MONEY[m.group(1)]}", t)
    t = re.sub(r"\b(\d{1,2}):(\d{2})\b(?!:)", lambda m: f"{number(int(m.group(1)))} {'o clock' if m.group(2) == '00' else ('oh ' if m.group(2)[0] == '0' else '') + number(int(m.group(2)))}", t)
    t = re.sub(r"\b(\d{1,4})(st|nd|rd|th)\b", lambda m: _ordinal(int(m.group(1))), t)
    t = re.sub(r"(?<=\d)\s?[–-]\s?(?=\d)", " to ", t)
    t = re.sub(r"(?<![\w.])-(?=\d)", "minus ", t)
    t = re.sub(r"\b\d+(?:\.\d+){2,}\b", lambda m: " point ".join(number(int(n)) for n in m.group().split(".")), t)      # 3.15.3: a version, each part a number of its own
    t = re.sub(r"\d[\d,]*(?:\.\d+)?", _digits, t)
    for sign, word in SIGNS.items():
        t = t.replace(sign, word)
    t = re.sub(r"\s*\n\s*", ". ", t.strip())
    return re.sub(r"\s+", " ", re.sub(r"([.!?,:;])\s*[.,]+(?=\s|$)", r"\1", t)).strip()


SENTENCE = re.compile(r"(?<=[.!?…।])[\"')\]]*\s+|(?<=[:;])\s+")
MARKS = {".", ",", "!", "?", ";", ":", "…", "—"}


BREATH, INSIDE = 110, re.compile(r"[,;:](?=\s)|\s[—–-](?=\s)|—")


def sentences(text: str, begins: bool = False) -> list[str]:
    """One breath after the other. A long one is taken apart where one breathes in it: a sentence is heard only when all of it is made, and a long one took five seconds.
    `begins`: somebody waits for the first word; so the first breath is a short one, where the sentence has a place for it."""
    out: list[str] = []
    for s in SENTENCE.split(text):
        if begins and not out and len(s) > 40 and (cut := next((m for m in INSIDE.finditer(s) if 10 <= m.end() <= 60 and len(s) - m.end() >= 12), None)):
            out.append(s[:cut.end()].strip())
            s = s[cut.end():]
        while len(s) > BREATH and (cut := next((m for m in INSIDE.finditer(s) if m.end() >= 36 and len(s) - m.end() >= 24), None)):
            out.append(s[:cut.end()].strip())
            s = s[cut.end():]
        while len(s) > 260 and (cut := s.rfind(",", 40, 240)) > 0 or len(s) > 300 and (cut := s.rfind(" ", 40, 280)) > 0:
            out.append(s[:cut + 1].strip())
            s = s[cut + 1:]
        if any(c.isalnum() for c in s):
            out.append(s.strip())
    return out


def signs(sounds: Sounds, sentence: str) -> list[str]:
    out: list[str] = []
    for part in re.findall(rf"{indic.LETTERS.pattern}|[A-Za-z]+(?:['’][A-Za-z]+)?|[.,!?;:…—।]|[–-]", sentence.replace("॥", "।")):
        if part == "।" or part in MARKS:
            out.append("." if part == "।" else part)
        elif indic.LETTERS.match(part):
            if out and out[-1] != " ":
                out.append(" ")
            out += sounds.word(part)
        elif part[0].isalpha():
            pieces = re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z'’]+|[A-Z]", part) if re.search(r"[a-z][A-Z]", part) else [part]      # OpenAI, GitHub
            for piece in pieces:
                if out and out[-1] != " ":
                    out.append(" ")
                out += sounds.word(piece)
    return out
