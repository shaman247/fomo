"""Repeated-symbol level markers in event names (BL102).

Some sites grade a class by repeating an emoji or symbol: Everyone Yoga
(w6454) lists "Rebuild Class (Mat Pilates 🔥)", "… 🔥🔥" and "… 🔥🔥🔥" as
three levels on three Momence pages. Every name normalizer in the pipeline
drops non-word characters, so the three titles compare equal and processing
fused them into one crawl_event (cr 144773 → 1798172, 32 slots).

`symbol_level_mismatch` is the veto: both names carry the same symbol, and the
longest consecutive run of it differs ("🔥" vs "🔥🔥", "$" vs "$$$"). A symbol
on one side only, or the same symbol used as a bookend ("🔥 Hot Night 🔥" vs
"🔥 Hot Night") is decoration and never fires: only the longest run counts.
"""

from functools import lru_cache
import unicodedata

import regex

_GRAPHEME_RE = regex.compile(r'\X')
# Presentation selectors and skin-tone modifiers: "❤️❤️" is two hearts, and a
# toned repeat is still the same marker.
_MODIFIERS = dict.fromkeys(map(ord, '︎️'), None)
_MODIFIERS.update(dict.fromkeys(range(0x1F3FB, 0x1F400), None))


def _symbol_unit(grapheme):
    """The grapheme's symbol identity, or None when it is not a symbol.

    A symbol is a grapheme containing an `So` (emoji, ★, ✓) or `Sc` ($, €)
    character. Letters, digits, punctuation and spaces are never units.
    """
    unit = grapheme.translate(_MODIFIERS)
    if not unit:
        return None
    if any(unicodedata.category(ch) in ('So', 'Sc') for ch in unit):
        return unit
    return None


@lru_cache(maxsize=4096)
def symbol_runs(name):
    """{symbol: longest consecutive run} for the symbols in `name`.

    Whitespace between repeats does not break a run ("★ ★ ★" is three), any
    other character does.
    """
    runs = {}
    current, length = None, 0
    for grapheme in _GRAPHEME_RE.findall(name or ''):
        if grapheme.isspace():
            continue
        unit = _symbol_unit(grapheme)
        if unit is not None and unit == current:
            length += 1
        else:
            current, length = unit, (1 if unit is not None else 0)
        if unit is not None and length > runs.get(unit, 0):
            runs[unit] = length
    return runs


def symbol_level_mismatch(name_a, name_b):
    """True when both names repeat a shared symbol a different number of times."""
    if not name_a or not name_b or name_a == name_b:
        return False
    runs_a, runs_b = symbol_runs(name_a), symbol_runs(name_b)
    return any(runs_a[unit] != runs_b[unit]
               for unit in runs_a.keys() & runs_b.keys())
