"""
SHAP Özellik Görüntüleme Etiketleri
===================================
Modeldeki teknik özellik kodlarını insan/klinisyen okunabilir Türkçe
açıklamalara çevirir. Ağır görselleştirme kütüphanelerinden bağımsızdır.
"""

from __future__ import annotations

FEATURE_DISPLAY_MAP: dict[str, str] = {
    "tirnak_tutulumu": "Tırnak tutulumu bulgusu",
    "sabah_turuklugu": "Klinik sabah tutukluğu (>30 dk)",
    "vki": "Vücut Kitle İndeksi (VKİ) tablosu",
    "ldl": "LDL Kolesterol seviyesi",
    "pasi_skoru": "Hesaplanan PASI Skoru",
    "sigara": "Aktif sigara kullanımı öyküsü",
    "vki_obez": "Klinik Obezite Bulgusu (VKİ > 30)",
    "vki_asiri_obez": "Morbid Obezite Riski (VKİ > 35)",
    "ldl_yuksek": "Yüksek LDL Profili (>130 mg/dL)",
    "ldl_cok_yuksek": "Çok Yüksek LDL (>160 mg/dL)",
    "pasi_orta": "Orta Şiddetli Hastalık Tablosu (PASI 5-10)",
    "pasi_siddetli": "Şiddetli Hastalık Bulgusu (PASI > 10)",
    "dlqi": "Dermatoloji Yaşam Kalite İndeksi (DLQI)",
    "dlqi_yuksek": "Ciddi Yaşam Kalitesi Bozukluğu (DLQI > 10)",
    "bsa": "Vücut Yüzey Alanı (BSA) Tutulum Oranı",
    "bsa_genis": "Yaygın Vücut Tutulumu (BSA > %10)",
    "yas": "Hasta Yaş Faktörü",
    "genc_hasta": "Erken Başlangıçlı Psoriazis Profili (<40 yaş)",
    "eklem_bulgulari": "Artüler (Eklem) Bulguları",
    "tip_plak": "Psoriazis Tipi: Plak",
    "tip_gutat": "Psoriazis Tipi: Guttat",
    "tip_inverz": "Psoriazis Tipi: İnvers",
    "tip_pustular": "Psoriazis Tipi: Püstüler",
    "tip_eritrodermik": "Psoriazis Tipi: Eritrodermik",
    "tip_unknown": "Psoriazis Tipi: Bilinmiyor",
    "onceki_iyi": "Önceki Sistemik Tedavi Yanıtı: İyi",
    "onceki_kotu": "Önceki Sistemik Tedavi Yanıtı: Kötü",
    "onceki_yok": "Önceki Sistemik Tedavi: Yok",
}


def get_feature_display_name(code: str) -> str:
    """Özellik kodunu Türkçe görüntü adına çevir."""
    return FEATURE_DISPLAY_MAP.get(code, code.replace("_", " ").title())
