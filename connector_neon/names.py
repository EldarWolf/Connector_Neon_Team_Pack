"""Common name matching for Russian and Latin terms."""
from functools import lru_cache
import re

_MENTION_SKIP_TOKENS = frozenset({
    'фон', 'де', 'ван', 'ле', 'ла', 'сэр', 'леди', 'лорд', 'граф', 'герцог',
    'король', 'королева', 'принц', 'принцесса', 'мастер', 'капитан', 'профессор',
    'наставник', 'отец', 'мать', 'брат', 'сестра', 'рыцарь', 'von', 'the', 'sir', 'lady', 'lord',
})
_CYR_RE = re.compile(r'^[а-яё\-]+$', re.I)
_LAT_RE = re.compile(r'^[a-z\-]+$', re.I)


def _compile_name_patterns(terms: list[str]) -> list[re.Pattern]:
    patterns: list[re.Pattern] = []
    seen: set[str] = set()
    expanded: list[str] = []
    for raw in terms:
        clean = str(raw or '').strip()
        if not clean:
            continue
        expanded.append(clean)
        parts = clean.split()
        if len(parts) > 1 and parts[0].lower() not in _MENTION_SKIP_TOKENS and len(parts[0]) >= 3:
            expanded.append(parts[0])

    for term in expanded:
        low = term.lower()
        if low in seen or low in _MENTION_SKIP_TOKENS:
            continue
        seen.add(low)
        if ' ' in term:
            if len(low) >= 5:
                patterns.append(re.compile(rf'(?<!\w){re.escape(low)}(?!\w)', re.I))
            continue
        if _CYR_RE.match(low):
            n = len(low)
            if n >= 6:
                stem = low[:-1] if low[-1] in 'аяуеёиоыэюьй' else low
                patterns.append(re.compile(rf'(?<!\w){re.escape(stem)}[а-яё]{{0,3}}(?!\w)', re.I))
            elif n == 5:
                stem = low[:-1] if low[-1] in 'аяуеёиоыэюьй' else low
                patterns.append(re.compile(rf'(?<!\w){re.escape(stem)}(?:[аяуюеиыоьй]|ой|ою|ей|ем|ём|ом|ий|ия|ию|ие|ии|ов|ам)?(?!\w)', re.I))
            elif n == 4:
                if low[-1] in 'аяйь':
                    stem = low[:-1]
                    patterns.append(re.compile(rf'(?<!\w){re.escape(stem)}(?:а|я|у|ю|е|и|ы|о|ой|ою|ей|ем|ём|ом|ий|ия|ию|ие|ии|ием)(?!\w)', re.I))
                else:
                    patterns.append(re.compile(rf'(?<!\w){re.escape(low)}(?:а|я|у|ю|е|и|ом|ем|ём|ой)?(?!\w)', re.I))
            elif n == 3:
                if low[-1] in 'ая':
                    stem = low[:-1]
                    patterns.append(re.compile(rf'(?<!\w){re.escape(stem)}(?:я|и|е|ю|ей|ёй|а|у|ой)(?!\w)', re.I))
                else:
                    patterns.append(re.compile(rf'(?<!\w){re.escape(low)}(?:а|у|ом|е)?(?!\w)', re.I))
            elif n == 2:
                cap = low[0].upper() + low[1:]
                patterns.append(re.compile(rf'(?<!\w){re.escape(cap)}(?:а|у|ем|е)?(?!\w)'))
        elif _LAT_RE.match(low) and len(low) >= 3:
            patterns.append(re.compile(rf"(?<!\w){re.escape(low)}(?:'s|s)?(?!\w)", re.I))
    return patterns


@lru_cache(maxsize=4096)
def compile_phrase(term: str) -> re.Pattern:
    # Preserve the whole phrase. The NPC matcher also expands a name to its first
    # word, which would make "Дом Глостер" fire on every mention of a house.
    parts = []
    for word in term.casefold().replace('ё', 'е').split():
        if re.fullmatch(r'[а-я-]{3,}(?:ый|ий|ая|ое|ые|ие)', word):
            ending = r'(?:ый|ий|ая|яя|ое|ее|ые|ие|ых|их|ым|им|ыми|ими|ого|его|ому|ему|ом|ем|ой|ей|ую|юю)'
            parts.append(re.escape(word[:-2]) + ending)
        elif re.fullmatch(r'[а-я-]{3,}[ыи]', word):
            parts.append(re.escape(word[:-1]) + r'(?:ы|и|ов|ев|ей|ам|ям|ами|ями|ах|ях)?')
        elif re.fullmatch(r'[а-я-]{3,}ь', word):
            parts.append(re.escape(word[:-1]) + r'(?:ь|и|ью|ям|ями|ях|ей|я|ю|ем|е)')
        else:
            patterns = _compile_name_patterns([word]) if len(word) >= 3 else []
            parts.append(patterns[0].pattern if patterns else re.escape(word))
    return re.compile(r'(?<!\w)' + r'\s+'.join(parts) + r'(?!\w)', re.I)
