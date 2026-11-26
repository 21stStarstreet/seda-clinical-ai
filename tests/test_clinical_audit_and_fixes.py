"""
Klinik Veri Bütünlüğü, Audit DB Migrasyonu, KVKK/DLP, Kılavuz KB ve API Entegrasyon Testleri
============================================================================================
Bu test paketi gerçek `audit.db` dosyasına HİÇBİR ZAMAN yazmaz; tüm DB testleri
`tmp_path` altında izole SQLite kopyaları veya yeni geçici veritabanları üzerinde çalışır.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from audit.logger import AuditLogger, encrypt_field, decrypt_field
from config.dlp import sanitize_hekim_notu
from explainability.feature_labels import FEATURE_DISPLAY_MAP, get_feature_display_name
from explainability.shap_explainer import SHAPExplainer
from feature_store.schema import PatientFeatures, PatientLabels, PsoriasisType
from llm.explainer import (
    LLMExplainer,
    SYSTEM_PROMPT,
    _EK_ONLY_OLLAMA_SCHEMA,
    _MAIN_OLLAMA_SCHEMA,
    _merge_ek_yonlendirmeler,
    build_explanation_prompt,
    build_fallback_supplementary_referrals,
)
from llm.guidelines_kb import guidelines_kb
from models.predictor import PredictionResult, Predictor


# ─── 1. DLP & KVKK Testleri ──────────────────────────────────────────────────

class TestClinicalDlp:
    def test_masks_pii_and_preserves_clinical_text(self):
        raw = (
            "Hasta TC 12345678901, tel 0532 123 45 67 veya +905551112233, "
            "eposta ornek.hasta@hastane.org, IP 192.168.1.44, "
            "IBAN TR123456789012345678901234, protokol 98765432. "
            "Klinik bulgu: Ters psoriazis, PASI 2.0, BSA %13, DLQI 21, LDL 150, VKİ 23.0."
        )
        sanitized = sanitize_hekim_notu(raw)

        assert "12345678901" not in sanitized
        assert "[GİZLENDİ-TC]" in sanitized
        assert "0532 123 45 67" not in sanitized
        assert "+905551112233" not in sanitized
        assert "[GİZLENDİ-TEL]" in sanitized
        assert "ornek.hasta@hastane.org" not in sanitized
        assert "[GİZLENDİ-EPOSTA]" in sanitized
        assert "192.168.1.44" not in sanitized
        assert "[GİZLENDİ-IP]" in sanitized
        assert "TR123456789012345678901234" not in sanitized
        assert "[GİZLENDİ-IBAN]" in sanitized
        assert "98765432" not in sanitized
        # Klinik veriler korunmalı
        assert "Ters psoriazis" in sanitized
        assert "PASI 2.0" in sanitized
        assert "DLQI 21" in sanitized
        assert "LDL 150" in sanitized

    def test_empty_and_none_passthrough(self):
        assert sanitize_hekim_notu("") == ""
        assert sanitize_hekim_notu(None) is None  # type: ignore[arg-type]


# ─── 2. Kılavuz Bilgi Tabanı (guidelines_kb) Testleri ────────────────────────

class TestGuidelinesKnowledgeBase:
    def test_bsa_over_10_triggers_tr2025_page_11_even_with_low_pasi(self):
        citations = guidelines_kb.get_relevant_citations(
            ftr_karari=False,
            sistemik_karari=True,
            aile_hek_karari=False,
            pasi=2.0,
            bsa=13.0,
            dlqi=21.0,
        )
        formatted = guidelines_kb.format_citations_for_api(citations)
        assert any(
            "TR2025 — Hastalık Şiddetinin Tanımlanması — Orta-Şiddetli Plak Psoriazisi (s.11)" == item
            for item in formatted
        )
        assert any("DLQI Eşiği" in item for item in formatted)
        assert any("EuroGuiDerm" in c.kaynak_adi and c.sayfa == "23-24" for c in citations)

    def test_shared_page_dedup_does_not_drop_eg2025_page_19_or_tr2025_page_11(self):
        citations = guidelines_kb.get_relevant_citations(
            ftr_karari=True,
            sistemik_karari=True,
            aile_hek_karari=True,
            pasi=12.0,
            bsa=15.0,
            dlqi=14.0,
            vki=32.0,
            ldl=150.0,
            tirnak_tutulumu=True,
            sabah_turuklugu=True,
            eklem_bulgulari=True,
            sigara=False,
        )
        formatted = guidelines_kb.format_citations_for_api(citations)
        # EG2025 s.19 iki farklı tablo aynı anda mevcut olmalı
        assert "EG2025 — Table 3: Psoriatic Arthritis — Comorbidity Management (s.19)" in formatted
        assert "EG2025 — Table 3: Cardiovascular Comorbidity — Diabetes mellitus & Heart disease (s.19)" in formatted
        # TR2025 s.11 iki farklı alt başlık aynı anda mevcut olmalı
        assert "TR2025 — Hastalık Şiddetinin Tanımlanması — Özel Durum Endikasyonları (s.11)" in formatted
        assert "TR2025 — Hastalık Şiddetinin Tanımlanması — Orta-Şiddetli Plak Psoriazisi (s.11)" in formatted

    def test_resolve_citation_details_from_codes_preserves_icerik(self):
        citations = guidelines_kb.get_relevant_citations(
            ftr_karari=True, sistemik_karari=True, aile_hek_karari=True,
            pasi=2.0, bsa=13.0, dlqi=21.0, ldl=150.0, sabah_turuklugu=True,
        )
        codes = guidelines_kb.format_citations_for_api(citations)
        details = guidelines_kb.resolve_citation_details_from_codes(codes)
        assert len(details) == len(codes)
        for d in details:
            assert d["kaynak_kodu"] in ("TR2025", "EG2025")
            assert len(d["icerik"]) > 20


# ─── 3. Özellik Etiketleri & SHAP Explainability Testleri ───────────────────

class TestFeatureLabelsAndShap:
    def test_no_cyrillic_characters_in_feature_display_map(self):
        for code, label in FEATURE_DISPLAY_MAP.items():
            assert "\u043a" not in label, f"Kiril 'к' karakteri bulundu: {code} -> {label}"
            for ch in label:
                assert not ("\u0400" <= ch <= "\u04FF"), f"Kiril karakter ({ch!r}) bulundu: {code}"
        assert get_feature_display_name("sigara") == "Aktif sigara kullanımı öyküsü"

    def test_shap_explainer_outputs_all_28_factors_and_thresholds(self):
        prod_dir = ROOT_DIR / "models" / "artifacts" / "production"
        if not (prod_dir / "metadata.json").exists():
            pytest.skip("Production model artifact bulunamadı")

        predictor = Predictor.load(str(prod_dir))
        explainer = SHAPExplainer(
            models=predictor.models,
            feature_names=predictor.pipeline.feature_names,
        )

        patient = PatientFeatures(
            hasta_id="PSO-TEST-001",
            psoriazis_tipi=PsoriasisType.INVERZ,
            tirnak_tutulumu=False,
            sabah_turuklugu_30dk=True,
            vki=23.0,
            ldl=150.0,
            pasi_skoru=2.0,
            sigara=False,
            dlqi=21.0,
            bsa=13.0,
            yas=67,
            eklem_bulgulari=True,
            cinsiyet="Kadın",
            hastalik_suresi_ay=48,
        )

        pred = predictor.predict(patient)
        assert set(pred.thresholds.keys()) == {"ftr", "aile_hekimligi", "sistemik_tedavi"}

        X = predictor.pipeline.transform_single(patient)
        shap_exp = explainer.explain_single(X, top_n=5)

        for target in ("ftr", "aile_hekimligi", "sistemik_tedavi"):
            item = shap_exp[target]
            assert len(item["top_faktorler"]) == 5
            assert len(item["tum_faktorler"]) == 28
            assert len(item["tum_shap"]) == 28
            assert not any(k.startswith("rule_") for k in item["tum_shap"])
            # 0 değerleri 'etkisiz' etiketi taşımalı
            zero_items = [f for f in item["tum_faktorler"] if f["shap_degeri"] == 0.0]
            for zi in zero_items:
                assert "etkisiz" in zi["etki"]


# ─── 4. Prompt Doğrulama & Halüsinasyon Önleme Testleri ──────────────────────

class TestLlmPromptGrounding:
    def test_prompt_injects_raw_ground_truth_and_unit_rules(self):
        pred = PredictionResult(
            labels=PatientLabels(ftr=True, aile_hekimligi=True, sistemik_tedavi=True),
            probabilities={"ftr": 0.91, "aile_hekimligi": 0.99, "sistemik_tedavi": 0.99},
            model_version="2.0.0",
            thresholds={"ftr": 0.5, "aile_hekimligi": 0.5, "sistemik_tedavi": 0.5},
        )
        shap_exp = {
            "ftr": {
                "base_value": -0.2,
                "top_faktorler": [
                    {"ozellik": "Klinik sabah tutukluğu (>30 dk)", "ozellik_kodu": "sabah_turuklugu", "shap_degeri": 4.0, "etki": "+4.000 (karar yönünde)"},
                    {"ozellik": "Tırnak tutulumu bulgusu", "ozellik_kodu": "tirnak_tutulumu", "shap_degeri": -1.5, "etki": "-1.500 (karar aleyhine)"},
                ],
            },
            "aile_hekimligi": {"base_value": 0.1, "top_faktorler": []},
            "sistemik_tedavi": {"base_value": 0.3, "top_faktorler": []},
        }

        prompt = build_explanation_prompt(
            prediction=pred,
            shap_explanation=shap_exp,
            hekim_notu="Hasta 12345678901 eklem ağrısı tarifliyor.",
            pasi=2.0,
            bsa=13.0,
            dlqi=21.0,
            vki=23.0,
            ldl=150.0,
            tirnak_tutulumu=False,
            sabah_turuklugu=True,
            eklem_bulgulari=True,
            sigara=False,
            psoriazis_tipi="Ters",
            yas=67,
            cinsiyet="Kadın",
            hastalik_suresi_ay=48,
            onceki_sistemik_yanit="kotu",
        )

        # System Prompt kuralları mevcut olmalı
        assert "KURAL 6 — HAM VERİYE MUTLAK SADAKAT" in SYSTEM_PROMPT
        assert "KURAL 7 — 3 TEMEL CDSS BİRİMİ + EK BRANŞ / KONSÜLTASYON ÖNERİLERİ" in SYSTEM_PROMPT
        assert '"ek_yonlendirmeler"' in SYSTEM_PROMPT

        # Prompt içinde gerçek parametreler net yazılmalı
        assert "Psoriazis Tipi: Ters" in prompt
        assert "Tırnak Tutulumu: YOK" in prompt
        assert "VKİ (kg/m²): 23.0 (Normal — obezite YOK)" in prompt
        assert "Aktif Sigara Kullanımı: HAYIR (Kullanmıyor)" in prompt
        assert "Yaş: 67 | Cinsiyet: Kadın | Hastalık Süresi: 48 ay" in prompt
        assert "Eklem Bulguları (şişlik/hassasiyet): VAR" in prompt
        assert "Önceki Sistemik Tedavi Yanıtı: Önceki sistemik tedaviye yetersiz yanıt / intolerans" in prompt
        assert "[GİZLENDİ-TC]" in prompt
        assert "12345678901" not in prompt
        assert "ÖNERİYİ ARTIRAN / LEHTE BULGULAR (+)" in prompt
        assert "ÖNERİ ALEYHİNE / KORUYUCU VEYA YOKLUK BİLDİREN BULGULAR" in prompt
        assert "YALNIZCA sistemin 3 temel hedef birimi" in prompt
        assert '"ek_yonlendirmeler"' in prompt


# ─── 5. AuditLogger Şema Migrasyonu & Hibrit KVKK Testleri ──────────────────

class TestAuditLoggerMigrationAndPersistence:
    def test_migrates_legacy_16_column_db_and_hydrates_row(self, tmp_path):
        db_file = tmp_path / "legacy_audit.db"
        conn = sqlite3.connect(str(db_file))
        conn.execute(
            """
            CREATE TABLE prediction_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp DATETIME NOT NULL,
                hasta_id VARCHAR(50),
                model_version VARCHAR(20) NOT NULL,
                input_json TEXT NOT NULL,
                pred_ftr INTEGER NOT NULL,
                pred_aile_hekimligi INTEGER NOT NULL,
                pred_sistemik_tedavi INTEGER NOT NULL,
                prob_ftr FLOAT NOT NULL,
                prob_aile_hekimligi FLOAT NOT NULL,
                prob_sistemik_tedavi FLOAT NOT NULL,
                shap_json TEXT,
                llm_explanation TEXT,
                llm_fallback_used INTEGER NOT NULL DEFAULT 0,
                processing_time_ms FLOAT
            )
            """
        )

        legacy_input = {
            "hasta_id": "PSO-LEGACY-1",
            "psoriazis_tipi": "Ters",
            "pasi_skoru": 2.0,
            "bsa": 13.0,
            "dlqi": 21.0,
            "vki": 23.0,
            "ldl": 150.0,
            "tirnak_tutulumu": False,
            "sabah_turuklugu_30dk": True,
            "sigara": False,
        }
        legacy_shap = {
            "ftr": {
                "label_adi": "Fizik Tedavi ve Rehabilitasyon (FTR)",
                "base_value": -0.35,
                "top_faktorler": [],
                "tum_shap": {"sabah_turuklugu": 3.5, "tirnak_tutulumu": -1.2},
            },
            "aile_hekimligi": {
                "label_adi": "Aile Hekimliği",
                "base_value": 0.1,
                "top_faktorler": [],
                "tum_shap": {"ldl": 4.1, "vki": -0.8},
            },
            "sistemik_tedavi": {
                "label_adi": "Sistemik Tedavi",
                "base_value": 0.25,
                "top_faktorler": [],
                "tum_shap": {"dlqi": 5.2, "bsa": 2.1},
            },
        }
        conn.execute(
            """
            INSERT INTO prediction_logs (
                id, timestamp, hasta_id, model_version, input_json,
                pred_ftr, pred_aile_hekimligi, pred_sistemik_tedavi,
                prob_ftr, prob_aile_hekimligi, prob_sistemik_tedavi,
                shap_json, llm_explanation, llm_fallback_used, processing_time_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                10,
                "2026-11-09 08:00:58.615367",
                "PSO-LEGACY-1",
                "2.0.0",
                encrypt_field(json.dumps(legacy_input)),
                1, 1, 1,
                0.91, 0.99, 0.99,
                encrypt_field(json.dumps(legacy_shap)),
                encrypt_field("**Fizik Tedavi ve Rehabilitasyon (FTR):** Öneri."),
                0,
                1234.5,
            ),
        )
        conn.commit()
        conn.close()

        logger = AuditLogger(database_url=f"sqlite:///{db_file}")
        # İdempotent ikinci çağrı hata vermemeli
        logger._ensure_schema_columns()

        detail = logger.get_log_by_id(10, thresholds={"ftr": 0.5, "aile_hekimligi": 0.45, "sistemik_tedavi": 0.5})
        assert detail is not None
        pr = detail["prediction_response"]

        # UTC ISO offset garantilenmeli (+00:00)
        assert pr["degerlendirme_tarihi"].endswith("+00:00")
        # Eşikler bağlanmalı
        assert pr["tahmin"]["aile_hekimligi"]["esik"] == 0.45
        # Eski DB kaydında tum_faktorler hydrate edilmeli
        assert len(pr["shap_aciklamalari"]["ftr"]["tum_faktorler"]) == 2
        # Eski DB kaydında kılavuz atıf + detayları otomatik kurtarılmalı
        assert any("Orta-Şiddetli Plak Psoriazisi (s.11)" in a for a in pr["kilavuz_atiflar"])
        assert len(pr["kilavuz_detaylari"]) == len(pr["kilavuz_atiflar"])
        assert pr["ek_yonlendirmeler"] == []

    def test_read_only_copy_of_real_audit_db_migrates_cleanly(self, tmp_path):
        real_db = ROOT_DIR / "audit.db"
        if not real_db.exists():
            pytest.skip("audit.db bulunamadı")

        copy_db = tmp_path / "audit_copy.db"
        shutil.copy2(real_db, copy_db)

        logger = AuditLogger(database_url=f"sqlite:///{copy_db}")
        logs = logger.get_logs(limit=5)
        if logs:
            detail = logger.get_log_by_id(logs[0]["id"], thresholds={"ftr": 0.5, "aile_hekimligi": 0.5, "sistemik_tedavi": 0.5})
            assert detail is not None
            assert detail["prediction_response"]["degerlendirme_tarihi"].endswith("+00:00")

    def test_hybrid_kvkk_pii_exclusion_and_dlp_encrypted_note(self, tmp_path):
        db_file = tmp_path / "kvkk_test.db"
        logger = AuditLogger(database_url=f"sqlite:///{db_file}")

        pred = PredictionResult(
            labels=PatientLabels(ftr=False, aile_hekimligi=True, sistemik_tedavi=False),
            probabilities={"ftr": 0.1, "aile_hekimligi": 0.88, "sistemik_tedavi": 0.2},
            model_version="2.0.0",
            thresholds={"ftr": 0.5, "aile_hekimligi": 0.5, "sistemik_tedavi": 0.5},
        )
        patient_payload = {
            "hasta_id": "PSO-KVKK-1",
            "hasta_adi": "Ayşe Yılmaz",
            "tc_no": "12345678901",
            "dogum_tarihi": "1959-01-01",
            "ilk_tani_tarihi": "2022-01-01",
            "telefon": "05321112233",
            "patient_tc_hash": "deadbeef",
            "psoriazis_tipi": "Plak",
            "cinsiyet": "Kadın",
            "hastalik_suresi_ay": 36,
            "eklem_bulgulari": True,
            "onceki_sistemik_yanit": "kotu",
            "vki": 29.0,
            "ldl": 155.0,
            "pasi_skoru": 4.0,
            "tirnak_tutulumu": False,
            "sabah_turuklugu_30dk": False,
            "sigara": True,
            "hekim_notu": "Hastanın TC 12345678901 ve tel 05321112233 gizlenmeli, plaklar sol dizde.",
        }
        ts = datetime(2026, 11, 9, 8, 15, 0, tzinfo=timezone.utc)
        rec_id = logger.log(
            patient_dict=patient_payload,
            prediction=pred,
            shap_explanation={"ftr": {"base_value": 0.0, "top_faktorler": []}},
            llm_text="**Aile Hekimliği:** Kardiyometabolik izlem.",
            llm_fallback_used=False,
            processing_time_ms=42.5,
            llm_ozet="Özetle: Aile Hekimliği önerilir.",
            llm_provider_used="gemini",
            kilavuz_atiflar=["TR2025 — Hastalık Şiddetinin Tanımlanması — PASI Ölçeği (s.4)"],
            hekim_adi="Mustafa Tıraş",
            timestamp=ts,
            ek_yonlendirmeler=[
                {
                    "birim": "Romatoloji",
                    "durum": "onerilir",
                    "oncelik": "Öncelikli",
                    "tetikleyen_bulgu": "Eklem bulguları VAR + plaklar sol dizde",
                    "gerekce": "Psoriatik artrit kuşkusu açısından erken değerlendirme.",
                }
            ],
        )

        # Ham SQLite satırında hiçbir açık metin hasta adı, TCKN veya şifresiz özet/not olmamalı
        conn = sqlite3.connect(str(db_file))
        row = conn.execute(
            "SELECT input_json, llm_ozet, llm_provider_used, hekim_adi, ek_yonlendirmeler_json FROM prediction_logs WHERE id = ?",
            (rec_id,),
        ).fetchone()
        conn.close()
        raw_input_col, raw_ozet_col, provider_col, hekim_col, raw_ek_col = row
        assert "plaklar sol dizde" not in raw_input_col
        assert "Özetle" not in raw_ozet_col
        assert "Romatoloji" not in raw_ek_col
        assert decrypt_field(raw_ozet_col) == "Özetle: Aile Hekimliği önerilir."
        assert provider_col == "gemini"
        assert hekim_col == "Mustafa Tıraş"

        detail = logger.get_log_by_id(rec_id, thresholds=pred.thresholds)
        pi = detail["patient_input"]
        pr = detail["prediction_response"]

        # Doğrudan kimlik alanları asla dönmemeli / kaydedilmemeli
        for pii_key in ("hasta_adi", "tc_no", "dogum_tarihi", "ilk_tani_tarihi", "telefon", "patient_tc_hash"):
            assert pii_key not in pi

        # Klinik alanlar ve DLP maskeli not korunmalı
        assert pi["cinsiyet"] == "Kadın"
        assert pi["hastalik_suresi_ay"] == 36
        assert pi["eklem_bulgulari"] is True
        assert pi["onceki_sistemik_yanit"] == "kotu"
        assert "[GİZLENDİ-TC]" in pi["hekim_notu"]
        assert "[GİZLENDİ-TEL]" in pi["hekim_notu"]
        assert "plaklar sol dizde" in pi["hekim_notu"]
        assert pr["llm_ozet"] == "Özetle: Aile Hekimliği önerilir."
        assert pr["hekim_adi"] == "Mustafa Tıraş"
        assert pr["llm_provider_used"] == "gemini"
        assert pr["degerlendirme_tarihi"] == ts.isoformat()
        assert len(pr["ek_yonlendirmeler"]) == 1
        assert pr["ek_yonlendirmeler"][0]["birim"] == "Romatoloji"
        assert pr["ek_yonlendirmeler"][0]["durum"] == "onerilir"


# ─── 6. FastAPI End-to-End TestClient Entegrasyonu ──────────────────────────

class TestFastApiPredictAndAuditFlow:
    def test_token_predict_and_audit_roundtrip(self, tmp_path):
        import api.main as api_main
        from api.routes.auth import verify_token

        prod_dir = ROOT_DIR / "models" / "artifacts" / "production"
        if not (prod_dir / "metadata.json").exists():
            pytest.skip("Production model artifact bulunamadı")

        real_predictor = Predictor.load(str(prod_dir))
        real_shap = SHAPExplainer(
            models=real_predictor.models,
            feature_names=real_predictor.pipeline.feature_names,
        )
        temp_audit = AuditLogger(database_url=f"sqlite:///{tmp_path / 'api_test.db'}")

        class _StubLlmExplainer:
            enabled = True

            def explain(self, prediction, shap_explanation, **kwargs):
                # Gerçek build_explanation_prompt akışını da doğrula
                prompt = build_explanation_prompt(
                    prediction,
                    shap_explanation,
                    hekim_notu=kwargs.get("hekim_notu"),
                    pasi=kwargs.get("pasi"),
                    bsa=kwargs.get("bsa"),
                    dlqi=kwargs.get("dlqi"),
                    vki=kwargs.get("vki"),
                    ldl=kwargs.get("ldl"),
                    tirnak_tutulumu=kwargs.get("tirnak_tutulumu", False),
                    sabah_turuklugu=kwargs.get("sabah_turuklugu", False),
                    eklem_bulgulari=kwargs.get("eklem_bulgulari"),
                    sigara=kwargs.get("sigara", False),
                    psoriazis_tipi=kwargs.get("psoriazis_tipi"),
                    yas=kwargs.get("yas"),
                    cinsiyet=kwargs.get("cinsiyet"),
                    hastalik_suresi_ay=kwargs.get("hastalik_suresi_ay"),
                    onceki_sistemik_yanit=kwargs.get("onceki_sistemik_yanit"),
                )
                assert "Ters" in prompt
                assert "Kadın" in prompt
                citations = guidelines_kb.get_relevant_citations(
                    ftr_karari=prediction.labels.ftr,
                    sistemik_karari=prediction.labels.sistemik_tedavi,
                    aile_hek_karari=prediction.labels.aile_hekimligi,
                    pasi=kwargs.get("pasi"),
                    bsa=kwargs.get("bsa"),
                    dlqi=kwargs.get("dlqi"),
                    vki=kwargs.get("vki"),
                    ldl=kwargs.get("ldl"),
                    tirnak_tutulumu=kwargs.get("tirnak_tutulumu", False),
                    sabah_turuklugu=kwargs.get("sabah_turuklugu", False),
                    eklem_bulgulari=kwargs.get("eklem_bulgulari"),
                    sigara=kwargs.get("sigara", False),
                )
                codes = guidelines_kb.format_citations_for_api(citations)
                extras = [
                    {
                        "birim": "Romatoloji",
                        "durum": "onerilir",
                        "oncelik": "Öncelikli",
                        "tetikleyen_bulgu": "Eklem bulguları VAR + el bileğinde sabah tutukluğu",
                        "gerekce": "Psoriatik artrit kuşkusu açısından erken değerlendirme önerilir.",
                    }
                ]
                return (
                    "**Fizik Tedavi ve Rehabilitasyon (FTR):** Test epikrizi.",
                    "Özetle: Test hızlı karar özeti.",
                    False,
                    codes,
                    "gemini",
                    extras,
                )

        orig = (
            api_main.predictor,
            api_main.shap_explainer,
            api_main.llm_explainer,
            api_main.audit_logger,
            api_main.access_logger,
        )
        api_main.predictor = real_predictor
        api_main.shap_explainer = real_shap
        api_main.llm_explainer = _StubLlmExplainer()
        api_main.audit_logger = temp_audit
        api_main.access_logger = None

        try:
            # Lifespan tetiklemeden mevcut app'i test et
            client = TestClient(api_main.app)

            tok_resp = client.post(
                "/token",
                data={"username": "mustafa.tiras", "password": "12345"},
            )
            assert tok_resp.status_code == 200
            token_json = tok_resp.json()
            assert token_json["username"] == "Mustafa Tıraş"

            token_data = verify_token(token_json["access_token"])
            assert token_data.full_name == "Mustafa Tıraş"

            headers = {"Authorization": f"Bearer {token_json['access_token']}"}
            payload = {
                "hasta_id": "PSO-E2E-001",
                "hasta_adi": "Gizli Hasta Adı",
                "psoriazis_tipi": "Ters",
                "tirnak_tutulumu": False,
                "sabah_turuklugu_30dk": True,
                "sigara": False,
                "vki": 23.0,
                "ldl": 150.0,
                "pasi_skoru": 2.0,
                "dlqi": 21.0,
                "bsa": 13.0,
                "yas": 67,
                "cinsiyet": "Kadın",
                "hastalik_suresi_ay": 48,
                "eklem_bulgulari": True,
                "onceki_sistemik_yanit": "kotu",
                "hekim_notu": "TC 12345678901 el bileğinde sabah tutukluğu var.",
                "llm_provider": "gemini",
            }
            pred_resp = client.post("/predict", json=payload, headers=headers)
            assert pred_resp.status_code == 200
            data = pred_resp.json()

            assert data["hekim_adi"] == "Mustafa Tıraş"
            assert data["degerlendirme_tarihi"].endswith("+00:00")
            assert data["llm_ozet"] == "Özetle: Test hızlı karar özeti."
            assert data["llm_provider_used"] == "gemini"
            assert data["tahmin"]["ftr"]["esik"] == round(float(real_predictor.thresholds["ftr"]), 4)
            assert len(data["shap_aciklamalari"]["ftr"]["tum_faktorler"]) == 28
            assert len(data["kilavuz_detaylari"]) == len(data["kilavuz_atiflar"])
            assert len(data["ek_yonlendirmeler"]) == 1
            assert data["ek_yonlendirmeler"][0]["birim"] == "Romatoloji"
            assert data["ek_yonlendirmeler"][0]["durum"] == "onerilir"

            # Audit log detayı ile birebir eşleşmeli
            audit_id = data["audit_id"]
            detail_resp = client.get(f"/audit/logs/{audit_id}", headers=headers)
            assert detail_resp.status_code == 200
            detail = detail_resp.json()
            assert "hasta_adi" not in detail["patient_input"]
            assert "[GİZLENDİ-TC]" in detail["patient_input"]["hekim_notu"]
            assert detail["patient_input"]["cinsiyet"] == "Kadın"
            assert detail["patient_input"]["eklem_bulgulari"] is True
            assert detail["prediction_response"]["degerlendirme_tarihi"] == data["degerlendirme_tarihi"]
            assert detail["prediction_response"]["hekim_adi"] == "Mustafa Tıraş"
            assert detail["prediction_response"]["llm_ozet"] == data["llm_ozet"]
            assert len(detail["prediction_response"]["kilavuz_detaylari"]) == len(data["kilavuz_detaylari"])
            assert detail["prediction_response"]["ek_yonlendirmeler"] == data["ek_yonlendirmeler"]
        finally:
            (
                api_main.predictor,
                api_main.shap_explainer,
                api_main.llm_explainer,
                api_main.audit_logger,
                api_main.access_logger,
            ) = orig


# ─── 7. Ek Branş / Konsültasyon Önerileri (Seçenek 2) Testleri ─────────────────

class TestSupplementaryReferralsOption2:
    def _make_explainer(self) -> LLMExplainer:
        return LLMExplainer(api_key="", enabled=False)

    def test_parses_structured_ek_yonlendirmeler_and_filters_core_units(self):
        exp = self._make_explainer()
        raw = json.dumps(
            {
                "detayli_epikriz": (
                    "**Fizik Tedavi ve Rehabilitasyon (FTR):** Hareket kısıtlılığı değerlendirildi.\n\n"
                    "**Aile Hekimliği:** Kardiyometabolik izlem planlandı.\n\n"
                    "**Sistemik Tedavi:** Şiddetli tutulum nedeniyle uygundur."
                ),
                "kisa_ozet": "Özetle: 3 ana birim ve ek psikiyatri konsültasyonu planlandı.",
                "ek_yonlendirmeler": [
                    {
                        "birim": "Psikiyatri",
                        "durum": "onerilir",
                        "oncelik": "Öncelikli",
                        "tetikleyen_bulgu": "Hekim notu: Ani tepkisel davranışlar / DLQI: 21",
                        "gerekce": "Psikososyal destek ihtiyacı mevcuttur.",
                    },
                    {
                        "birim": "Fizik Tedavi ve Rehabilitasyon (FTR)",
                        "durum": "onerilir",
                        "oncelik": "Öncelikli",
                        "tetikleyen_bulgu": "Tekrar",
                        "gerekce": "Ana birim asla ek listede tekrarlanmamalı.",
                    },
                ],
            },
            ensure_ascii=False,
        )
        detayli, ozet, extras = exp._parse_json_response(raw)
        assert "**Fizik Tedavi ve Rehabilitasyon (FTR):**" in detayli
        assert "Özetle:" in ozet
        assert len(extras) == 1
        assert extras[0]["birim"] == "Psikiyatri"
        assert extras[0]["durum"] == "onerilir"
        assert extras[0]["oncelik"] == "Öncelikli"

    def test_extracts_stray_specialty_headings_from_epikriz_without_duplication(self):
        exp = self._make_explainer()
        # Küçük yerel model JSON ek_yonlendirmeler yerine ana epikrize ekstra **Branş:** yazmış olsun
        raw = json.dumps(
            {
                "detayli_epikriz": (
                    "**Fizik Tedavi ve Rehabilitasyon (FTR):** FTR uygundur.\n\n"
                    "**Aile Hekimliği:** Birincil basamak takibi uygundur.\n\n"
                    "**Sistemik Tedavi:** Sistemik tedavi endikedir.\n\n"
                    "**Psikiyatri:** Hekim notunda belirtilen ani tepkisel davranışlar nedeniyle psikiyatri görüşü önerilir.\n\n"
                    "**Acil Tıp:** Mevcut bulgularla acil servis müdahalesi şu aşamada gerekli görülmemektedir.\n\n"
                    "**Diyetisyen:** Metabolik izlem kapsamında sağlıklı beslenme önerilir."
                ),
                "kisa_ozet": "Özetle: Çoklu konsültasyon değerlendirmesi.",
            },
            ensure_ascii=False,
        )
        detayli, ozet, extras = exp._parse_json_response(raw)

        # Ana epikrizde SADECE 3 resmi birim kalmalı
        assert "**Fizik Tedavi ve Rehabilitasyon (FTR):**" in detayli
        assert "**Aile Hekimliği:**" in detayli
        assert "**Sistemik Tedavi:**" in detayli
        assert "**Psikiyatri:**" not in detayli
        assert "**Acil Tıp:**" not in detayli
        assert "**Diyetisyen:**" not in detayli

        by_unit = {e["birim"]: e for e in extras}
        assert set(by_unit.keys()) == {"Psikiyatri", "Acil Tıp", "Diyetisyen"}
        assert by_unit["Psikiyatri"]["durum"] == "onerilir"
        assert by_unit["Acil Tıp"]["durum"] == "oncelikli_degil"
        assert by_unit["Acil Tıp"]["oncelik"] == "Şu Aşamada Gerekli Değil"
        assert by_unit["Diyetisyen"]["durum"] == "izlem"

    def test_katman3_regex_and_bracket_scanner_preserves_masked_brackets(self):
        exp = self._make_explainer()
        # Tırnak/kaçış bozuk kırık JSON senaryosu + içinde [GİZLENDİ-TC] köşeli parantezi
        malformed_raw = (
            '{\n'
            '  "detayli_epikriz": "**Sistemik Tedavi:** Geçerli paragraf.",\n'
            '  "kisa_ozet": "Özetle: Bozuk JSON kurtarma testi.",\n'
            '  "ek_yonlendirmeler": [\n'
            '    {"birim": "Romatoloji", "durum": "İZLEM", "oncelik": "Rutin", '
            '"tetikleyen_bulgu": "Not [GİZLENDİ-TC] el bileği", "gerekce": "Artrit izlemi."}\n'
            '  ]\n'
            '  "bozuk_alan_sonrasi_virgul_eksik": "x"\n'
            '}'
        )
        detayli, ozet, extras = exp._parse_json_response(malformed_raw)
        assert "**Sistemik Tedavi:**" in detayli
        assert "Bozuk JSON kurtarma testi." in ozet
        assert len(extras) == 1
        assert extras[0]["birim"] == "Romatoloji"
        assert extras[0]["durum"] == "izlem"
        assert "[GİZLENDİ-TC]" in extras[0]["tetikleyen_bulgu"]

    def test_fallback_supplementary_referrals_objective_and_hallucination_free(self):
        # Basit komplike olmayan vaka -> boş liste
        mild = build_fallback_supplementary_referrals(
            psoriazis_tipi="Plak",
            pasi=4.0,
            bsa=2.0,
            dlqi=5.0,
            vki=23.0,
            sabah_turuklugu=False,
            eklem_bulgulari=False,
        )
        assert mild == []

        # Yüksek riskli çoklu tetikleyici -> 4 nesnel ek yönlendirme
        complex_case = build_fallback_supplementary_referrals(
            psoriazis_tipi="Eritrodermik",
            pasi=24.0,
            bsa=55.0,
            dlqi=19.0,
            vki=32.5,
            sabah_turuklugu=True,
            eklem_bulgulari=True,
        )
        branches = {item["birim"]: item for item in complex_case}
        assert "Acil Dermatoloji / Dahili Triyaj" in branches
        assert branches["Acil Dermatoloji / Dahili Triyaj"]["oncelik"] == "Acil"
        assert "Romatoloji" in branches
        assert branches["Romatoloji"]["durum"] == "onerilir"
        assert "Beslenme ve Diyet (Diyetisyen)" in branches
        assert "Psikiyatri / Psikososyal Destek" in branches

    def test_splits_inline_single_line_headings_from_gemini(self):
        exp = self._make_explainer()
        raw = json.dumps(
            {
                "detayli_epikriz": (
                    "**Fizik Tedavi ve Rehabilitasyon (FTR):** Mevcut klinik bulgular eklem tutulumunu desteklemektedir. "
                    "**Aile Hekimliği:** Hastanın aktif sigara kullanımı risk faktörüdür. "
                    "**Sistemik Tedavi:** PASI 12.0 ve BSA %14.0 nedeniyle sistemik tedavi uygundur. "
                    "**Psikiyatri:** Ani tepkisel davranışlar nedeniyle psikiyatri görüşü önerilir."
                ),
                "kisa_ozet": "Özetle: Çoklu birim ve psikiyatri önerilir.",
            },
            ensure_ascii=False,
        )
        detayli, _, extras = exp._parse_json_response(raw)
        paragraphs = [p for p in detayli.split("\n\n") if p.strip()]
        assert len(paragraphs) == 3
        assert paragraphs[0].startswith("**Fizik Tedavi ve Rehabilitasyon (FTR):**")
        assert paragraphs[1].startswith("**Aile Hekimliği:**")
        assert paragraphs[2].startswith("**Sistemik Tedavi:**")
        assert len(extras) == 1
        assert extras[0]["birim"] == "Psikiyatri"

    def test_coerces_qwen_list_detayli_epikriz_and_unbolded_headings(self):
        exp = self._make_explainer()
        raw_list = json.dumps(
            {
                "detayli_epikriz": [
                    {"Başlık: Fizik Tedavi ve Rehabilitasyon (FTR)": "FTR değerlendirmesi uygundur."},
                    {"baslik": "Aile Hekimliği", "icerik": "Birincil basamak takibi planlandı."},
                    {"birim": "Sistemik Tedavi", "aciklama": "Sistemik ajan endikedir."},
                ],
                "kisa_ozet": "Özetle: 3 birim önerilir.",
                "ek_yonlendirmeler": [],
            },
            ensure_ascii=False,
        )
        detayli, ozet, extras = exp._parse_json_response(raw_list)
        assert "**Fizik Tedavi ve Rehabilitasyon (FTR):** FTR değerlendirmesi uygundur." in detayli
        assert "**Aile Hekimliği:** Birincil basamak takibi planlandı." in detayli
        assert "**Sistemik Tedavi:** Sistemik ajan endikedir." in detayli
        assert ozet == "Özetle: 3 birim önerilir."
        assert extras == []

        raw_unbolded = json.dumps(
            {
                "detayli_epikriz": (
                    "Fizik Tedavi ve Rehabilitasyon (FTR): FTR uygundur. "
                    "Aile Hekimliği: Kardiyometabolik izlem uygundur. "
                    "Sistemik Tedavi: PASI 21 nedeniyle endikedir."
                ),
                "kisa_ozet": "Özetle: 3 birim.",
                "ek_yonlendirmeler": [],
            },
            ensure_ascii=False,
        )
        detayli_u, _, _ = exp._parse_json_response(raw_unbolded)
        paras = [p for p in detayli_u.split("\n\n") if p.strip()]
        assert len(paras) == 3
        assert paras[0].startswith("**Fizik Tedavi ve Rehabilitasyon (FTR):**")
        assert paras[1].startswith("**Aile Hekimliği:**")
        assert paras[2].startswith("**Sistemik Tedavi:**")

    def test_ollama_pass1_empty_triggers_focused_pass2_and_merges_objective_referrals(self):
        calls: list[dict] = []

        class _MockOllama:
            base_url = "http://10.69.0.20:11434"
            model = "qwen2.5:7b-instruct"
            timeout = 60.0

            def generate(self, prompt, system=None, format=None, temperature=None, max_tokens=None, num_ctx=None, timeout=None):
                calls.append({"format": format, "num_ctx": num_ctx, "prompt": prompt})
                if len(calls) == 1:
                    return json.dumps(
                        {
                            "detayli_epikriz": (
                                "Fizik Tedavi ve Rehabilitasyon (FTR): FTR önerilir. "
                                "Aile Hekimliği: Aile hekimliği izlemi önerilir. "
                                "Sistemik Tedavi: Sistemik tedavi uygundur."
                            ),
                            "kisa_ozet": "Özetle: Şiddetli eritrodermik tablo ve ani ajitasyon mevcuttur.",
                            "ek_yonlendirmeler": [],
                        },
                        ensure_ascii=False,
                    )
                return json.dumps(
                    {
                        "ek_yonlendirmeler": [
                            {
                                "birim": "Psikiyatri",
                                "durum": "onerilir",
                                "oncelik": "Acil",
                                "tetikleyen_bulgu": "Hekim notu: BİR ANDA BAĞIRMAYA BAŞLADI VE SALDIRDI",
                                "gerekce": "Ani agresyon ve bağırma nedeniyle acil psikiyatrik değerlendirme önerilir.",
                            }
                        ]
                    },
                    ensure_ascii=False,
                )

        exp = LLMExplainer(
            api_key="",
            enabled=False,
            default_provider="ollama",
            ollama_client_instance=_MockOllama(),  # type: ignore[arg-type]
        )
        pred = PredictionResult(
            labels=PatientLabels(ftr=True, aile_hekimligi=True, sistemik_tedavi=True),
            probabilities={"ftr": 0.9, "aile_hekimligi": 0.85, "sistemik_tedavi": 0.95},
            model_version="3.1",
            thresholds={"ftr": 0.5, "aile_hekimligi": 0.5, "sistemik_tedavi": 0.5},
        )
        detayli, ozet, is_fb, _, prov, extras = exp.explain(
            prediction=pred,
            shap_explanation={},
            hekim_notu="BİR ANDA BAĞIRMAYA BAŞLADI VE SALDIRDI",
            pasi=21.0,
            bsa=34.0,
            dlqi=18.0,
            eklem_bulgulari=True,
            psoriazis_tipi="Eritrodermik",
            provider="ollama",
        )

        assert is_fb is False
        assert prov == "ollama"
        assert len(calls) == 2
        assert calls[0]["format"] == _MAIN_OLLAMA_SCHEMA
        assert calls[0]["num_ctx"] == 6144
        assert calls[1]["format"] == _EK_ONLY_OLLAMA_SCHEMA
        assert calls[1]["num_ctx"] == 4096
        assert "**Fizik Tedavi ve Rehabilitasyon (FTR):**" in detayli
        assert "**Aile Hekimliği:**" in detayli
        assert "Özetle:" in ozet

        birim_names = {e["birim"]: e for e in extras}
        assert "Psikiyatri" in birim_names
        assert birim_names["Psikiyatri"]["oncelik"] == "Acil"
        # DLQI > 15 nedeniyle ikinci bir "Psikiyatri / Psikososyal Destek" kartı çoğaltılmamalı
        assert "Psikiyatri / Psikososyal Destek" not in birim_names
        assert "Acil Dermatoloji / Dahili Triyaj" in birim_names
        assert "Romatoloji" in birim_names

    def test_ollama_skips_pass2_for_neutral_note_and_mild_case_returns_empty(self):
        calls: list[dict] = []

        class _MockMildOllama:
            base_url = "http://10.69.0.20:11434"
            model = "qwen2.5:7b-instruct"
            timeout = 60.0

            def generate(self, prompt, system=None, format=None, temperature=None, max_tokens=None, num_ctx=None, timeout=None):
                calls.append({"format": format, "num_ctx": num_ctx})
                return json.dumps(
                    {
                        "detayli_epikriz": (
                            "**Fizik Tedavi ve Rehabilitasyon (FTR):** Önerilmez.\n\n"
                            "**Aile Hekimliği:** Önerilmez.\n\n"
                            "**Sistemik Tedavi:** Önerilmez."
                        ),
                        "kisa_ozet": "Özetle: Ek konsültasyon gerekmez.",
                        "ek_yonlendirmeler": [],
                    },
                    ensure_ascii=False,
                )

        exp = LLMExplainer(
            api_key="",
            enabled=False,
            default_provider="ollama",
            ollama_client_instance=_MockMildOllama(),  # type: ignore[arg-type]
        )
        pred = PredictionResult(
            labels=PatientLabels(ftr=False, aile_hekimligi=False, sistemik_tedavi=False),
            probabilities={"ftr": 0.1, "aile_hekimligi": 0.1, "sistemik_tedavi": 0.1},
            model_version="3.1",
            thresholds={"ftr": 0.5, "aile_hekimligi": 0.5, "sistemik_tedavi": 0.5},
        )
        _, _, is_fb, _, prov, extras = exp.explain(
            prediction=pred,
            shap_explanation={},
            hekim_notu=None,
            pasi=3.0,
            bsa=2.0,
            dlqi=4.0,
            vki=22.0,
            eklem_bulgulari=False,
            psoriazis_tipi="Plak",
            provider="ollama",
        )
        assert is_fb is False
        assert prov == "ollama"
        assert len(calls) == 1
        assert extras == []

    def test_pass2_failure_preserves_pass1_and_red_flag_guardrail_rescues_emergency_note(self):
        calls = 0

        class _MockPass2FailOllama:
            base_url = "http://10.69.0.20:11434"
            model = "qwen2.5:7b-instruct"
            timeout = 60.0

            def generate(self, prompt, system=None, format=None, temperature=None, max_tokens=None, num_ctx=None, timeout=None):
                nonlocal calls
                calls += 1
                if calls == 1:
                    return json.dumps(
                        {
                            "detayli_epikriz": "**Fizik Tedavi ve Rehabilitasyon (FTR):** Önerilmez.",
                            "kisa_ozet": "Özetle: Klinik özet.",
                            "ek_yonlendirmeler": [],
                        },
                        ensure_ascii=False,
                    )
                raise TimeoutError("Pass 2 zaman aşımı simülasyonu")

        exp = LLMExplainer(
            api_key="",
            enabled=False,
            default_provider="ollama",
            ollama_client_instance=_MockPass2FailOllama(),  # type: ignore[arg-type]
        )
        pred = PredictionResult(
            labels=PatientLabels(ftr=False, aile_hekimligi=False, sistemik_tedavi=False),
            probabilities={"ftr": 0.1, "aile_hekimligi": 0.1, "sistemik_tedavi": 0.1},
            model_version="3.1",
            thresholds={"ftr": 0.5, "aile_hekimligi": 0.5, "sistemik_tedavi": 0.5},
        )
        detayli, _, is_fb, _, prov, extras = exp.explain(
            prediction=pred,
            shap_explanation={},
            hekim_notu="BİR ANDA BAĞIRMAYA BAŞLADI VE SALDIRDI",
            pasi=5.0,
            bsa=5.0,
            dlqi=4.0,
            vki=22.0,
            eklem_bulgulari=False,
            psoriazis_tipi="Plak",
            provider="ollama",
        )
        assert is_fb is False
        assert prov == "ollama"
        assert "**Fizik Tedavi ve Rehabilitasyon (FTR):**" in detayli
        assert len(extras) == 1
        assert extras[0]["birim"] == "Psikiyatri"
        assert extras[0]["durum"] == "onerilir"
        assert extras[0]["oncelik"] == "Acil"

    def test_red_flag_guardrail_respects_negations_and_merge_priority(self):
        negated = build_fallback_supplementary_referrals(
            psoriazis_tipi="Plak",
            pasi=3.0,
            bsa=2.0,
            dlqi=3.0,
            vki=22.0,
            eklem_bulgulari=False,
            hekim_notu="Göğüs ağrısı yok, saldırganlık saptanmadı, nefes darlığı bulunmuyor.",
        )
        assert negated == []

        merged = _merge_ek_yonlendirmeler(
            [
                {
                    "birim": "Psikiyatri / Psikososyal Destek",
                    "durum": "izlem",
                    "oncelik": "Rutin",
                    "tetikleyen_bulgu": "DLQI: 18",
                    "gerekce": "Yaşam kalitesi desteği.",
                }
            ],
            [
                {
                    "birim": "Psikiyatri",
                    "durum": "onerilir",
                    "oncelik": "Acil",
                    "tetikleyen_bulgu": "Hekim notu: Ani saldırganlık",
                    "gerekce": "Acil psikiyatrik değerlendirme.",
                }
            ],
        )
        assert len(merged) == 1
        assert merged[0]["birim"] == "Psikiyatri"
        assert merged[0]["durum"] == "onerilir"
        assert merged[0]["oncelik"] == "Acil"

        # Dermatoloji / Dahili Triyaj ile Acil Dermatoloji / Dahili Triyaj tekilleştirilmeli
        derm_merged = _merge_ek_yonlendirmeler(
            [
                {
                    "birim": "Dermatoloji / Dahili Triyaj",
                    "durum": "onerilir",
                    "oncelik": "Acil",
                    "tetikleyen_bulgu": "Not",
                    "gerekce": "Genel triyaj.",
                }
            ],
            [
                {
                    "birim": "Acil Dermatoloji / Dahili Triyaj",
                    "durum": "onerilir",
                    "oncelik": "Acil",
                    "tetikleyen_bulgu": "Psoriazis tipi: Eritrodermik, PASI: 21.0",
                    "gerekce": "Eritrodermik triyaj.",
                }
            ],
        )
        assert len(derm_merged) == 1
        assert derm_merged[0]["birim"] == "Acil Dermatoloji / Dahili Triyaj"

    def test_strips_leaked_shap_brackets_and_exposes_enabled_flag(self):
        exp = LLMExplainer(api_key="", enabled=True)
        assert exp.enabled is True
        raw = json.dumps(
            {
                "detayli_epikriz": (
                    "Özetle: Bu paragraf detayli_epikriz içinde yinelenmemelidir.\n\n"
                    "**Fizik Tedavi ve Rehabilitasyon (FTR):** Eklem tutulumu [-1.671] ve sabah tutukluğu [+2.887] değerlendirildi [GİZLENDİ-TC]."
                ),
                "kisa_ozet": "Özetle: Klinik özet.",
                "ek_yonlendirmeler": [],
            },
            ensure_ascii=False,
        )
        detayli, _, _ = exp._parse_json_response(raw)
        assert "yinelenmemelidir" not in detayli
        assert "[-1.671]" not in detayli
        assert "[+2.887]" not in detayli
        assert "[GİZLENDİ-TC]" in detayli



