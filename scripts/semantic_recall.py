"""Semantic TF-IDF recall layer for Canon — a dependency-free drop-in for
``CanonArchive.recall``.

Replaces the naive single-character overlap matcher with character n-gram
TF-IDF + cosine similarity, implemented in pure Python (no numpy/sklearn), so
the archive keeps its zero-dependency guarantee and runs under system Python.

Integration
-----------
Use :class:`SemanticArchive` in place of :class:`CanonArchive`; only ``recall``
is overridden. The four-layer archive, ``resurrect``, ``borrow``, ``outcome``
and the event journal are inherited unchanged.

Score scale (important)
-----------------------
Cosine similarity is in [0, 1] but for char n-grams a strong match lands near
0.2-0.6 while weak matches sit below ~0.1. Thresholds that assumed the old
0-1 overlap scale must be recalibrated:

    old                         -> new (approx)
    preflight revive_threshold 0.45  -> 0.12
    observe missed threshold  0.35  -> 0.08
    plugin filter score >= 0.45      -> 0.10 (keep ``top_score * 0.7``)

The constants below are the recommended defaults.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from typing import Any, Dict, List, Tuple

try:
    from .canon_archive import (
        CanonArchive,
        RECOVERABLE_LAYERS,
        timestamp,
        utc_now,
    )
except ImportError:  # pragma: no cover - standalone / bare-module import
    from scripts.canon_archive import (
        CanonArchive,
        RECOVERABLE_LAYERS,
        timestamp,
        utc_now,
    )

# Recalibrated thresholds for the cosine score scale.
REVIVE_THRESHOLD = 0.12
OBSERVE_THRESHOLD = 0.08
MIN_SCORE = 0.10


_ASCII_WORD = re.compile(r"[a-z0-9]+")
_CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")

_ASCII_STOP = {
    "a", "an", "and", "for", "in", "of", "on", "or", "the", "to", "with",
    "skill", "skills", "use", "using", "need", "help", "please", "you", "your",
    "my", "me", "is", "are", "be", "do", "can", "how", "what", "this", "that",
}

_CJK_STOP = set(
    "把这段话说的是了我你他她要想想写做怎么如何帮助请给等就都但而及与或呢吗吧啊哦嗯"
    "这个那个一下一下来去里在有些没有可能可以应该需要想要能否用用了为为什什么多少"
)


def tokenize(text: Any) -> List[str]:
    """Hybrid tokenizer: ASCII words are atomic (word boundaries) plus 4-grams
    for words of length >= 5 (recovers prefix/substring matches like
    'token'→'tokenscale' without reintroducing the 2-char 'ai'⊂'airtable'
    collision); CJK becomes overlapping bigrams/trigrams with high-frequency
    function characters dropped.
    """
    s = str(text or "").lower()
    out: List[str] = []
    for m in _ASCII_WORD.finditer(s):
        w = m.group(0)
        if w in _ASCII_STOP:
            continue
        if len(w) >= 2:
            out.append(w)
        if len(w) >= 5:
            for i in range(len(w) - 3):
                out.append(w[i : i + 4])
    for m in _CJK_RUN.finditer(s):
        run = "".join(ch for ch in m.group(0) if ch not in _CJK_STOP)
        for n in (2, 3):
            for i in range(len(run) - n + 1):
                out.append(run[i : i + n])
    return out


class SemanticIndex:
    """Hybrid TF-IDF index (ASCII word + CJK n-gram) with cosine ranking. Pure Python."""

    def __init__(self, docs: List[str], ids: List[str]):
        self.ids = ids
        self.doc_freq: Counter = Counter()
        self.doc_terms: List[Counter] = []
        for doc in docs:
            terms = Counter(tokenize(doc))
            self.doc_terms.append(terms)
            for term in terms:
                self.doc_freq[term] += 1
        n = len(docs) if docs else 1
        self.idf = {
            t: math.log((n + 1) / (df + 1)) + 1.0
            for t, df in self.doc_freq.items()
        }
        self.doc_vecs: List[Dict[str, float]] = []
        for terms in self.doc_terms:
            vec = {t: tf * self.idf[t] for t, tf in terms.items()}
            norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
            self.doc_vecs.append({t: v / norm for t, v in vec.items()})

    def query(self, text: str) -> List[Tuple[float, int]]:
        """Return ``(cosine_score, doc_index)`` for every doc with score > 0,
        sorted descending."""
        qt = Counter(tokenize(text))
        qv = {t: tf * self.idf.get(t, 1.0) for t, tf in qt.items()}
        qnorm = math.sqrt(sum(v * v for v in qv.values())) or 1.0
        qv = {t: v / qnorm for t, v in qv.items()}
        scored: List[Tuple[float, int]] = []
        for i, dv in enumerate(self.doc_vecs):
            dot = 0.0
            if len(qv) < len(dv):
                for t, v in qv.items():
                    dot += v * dv.get(t, 0.0)
            else:
                for t, v in dv.items():
                    dot += v * qv.get(t, 0.0)
            if dot > 0.0:
                scored.append((dot, i))
        scored.sort(key=lambda x: -x[0])
        return scored


class SemanticArchive(CanonArchive):
    """CanonArchive with a semantic recall matcher; everything else unchanged."""

    def __init__(self, path: Any, clock=None, **kwargs: Any) -> None:
        super().__init__(path, clock=clock if clock is not None else utc_now)
        self._index: Any = None
        self._index_fp: Tuple[str, ...] = ()

    def reload(self) -> None:
        """Replace in-memory data with the on-disk archive and drop the index so
        external changes (e.g. a scheduled refresh) take effect on next recall."""
        if self.path.exists():
            with self.path.open("r", encoding="utf-8") as handle:
                self.data = json.load(handle)
            self.data.setdefault("events", [])
            self.data.setdefault("schema_version", 1)
        self._index = None
        self._index_fp = ()

    @staticmethod
    def _field(record: Dict[str, Any], key: str, default: Any = "") -> str:
        v = record.get("metadata", {}).get(key, default) or default
        if isinstance(v, (list, tuple)):
            return " ".join(str(x) for x in v)
        return str(v)

    def _skill_doc(self, name: str, record: Dict[str, Any]) -> str:
        # Repeat high-signal fields to weight them (mirrors old field weights).
        name_txt = " ".join([name] * 3)
        trig = self._field(record, "triggers", "")
        return " ".join(
            [
                name_txt,
                " ".join(str(x) for x in record.get("aliases", [])),
                " ".join([trig] * 2),
                self._field(record, "description", ""),
                self._field(record, "tags", ""),
                self._field(record, "category", ""),
            ]
        )

    def _fingerprint(self) -> Tuple[str, ...]:
        parts: List[str] = []
        for name in sorted(self.data["skills"]):
            r = self.data["skills"][name]
            parts.extend(
                [
                    name,
                    self._field(r, "description", ""),
                    self._field(r, "triggers", ""),
                    self._field(r, "tags", ""),
                    self._field(r, "category", ""),
                    str(r.get("aliases", [])),
                ]
            )
        return tuple(parts)

    def _ensure_index(self) -> SemanticIndex:
        fp = self._fingerprint()
        if self._index is None or self._index_fp != fp:
            names, docs = [], []
            for name in sorted(self.data["skills"]):
                names.append(name)
                docs.append(self._skill_doc(name, self.data["skills"][name]))
            self._index = SemanticIndex(docs, names)
            self._index_fp = fp
        return self._index

    def recall(self, task: str, limit: int = 5, include_isolation: bool = True) -> List[Dict[str, Any]]:
        """Semantic recall; same result shape and side effects as the base."""
        index = self._ensure_index()
        results: List[Dict[str, Any]] = []
        for dot, i in index.query(task):
            name = index.ids[i]
            record = self.data["skills"][name]
            layer = record.get("layer", "seed_bank")
            if layer == "isolation" and not include_isolation:
                continue
            if layer == "isolation":
                action = "authorize"
            elif layer in RECOVERABLE_LAYERS:
                action = "resurrect"
            else:
                action = "load"
            results.append(
                {
                    "skill": name,
                    "layer": layer,
                    "score": round(dot, 4),
                    "matched_on": {"semantic": round(dot, 4)},
                    "action": action,
                    "requires_authorization": layer == "isolation",
                    "reason": (
                        "命中隔离技能，必须显式授权并审计。"
                        if action == "authorize"
                        else "任务上下文命中技能档案，可按需加载。"
                    ),
                }
            )
            if len(results) >= limit:
                break
        for result in results[:limit]:
            self.data["skills"][result["skill"]]["stats"]["last_recalled_at"] = timestamp(
                self.clock()
            )
        return results

    def observe(self, task: str, selected=(), threshold: float = OBSERVE_THRESHOLD) -> List[Dict[str, Any]]:
        """Base observe, with the score scale recalibrated for cosine similarity."""
        return super().observe(task, selected=selected, threshold=threshold)

    def preflight(self, task: str, selected=(), limit: int = 5,
                  revive_threshold: float = REVIVE_THRESHOLD) -> Dict[str, Any]:
        """Base preflight, with the revive threshold recalibrated for cosine."""
        return super().preflight(
            task, selected=selected, limit=limit, revive_threshold=revive_threshold
        )
