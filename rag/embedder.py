"""
Gemini Embedding Wrapper.
Chunk metinlerini vektörlere (768 boyutlu) dönüştürür.

Teknik Notlar:
    - text-embedding-004: Google'ın en güncel çokdilli embedding modeli
    - Türkçe (TR2025) ve İngilizce (EG2025) aynı vektör uzayında temsil edilir
    - Batch işlem: 50 metin / request → API rate limit'e saygılı
    - Retry: Geçici hatalarda 3 deneme, üstel bekleme
"""

from __future__ import annotations

import time
import logging
from typing import Sequence

import google.generativeai as genai

from rag.config import (
    EMBEDDING_MODEL,
    EMBEDDING_BATCH_SIZE,
    EMBEDDING_DELAY_SEC,
    TASK_TYPE_INDEX,
    TASK_TYPE_QUERY,
)
from config.settings import settings

logger = logging.getLogger(__name__)


class Embedder:
    """
    Gemini text-embedding-004 ile metin → vektör dönüşümü.

    Kullanım:
        embedder = Embedder()
        vectors = embedder.embed_documents(["metin 1", "metin 2"])
        query_vec = embedder.embed_query("PASI eşiği nedir?")
    """

    def __init__(self) -> None:
        api_key = settings.gemini_api_key
        self._model = EMBEDDING_MODEL
        self.ready = bool(api_key)
        if not self.ready:
            logger.warning(
                "[Embedder] GEMINI_API_KEY ayarlı değil; vektör embedding devre dışı. "
                "Çevrimdışı BM25 arama modu aktif."
            )
            return
        genai.configure(api_key=api_key)
        logger.info("[Embedder] Gemini %s hazır.", self._model)

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """
        Belge embedding'leri üret (indexleme için).
        Batch işlem ve rate limiting içerir.

        Args:
            texts: Embed edilecek metin listesi.

        Returns:
            Her metne karşılık gelen vektör listesi.
        """
        if not self.ready:
            raise RuntimeError(
                "GEMINI_API_KEY ortam değişkeni ayarlanmamış. "
                ".env dosyasını kontrol edin."
            )

        all_vectors: list[list[float]] = []
        total = len(texts)

        for batch_start in range(0, total, EMBEDDING_BATCH_SIZE):
            batch = texts[batch_start: batch_start + EMBEDDING_BATCH_SIZE]
            batch_end = min(batch_start + EMBEDDING_BATCH_SIZE, total)

            vectors = self._embed_with_retry(batch, task_type=TASK_TYPE_INDEX)
            all_vectors.extend(vectors)

            print(
                f"  Embedding: {batch_end}/{total} "
                f"({batch_end/total*100:.0f}%)",
                end="\r",
            )

            # Rate limiting — sadece batch aralarında bekle
            if batch_end < total:
                time.sleep(EMBEDDING_DELAY_SEC)

        print()  # newline after \r progress
        return all_vectors

    def embed_query(self, text: str) -> list[float]:
        """
        Tek sorgu embedding'i üret (retrieval için).
        RETRIEVAL_QUERY task type kullanılır — indexlemeden farklı.
        Kullanıcı arayüzünde hızlı yanıt ve çevrimdışı geçiş için kısa timeout kullanılır.
        """
        if not self.ready:
            raise RuntimeError("Gemini embedding devre dışı (GEMINI_API_KEY ayarlı değil).")
        vectors = self._embed_with_retry([text], task_type=TASK_TYPE_QUERY, max_retries=2, is_interactive=True)
        return vectors[0]

    def _embed_with_retry(
        self,
        texts: list[str],
        task_type: str,
        max_retries: int = 8,
        is_interactive: bool = False,
    ) -> list[list[float]]:
        """
        Üstel ve kota duyarlı bekleme ile retry mantığı.
        429 Rate limit veya geçici API hatalarında adaptif bekler.
        is_interactive=True ise (kullanıcı aramaları) ağ/DNS kesintisinde hızla BM25'e geçer.
        """
        import re

        timeout = 6.0 if is_interactive else 30.0

        for attempt in range(max_retries):
            try:
                result = genai.embed_content(
                    model=self._model,
                    content=texts,
                    task_type=task_type,
                    request_options={"timeout": timeout},
                )
                embeddings = result.get("embedding", [])

                # Tek metin gönderildiğinde API bazen liste değil dict döner
                if embeddings and isinstance(embeddings[0], (int, float)):
                    embeddings = [embeddings]

                return embeddings  # type: ignore[return-value]

            except Exception as exc:
                err_str = str(exc).lower()
                is_quota = "429" in err_str or "quota" in err_str or "exhausted" in err_str
                is_offline = any(
                    k in err_str
                    for k in (
                        "dns",
                        "name resolution",
                        "failed to connect",
                        "network",
                        "nodename nor servname",
                        "api_key",
                        "api key",
                    )
                )

                # Çevrimdışı / ağ erişim hatasında kullanıcıyı bekletmeden hızlıca BM25 fallback'e düş
                if is_interactive and is_offline:
                    logger.warning("[Embedder] Ağ/API erişilemedi (%s). Yerel BM25 moduna geçiliyor.", exc)
                    raise

                if is_interactive:
                    wait = 0.5 + (attempt * 0.5)
                elif is_quota:
                    # Hata mesajında "retry in X.Xs" varsa yakala
                    retry_match = re.search(r"retry\s+in\s+([\d\.]+)\s*s", err_str)
                    if retry_match:
                        suggested = float(retry_match.group(1))
                        wait = max(suggested + 3.0, 20.0 + (attempt * 15))
                    else:
                        wait = 20.0 + (attempt * 15)  # 20s, 35s, 50s, 65s, 80s...
                else:
                    wait = 2.0 ** attempt

                if attempt < max_retries - 1:
                    logger.warning(
                        "[Embedder] API uyarısı (%s), %.1fs beklenip tekrar denenecek (deneme %d/%d)...",
                        'Kota/RateLimit 429' if is_quota else 'Hata',
                        wait, attempt + 1, max_retries,
                    )
                    time.sleep(wait)
                else:
                    logger.error("[Embedder] Tüm denemeler başarısız: %s", exc)
                    raise

        return []  # mypy için (ulaşılamaz)
