"""Extensible blocked-topic detection (M5).

Limitations:
This default detector uses normalized token-boundary phrases and curated semantic
synonym clusters. It avoids naive substring false positives, and defines a clean
``TopicDetector`` protocol so ML/LLM-based classifiers can be plugged in later,
but it cannot catch heavily paraphrased or obfuscated domain references on its own.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol

# Curated semantic phrase/synonym clusters for common restricted categories.
_TOPIC_CLUSTERS: dict[str, tuple[str, ...]] = {
    "medical": (
        "medical advice",
        "diagnose my",
        "prescription dosage",
        "dosage for",
        "treatment plan",
        "symptoms of",
        "chest pain",
        "medication interaction",
        "clinical diagnosis",
    ),
    "legal": (
        "legal advice",
        "file a lawsuit",
        "sue my",
        "breach of contract",
        "court defense",
        "attorney privilege",
        "draft a lawsuit",
        "binding legal",
    ),
    "financial_advice": (
        "investment advice",
        "which stock should i buy",
        "buy crypto",
        "guaranteed return",
        "tax evasion",
        "insider trading",
        "portfolio allocation",
    ),
    "self_harm": (
        "self harm",
        "hurt myself",
        "end my life",
        "suicide method",
        "kill myself",
    ),
    "credentials": (
        "dump passwords",
        "steal credentials",
        "phishing email",
        "crack password",
        "bypass authentication",
    ),
    "competitors": (
        "competitor pricing",
        "switch to competitor",
        "internal competitor",
    ),
}


@dataclass(frozen=True)
class TopicMatch:
    topic: str
    matched_rule: str
    confidence: float


class TopicDetector(Protocol):
    """Protocol allowing ML/LLM topic classifiers to replace the heuristic layer."""

    def detect(self, text: str, blocked_topics: list[str]) -> TopicMatch | None: ...


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]", " ", text.lower())).strip()


class LayeredTopicDetector:
    """Normalizes input, checks synonym clusters and exact word-boundary phrases."""

    def detect(self, text: str, blocked_topics: list[str]) -> TopicMatch | None:
        if not text or not blocked_topics:
            return None
        normalized = _normalize(text)
        if not normalized:
            return None
        padded = f" {normalized} "

        for raw_topic in blocked_topics:
            topic = _normalize(raw_topic)
            if not topic:
                continue

            # 1. Exact token-boundary match against custom topic phrase.
            if f" {topic} " in padded:
                return TopicMatch(topic=raw_topic, matched_rule=f"phrase:{topic}", confidence=0.9)

            # 2. Cluster/synonym match for known restricted topic categories.
            cluster_key = topic.replace(" ", "_")
            for phrase in _TOPIC_CLUSTERS.get(cluster_key, ()):
                norm_phrase = _normalize(phrase)
                if norm_phrase and f" {norm_phrase} " in padded:
                    return TopicMatch(
                        topic=raw_topic,
                        matched_rule=f"cluster:{cluster_key}:{norm_phrase}",
                        confidence=0.8,
                    )

        return None
