"""
Data Loss Prevention (DLP) — Klinik Not Kişisel Veri Maskeleme
==============================================================
Hekimin serbest metin klinik notu LLM'e veya Audit DB'ye gitmeden önce
olası kişisel tanımlayıcıların (TCKN, telefon, e-posta, IBAN, IP vb.)
maskelenmesini sağlar. Klinik gözlem içeriği korunur.
"""

from __future__ import annotations

import re

_DLP_PATTERNS: tuple[tuple[str, str], ...] = (
    # IBAN: TR + 24 rakam (telefon/genel rakam kurallarından ÖNCE kontrol edilir)
    (r"\bTR(?:\s*[0-9]){24}\b", "[GİZLENDİ-IBAN]"),
    # E-posta adresleri
    (r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}", "[GİZLENDİ-EPOSTA]"),
    # IPv4 adresleri
    (r"\b(?:[0-9]{1,3}\.){3}[0-9]{1,3}\b", "[GİZLENDİ-IP]"),
    # 11 haneli TC Kimlik Numarası (ilk hane 1-9, tam sınır)
    (r"(?<![0-9])[1-9][0-9]{10}(?![0-9])", "[GİZLENDİ-TC]"),
    # Türk cep telefon numaraları: +905xx, +90 05xx, 05xx, 0(5xx), 5xx (sınır korumalı)
    (
        r"(?<![A-Za-z0-9])(?:\+?90[\s\-]?0?[\s\-]?|0[\s\-]?)?\(?5[0-9]{2}\)?[\s\-]?[0-9]{3}[\s\-]?[0-9]{2}[\s\-]?[0-9]{2}(?![0-9])",
        "[GİZLENDİ-TEL]",
    ),
    # Genel uzun rakam dizileri (>=8 haneli — seri/dosya numarası görünümlü)
    (r"\b[0-9]{8,}\b", "[GİZLENDİ]"),
)


def sanitize_hekim_notu(text: str) -> str:
    """
    Serbest hekim notundaki olası kişisel tanımlayıcıları maskeler.
    Boş/None dışı olmayan değerleri olduğu gibi döner.
    """
    if not text:
        return text

    sanitized = text
    for pattern, replacement in _DLP_PATTERNS:
        sanitized = re.sub(pattern, replacement, sanitized, flags=re.IGNORECASE)

    return sanitized
