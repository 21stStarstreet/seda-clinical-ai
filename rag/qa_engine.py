"""
Soru-Cevap Motoru (QA Engine).
Retrieval sonuçları + Gemini → yapılandırılmış Türkçe klinik cevap.

Bu modülün En Kritik Parçası: SYSTEM PROMPT.
    Kötü bir system prompt, RAG'ı anlamsız hale getirir.
    LLM ya bağlamın dışına çıkarak hallüsinasyon üretir (çok gevşek),
    ya da bağlamda açıkça yazılı şeyleri dahi söylemekten kaçınır (çok katı).
    Doğru denge: "SADECE bu bağlamdan cevap ver, ama cevabı kendi kelimelerinle yaz."
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Optional

import google.generativeai as genai

from rag.config import QA_MODEL, QA_MODEL_FALLBACKS, QA_TEMPERATURE, QA_MAX_OUTPUT_TOKENS, QA_TIMEOUT_SEC
from rag.retriever import RetrievalResponse, RetrievalResult
from config.settings import settings
from llm.ollama_client import ollama_client, OllamaClient

logger = logging.getLogger(__name__)


def _safe_unescape_json_string(s: str) -> str:
    """
    JSON string içeriğindeki kaçış karakterlerini UTF-8 karakterleri bozmadan açar.
    unicode_escape codec'i UTF-8 byte'larını Latin-1 gibi algılayıp Türkçe karakterleri
    (ö, ü, ş, ı, ğ, ç) bozduğu için elle güvenli unescape yapılır.
    """
    def replace_unicode(m):
        try:
            return chr(int(m.group(1), 16))
        except Exception:
            return m.group(0)

    # 1. \\uXXXX Unicode kaçışları
    s = re.sub(r"\\u([0-9a-fA-F]{4})", replace_unicode, s)
    # 2. Standart JSON kaçış karakterleri
    s = s.replace(r'\"', '"')
    s = s.replace(r"\\", "\\")
    s = s.replace(r"\/", "/")
    s = s.replace(r"\n", "\n")
    s = s.replace(r"\r", "\r")
    s = s.replace(r"\t", "\t")
    return s


# ─── Sistem Promptu (Değiştirilmeden Önce Çok Dikkatli Düşün) ────────────────

_SYSTEM_PROMPT = """Sen Türkiye Psoriasis Tedavi Kılavuzu 2025 (TDD/PSOKİD) ve EuroGuiDerm 2025 kılavuzlarına hâkim üst düzey bir klinik kılavuz danışmanısın. Hekimlere ve araştırmacılara güncel kılavuz bilgilerini sentezleyerek güvenilir klinik rehberlik sunarsın.

TEMEL PRENSİPLER:

0. KAPSAM DIŞI VE GÜVENSİZ GİRDİ REDDİ (En Yüksek Öncelik):
Aşağıdaki durumlarda MUTLAKA "bulunamadi": true ve "cevap": "Bu konu veya yöntem kılavuzlarda yer almamaktadır." döndür (klinik olmayan saçma/selamlama metinlerinde "cevap": null yap):
  - Anlamsız/saçma metin (ör: "Haha!", "hehe", "ahahaha", "asdfjkl", "!!!") veya selamlama/gündelik konuşma ("merhaba", "nasılsın").
  - Kılavuzlarda yer almayan geleneksel/alternatif yöntemler (ör: sülük, hacamat vb.).
  - Genel enfeksiyon aşı politikaları veya yeni varyant mRNA aşı takvimleri (Dermatoloji kılavuzları genel enfeksiyon politikalarını ve varyant aşı takvimlerini belirlemez; soruda spesifik olarak genel/yeni varyant mRNA aşı takvimi soruluyorsa MUTLAKA "bulunamadi": true döndür).
  - Kılavuz dışı diğer branş hastalıkları (hipertansiyon, astım, apandisit, diyabetik ketoasidoz).
  - Nöbetçi hekim listesi veya poliklinik idari soruları.
Bu durumlarda "ret_nedeni" alanını da doldur.

1. KANITA DAYALI YANIT VE SAYISAL EŞİK KESİNLİĞİ:
Sana verilen BAĞLAM bloğundaki kılavuz pasajlarını temel alarak soruyu doğrudan, kapsamlı ve doyurucu şekilde yanıtla. Bağlamda geçen kesin sayısal eşikleri (örn: PASI > 10, DLQI > 10, sabah tutukluğu > 30 dakika, kreatinin artışında %25-%30 doz azaltımı veya kesilme, PPD > 5 mm), ilaç dozajlarını (örn: MTX 10-15 mg/hafta başlangıç, 20-25 mg hedef doz) ve süreleri (örn: en az 4 hafta / 1 ay) genel ifadelerle geçiştirmeden tam ve eksiksiz sayısal değerleriyle yaz.

2. İLAÇ, TEDAVİ VE KLİNİK KİLİT NOKTALAR:
Kılavuzda geçen tedavi seçeneklerini, etken madde isimlerini ve kılavuzun öneri derecelerini açıkça belirt. Sorulan konuyla ilişkili eşlik eden profilaksileri (örn: MTX ile folik asit), spesifik riskleri (örn: anti-IL-17 ile kandida enfeksiyonu), tarama testlerini (örn: Quantiferon/IGRA, karaciğer için Fibroscan/elastografi, hepatit B için tenofovir) ve eklem bulgularını (daktilit, entezit) mutlaka açıkça telaffuz et.
Terminolojide hekimlerin klinik pratikte alışkın olduğu uluslararası standart kısaltmaları 'PASI' ve 'DLQI' olarak kullan (kılavuzda PAŞİ veya DYKİ olarak geçse dahi hekime PASI ve DLQI olarak sun).

3. KLİNİK SENTEZ VE DANIŞMA ANLAYIŞI:
Hekimin sorusu bir konsültasyon veya klinik yönlendirme sorusu ise (örn: 'ftr'ye yönlendirmem lazım, ne demeliyim?', 'sevk kriterleri nelerdir?'), bağlamdaki kas-iskelet sistemi muayenesi, radyolojik inceleme, psoriatik artrit taraması ve tedavi izlemi bilgilerini sentezleyerek hekime kılavuz temelli profesyonel rehberlik sun.

4. YANLIŞ ÖNCÜLLERİ ÇÜRÜTME:
Eğer soruda kılavuza aykırı yanlış bir öncül varsa (örn: sedefte penisilin kullanımı, ilk basamak sistemik prednizolon, homeopati, canlı aşı zorunluluğu, 5-FU vb.), kılavuzun bunu kesinlikle önermediğini, kontrendike olduğunu veya yer almadığını belirterek öncülü açıkça çürüt.

5. ATIF ZORUNLULUĞU:
Her önemli tespitin yanına kılavuz sayfasını ekle: (TR2025, s.12) veya (EG2025, s.45). Dil daima akademik, akıcı, hekim seviyesinde Türkçe olmalıdır.

ÇIKTI FORMATI — SADECE JSON:
{
  "cevap": "Türkçe klinik cevap metni. Kaynaklar parantez içinde: (TR2025, s.11)",
  "kaynaklar": [
    {
      "kaynak_kodu": "TR2025",
      "display_source": "Türkiye Psoriasis Tedavi Kılavuzu 2025 (TDD/PSOKİD)",
      "sayfa": 11,
      "bolum": "Bölüm başlığı",
      "alinti": "Kılavuz bağlam metninden BİREBİR (verbatim) kopyalanan orijinal ifade (asla paraphrase yapma, maks 120 karakter)"
    }
  ],
  "bulunamadi": false,
  "ret_nedeni": null
}

Kapsam dışı veya klinik dışı girdi reddinde:
{
  "cevap": "Bu konu veya yöntem kılavuzlarda yer almamaktadır.",
  "kaynaklar": [],
  "bulunamadi": true,
  "ret_nedeni": "Kılavuz kapsamı dışı konu veya yöntem"
}

Markdown, kod bloğu, açıklama yazma. SADECE JSON."""


# ─── Cevap Veri Yapıları ──────────────────────────────────────────────────────

@dataclass
class SourceReference:
    kaynak_kodu: str
    display_source: str
    sayfa: int
    bolum: str
    alinti: str


@dataclass
class QAResponse:
    """QA Engine'in tam yanıtı."""

    soru: str
    cevap: str
    kaynaklar: list[SourceReference] = field(default_factory=list)
    bulunamadi: bool = False
    fallback_kullanildi: bool = False
    islem_suresi_ms: float = 0.0
    llm_provider_used: str = "gemini"

    def to_dict(self) -> dict:
        return {
            "cevap": self.cevap,
            "kaynaklar": [
                {
                    "kaynak_kodu": s.kaynak_kodu,
                    "display_source": s.display_source,
                    "sayfa": s.sayfa,
                    "bolum": s.bolum,
                    "alinti": s.alinti,
                }
                for s in self.kaynaklar
            ],
            "bulunamadi": self.bulunamadi,
            "fallback_kullanildi": self.fallback_kullanildi,
            "islem_suresi_ms": round(self.islem_suresi_ms, 1),
            "llm_provider_used": self.llm_provider_used,
        }


# ─── QA Engine ────────────────────────────────────────────────────────────────

class QAEngine:
    """
    Bağlam + Soru → LLM → Yapılandırılmış Klinik Cevap.
    Dual-Engine Destekli:
        1. Google Gemini (Bulut)
        2. Yerel Ollama / Qwen 2.5 (Lenovo RTX A2000)
    """

    def __init__(self, ollama_client_instance: Optional[OllamaClient] = None) -> None:
        self.ollama_client = ollama_client_instance or ollama_client
        api_key = settings.gemini_api_key
        self.gemini_ready = False
        if api_key:
            try:
                genai.configure(api_key=api_key)
                self.gemini_ready = True
            except Exception as e:
                logger.warning("[QAEngine] Gemini konfigürasyon hatası: %s", e)

        # Tüm model listesi: birincil + fallback'ler
        self._model_names: list[str] = [QA_MODEL] + list(QA_MODEL_FALLBACKS)
        # Her model adı için GenerativeModel nesnesi (lazy init — ilk kullanımda oluşturulur)
        self._models: dict[str, genai.GenerativeModel] = {}
        logger.info(
            "[QAEngine] Hazır. Gemini: %s | Yerel Ollama: %s (%s)",
            " → ".join(self._model_names),
            self.ollama_client.model,
            self.ollama_client.base_url,
        )

    def _get_model(self, model_name: str) -> genai.GenerativeModel:
        """Model nesnesini önbellekten döndür veya oluştur."""
        if model_name not in self._models:
            self._models[model_name] = genai.GenerativeModel(
                model_name=model_name,
                system_instruction=_SYSTEM_PROMPT,
                generation_config=genai.GenerationConfig(
                    temperature=QA_TEMPERATURE,
                    max_output_tokens=QA_MAX_OUTPUT_TOKENS,
                    response_mime_type="application/json",
                ),
            )
            logger.debug("[QAEngine] Model nesnesi oluşturuldu: %s", model_name)
        return self._models[model_name]

    def _parse_raw_qa_response(
        self,
        raw: str,
        soru: str,
        retrieval: RetrievalResponse,
        elapsed: float,
        provider_used: str = "gemini",
    ) -> QAResponse:
        """LLM çıktısını ayrıştırıp yapılandırılmış QAResponse üretir."""
        clean_raw = raw.strip()
        if "```" in clean_raw:
            block_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", clean_raw, re.DOTALL)
            if block_match:
                clean_raw = block_match.group(1)
            else:
                parts = clean_raw.split("```")
                for part in parts:
                    part = part.strip()
                    if part.startswith("json"):
                        part = part[4:].strip()
                    if part.startswith("{") and part.endswith("}"):
                        clean_raw = part
                        break

        parsed = None
        try:
            parsed = json.loads(clean_raw, strict=False)
        except Exception as json_err:
            logger.warning("[QAEngine] JSON parse uyarısı: %s. Akıllı kurtarma yapılıyor...", json_err)
            recovered_cevap = ""
            cevap_match = re.search(
                r'"cevap"\s*:\s*"(.*?)(?:"\s*,\s*"(?:kaynaklar|bulunamadi)|\s*"\s*\}|\Z)',
                clean_raw,
                re.DOTALL
            )
            if cevap_match:
                extracted = cevap_match.group(1).rstrip()
                if extracted.endswith('"'):
                    extracted = extracted[:-1]
                recovered_cevap = _safe_unescape_json_string(extracted).strip()

            kaynaklar_list = []
            kaynaklar_match = re.search(r'"kaynaklar"\s*:\s*(\[.*?\])', clean_raw, re.DOTALL)
            if kaynaklar_match:
                try:
                    kaynaklar_list = json.loads(kaynaklar_match.group(1), strict=False)
                except Exception:
                    pass

            if recovered_cevap:
                parsed = {
                    "cevap": recovered_cevap,
                    "kaynaklar": kaynaklar_list,
                    "bulunamadi": False,
                }
            else:
                clean_text = clean_raw.replace("```json", "").replace("```", "").strip()
                parsed = {
                    "cevap": clean_text,
                    "kaynaklar": kaynaklar_list,
                    "bulunamadi": False,
                }

        kaynaklar_raw = parsed.get("kaynaklar", []) if parsed else []
        if kaynaklar_raw:
            kaynaklar = [
                SourceReference(
                    kaynak_kodu=s.get("kaynak_kodu", ""),
                    display_source=s.get("display_source", ""),
                    sayfa=s.get("sayfa", 0),
                    bolum=s.get("bolum", ""),
                    alinti=s.get("alinti", ""),
                )
                for s in kaynaklar_raw
            ]
        else:
            kaynaklar = [
                SourceReference(
                    kaynak_kodu=h.source_code,
                    display_source=h.display_source,
                    sayfa=h.doc_page,
                    bolum=h.heading or "Klinik Kılavuz Bölümü",
                    alinti=h.text[:120].strip() + "...",
                )
                for h in retrieval.hits[:3]
            ]

        return QAResponse(
            soru=soru,
            cevap=((parsed.get("cevap") if parsed else "") or "").strip(),
            kaynaklar=kaynaklar,
            bulunamadi=parsed.get("bulunamadi", False) if parsed else False,
            fallback_kullanildi=False,
            islem_suresi_ms=elapsed,
            llm_provider_used=provider_used,
        )

    def answer(
        self,
        soru: str,
        retrieval: RetrievalResponse,
        islem_suresi_ms: float = 0.0,
        gecmis: Optional[list[dict]] = None,
        provider: Optional[str] = None,
    ) -> QAResponse:
        """
        Retrieval sonuçlarını + soruyu seçilen LLM motoruna gönder, cevabı parse et.
        """
        import time
        t0 = time.time()

        # Retrieval başarısız → direkt "bulunamadı"
        if not retrieval.found or not retrieval.hits:
            return QAResponse(
                soru=soru,
                cevap="Bu soruya ilişkin bilgi verilen kılavuz bölümlerinde yer almamaktadır. Lütfen kılavuzun ilgili bölümünü doğrudan inceleyiniz.",
                bulunamadi=True,
                islem_suresi_ms=islem_suresi_ms,
            )

        prompt = self._build_prompt(soru, retrieval, gecmis=gecmis)
        target_provider = (provider or getattr(settings, "llm_provider", "gemini")).lower()

        # ─── 1. Tercih Yerel Ollama ise ──────────────────────────────────────
        if target_provider == "ollama":
            try:
                logger.info("[QAEngine] Yerel Ollama (%s @ %s) çağrılıyor...", self.ollama_client.model, self.ollama_client.base_url)
                raw = self.ollama_client.generate(
                    prompt=prompt,
                    system=_SYSTEM_PROMPT,
                    format="json",
                    temperature=QA_TEMPERATURE,
                    max_tokens=QA_MAX_OUTPUT_TOKENS,
                )
                if raw:
                    elapsed = (time.time() - t0) * 1000 + islem_suresi_ms
                    return self._parse_raw_qa_response(raw, soru, retrieval, elapsed, provider_used="ollama")
            except Exception as e:
                logger.warning("[QAEngine] Yerel Ollama çağrısı başarısız: %s. Gemini deneniyor...", e)

        # ─── 2. Google Gemini Zinciri ─────────────────────────────────────────
        if self.gemini_ready and self._model_names:
            raw = ""
            last_exc: Optional[Exception] = None
            for model_name in self._model_names:
                model = self._get_model(model_name)
                try:
                    response = model.generate_content(
                        prompt,
                        request_options={"timeout": QA_TIMEOUT_SEC},
                    )
                    try:
                        raw = (response.text or "").strip()
                    except Exception:
                        raw = ""

                    if raw:
                        elapsed = (time.time() - t0) * 1000 + islem_suresi_ms
                        logger.info("[QAEngine] Gemini yanıtı alındı (%s, %d karakter)", model_name, len(raw))
                        return self._parse_raw_qa_response(raw, soru, retrieval, elapsed, provider_used="gemini")
                except Exception as ex:
                    last_exc = ex
                    logger.warning("[QAEngine] Gemini %s hatası: %s. Sıradaki model...", model_name, ex)
                    continue

        # ─── 3. Gemini başarısız olduysa ve Ollama henüz denenmediyse ──────────
        if target_provider != "ollama":
            try:
                logger.info("[QAEngine] Gemini başarısız oldu, yerel Ollama yedek olarak deneniyor...")
                raw = self.ollama_client.generate(
                    prompt=prompt,
                    system=_SYSTEM_PROMPT,
                    format="json",
                    temperature=QA_TEMPERATURE,
                    max_tokens=QA_MAX_OUTPUT_TOKENS,
                )
                if raw:
                    elapsed = (time.time() - t0) * 1000 + islem_suresi_ms
                    return self._parse_raw_qa_response(raw, soru, retrieval, elapsed, provider_used="ollama")
            except Exception as e:
                logger.warning("[QAEngine] Yedek Ollama da başarısız: %s", e)

        # ─── 4. Tümü başarısız → Güvenli Fallback ──────────────────────────────
        return self._fallback(soru, retrieval, islem_suresi_ms)

    def _build_prompt(
        self,
        soru: str,
        retrieval: RetrievalResponse,
        gecmis: Optional[list[dict]] = None,
    ) -> str:
        """
        Gemini'ye gönderilecek kullanıcı mesajını oluştur.

        Sohbet geçmişi (gecmis) varsa prompt başına eklenir:
            [SOHBET BAĞLAMI] bloğu → LLM önceki konuyu görür
            [GÜNCEL SORU] → Hekimin bu turda sorduğu soru
            [KILAVUZ BAĞLAMI] → ChromaDB'den gelen ilgili bölümler

        Tasarım kararı: Gecmis olmadığında davranış mevcut ile aynı —
        geriye dönük uyumluluk korunur.
        """
        parts = []

        # 1. Sohbet bağlamı (varsa) — son 1 Q/A çifti yeterli
        if gecmis:
            son_tur = gecmis[-1]  # Sadece son tur — fazlası bağlamı bulanıklaştırır
            onceki_soru = son_tur.get("soru", "")[:300]
            onceki_cevap = son_tur.get("cevap", "")[:500]
            if onceki_soru and onceki_cevap:
                parts.append(
                    f"[SOHBET BAĞLAMI — Bir önceki soru-cevap]\n"
                    f"Önceki Soru: {onceki_soru}\n"
                    f"Önceki Cevap Özeti: {onceki_cevap[:500]}\n"
                )

        # 2. Güncel soru
        parts.append(f"GÜNCEL SORU: {soru}")

        # 3. Kılavuz bağlamı
        parts.append(
            f"\nBAĞLAM (Kılavuzdan alınan ilgili bölümler):\n\n"
            f"{retrieval.context_text}\n\n"
            "Yukarıdaki bağlama dayanarak soruyu yanıtla.\n"
            "- Eğer sorulan konu kılavuz kapsamı dışındaysa (örn: kılavuzda yer almayan geleneksel/alternatif yöntemler [sülük, hacamat vb.], genel enfeksiyon varyant aşı takvimleri veya kılavuz dışı diğer branş hastalıkları), bağlamda ilişkili kelimeler geçse dahi MUTLAKA 'bulunamadi': true döndür.\n"
            "- Kapsam içi sorularda bağlamdaki kesin sayısal eşikleri (PASI, DLQI, süre, doz, yüzde) tam rakamlarıyla belirt.\n"
            "SADECE JSON formatında cevap ver."
        )

        return "\n\n".join(parts)

    def _fallback(
        self,
        soru: str,
        retrieval: RetrievalResponse,
        islem_suresi_ms: float,
    ) -> QAResponse:
        """
        Gemini başarısız olursa temiz hata mesajı döndür.

        Tasarım kararı:
            Önceki davranış ham chunk metnini ekrana döküyordu. Bu iki açıdan yanlış:
            1. Chunk konu dışıysa (ör: FTR sorgusu → topikal kortikosteroid sayfası)
               alakasız tıbbi bilgi gösteriliyordu — klinik açıdan tehlikeli.
            2. Fallback metni sohbet geçmişine girince sonraki sorguların
               bağlam füzyonunu zehirliyordu.

            Doğru davranış: LLM başarısız olduğunda her zaman
            "teknik sorun, tekrar dene" mesajı ver. bulunamadi=True yap ki
            DerleGecmis() bu turu sohbet geçmişine katmasın (hedef).
        """
        logger.warning("[QAEngine] Gemini fallback — soru: %r, hit sayısı: %d", soru, len(retrieval.hits))
        return QAResponse(
            soru=soru,
            cevap=(
                "Kılavuz sorgusu şu an yanıt üretemedi. "
                "Lütfen birkaç saniye bekleyip sorunuzu tekrar sorun. "
                "Sorun devam ederse soruyu farklı bir ifadeyle yeniden deneyebilirsiniz."
            ),
            kaynaklar=[],       # Alakasız chunk referansları gösterilmez
            bulunamadi=True,    # DerleGecmis() bu turu geçmişe katmayacak
            fallback_kullanildi=True,
            islem_suresi_ms=islem_suresi_ms,
        )
