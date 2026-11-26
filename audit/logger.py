"""
Audit Log Sistemi (Faz 4: KVKK Uyumlu Şifreleme Eklendi)
==========================================================
Her tahmin: girdi + çıktı + SHAP + LLM açıklama + timestamp.
SQLAlchemy ORM ile SQLite (geliştirme) / PostgreSQL (üretim).

Faz 4 değişikliği:
    Hassas klinik alanlar (input_json, shap_json, llm_explanation)
    Fernet/AES-128 ile şifrelenerek kaydedilir.
    Disk üzerinde açık metin hasta verisi bulunmaz → KVKK uyumlu.

Öğrenme notu — Fernet şifreleme:
    Fernet simetrik şifrelemedir (AES-128-CBC + HMAC-SHA256).
    Tek bir anahtar hem şifreler hem çözer.
    Anahtar .env dosyasında saklanır, kaynak koda girmez.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import date, datetime, timezone
import functools
from typing import Optional

from cryptography.fernet import Fernet
from sqlalchemy import create_engine, Column, Integer, String, Text, DateTime, Date, Float, inspect, text
from sqlalchemy.orm import declarative_base, sessionmaker

from config.dlp import sanitize_hekim_notu
from config.settings import settings
from explainability.feature_labels import get_feature_display_name
from llm.guidelines_kb import guidelines_kb

log = logging.getLogger(__name__)

Base = declarative_base()


# ─── Şifreleme Yardımcısı ─────────────────────────────────────────────────────

@functools.lru_cache(maxsize=1)
def _get_cipher() -> Fernet:
    """
    Settings'ten şifreleme anahtarını okur ve Fernet nesnesi döner.
    Performans için lru_cache ile önbelleğe alınmıştır.
    """
    key = settings.encryption_key
    return Fernet(key.encode() if isinstance(key, str) else key)


def encrypt_field(value: str) -> str:
    """Metni Fernet ile şifrele, base64 string döndür."""
    if not value:
        return value
    cipher = _get_cipher()
    return cipher.encrypt(value.encode("utf-8")).decode("utf-8")


def decrypt_field(value: str) -> str:
    """Fernet şifrelenmiş metni çöz."""
    if not value:
        return value
    try:
        cipher = _get_cipher()
        return cipher.decrypt(value.encode("utf-8")).decode("utf-8")
    except Exception as e:
        # Eski (şifrelenmemiş) kayıtlar veya anahtar uyumsuzluğu için geri dönüş
        log.warning("[Audit] decrypt_field başarısız (ham değer döndürüldü): %s", e)
        return value


# ─── TC Hash Yardımcısı ───────────────────────────────────────────────────────

def hash_tc(tc_no: str) -> str:
    """TC Kimlik No'nun SHA-256 hash'ini üret (geri döndürülemez, sadece arama için)."""
    return hashlib.sha256(tc_no.strip().encode("utf-8")).hexdigest()


# ─── Hasta Kimlik Tablosu (Legacy - Supabase/PostgreSQL'e kaydedilmez) ─────────
LegacyPatientBase = declarative_base()

class Patient(LegacyPatientBase):
    """
    Hasta kimlik bilgileri tablosu (Legacy yerel model).
    Zero-PII mimarisi gereği bu tablo PostgreSQL/Supabase bulutuna ASLA kaydedilmez.
    """

    __tablename__ = "patients"

    id = Column(Integer, primary_key=True, autoincrement=True)
    tc_hash = Column(String(64), nullable=False, unique=True, index=True)
    tc_encrypted        = Column(Text, nullable=False)
    ad_soyad            = Column(Text, nullable=False)
    dogum_tarihi        = Column(Text, nullable=True)
    cinsiyet            = Column(String(20), nullable=True)
    telefon             = Column(Text, nullable=True)
    kan_grubu           = Column(String(10), nullable=True)
    ilk_tani_tarihi     = Column(Date, nullable=True)
    hekim_notu          = Column(Text, nullable=True)
    kayit_tarihi = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)


# ─── ORM Modeli (Sadece Anonim Tahmin ve Klinik Loglar) ─────────────────────────

class PredictionLog(Base):
    """
    Audit log tablosu — her satır bir tahmin kaydıdır.
    Zero-PII: TC, ad, soyad, cinsiyet, doğum tarihi vb. kişisel veri ASLA içermez.
    """

    __tablename__ = "prediction_logs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    timestamp = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    hasta_id = Column(String(50), nullable=True, index=True)
    model_version = Column(String(20), nullable=False)

    # Girdi — ŞİFRELİ (Fernet) - Yalnızca anonim klinik özellikler
    input_json = Column(Text, nullable=False)

    # ML Çıktısı — açık (zaten anonim binary değerler)
    pred_ftr = Column(Integer, nullable=False)
    pred_aile_hekimligi = Column(Integer, nullable=False)
    pred_sistemik_tedavi = Column(Integer, nullable=False)
    prob_ftr = Column(Float, nullable=False)
    prob_aile_hekimligi = Column(Float, nullable=False)
    prob_sistemik_tedavi = Column(Float, nullable=False)

    # SHAP — ŞİFRELİ (Fernet)
    shap_json = Column(Text, nullable=True)

    # LLM açıklama — ŞİFRELİ (Fernet)
    llm_explanation = Column(Text, nullable=True)

    # LLM kısa özet ("Hızlı Karar") — ŞİFRELİ (Fernet)
    llm_ozet = Column(Text, nullable=True)

    # LLM fallback kullanıldı mı? — açık
    llm_fallback_used = Column(Integer, nullable=False, default=0)

    # Açıklamayı üreten LLM motoru ('gemini' | 'ollama' | 'fallback') — açık metadata
    llm_provider_used = Column(String(32), nullable=True)

    # Seçilen resmi kılavuz atıfları (JSON listesi) — açık klinik dayanak metadatası
    kilavuz_atiflar_json = Column(Text, nullable=True)

    # Değerlendirmeyi gerçekleştiren hekimin görünen adı — açık audit metadatası
    hekim_adi = Column(String(120), nullable=True)

    # Ek branş / konsültasyon önerileri (hekim notu / komorbidite türevli) — ŞİFRELİ (Fernet)
    ek_yonlendirmeler_json = Column(Text, nullable=True)

    # İşlem süresi (ms) — açık
    processing_time_ms = Column(Float, nullable=True)


def _to_utc_iso(dt: Optional[datetime]) -> Optional[str]:
    """SQLite gibi timezone bilgisi düşüren motorlar için UTC offset'i garantile."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


# ─── Audit Logger Servisi ─────────────────────────────────────────────────────

class AuditLogger:
    """Tahmin loglarını şifreleyerek veritabanına kaydeden servis."""

    def __init__(self, database_url: str = ""):
        url = database_url or settings.database_url
        connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
        self.engine = create_engine(url, echo=False, connect_args=connect_args)
        Base.metadata.create_all(self.engine)
        self._ensure_schema_columns()
        self.SessionLocal = sessionmaker(bind=self.engine)
        print(f"[Audit] Veritabanı hazır (şifreli): {url}")

    def _ensure_schema_columns(self) -> None:
        """
        Mevcut SQLite / PostgreSQL tablolarında eksik kalan yeni sütunları
        geriye dönük uyumlu biçimde ekler (idempotent migrasyon).
        """
        inspector = inspect(self.engine)
        if not inspector.has_table("prediction_logs"):
            return

        existing_cols = {c["name"] for c in inspector.get_columns("prediction_logs")}
        expected_cols = {
            "llm_ozet": "TEXT",
            "llm_provider_used": "VARCHAR(32)",
            "kilavuz_atiflar_json": "TEXT",
            "hekim_adi": "VARCHAR(120)",
            "ek_yonlendirmeler_json": "TEXT",
        }

        missing = {k: v for k, v in expected_cols.items() if k not in existing_cols}
        if not missing:
            return

        with self.engine.begin() as conn:
            for col_name, col_type in missing.items():
                conn.execute(
                    text(f"ALTER TABLE prediction_logs ADD COLUMN {col_name} {col_type}")
                )
                log.info("[Audit] Şema güncellendi: prediction_logs.%s eklendi", col_name)

    def log(
        self,
        patient_dict: dict,
        prediction,
        shap_explanation: dict,
        llm_text: str,
        llm_fallback_used: bool = False,
        processing_time_ms: float = 0.0,
        patient_tc_hash: Optional[str] = None,
        llm_ozet: str = "",
        llm_provider_used: str = "gemini",
        kilavuz_atiflar: Optional[list[str]] = None,
        hekim_adi: Optional[str] = None,
        timestamp: Optional[datetime] = None,
        ek_yonlendirmeler: Optional[list[dict]] = None,
    ) -> int:
        """
        Tahmin kaydını şifreleyerek veritabanına yaz.
        Hibrit KVKK / Zero-PII: Açık hasta kimlikleri (TC, ad, soyad, doğum tarihi,
        ilk tanı tarihi, telefon) veritabanına KESİNLİKLE kaydedilmez.
        Serbest hekim notu DLP filtresiyle maskelendikten sonra Fernet ile şifrelenerek saklanır.
        """
        EXCLUDED_PII = {
            "extra_features", "patient_tc_hash", "tc_no", "tc", "hasta_adi",
            "ad_soyad", "dogum_tarihi", "ilk_tani_tarihi", "telefon",
        }
        sanitized_input = {k: v for k, v in patient_dict.items() if k not in EXCLUDED_PII}

        raw_note = sanitized_input.get("hekim_notu")
        if isinstance(raw_note, str):
            stripped_note = raw_note.strip()
            sanitized_input["hekim_notu"] = (
                sanitize_hekim_notu(stripped_note) if stripped_note else None
            )

        raw_input = json.dumps(sanitized_input, ensure_ascii=False)
        raw_shap = json.dumps(shap_explanation, ensure_ascii=False)
        atiflar_json = (
            json.dumps(kilavuz_atiflar, ensure_ascii=False)
            if kilavuz_atiflar is not None
            else None
        )
        raw_ek_json = (
            json.dumps(ek_yonlendirmeler, ensure_ascii=False)
            if ek_yonlendirmeler
            else None
        )

        with self.SessionLocal() as session:
            record = PredictionLog(
                timestamp=timestamp or datetime.now(timezone.utc),
                hasta_id=patient_dict.get("hasta_id"),
                model_version=prediction.model_version,
                # ── Hassas alanlar şifreli ──
                input_json=encrypt_field(raw_input),
                shap_json=encrypt_field(raw_shap),
                llm_explanation=encrypt_field(llm_text),
                llm_ozet=encrypt_field(llm_ozet) if llm_ozet else None,
                ek_yonlendirmeler_json=encrypt_field(raw_ek_json) if raw_ek_json else None,
                # ── Binary tahminler ve anonim metadata açık ──
                pred_ftr=int(prediction.labels.ftr),
                pred_aile_hekimligi=int(prediction.labels.aile_hekimligi),
                pred_sistemik_tedavi=int(prediction.labels.sistemik_tedavi),
                prob_ftr=prediction.probabilities["ftr"],
                prob_aile_hekimligi=prediction.probabilities["aile_hekimligi"],
                prob_sistemik_tedavi=prediction.probabilities["sistemik_tedavi"],
                llm_fallback_used=int(llm_fallback_used),
                llm_provider_used=llm_provider_used,
                kilavuz_atiflar_json=atiflar_json,
                hekim_adi=hekim_adi,
                processing_time_ms=processing_time_ms,
            )
            session.add(record)
            session.commit()
            session.refresh(record)
            return record.id

    def get_logs(self, limit: int = 100, hasta_id: Optional[str] = None) -> list[dict]:
        """
        Audit loglarını sorgula ve hassas alanları çöz.
        Bu metod yalnızca yetkili çağrılmalıdır (API katmanında kontrol edilir).
        """
        with self.SessionLocal() as session:
            query = session.query(PredictionLog).order_by(
                PredictionLog.timestamp.desc()
            )
            if hasta_id:
                query = query.filter(PredictionLog.hasta_id == hasta_id)
            records = query.limit(limit).all()

        result = []
        for r in records:
            input_json_str = decrypt_field(r.input_json) if r.input_json else None
            result.append({
                "id": r.id,
                "timestamp": _to_utc_iso(r.timestamp),
                "hasta_id": r.hasta_id,
                "hasta_adi": None,
                "model_version": r.model_version,
                "tahmin": {
                    "ftr": bool(r.pred_ftr),
                    "aile_hekimligi": bool(r.pred_aile_hekimligi),
                    "sistemik_tedavi": bool(r.pred_sistemik_tedavi),
                },
                "processing_time_ms": r.processing_time_ms,
                "patient_tc_hash": None,
                "hekim_adi": getattr(r, "hekim_adi", None),
                "llm_provider_used": getattr(r, "llm_provider_used", None),
                "input_json": input_json_str,
            })

        return result

    def get_logs_by_tc_hash(self, tc_hash: str, limit: int = 50) -> list[dict]:
        """Zero-PII mimarisi gereği TC bazlı log tutulmaz."""
        return []

    @staticmethod
    def _hydrate_shap_all_factors(shap_map: dict) -> dict:
        """
        Eski DB kayıtlarında yalnızca `tum_shap` varsa, PDF Tam Denetim Tablosu
        için `tum_faktorler` listesini dinamik olarak üretir.
        """
        if not isinstance(shap_map, dict):
            return {}
        for _, val in shap_map.items():
            if not isinstance(val, dict):
                continue
            if not val.get("tum_faktorler") and isinstance(val.get("tum_shap"), dict):
                sorted_pairs = sorted(
                    val["tum_shap"].items(),
                    key=lambda x: abs(float(x[1])),
                    reverse=True,
                )
                factors = []
                for feat_code, raw_val in sorted_pairs:
                    shap_val = round(float(raw_val), 4)
                    if shap_val > 0:
                        direction = "karar yönünde"
                        prefix = "+"
                    elif shap_val < 0:
                        direction = "karar aleyhine"
                        prefix = ""
                    else:
                        direction = "etkisiz"
                        prefix = ""
                    factors.append({
                        "ozellik": get_feature_display_name(feat_code),
                        "ozellik_kodu": feat_code,
                        "shap_degeri": shap_val,
                        "etki": f"{prefix}{shap_val:.3f} ({direction})",
                    })
                val["tum_faktorler"] = factors
        return shap_map

    def get_log_by_id(
        self,
        log_id: int,
        thresholds: Optional[dict[str, float]] = None,
    ) -> dict | None:
        """
        Spesifik bir log kaydını id ile getirir.
        Girdi parametreleri (input_json), SHAP açıklamaları (shap_json), LLM (llm_explanation/llm_ozet)
        alanlarını Fernet şifresinden çözerek ve kılavuz ayrıntılarını eşleyerek tam detaylı dict döner.
        """
        with self.SessionLocal() as session:
            r = session.query(PredictionLog).filter(PredictionLog.id == log_id).first()
            if not r:
                return None

            try:
                patient_input = json.loads(decrypt_field(r.input_json)) if r.input_json else {}
                if "yas" in patient_input and isinstance(patient_input["yas"], float):
                    patient_input["yas"] = int(patient_input["yas"])
                if "hastalik_suresi_ay" in patient_input and isinstance(patient_input["hastalik_suresi_ay"], float):
                    patient_input["hastalik_suresi_ay"] = int(patient_input["hastalik_suresi_ay"])
            except Exception as e:
                log.warning("[Audit] get_log_by_id patient_input JSON çözme hatası (id=%s): %s", log_id, e)
                patient_input = {}

            try:
                shap_aciklamalari = json.loads(decrypt_field(r.shap_json)) if r.shap_json else {}
                shap_aciklamalari = self._hydrate_shap_all_factors(shap_aciklamalari)
            except Exception as e:
                log.warning("[Audit] get_log_by_id shap_json çözme hatası (id=%s): %s", log_id, e)
                shap_aciklamalari = {}

            llm_aciklamasi = decrypt_field(r.llm_explanation) if r.llm_explanation else ""
            raw_ozet = getattr(r, "llm_ozet", None)
            llm_ozet = decrypt_field(raw_ozet) if raw_ozet else ""

            raw_ek_enc = getattr(r, "ek_yonlendirmeler_json", None)
            ek_yonlendirmeler: list[dict] = []
            if raw_ek_enc:
                try:
                    parsed_ek = json.loads(decrypt_field(raw_ek_enc))
                    if isinstance(parsed_ek, list):
                        ek_yonlendirmeler = parsed_ek
                except Exception as e:
                    log.warning(
                        "[Audit] get_log_by_id ek_yonlendirmeler_json çözme hatası (id=%s): %s",
                        log_id,
                        e,
                    )
                    ek_yonlendirmeler = []

            # Kılavuz atıflarını yükle; yoksa eski kayıtlar için klinik girdilerden türet
            raw_atiflar_json = getattr(r, "kilavuz_atiflar_json", None)
            kilavuz_atiflar: list[str]
            if raw_atiflar_json:
                try:
                    kilavuz_atiflar = json.loads(raw_atiflar_json)
                except Exception:
                    kilavuz_atiflar = []
            else:
                citations = guidelines_kb.get_relevant_citations(
                    ftr_karari=bool(r.pred_ftr),
                    sistemik_karari=bool(r.pred_sistemik_tedavi),
                    aile_hek_karari=bool(r.pred_aile_hekimligi),
                    pasi=patient_input.get("pasi_skoru"),
                    bsa=patient_input.get("bsa"),
                    dlqi=patient_input.get("dlqi"),
                    vki=patient_input.get("vki"),
                    ldl=patient_input.get("ldl"),
                    tirnak_tutulumu=bool(patient_input.get("tirnak_tutulumu", False)),
                    sabah_turuklugu=bool(patient_input.get("sabah_turuklugu_30dk", False)),
                    eklem_bulgulari=patient_input.get("eklem_bulgulari"),
                    sigara=bool(patient_input.get("sigara", False)),
                )
                kilavuz_atiflar = guidelines_kb.format_citations_for_api(citations)

            kilavuz_detaylari = guidelines_kb.resolve_citation_details_from_codes(kilavuz_atiflar)

            aktif_birimler = []
            if r.pred_ftr:
                aktif_birimler.append("Fizik Tedavi ve Rehabilitasyon (FTR)")
            if r.pred_aile_hekimligi:
                aktif_birimler.append("Aile Hekimliği")
            if r.pred_sistemik_tedavi:
                aktif_birimler.append("Sistemik Tedavi")

            def _thresh(key: str) -> Optional[float]:
                if thresholds and key in thresholds:
                    return round(float(thresholds[key]), 4)
                return None

            provider_used = getattr(r, "llm_provider_used", None) or (
                "fallback" if r.llm_fallback_used else (patient_input.get("llm_provider") or "gemini")
            )

            prediction_response = {
                "hasta_id": r.hasta_id,
                "tahmin": {
                    "ftr": {
                        "karar": bool(r.pred_ftr),
                        "olasilik": r.prob_ftr,
                        "goruntu_adi": "Fizik Tedavi ve Rehabilitasyon (FTR)",
                        "esik": _thresh("ftr"),
                    },
                    "aile_hekimligi": {
                        "karar": bool(r.pred_aile_hekimligi),
                        "olasilik": r.prob_aile_hekimligi,
                        "goruntu_adi": "Aile Hekimliği",
                        "esik": _thresh("aile_hekimligi"),
                    },
                    "sistemik_tedavi": {
                        "karar": bool(r.pred_sistemik_tedavi),
                        "olasilik": r.prob_sistemik_tedavi,
                        "goruntu_adi": "Sistemik Tedavi",
                        "esik": _thresh("sistemik_tedavi"),
                    },
                },
                "aktif_birimler": aktif_birimler,
                "shap_aciklamalari": shap_aciklamalari,
                "llm_aciklamasi": llm_aciklamasi,
                "llm_ozet": llm_ozet,
                "llm_fallback_used": bool(r.llm_fallback_used),
                "llm_provider_used": provider_used,
                "model_versiyonu": r.model_version,
                "islem_suresi_ms": r.processing_time_ms or 0.0,
                "audit_id": r.id,
                "kilavuz_atiflar": kilavuz_atiflar,
                "kilavuz_detaylari": kilavuz_detaylari,
                "ek_yonlendirmeler": ek_yonlendirmeler,
                "degerlendirme_tarihi": _to_utc_iso(r.timestamp),
                "hekim_adi": getattr(r, "hekim_adi", None),
            }

            return {
                "patient_input": patient_input,
                "prediction_response": prediction_response,
            }
