"""Prepares the responder's text for the voice, before the TTS.

What any responder gets wrong when its text is spoken sentence by sentence:

- very short sentences ("Done.", "Let me check.") come out of the TTS with a stray sound at the end, so a
  sentence of up to `short_words` words is joined to its neighbour with a comma (the first sentence still
  goes out as soon as it has more words than that, so the first audio is not delayed);
- fragments without a letter or digit (a lone quote, "...") are never sent;
- quotes are dropped, a colon becomes a comma (the splitter would cut there) and an ellipsis a full stop;
- a sentence glued to the next one ("check.Done") still splits;
- a responder that pauses mid-answer (a tool call, a slow backend) does not hold the last complete sentence
  back: `idle()` releases it.
"""

import re

from .sentences import SentenceSplitter

_LETTER = re.compile(r"\w", re.UNICODE)
_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_QUOTES = re.compile(r"[\"“”«»]")
_ELLIPSIS = re.compile(r"\.{3}|…")
_COLON = re.compile(r":(?=\s)")
# End punctuation glued to the next sentence ("ver.Pronto"): a capital letter right after it.
_GLUED = re.compile(r"([.!?])(?=[A-ZÀ-ÖØ-Þ])")
_TRAILING_END = re.compile(r"[.!?]+$")
_ENDS_SENTENCE = re.compile(r"[.!?]['”’)\]]*\s*$")


def _words(text: str) -> int:
    return len(_WORD.findall(text))


def clean(text: str) -> str:
    """Quotes, ellipsis, colons and glued sentences (idempotent: safe to apply to a growing buffer)."""
    text = _QUOTES.sub("", text)
    text = _ELLIPSIS.sub(".", text)
    text = _COLON.sub(",", text)
    return _GLUED.sub(r"\1 ", text)


class SpeechPrep:
    """Text pieces in, sentences ready for the TTS out."""

    def __init__(self, short_words: int = 4, max_chars: int = 200) -> None:
        self._short = short_words
        self._splitter = SentenceSplitter(max_chars=max_chars)
        self._raw = ""          # text not yet handed to the splitter (a colon/quote may still be completed)
        self._pending = ""      # last complete sentence, held to receive a short one after it
        self._started = False   # the first sentence already went out

    def push(self, piece: str) -> list[str]:
        self._raw += piece
        # Keep a trailing ':' or '.' back: whether it is a colon before a space, an ellipsis or a glued
        # sentence is only known with the next character.
        cut = len(self._raw.rstrip(".:"))
        ready, self._raw = self._raw[:cut], self._raw[cut:]
        out: list[str] = []
        for sentence in self._splitter.push(clean(ready)):
            out += self._take(sentence)
        return out

    def idle(self) -> list[str]:
        """The responder paused: release the held sentence and a complete one still in the buffer."""
        out: list[str] = []
        for sentence in self._splitter.push(clean(self._raw)):
            out += self._take(sentence)
        self._raw = ""
        rest = self._splitter.flush()
        if rest and _ENDS_SENTENCE.search(rest[0]):
            out += self._take(rest[0])
        elif rest:
            self._splitter.push(rest[0])   # incomplete: keep waiting for the end of the sentence
        if self._pending:
            out.append(self._pending)
            self._pending = ""
            self._started = True
        return out

    def flush(self) -> list[str]:
        """End of the answer: everything left that has a letter."""
        out: list[str] = []
        for sentence in self._splitter.push(clean(self._raw)) + self._splitter.flush():
            out += self._take(sentence)
        self._raw = ""
        if self._pending:
            out.append(self._pending)
            self._pending = ""
            self._started = True
        return out

    def _take(self, sentence: str) -> list[str]:
        sentence = sentence.strip()
        if not _LETTER.search(sentence):
            return []
        out: list[str] = []
        if not self._pending:
            self._pending = sentence
        elif _words(sentence) <= self._short or _words(self._pending) <= self._short:
            self._pending = _TRAILING_END.sub(",", self._pending) + " " + sentence
        else:
            out.append(self._pending)
            self._started = True
            self._pending = sentence
        if not self._started and _words(self._pending) > self._short:
            out.append(self._pending)
            self._pending = ""
            self._started = True
        return out
