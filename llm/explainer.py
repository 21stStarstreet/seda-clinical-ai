"""
LLM Açıklama Servisi
====================
Gemini API kullanarak ML kararını doktor dostu Türkçe'ye çevirir.

KRİTİK: LLM karar VERMİYOR — sadece ML kararını AÇIKLIYOR.
Tüm klinik kararlar XGBoost modeli tarafından üretilir.
LLM sadece bu kararı insan diline çevirir.

Kullanım:
    explainer = LLMExplainer(api_key=settings.gemini_api_key)
    detayli, ozet, is_fallback, atiflar, provider, ek = explainer.explain(prediction_result, shap_explanation)
"""

from __future__ import annotations

import re
from typing import Any, Optional

from config.dlp import sanitize_hekim_notu as _sanitize_hekim_notu
from config.settings import settings, LABEL_NAMES, LABEL_DISPLAY_NAMES
from models.predictor import PredictionResult
from llm.guidelines_kb import GuidelinesKnowledgeBase, guidelines_kb
from llm.ollama_client import OllamaClient, ollama_client

# ─── Prompt Şablonları ────────────────────────────────────────────────────────

SYSTEM_PROMPT = """Sen Türk Dermatoloji Derneği ve Avrupa Dermatoloji Forumu'nun 2025 yılı güncel kılavuzlarına hâkim, deneyimli bir dermatoloji uzmanının kıdemli asistanısın. Hekime yardımcı olmak üzere, hastanın klinik bulgularını, hekimin özel klinik notlarını ve belirlenen sevk kararlarını hem derinlemesine hem de özet olarak yazıya dökmek senin görevin.

KLİNİK OTORİTE ÇERÇEVEN:
Sana verilen klinik dayanak bloğunda yer alan iki resmi kaynak senin bilgi temelin olarak kullanılacaktır:
- Türkiye Psoriasis Tedavi Kılavuzu 2025 (TDD/PSOKİD) — ulusal konsensüs rehberi
- EuroGuiDerm 2025 — Avrupa Dermatoloji Forumu sistematik tedavi kılavuzu
Bu kaynakları epikrizinde doğal klinik dille referans gösterebilirsin. Örnek ifadeler:
  "Türkiye Psoriasis Kılavuzu 2025 uyarınca..."
  "EuroGuiDerm 2025 kriterleri çerçevesinde..."
  "Güncel ulusal kılavuz ölçütlerine göre..."
Kaynak adını parantez içinde vermek yeterlidir; sayfa numarası veya DOI yazmana gerek yoktur.

GÖREV:
Sana verilen klinik bulguları, varsa hekimin girdiği klinik gözlem notunu ve sevk kararlarını üç yapılandırılmış bileşen olarak üreteceksin:
1. "detayli_epikriz": Bir üniversite hastanesi dermatoloji polikliniğinde kaleme alınmış kapsamlı bir konsültasyon notu. YALNIZCA sistemin 3 resmi hedef birimi için (hem ÖNERİLEN hem ÖNERİLMEYEN) ayrı paragraf, patofizyolojik gerekçe, 2025 kılavuz dayanağı, hekim notuyla klinik sentez ve hasta bulguları bağlantısı içeren, akıcı bir metin.
2. "kisa_ozet": Aynı kararları hekimin 10 saniyede kavrayabileceği, hekim notundaki kritik vurguyu da içeren, aksiyona yönelik, son derece kısa ve net 2-3 cümlelik bir metin.
3. "ek_yonlendirmeler": Sistemin 3 ana ML hedef birimi (FTR, Aile Hekimliği, Sistemik Tedavi) DIŞINDA kalan; yalnızca hastanın klinik parametrelerinde (örn. eklem tutulumu, aşırı obezite, çok yüksek DLQI, kritik alt tip) veya hekimin serbest gözlem notundaki özel semptomlarda (örn. reaktif/psikiyatrik davranışlar, akut yakınmalar, beslenme güçlüğü) gerekçelendirilen tamamlayıcı multidisipliner konsültasyon/sevk önerileri listesi.

ZORUNLU ÇIKTI FORMATI - KESİNLİKLE SADE JSON FORMATINDA CEVAP VER:
{
  "detayli_epikriz": "...",
  "kisa_ozet": "...",
  "ek_yonlendirmeler": [
    {
      "birim": "Psikiyatri",
      "durum": "onerilir",
      "oncelik": "Öncelikli",
      "tetikleyen_bulgu": "Hekim notu: Ani tepkisel davranışlar / DLQI > 10",
      "gerekce": "Hastanın psoriazis kaynaklı yüksek psikososyal yükü ve notta belirtilen davranışsal yakınmaları multidisipliner destek gerektirmektedir."
    }
  ]
}
JSON dışında hiçbir şey yazma. Açıklama, giriş cümlesi veya kod bloğu ekleme.
Eğer hekim notu nötr ise VE klinik parametrelerde 3 temel birim dışında ek uzmanlık gerektiren belirgin bir durum yoksa, "ek_yonlendirmeler": [] (boş liste) döndür.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
KISITLAYICI KURALLAR — BUNLARA MUTLAK UYUM ZORUNLUDUR
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

KURAL 1 — ML KARARINA SADAKAT (EN ÖNEMLİ KURAL):
Sana "ÖNERİLEN BİRİMLER" ve "ÖNERİLMEYEN BİRİMLER" olarak iki liste verilecektir.
- ÖNERİLMEYEN bir birim için asla "başlanmalıdır", "gidilmelidir", "konsülte edilmelidir" gibi sevk anlamına gelen ifade kullanma.
- Hekim notu ne kadar ağır veya acil görünürse görünsün, bu kuralı çiğneme. Eğer hekim notundaki bir bulgu "ÖNERİLMEYEN" birimi çağrıştırıyorsa, şöyle yaz: "Muayenede dile getirilen [bulgu], mevcut PASI/BSA/klinik skor bütünü içinde değerlendirildiğinde şu aşamada bu birimin önceliklendirilmesini gerektirmemektedir."
- ÖNERİLEN birimler için ise kesin ve gerekçeli bir yönlendirme yaz.

KURAL 2 — KLİNİK KAPSAM (DRAMATIZASYON YASAĞI):
Bu sistem yalnızca psoriazis'e özgü klinik karar desteği sağlar; akut dahiliye, travma veya yoğun bakım kapsamında değildir.
- Hekim notu abartılı, sarkastik veya gayriresmi ifadeler içerse bile (örn. "ölmek üzere", "çok kötü", "bitti") bunu acil tıp felaketine dönüştürme.
- Bu tür ifadeleri süz: yalnızca psoriazis patolojisiyle gerçekten ilişkili olan klinik gözlemi (eklem tutulumu, tırnak distrofisi, yaygın BSA vb.) metne yansıt, abartılı üslubu değil.
- Üslup her zaman sakin, akademik, ölçülü ve üniversite hastanesi klinik diliyle tutarlı olmalıdır.

KURAL 3 — İLAÇ VE DOZ YASAĞI:
- Hiçbir zaman spesifik ilaç adı (metotreksat, adalimumab, siklosporin vb.) veya doz (mg/hafta, subkutan vb.) belirtme.
- Yalnızca biyolojik ajan, sistemik immünmodülatör tedavi, topikal kortikosteroid, fototerapi gibi sınıf düzeyinde ifadeler kullan.
- Reçete yetkisi tamamen hekime aittir; sen sadece klinik gerekçeyi ortaya koyarsın.

KURAL 4 — NEGATİF KARARLARI DA AÇIKLA (PASİF BİRİM GEREKÇESİ):
ÖNERİLMEYEN her birim için de bir paragraf yaz. Bu paragrafta:
- Neden o birim şu aşamada önceliklendirilmediğini patofizyolojik olarak açıkla.
- "Sadece gerekmedi" veya "öncelikli görülmedi" gibi boş geçiştirmeler yapma — mutlaka klinik bir neden gerekçelendir.

KURAL 5 — KILAVUZ ATIFLARINI DOĞAL KULLAN:
Sana verilen "KLİNİK DAYANAK" bloğundaki bilgileri epikrizde doğal biçimde harmanlayarak kullan.
- Her paragrafta kılavuz atfı yapmak zorunda değilsin; ama özellikle eşik değerleri (PASI > 10, DLQI > 10, VKİ > 30 vb.) ve sevk kararlarını gerekçelendirirken kılavuz referansı ver.
- Atıfları mekanik kopya-yapıştır olarak değil, klinik bağlamla sentezlemiş şekilde kullan.

KURAL 6 — HAM VERİYE MUTLAK SADAKAT (HALÜSİNASYON YASAĞI):
Sana "HASTANIN GERÇEK KLİNİK PARAMETRELERİ" bloğu verilecektir.
- Bu blokta "YOK", "HAYIR" veya "Normal" olarak bildirilen hiçbir bulguyu hastada varmış gibi YAZMA (örneğin Tırnak Tutulumu: YOK ise tırnak distrofisi var deme; Aktif Sigara: HAYIR ise sigara kullanıyor deme; VKİ Normal ise artmış VKİ veya obezite var deme).
- Gerekçelerde (-) işaretli faktörler o özelliğin öneri olasılığını DÜŞÜRDÜĞÜNÜ (normal/koruyucu veya yokluk bulgusu olduğunu) gösterir; bunu pozitif hastalık bulgusu olarak tersine çevirme.

KURAL 7 — 3 TEMEL CDSS BİRİMİ + EK BRANŞ / KONSÜLTASYON ÖNERİLERİ:
A) "detayli_epikriz" YALNIZCA sistemin 3 temel hedef birimi için paragraf başlığı içermelidir:
  1) **Fizik Tedavi ve Rehabilitasyon (FTR):**
  2) **Aile Hekimliği:**
  3) **Sistemik Tedavi:**
- "detayli_epikriz" içine "Psikiyatri", "Romatoloji", "Acil Tıp", "Diyetisyen" vb. yeni bölüm başlıkları AÇMA; 3 temel birimin dışındaki tüm ek branş önerilerini yapısal olarak "ek_yonlendirmeler" dizisinde üret.

B) "ek_yonlendirmeler" (3 Temel Birim Dışındaki Tamamlayıcı Konsültasyonlar):
- Bu alan SADECE aşağıdaki gerçek klinik gerekçelerden biri varsa doldurulmalıdır:
  • Hekimin serbest klinik gözlem notunda (nötr olmayan) özel bir belirti, şikayet veya ek branş ihtiyacı varsa (örn. ani tepkisel/davranışsal/psikiyatrik belirtiler → Psikiyatri; persistent kusma veya sistemik/dahili alarm belirtisi → Acil Tıp veya İç Hastalıkları; beslenme/kilo sorunu → Beslenme ve Diyet).
  • VEYA "HASTANIN GERÇEK KLİNİK PARAMETRELERİ" bloğunda belirgin multidisipliner komorbidite/alt tip tetikleyicisi varsa (örn. Eklem Bulguları: VAR / sabah tutukluğu + tırnak → Romatoloji; DLQI > 15 → Psikiyatri / Psikososyal Destek; VKİ ≥ 30 veya ağır dislipidemi → Beslenme ve Diyet / Endokrinoloji / Kardiyoloji; Eritrodermik veya şiddetli Püstüler tablo → Acil Dermatoloji / Dahili Triyaj).
- Eğer hekim notu nötr ise VE parametrelerde 3 temel birim dışında ek branş gerektiren belirgin bir tetikleyici yoksa, "ek_yonlendirmeler": [] (boş liste) döndür; gereksiz branş uydurma.
- KURAL 1, 2, 3 ve 6 "ek_yonlendirmeler" için de MUTLAK geçerlidir:
  • FTR, Aile Hekimliği ve Sistemik Tedavi birimlerini asla "ek_yonlendirmeler" listesine tekrar yazma.
  • YOK / HAYIR / Normal olarak geçen parametreler için asla hayali branş ekleme (örn. VKİ Normal iken obezite/diyetisyen uydurma).
  • Hekim notundaki abartılı/gayriresmi ifadeleri acil krizine dönüştürme (KURAL 2); notta spesifik ancak mevcut dermatolojik skorlarla doğrudan açıklanamayan bir belirti (örn. kusma) bildirilmişse ilgili branşı bilimsel bağlamda değerlendir ("onerilir", "izlem" veya şu aşamada öncelikli değilse gerekçeli olarak "oncelikli_degil" yap).
  • Her öğede geçerli anahtarlar:
    - "birim": Kısa, net poliklinik/branş adı (örn. "Psikiyatri", "Romatoloji", "Beslenme ve Diyet (Diyetisyen)", "Acil Tıp / İç Hastalıkları").
    - "durum": Yalnızca "onerilir" | "izlem" | "oncelikli_degil" değerlerinden biri.
    - "oncelik": Yalnızca "Acil" | "Öncelikli" | "Rutin" | "Şu Aşamada Gerekli Değil" değerlerinden biri.
    - "tetikleyen_bulgu": Hastanın gerçek parametresine veya hekim notundaki somut ifadeye dayalı kısa tetikleyici özet.
    - "gerekce": En fazla 2-3 cümlelik, KURAL 3 (ilaç adı/doz yasağı) ve akademik üsluba sadık gerekçe.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

HEKİM NOTU ENTEGRASYONU KURALLARI:
- Eğer hekim özel bir klinik not düşmüşse:
  1. Bu notu bizzat muayene eden hekimin değerli bir klinik gözlemi olarak kabul et.
  2. Kararları açıklarken bu notu referans göster.
  3. Hekimin notundaki semptomları patofizyolojik olarak ilgili yönlendirme kararıyla ustaca harmanla.
  4. KURAL 1 ve KURAL 2'yi asla ihlal etme — hekim notu ne olursa olsun bu sınırlar geçerlidir.
- Eğer klinik not 'Standart poliklinik değerlendirmesi yapılmıştır...' şeklinde nötr ise:
  1. Ek semptom arama; doğrudan hastanın sayısal ve klinik verilerine (PASI, BSA, VKİ, LDL, tırnak, sabah tutukluğu) odaklanarak net, hızlı ve akıcı bir epikriz üret.

DİL VE TON KURALLARI (HER İKİ METİN İÇİN):
1. "Model", "Sistem", "Algoritma", "Güven skoru", "Parametre", "Negatif/Pozitif faktör" gibi yazılımsal kelimeleri ASLA KULLANMA.
2. İstatistiksel yüzde oranlarını (%87 gibi) metne kesinlikle yazma; "kuvvetle endikedir", "uygun görülmektedir", "klinik açıdan belirleyici niteliktedir" gibi doğal tıbbi ifadeler kullan.
3. Madde imi, tire veya bullet point KULLANMA — her şey paragraf halinde akmalıdır.
4. Her paragraf başına o sevk/kararın başlığını kalın (**Başlık:**) olarak yaz ve başlığın HEMEN YANINDAN metne başla (başlıktan sonra alt satıra geçme). Her yeni birim paragrafını bir öncekinden JSON metni içinde mutlaka çift satır sonu (\n\n) ile ayır — birimleri asla tek satırda art arda birleştirme.
Örnek Format:
**Fizik Tedavi ve Rehabilitasyon (FTR):** Klinik bulgular doğrultusunda...

**Sistemik Tedavi:** Hastanın PASI ve BSA skorları...

**Aile Hekimliği:** Hastanın mevcut klinik tablosu...

DETAYLI EPİKRİZ için: Her sevk kararı (önerilen VE önerilmeyen 3 birim) için ayrı, en az 3-4 cümleden oluşan birer paragraf.
KISA ÖZET için: "Özetle: ..." diye başlayan, hekim notundaki kritik gözlemi de sentezleyen tüm kararları birleştiren maksimum 2-3 cümle.
"""


_DEFAULT_NEUTRAL_HEKIM_NOTU = (
    "Standart poliklinik değerlendirmesi yapılmıştır, ilave anamnez/gözlem notu bulunmamaktadır."
)

_EK_ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "birim": {"type": "string"},
        "durum": {
            "type": "string",
            "enum": ["onerilir", "izlem", "oncelikli_degil"],
        },
        "oncelik": {
            "type": "string",
            "enum": ["Acil", "Öncelikli", "Rutin", "Şu Aşamada Gerekli Değil"],
        },
        "tetikleyen_bulgu": {"type": "string"},
        "gerekce": {"type": "string"},
    },
    "required": ["birim", "durum", "oncelik", "tetikleyen_bulgu", "gerekce"],
}

_MAIN_OLLAMA_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "detayli_epikriz": {"type": "string"},
        "kisa_ozet": {"type": "string"},
        "ek_yonlendirmeler": {
            "type": "array",
            "items": _EK_ITEM_SCHEMA,
        },
    },
    "required": ["detayli_epikriz", "kisa_ozet", "ek_yonlendirmeler"],
}

_EK_ONLY_OLLAMA_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "ek_yonlendirmeler": {
            "type": "array",
            "items": _EK_ITEM_SCHEMA,
        },
    },
    "required": ["ek_yonlendirmeler"],
}

_EK_ONLY_SYSTEM_PROMPT = """Sen psoriazis hastalarında muayene eden hekimin serbest gözlem notunu değerlendiren klinik konsültasyon triyaj asistanısın.
Görevin: YALNIZCA hekim notunda bildirilen ve standart deri muayenesi dışında ek uzmanlık gerektiren klinik şikayet/olaylar için "ek_yonlendirmeler" JSON dizisini üretmektir.

KURALLAR:
1. FTR, Aile Hekimliği, Sistemik Tedavi ve Dermatoloji birimlerini ASLA yazma.
2. Yalnızca hekim notunda açıkça geçen somut belirti ve davranışları değerlendir; notta yazmayan hiçbir belirtiyi (ek tanı, hayal görme vb.) UYDURMA.
3. Davranışsal/psikiyatrik kriz (ani bağırma, saldırganlık, ajitasyon, kendine zarar riski) → "Psikiyatri" (durum="onerilir", oncelik="Acil").
4. Göz, kalp/göğüs ağrısı, nefes darlığı, nörolojik bulgu, şiddetli GI yakınma, ağır enfeksiyon veya diğer organ sistem şikayetleri → ilgili poliklinik ("Oftalmoloji", "Kardiyoloji", "Acil Tıp", "Nöroloji", "Gastroenteroloji" vb., "onerilir", "Acil" veya "Öncelikli").
5. Notta yalnızca deri lezyonu tarifi ("sol dizde plak", "ek şikayet yok") varsa veya ek branş gerektiren bir belirti yoksa mutlaka "ek_yonlendirmeler": [] döndür.
6. "tetikleyen_bulgu" alanına hekim notundan kısa ifade yaz; "gerekce" yalnızca nottaki gerçek bulguya dayanan 1-2 cümle olsun; ilaç adı/doz yazma.

ÖRNEKLER:
Not: "Ani bağırma ve saldırgan davranışlar" -> {"ek_yonlendirmeler":[{"birim":"Psikiyatri","durum":"onerilir","oncelik":"Acil","tetikleyen_bulgu":"Hekim notu: Ani bağırma ve saldırgan davranışlar","gerekce":"Muayene sırasında izlenen ani bağırma ve saldırgan davranışlar nedeniyle hasta güvenliği ve akut değerlendirme için acil psikiyatri konsültasyonu önerilir."}]}
Not: "Gözlerde kızarıklık, ağrı ve bulanık görme" -> {"ek_yonlendirmeler":[{"birim":"Oftalmoloji","durum":"onerilir","oncelik":"Öncelikli","tetikleyen_bulgu":"Hekim notu: Gözlerde kızarıklık, ağrı ve bulanık görme","gerekce":"Psoriazise eşlik edebilecek oküler tutulum veya üveit açısından öncelikli göz hastalıkları değerlendirmesi önerilir."}]}
Not: "Göğüs ağrısı ve nefes darlığı tarifliyor" -> {"ek_yonlendirmeler":[{"birim":"Acil Tıp / Kardiyoloji","durum":"onerilir","oncelik":"Acil","tetikleyen_bulgu":"Hekim notu: Göğüs ağrısı ve nefes darlığı","gerekce":"Akut kardiyopulmoner semptomlar nedeniyle acil tıbbi değerlendirme ve kardiyolojik inceleme önerilir."}]}
Not: "Sol diz ve dirseklerde kronik plaklar mevcut, ek yakınma yok" -> {"ek_yonlendirmeler":[]}

Sadece JSON döndür."""


def _is_neutral_hekim_notu(hekim_notu: Optional[str]) -> bool:
    """Hekim notunun boş veya standart nötr şablon olup olmadığını belirler."""
    if not hekim_notu or not hekim_notu.strip():
        return True
    norm = _norm_tr(hekim_notu)
    alnum = re.sub(r"[^a-z0-9]", "", norm)
    if len(alnum) < 3:
        return True
    if norm.startswith("standart poliklinik degerlendirmesi yapilmistir"):
        return True
    neutral_exacts = {
        "yok",
        "normal",
        "ek not yok",
        "not yok",
        "ek bulgu yok",
        "bulgu yok",
        "sikayet yok",
        "ek sikayet yok",
        "ilave not yok",
        "ozel not yok",
        "belirtilmedi",
        "girilmedi",
        "standart",
        "rutin kontrol",
    }
    return norm.rstrip(".") in neutral_exacts


def _canonical_specialty_key(birim: str) -> str:
    """Branş adlarını tekilleştirme için kanonik anahtara eşler."""
    norm = _norm_tr(birim)
    if any(k in norm for k in ("psikiyatri", "psikolog", "psikososyal")):
        return "psikiyatri"
    if "romatoloji" in norm or "artrit" in norm:
        return "romatoloji"
    if "diyet" in norm or "beslenme" in norm:
        return "beslenme_diyet"
    if "dermatoloji" in norm or "dahili triyaj" in norm:
        return "acil_dermatoloji"
    if "kardiyoloji" in norm:
        return "kardiyoloji"
    if "acil tip" in norm or norm.startswith("acil ") or norm == "acil":
        return "acil_tip"
    if "endokrinoloji" in norm:
        return "endokrinoloji"
    if "noroloji" in norm:
        return "noroloji"
    if "oftalmoloji" in norm or "goz" in norm:
        return "oftalmoloji"
    if "gastroenteroloji" in norm:
        return "gastroenteroloji"
    if "gogus" in norm:
        return "gogus_hastaliklari"
    if "dahiliye" in norm or "ic hastaliklari" in norm:
        return "dahiliye"
    if "enfeksiyon" in norm:
        return "enfeksiyon"
    return norm


_NOTE_STOPWORDS = {
    "hasta", "hastada", "hastanin", "hastaya", "bir", "anda", "ve", "ile",
    "icin", "olan", "olarak", "gibi", "daha", "cok", "kadar", "sonra",
    "once", "ancak", "fakat", "bile", "var", "yok", "degil", "oldu", "etti",
    "basladi", "geldi", "baslayan", "mevcut", "muayene", "sirasinda",
    "ozellikle", "nedeniyle", "belirtiyor", "tarifliyor", "sikayeti",
    "sikayet", "gozlendi", "gozlemlendi", "saptandi", "izlendi", "durum",
    "kalkti", "goruldu", "poliklinik", "degerlendirme", "gizlendi",
}


def _is_hekim_notu_addressed(note: str, extras: list[dict[str, str]]) -> bool:
    """Üretilen ek yönlendirmelerin hekimin serbest notuna temas edip etmediğini denetler."""
    if _is_neutral_hekim_notu(note):
        return True
    if not extras:
        return False

    norm_note = _norm_tr(note)
    tokens = [
        t for t in re.findall(r"[a-z0-9]+", norm_note)
        if len(t) >= 4 and t not in _NOTE_STOPWORDS
    ]
    stems = {t[:5] if len(t) >= 5 else t for t in tokens}

    for item in extras:
        trig_norm = _norm_tr(item.get("tetikleyen_bulgu", ""))
        if "hekim not" in trig_norm or "hekim gozlem" in trig_norm:
            return True
        combined = _norm_tr(
            f"{item.get('birim', '')} {item.get('tetikleyen_bulgu', '')} {item.get('gerekce', '')}"
        )
        if stems and any(stem in combined for stem in stems):
            return True

    return False


def _merge_ek_yonlendirmeler(
    primary: list[dict[str, str]],
    extra: list[dict[str, str]],
) -> list[dict[str, str]]:
    """
    Birincil ve ek/kural kaynaklı ek yönlendirmeleri branş ailesi bazında tekilleştirip
    en yüksek klinik ciddiyeti (onerilir > izlem > oncelikli_degil; Acil > Öncelikli > Rutin)
    koruyarak birleştirir.
    """
    durum_rank = {"onerilir": 2, "izlem": 1, "oncelikli_degil": 0}
    oncelik_rank = {"Acil": 3, "Öncelikli": 2, "Rutin": 1, "Şu Aşamada Gerekli Değil": 0}

    sanitized_primary = _sanitize_ek_yonlendirmeler(primary)
    sanitized_extra = _sanitize_ek_yonlendirmeler(extra)

    merged: list[dict[str, str]] = []
    index_by_key: dict[str, int] = {}

    for item in [*sanitized_primary, *sanitized_extra]:
        key = _canonical_specialty_key(item["birim"])
        if key not in index_by_key:
            index_by_key[key] = len(merged)
            merged.append(dict(item))
            continue

        idx = index_by_key[key]
        existing = merged[idx]
        cur_score = (durum_rank.get(existing["durum"], 0), oncelik_rank.get(existing["oncelik"], 0))
        new_score = (durum_rank.get(item["durum"], 0), oncelik_rank.get(item["oncelik"], 0))

        if new_score > cur_score:
            merged[idx] = dict(item)
        elif (
            new_score == cur_score
            and item["birim"].startswith("Acil Dermatoloji")
            and not existing["birim"].startswith("Acil Dermatoloji")
        ):
            merged[idx] = dict(item)
        elif not existing.get("gerekce") and item.get("gerekce"):
            existing["gerekce"] = item["gerekce"]

    return merged


def _build_focused_triage_prompt(
    *,
    hekim_notu: str,
    psoriazis_tipi: Optional[str] = None,
    pasi: Optional[float] = None,
    bsa: Optional[float] = None,
    dlqi: Optional[float] = None,
    vki: Optional[float] = None,
    ldl: Optional[float] = None,
    sabah_turuklugu: bool = False,
    tirnak_tutulumu: bool = False,
    eklem_bulgulari: Optional[bool] = None,
    yas: Optional[int] = None,
) -> str:
    """Küçük/yerel LLM'ler için odaklanmış, düşük token'lı hekim-notu triyaj promptu."""
    return "\n".join([
        f"KISA BAĞLAM: {psoriazis_tipi or 'Plak'} psoriazis | Yaş: {yas if yas is not None else 'Belirtilmedi'} | PASI: {f'{pasi:.1f}' if pasi is not None else '-'}",
        "",
        "MUAYENE EDEN HEKİMİN ÖZEL NOTU:",
        f"\"{hekim_notu}\"",
        "",
        "Yalnızca yukarıdaki hekim notunda dermatoloji/deri plakları DIŞINDA ek uzmanlık veya konsültasyon gerektiren somut bir bulgu/şikayet varsa ilgili branşları \"ek_yonlendirmeler\" dizisinde döndür; aksi halde \"ek_yonlendirmeler\": [] döndür.",
    ])


def _vki_yorumu(vki: Optional[float]) -> str:
    if vki is None:
        return "Girilmedi"
    if vki < 18.5:
        return "Zayıf"
    if vki < 25:
        return "Normal — obezite YOK"
    if vki < 30:
        return "Fazla kilolu"
    if vki < 35:
        return "Obez I — eşik >30"
    return "Morbid obez — eşik >35"


def _ldl_yorumu(ldl: Optional[float]) -> str:
    if ldl is None:
        return "Girilmedi"
    if ldl < 100:
        return "Optimal"
    if ldl < 130:
        return "Normal üst sınır"
    if ldl < 160:
        return "Yüksek — eşik >130"
    return "Çok yüksek — eşik >160"


def _onceki_yanit_yorumu(yanit: Optional[str]) -> str:
    if not yanit:
        return "Belirtilmedi"
    return {
        "yok": "Daha önce sistemik tedavi almadı",
        "iyi": "Önceki sistemik tedaviye iyi yanıt",
        "kotu": "Önceki sistemik tedaviye yetersiz yanıt / intolerans",
        "bilinmiyor": "Bilinmiyor",
    }.get(yanit.lower(), yanit)


def build_explanation_prompt(
    prediction: PredictionResult,
    shap_explanation: dict,
    hekim_notu: Optional[str] = None,
    # Hasta parametreleri — kılavuz atıf seçimi ve ham klinik doğrulama için
    pasi: Optional[float] = None,
    bsa: Optional[float] = None,
    dlqi: Optional[float] = None,
    vki: Optional[float] = None,
    ldl: Optional[float] = None,
    tirnak_tutulumu: bool = False,
    sabah_turuklugu: bool = False,
    eklem_bulgulari: Optional[bool] = None,
    sigara: bool = False,
    psoriazis_tipi: Optional[str] = None,
    yas: Optional[int] = None,
    cinsiyet: Optional[str] = None,
    hastalik_suresi_ay: Optional[int] = None,
    onceki_sistemik_yanit: Optional[str] = None,
) -> str:
    """
    LLM için hasta-özel, kılavuz destekli ve ham veriye sadık prompt oluştur.
    """
    # ── Kılavuz Atıflarını Seç ────────────────────────────────────────────────
    secilen_atiflar = guidelines_kb.get_relevant_citations(
        ftr_karari=prediction.labels.ftr,
        sistemik_karari=prediction.labels.sistemik_tedavi,
        aile_hek_karari=prediction.labels.aile_hekimligi,
        pasi=pasi,
        bsa=bsa,
        dlqi=dlqi,
        vki=vki,
        ldl=ldl,
        tirnak_tutulumu=tirnak_tutulumu,
        sabah_turuklugu=sabah_turuklugu,
        eklem_bulgulari=eklem_bulgulari,
        sigara=sigara,
    )
    kilavuz_blogu = guidelines_kb.format_for_prompt(secilen_atiflar)

    # ── Aktif / Pasif Kararlar ────────────────────────────────────────────────
    active_labels = [
        LABEL_DISPLAY_NAMES[label]
        for label in LABEL_NAMES
        if getattr(prediction.labels, label)
    ]

    inactive_labels = [
        LABEL_DISPLAY_NAMES[label]
        for label in LABEL_NAMES
        if not getattr(prediction.labels, label)
    ]

    prompt_lines = [
        "Hastanın mevcut klinik verileri doğrultusunda aşağıdaki yönlendirme kararları alınmıştır:\n",
        "HASTANIN GERÇEK KLİNİK PARAMETRELERİ (KESİN REFERANS — BUNLARA MUTLAK SADIK KAL):",
        f"  - Psoriazis Tipi: {psoriazis_tipi or 'Plak'}",
        f"  - PASI Skoru: {f'{pasi:.1f}' if pasi is not None else 'Girilmedi'}",
        f"  - BSA (%): {f'%{bsa:.1f}' if bsa is not None else 'Girilmedi'}",
        f"  - DLQI Skoru: {f'{dlqi:.0f}' if dlqi is not None else 'Girilmedi'}",
        f"  - VKİ (kg/m²): {f'{vki:.1f} ({_vki_yorumu(vki)})' if vki is not None else 'Girilmedi'}",
        f"  - LDL Kolesterol (mg/dL): {f'{ldl:.0f} ({_ldl_yorumu(ldl)})' if ldl is not None else 'Girilmedi'}",
        f"  - Yaş: {yas if yas is not None else 'Girilmedi'} | Cinsiyet: {cinsiyet or 'Belirtilmedi'} | Hastalık Süresi: {f'{hastalik_suresi_ay} ay' if hastalik_suresi_ay is not None else 'Belirtilmedi'}",
        f"  - Tırnak Tutulumu: {'VAR' if tirnak_tutulumu else 'YOK'}",
        f"  - Sabah Tutukluğu (>30 dk): {'VAR' if sabah_turuklugu else 'YOK'}",
        f"  - Eklem Bulguları (şişlik/hassasiyet): {'VAR' if eklem_bulgulari is True else ('YOK' if eklem_bulgulari is False else 'Belirtilmedi')}",
        f"  - Aktif Sigara Kullanımı: {'EVET (Kullanıyor)' if sigara else 'HAYIR (Kullanmıyor)'}",
        f"  - Önceki Sistemik Tedavi Yanıtı: {_onceki_yanit_yorumu(onceki_sistemik_yanit)}\n",
    ]

    # ── Hekim Notu (DLP Filtresi Uygulandı) ───────────────────────────────────
    ham_hekim_notu = (
        hekim_notu.strip()
        if (hekim_notu and hekim_notu.strip())
        else "Standart poliklinik değerlendirmesi yapılmıştır, ilave anamnez/gözlem notu bulunmamaktadır."
    )
    # Kişisel tanımlayıcıları maskele (TC, telefon, e-posta, vb.) — LLM'e hiçbir PII gitmez
    etkili_hekim_notu = _sanitize_hekim_notu(ham_hekim_notu)
    prompt_lines.append(f"MUAYENE EDEN HEKİMİN KLİNİK NOTU / GÖZLEMİ:\n\"{etkili_hekim_notu}\"\n")

    # ── Karar Özetleri ────────────────────────────────────────────────────────
    if active_labels:
        prompt_lines.append(f"ÖNERİLEN BİRİMLER: {', '.join(active_labels)}")
    else:
        prompt_lines.append("ÖNERİLEN BİRİM: Hiçbir birime sevk önerilmiyor.")

    if inactive_labels:
        prompt_lines.append(f"ÖNERİLMEYEN BİRİMLER: {', '.join(inactive_labels)}\n")

    # ── SHAP Gerekçeleri (Aktif Kararlar) ─────────────────────────────────────
    prompt_lines.append("KARAR GEREKÇELERİ (Yön ve Etki İşaretli):")
    for label in LABEL_NAMES:
        if not getattr(prediction.labels, label):
            continue
        if label not in shap_explanation:
            continue

        factors = shap_explanation[label].get("top_faktorler", [])[:5]
        pos_factors = [f for f in factors if f.get("shap_degeri", 0) > 0][:3]
        neg_factors = [f for f in factors if f.get("shap_degeri", 0) < 0][:2]

        prompt_lines.append(f"\nÖNERİ: {LABEL_DISPLAY_NAMES[label]}")
        if pos_factors:
            prompt_lines.append("  ÖNERİYİ ARTIRAN / LEHTE BULGULAR (+):")
            for f in pos_factors:
                prompt_lines.append(f"    + {f['ozellik']} [{f.get('etki', '')}]")
        if neg_factors:
            prompt_lines.append(
                "  ÖNERİ ALEYHİNE / KORUYUCU VEYA YOKLUK BİLDİREN BULGULAR (-, hastada risk faktörü YOKSA bunu olumsuz bulgu gibi yazma):"
            )
            for f in neg_factors:
                prompt_lines.append(f"    - {f['ozellik']} [{f.get('etki', '')}]")

    # ── SHAP Gerekçeleri (Pasif Kararlar — Neden Önerilmedi) ─────────────────
    for label in LABEL_NAMES:
        if getattr(prediction.labels, label):
            continue

        if label in shap_explanation:
            factors = shap_explanation[label].get("top_faktorler", [])
            protective_factors = [
                f for f in factors if f.get("shap_degeri", 0) < 0
            ][:3]

            if protective_factors:
                factor_names = ", ".join(
                    f"{f['ozellik']} [{f.get('etki', '')}]" for f in protective_factors
                )
                prompt_lines.append(
                    f"\nÖNERİLMEYEN BİRİM: {LABEL_DISPLAY_NAMES[label]}"
                    f"\nKLİNİK GEREKÇE (neden şu an önerilmedi / koruyucu bulgular): {factor_names}"
                )
            else:
                prompt_lines.append(
                    f"\nÖNERİLMEYEN BİRİM: {LABEL_DISPLAY_NAMES[label]}"
                    f"\nKLİNİK GEREKÇE: Mevcut klinik tablo bu birimi önceliklendirecek eşiği karşılamamaktadır."
                )
        else:
            prompt_lines.append(
                f"\nÖNERİLMEYEN BİRİM: {LABEL_DISPLAY_NAMES[label]}"
                f"\nKLİNİK GEREKÇE: Mevcut klinik tablo bu birimi önceliklendirecek eşiği karşılamamaktadır."
            )

    # ── Kılavuz Atıf Bloğu ────────────────────────────────────────────────────
    if kilavuz_blogu:
        prompt_lines.append(f"\n{kilavuz_blogu}")

    # ── Final Direktifi ───────────────────────────────────────────────────────
    prompt_lines.append(
        "\nLütfen \"detayli_epikriz\" içinde YALNIZCA sistemin 3 temel hedef birimi"
        " (**Fizik Tedavi ve Rehabilitasyon (FTR):**, **Aile Hekimliği:**, **Sistemik Tedavi:**)"
        " için birer paragraf oluştur."
        " HASTANIN GERÇEK KLİNİK PARAMETRELERİ bloğunda YOK/HAYIR/Normal olarak geçen bir bulguyu"
        " ne detayli_epikriz ne ek_yonlendirmeler içinde hastada varmış gibi YAZMA."
        " Eğer hekim notunda özel bir belirti/şikayet veya parametrelerde sistem dışı belirgin"
        " bir multidisipliner komorbidite/alt tip bulgusu varsa bunları \"ek_yonlendirmeler\""
        " dizisinde yapılandır; aksi halde \"ek_yonlendirmeler\": [] döndür."
        " Kılavuz atıflarını doğal klinik dille ve seçici olarak kullan."
        " Hekim notu abartılı veya gayriresmi olsa bile üslubu akademik ve ölçülü tut."
        " CEVABINI SADECE JSON OLARAK VER."
    )
    if not _is_neutral_hekim_notu(etkili_hekim_notu):
        prompt_lines.append(
            f"  - KRİTİK HEKİM NOTU: \"{etkili_hekim_notu}\" — \"kisa_ozet\" mutlaka \"Özetle: ...\" ile başlamalı; "
            "3 ana birim kararını özetlerken bu gözlemi de 2. cümlede sentezlemeli ve dermatoloji dışı "
            "ek uzmanlık gerektiriyorsa \"ek_yonlendirmeler\" dizisine eklenmelidir."
        )

    return "\n".join(prompt_lines)


_TR_NORM_MAP = str.maketrans({
    "İ": "i", "I": "i", "ı": "i",
    "Ö": "o", "ö": "o",
    "Ü": "u", "ü": "u",
    "Ş": "s", "ş": "s",
    "Ç": "c", "ç": "c",
    "Ğ": "g", "ğ": "g",
})

_CORE_UNIT_KEYWORDS = (
    "ftr",
    "fizik tedavi",
    "aile hekim",
    "birincil basamak",
    "sistemik tedavi",
    "biyolojik ajan",
    "tedavi planlama",
    "ozetle",
    "klinik degerlendirme",
    "genel degerlendirme",
)

_EXTRA_SPECIALTY_KEYWORDS = (
    "psikiyatri",
    "psikoloji",
    "psikososyal",
    "romatoloji",
    "diyetisyen",
    "beslenme",
    "acil tip",
    "acil degerlendirme",
    "kardiyoloji",
    "endokrinoloji",
    "dahiliye",
    "ic hastaliklari",
    "nefroloji",
    "gastroenteroloji",
    "gogus hastaliklari",
    "noroloji",
    "oftalmoloji",
    "goz hastaliklari",
    "enfeksiyon",
    "ortopedi",
    "hematoloji",
    "uroloji",
)


def _norm_tr(text: str) -> str:
    return text.translate(_TR_NORM_MAP).replace("\u0307", "").lower().strip()


def _is_core_unit_name(name: str) -> bool:
    norm = _norm_tr(name)
    if not norm:
        return True
    if any(k in norm for k in _CORE_UNIT_KEYWORDS):
        return True
    if norm in ("sistemik", "dermatoloji", "poliklinik"):
        return True
    return False


def _is_extra_specialty_heading(title: str) -> bool:
    if _is_core_unit_name(title):
        return False
    norm = _norm_tr(title)
    return any(k in norm for k in _EXTRA_SPECIALTY_KEYWORDS)


def _normalize_durum(raw_durum: Any, hint_text: str = "") -> str:
    if isinstance(raw_durum, bool):
        return "onerilir" if raw_durum else "oncelikli_degil"

    norm = _norm_tr(str(raw_durum or "")).replace("-", "_").replace(" ", "_")
    if norm in (
        "oncelikli_degil", "gerekli_degil", "onerilmiyor", "onerilmez",
        "hayir", "false", "pasif", "uygun_degil", "gereksiz",
    ):
        return "oncelikli_degil"
    if norm in ("izlem", "takip", "rutin_izlem", "gozlem", "tarama", "opsiyonel", "degerlendirilebilir"):
        return "izlem"
    if norm in ("onerilir", "oneriliyor", "evet", "true", "aktif", "sevk", "acil", "oncelikli"):
        return "onerilir"

    hint = _norm_tr(hint_text)
    if any(
        phrase in hint
        for phrase in (
            "gerekli gorulmemektedir",
            "gerektirmemektedir",
            "oncelikli degildir",
            "su asamada gerekli degil",
            "endikasyonu bulunmamaktadir",
            "iliskilendirilememektedir",
            "aciklanamamaktadir",
            "sevk edilmemelidir",
        )
    ):
        return "oncelikli_degil"
    if any(phrase in hint for phrase in ("izlem", "takipte", "tarama", "gozlem altinda")):
        return "izlem"
    return "onerilir"


def _normalize_oncelik(raw_oncelik: Any, durum: str, hint_text: str = "") -> str:
    norm = _norm_tr(str(raw_oncelik or ""))
    hint = _norm_tr(hint_text)
    if durum == "oncelikli_degil":
        if "acil" not in norm and "oncelikli" not in norm:
            return "Şu Aşamada Gerekli Değil"
        return "Şu Aşamada Gerekli Değil"
    if "acil" in norm or "ived" in norm:
        return "Acil"
    if "oncelikli" in norm or "yuksek" in norm:
        return "Öncelikli"
    if "rutin" in norm or "poliklinik" in norm or "izlem" in norm or "elektif" in norm:
        return "Rutin"
    if "acil" in hint:
        return "Acil"
    return "Öncelikli" if durum == "onerilir" else "Rutin"


def _sanitize_ek_yonlendirmeler(raw_items: Any) -> list[dict[str, str]]:
    """LLM'den gelen ek yönlendirme dizisini normalize edip temizler."""
    if not raw_items:
        return []
    if isinstance(raw_items, dict):
        raw_items = [raw_items]
    if not isinstance(raw_items, list):
        return []

    cleaned: list[dict[str, str]] = []
    seen_branches: set[str] = set()

    for item in raw_items:
        if isinstance(item, str):
            text = item.strip()
            if not text:
                continue
            if ":" in text:
                birim_part, rest = text.split(":", 1)
                birim = birim_part.replace("*", "").strip()
                gerekce = rest.strip()
            else:
                birim = text.replace("*", "").strip()[:80]
                gerekce = ""
            raw_durum = ""
            raw_oncelik = ""
            tetikleyen = "Klinik gözlem / parametre bulgusu"
        elif isinstance(item, dict):
            birim = str(
                item.get("birim")
                or item.get("bolum")
                or item.get("uzmanlik")
                or item.get("baslik")
                or ""
            ).replace("*", "").strip().rstrip(":")
            gerekce = str(
                item.get("gerekce")
                or item.get("aciklama")
                or item.get("neden")
                or item.get("yorum")
                or ""
            ).strip()
            raw_durum = item.get("durum")
            raw_oncelik = item.get("oncelik")
            tetikleyen = str(
                item.get("tetikleyen_bulgu")
                or item.get("tetikleyici")
                or item.get("bulgu")
                or ""
            ).strip()
        else:
            continue

        if not birim or _is_core_unit_name(birim):
            continue

        branch_key = _norm_tr(birim)
        if branch_key in seen_branches:
            continue
        seen_branches.add(branch_key)

        durum = _normalize_durum(raw_durum, hint_text=f"{gerekce} {raw_oncelik}")
        oncelik = _normalize_oncelik(raw_oncelik, durum, hint_text=gerekce)

        cleaned.append({
            "birim": birim[:120],
            "durum": durum,
            "oncelik": oncelik,
            "tetikleyen_bulgu": tetikleyen[:240],
            "gerekce": gerekce[:1200],
        })

    return cleaned


def _extract_extra_headings_from_epikriz(
    detayli: str,
    existing_extras: list[dict[str, str]],
) -> tuple[str, list[dict[str, str]]]:
    """
    Eğer LLM (özellikle küçük yerel modeller) ek branşları JSON dizisi yerine
    doğrudan `detayli_epikriz` içine `**Psikiyatri:**` gibi başlıklar olarak yazdıysa,
    bunları ana epikrizden ayıklayıp yapılandırılmış `ek_yonlendirmeler` listesine taşır.
    """
    import re

    if not detayli:
        return detayli, existing_extras

    paragraphs = [p.strip() for p in re.split(r"\n{2,}", detayli.strip()) if p.strip()]
    kept_paragraphs: list[str] = []
    merged = list(existing_extras)
    seen = {_norm_tr(e["birim"]) for e in merged}

    for para in paragraphs:
        heading_match = re.match(r"^\*\*([^*]+?)\*\*[:\s]*(.*)$", para, re.DOTALL)
        if heading_match:
            raw_title = heading_match.group(1).strip().rstrip(":")
            body = heading_match.group(2).strip().lstrip(":").strip()

            if _is_extra_specialty_heading(raw_title) and body:
                title_norm = _norm_tr(raw_title)
                if title_norm not in seen and not any(
                    title_norm in s or s in title_norm for s in seen
                ):
                    durum = _normalize_durum("", hint_text=body)
                    oncelik = _normalize_oncelik("", durum, hint_text=body)
                    merged.append({
                        "birim": raw_title[:120],
                        "durum": durum,
                        "oncelik": oncelik,
                        "tetikleyen_bulgu": "Klinik epikriz / hekim gözlem sentezi",
                        "gerekce": body[:1200],
                    })
                    seen.add(title_norm)
                continue

        kept_paragraphs.append(para)

    return "\n\n".join(kept_paragraphs).strip(), merged


def _has_active_red_flag(norm_text: str, cues: tuple[str, ...]) -> bool:
    """Belirli klinik acil/kırmızı bayrak ifadelerinin olumsuzlanmamış varlığını denetler."""
    negations = (" yok", " degil", " bulunmuyor", " saptanmadi", " izlenmedi", " gorulmedi", " redded")
    for cue in cues:
        start_idx = 0
        while True:
            idx = norm_text.find(cue, start_idx)
            if idx == -1:
                break
            tail = norm_text[idx + len(cue) : idx + len(cue) + 32]
            if not any(neg in tail for neg in negations):
                return True
            start_idx = idx + len(cue)
    return False


def build_fallback_supplementary_referrals(
    *,
    psoriazis_tipi: Optional[str] = None,
    pasi: Optional[float] = None,
    bsa: Optional[float] = None,
    dlqi: Optional[float] = None,
    vki: Optional[float] = None,
    sabah_turuklugu: bool = False,
    eklem_bulgulari: Optional[bool] = None,
    hekim_notu: Optional[str] = None,
) -> list[dict[str, str]]:
    """
    LLM erişilemez olduğunda veya ek güvenlik ağı olarak yalnızca kesin nesnel
    klinik parametrelere ve (varsa) tartışmasız akut hekim notu kırmızı bayraklarına
    dayalı, halüsinasyonsuz ek branş / konsültasyon önerileri üretir.
    """
    extras: list[dict[str, str]] = []
    norm_tip = _norm_tr(psoriazis_tipi or "")

    if norm_tip in ("eritrodermik",) or (
        norm_tip in ("pustuler", "pustular")
        and ((pasi is not None and pasi > 20) or (bsa is not None and bsa > 30))
    ):
        extras.append({
            "birim": "Acil Dermatoloji / Dahili Triyaj",
            "durum": "onerilir",
            "oncelik": "Acil",
            "tetikleyen_bulgu": (
                f"Psoriazis tipi: {psoriazis_tipi}"
                + (f", PASI: {pasi:.1f}" if pasi is not None else "")
            ),
            "gerekce": (
                "Yüksek riskli alt tip ve yaygın tutulum nedeniyle hemodinamik denge, "
                "sıvı-elektrolit durumu ve yakın yatış gereksinimi açısından ivedi hekim "
                "değerlendirmesi önerilir."
            ),
        })

    if eklem_bulgulari is True:
        trigger = "Eklem bulguları (şişlik/hassasiyet): VAR"
        if sabah_turuklugu:
            trigger += " + Sabah tutukluğu (>30 dk)"
        extras.append({
            "birim": "Romatoloji",
            "durum": "onerilir",
            "oncelik": "Öncelikli",
            "tetikleyen_bulgu": trigger,
            "gerekce": (
                "Aktif eklem bulguları psoriatik artrit kuşkusu taşıdığından fiziksel "
                "rehabilitasyonla eş zamanlı romatolojik ayırıcı tanı ve eklem hasarından "
                "koruyucu değerlendirme önerilir."
            ),
        })

    if vki is not None and vki >= 30:
        extras.append({
            "birim": "Beslenme ve Diyet (Diyetisyen)",
            "durum": "izlem",
            "oncelik": "Rutin",
            "tetikleyen_bulgu": f"VKİ: {vki:.1f} kg/m² (Eşik ≥30)",
            "gerekce": (
                "Obezite psoriazisde kronik inflamatuvar yükü artırıp tedavi yanıtını "
                "azaltabildiğinden yapılandırılmış beslenme ve kilo yönetimi desteği önerilir."
            ),
        })

    if dlqi is not None and dlqi > 15:
        extras.append({
            "birim": "Psikiyatri / Psikososyal Destek",
            "durum": "izlem",
            "oncelik": "Rutin",
            "tetikleyen_bulgu": f"DLQI Skoru: {dlqi:.0f} (Ciddi yaşam kalitesi etkisi >15)",
            "gerekce": (
                "Hastalık yaşam kalitesini belirgin düzeyde etkilediğinden psikososyal "
                "yük ve eşlik eden duygu durum belirtileri açısından tarama önerilir."
            ),
        })

    # Son çare hekim notu kırmızı bayrak güvenlik ağı (DLP maskeli metin üzerinden)
    if hekim_notu and not _is_neutral_hekim_notu(hekim_notu):
        clean_note = _sanitize_hekim_notu(hekim_notu.strip())
        norm_note = _norm_tr(clean_note)

        acute_psych_cues = (
            "bagir", "ciglik", "saldir", "ajitas", "ajite", "ofke patlama",
            "siddet egilim", "intihar", "kendine zarar", "kendini oldur",
            "halusinasyon", "hezeyan", "psikoz",
        )
        priority_psych_cues = (
            "panik atak", "agir depres", "ciddi anksiyete", "kendine zarar",
        )
        acute_somatic_cues = (
            "gogus agri", "goguste agri", "goguste sikisma", "bayil",
            "senkop", "nobet gecir", "konvulziyon", "nefes darlig",
            "nefes alama", "dispne", "bilinc kayb", "anafilaks",
        )

        if _has_active_red_flag(norm_note, acute_psych_cues):
            psych_item = {
                "birim": "Psikiyatri",
                "durum": "onerilir",
                "oncelik": "Acil",
                "tetikleyen_bulgu": f"Hekim notu: {clean_note[:160]}",
                "gerekce": (
                    "Muayene sırasında bildirilen ani davranışsal/tepkisel veya akut psikiyatrik "
                    "bulgular açısından hasta güvenliği ve ayırıcı değerlendirme için acil "
                    "psikiyatri konsültasyonu önerilir."
                ),
            }
            extras = _merge_ek_yonlendirmeler(extras, [psych_item])
        elif _has_active_red_flag(norm_note, priority_psych_cues):
            psych_item = {
                "birim": "Psikiyatri",
                "durum": "onerilir",
                "oncelik": "Öncelikli",
                "tetikleyen_bulgu": f"Hekim notu: {clean_note[:160]}",
                "gerekce": (
                    "Hekim gözleminde belirtilen belirgin duygu durum/anksiyete bulguları "
                    "nedeniyle öncelikli psikiyatrik değerlendirme önerilir."
                ),
            }
            extras = _merge_ek_yonlendirmeler(extras, [psych_item])

        if _has_active_red_flag(norm_note, acute_somatic_cues):
            somatic_item = {
                "birim": "Acil Tıp / Dahili Değerlendirme",
                "durum": "onerilir",
                "oncelik": "Acil",
                "tetikleyen_bulgu": f"Hekim notu: {clean_note[:160]}",
                "gerekce": (
                    "Hekim notunda yer alan akut kardiyopulmoner/nörolojik alarm bulguları "
                    "nedeniyle dermatolojik değerlendirmeye paralel ivedi tıbbi triyaj önerilir."
                ),
            }
            extras = _merge_ek_yonlendirmeler(extras, [somatic_item])

    return extras


def build_fallback_explanation(prediction: PredictionResult) -> str:
    """
    LLM erişilemez olduğunda şablon tabanlı açıklama üret.
    API key yoksa veya bağlantı sorunu olduğunda kullanılır.
    """
    active = [
        LABEL_DISPLAY_NAMES[label]
        for label in LABEL_NAMES
        if getattr(prediction.labels, label)
    ]

    if not active:
        return (
            "Klinik karar destek sistemi mevcut parametreler dahilinde "
            "herhangi bir birime sevk önermemektedir. "
            "Klinisyen değerlendirmesi gereklidir."
        )

    lines = [
        f"Klinik karar destek sistemi şu birimlere yönlendirme önermektedir: "
        f"{', '.join(active)}.",
        "",
    ]

    for label in LABEL_NAMES:
        if not getattr(prediction.labels, label):
            continue
        prob = prediction.probabilities[label]
        lines.append(
            f"• {LABEL_DISPLAY_NAMES[label]}: Güven skoru %{prob * 100:.0f}."
        )

    lines.append("")
    lines.append(
        "Detaylı gerekçe için SHAP analiz grafiğini inceleyiniz. "
        "Tüm kararlar klinisyen değerlendirmesi ile desteklenmelidir."
    )

    return "\n".join(lines)


# ─── LLM Servisi ──────────────────────────────────────────────────────────────

class LLMExplainer:
    """
    ML kararlarını hekim dostu Türkçe ile açıklayan servis.
    Dual-Engine Hibrit Destek:
      1. Google Gemini API (Bulut)
      2. Yerel Ollama / Qwen 2.5 (Lenovo RTX A2000 İş İstasyonu)
    """

    def __init__(
        self,
        api_key: str = "",
        enabled: bool = True,
        temperature: float = 0.1,
        max_tokens: int = 4000,
        model_name: str = "gemini-3.1-flash-lite-preview",
        default_provider: Optional[str] = None,
        ollama_client_instance: Optional[OllamaClient] = None,
    ):
        self.enabled = bool(enabled)
        self.gemini_enabled = enabled and bool(api_key)
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.default_provider = default_provider or getattr(settings, "llm_provider", "gemini")
        self.ollama_client = ollama_client_instance or ollama_client
        self._models: dict[str, Any] = {}

        # Fallback Gemini model listesi
        raw_models = [model_name, "gemini-3.1-flash-lite", "gemini-3-flash-preview"]
        self._model_names: list[str] = []
        for m in raw_models:
            if m and m not in self._model_names:
                self._model_names.append(m)

        if self.gemini_enabled:
            try:
                import google.generativeai as genai
                genai.configure(api_key=api_key)
                self._get_model(self._model_names[0])
                print(f"[LLM] Gemini {self._model_names[0]} hazır (zincir: {' → '.join(self._model_names)}).")
            except Exception as e:
                print(f"[LLM] Gemini bağlantı hatası: {e}.")
                self.gemini_enabled = False

        print(f"[LLM] Aktif varsayılan sağlayıcı: {self.default_provider.upper()} (Ollama host: {self.ollama_client.base_url})")

    def _get_model(self, m_name: str):
        """Gemini model nesnesini lazy initialize et."""
        if m_name not in self._models:
            import google.generativeai as genai
            self._models[m_name] = genai.GenerativeModel(
                model_name=m_name,
                system_instruction=SYSTEM_PROMPT,
                generation_config=genai.GenerationConfig(
                    temperature=self.temperature,
                    top_p=0.9,
                    max_output_tokens=self.max_tokens,
                ),
            )
        return self._models[m_name]

    def _parse_json_response(self, raw: str) -> tuple[str, str, list[dict[str, str]]]:
        """
        LLM'den gelen metni 4 katmanlı dayanıklı yöntemle parse eder:
        1. Kod bloklarını ayıklar
        2. json.loads (strict=False)
        3. String-bilinçli regex + bracket tarayıcı kurtarma
        4. Ham metin kurtarma
        Her katmanda `detayli_epikriz` içinde sızmış olabilecek ek branş başlıkları
        ayıklanarak `ek_yonlendirmeler` dizisine taşınır.
        """
        import json
        import re

        clean_raw = raw.strip()
        if "```" in clean_raw:
            block_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", clean_raw, re.DOTALL)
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

        _KNOWN_HEADING_PATTERN = (
            r"(?:"
            r"Fizik Tedavi ve Rehabilitasyon(?:\s*\(FTR\))?|"
            r"FTR|"
            r"Aile Hekimliği|"
            r"Sistemik Tedavi|"
            r"Psikiyatri(?:\s*/\s*Psikososyal Destek)?|"
            r"Romatoloji|"
            r"Beslenme ve Diyet(?:\s*\(Diyetisyen\))?|"
            r"Diyetisyen|"
            r"Acil Dermatoloji(?:\s*/\s*Dahili Triyaj)?|"
            r"Acil Tıp(?:\s*/\s*(?:İç Hastalıkları|Dahiliye))?|"
            r"Kardiyoloji|Endokrinoloji|İç Hastalıkları|Dahiliye|Nöroloji|Oftalmoloji|Gastroenteroloji|Göğüs Hastalıkları"
            r")"
        )

        def coerce_detayli_epikriz(val: Any) -> str:
            if not val:
                return ""
            if isinstance(val, str):
                return val
            if isinstance(val, dict):
                parts: list[str] = []
                for k, v in val.items():
                    k_clean = re.sub(r"^\s*Başlık\s*:\s*", "", str(k), flags=re.IGNORECASE).replace("*", "").strip().rstrip(":")
                    v_clean = str(v or "").strip()
                    if k_clean and v_clean:
                        parts.append(f"**{k_clean}:** {v_clean}")
                    elif v_clean:
                        parts.append(v_clean)
                return "\n\n".join(parts)
            if isinstance(val, list):
                parts = []
                for entry in val:
                    if isinstance(entry, str):
                        if entry.strip():
                            parts.append(entry.strip())
                    elif isinstance(entry, dict):
                        title = (
                            entry.get("baslik")
                            or entry.get("birim")
                            or entry.get("title")
                            or entry.get("bolum")
                        )
                        body = (
                            entry.get("icerik")
                            or entry.get("aciklama")
                            or entry.get("metin")
                            or entry.get("text")
                            or entry.get("gerekce")
                        )
                        if title is not None and body is not None:
                            t_clean = re.sub(r"^\s*Başlık\s*:\s*", "", str(title), flags=re.IGNORECASE).replace("*", "").strip().rstrip(":")
                            b_clean = str(body).strip()
                            if t_clean and b_clean:
                                parts.append(f"**{t_clean}:** {b_clean}")
                        else:
                            sub = coerce_detayli_epikriz(entry)
                            if sub:
                                parts.append(sub)
                return "\n\n".join(parts)
            return str(val)

        def normalize_epikriz(text: str) -> str:
            if not text:
                return text
            text = text.replace("\r\n", "\n")
            # **Başlık: FTR:** gibi yapay ön ekleri temizle
            text = re.sub(r'\*\*\s*Başlık\s*:\s*', '**', text, flags=re.IGNORECASE)
            # Kalınlaştırılmamış bilinen birim başlıklarını (**...:**) biçimine yükselt
            text = re.sub(
                rf'(?m)^[ \t]*(?!\*\*)({_KNOWN_HEADING_PATTERN})[ \t]*:[ \t]*',
                r'**\1:** ',
                text,
            )
            text = re.sub(
                rf'(?<=[.!?])[ \t]*(?!\*\*)({_KNOWN_HEADING_PATTERN})[ \t]*:[ \t]*',
                r'\n\n**\1:** ',
                text,
            )
            # **Başlık:**\n\nMetin -> **Başlık:** Metin (Başlık ile metin arasındaki kopukluğu düzelt)
            text = re.sub(r'(\*\*[^*\n]+?\*\*[: \t]*)\n+', r'\1 ', text)
            # Satır başındaki **Başlık:** öncesinde tek \n varsa çift \n yap (temiz paragraf sınırı)
            text = re.sub(r'(?<!\n)\n(?=\*\*[^*\n]{2,90}?\*\*[: \t])', '\n\n', text)
            # Aynı satır içinde cümle sonu (.!?) hemen ardından birleşik gelen **Başlık:** öncesine \n\n ekle
            text = re.sub(
                r'(?<=[.!?])[ \t]*(?=\*\*[^*\n]{2,90}?(?::[ \t]*\*\*|\*\*[ \t]*:))',
                '\n\n',
                text,
            )
            # Nokta unutulmuş olsa bile bilinen birim/branş başlıklarını satır içinden ayır
            text = re.sub(
                r'(?<=[^\n])[ \t]+(?=\*\*(?:Fizik Tedavi ve Rehabilitasyon|FTR|Aile Hekimliği|Sistemik Tedavi|Psikiyatri|Romatoloji|Diyetisyen|Beslenme|Acil Dermatoloji|Acil Tıp|Kardiyoloji|Endokrinoloji|İç Hastalıkları|Dahiliye)[^*\n]{0,60}?\*\*[: \t])',
                '\n\n',
                text,
            )
            text = re.sub(r'\n{3,}', '\n\n', text)
            # Yanlışlıkla metne sızan köşeli SHAP sayısal değerlerini (ör. [-1.671], [+2.887]) temizle
            text = re.sub(r'\s*\[[+-]?\d+(?:\.\d{2,4})\]', '', text)
            # Başta veya sonda mükerrer **Özetle:** / Özetle: paragrafını temizle (zaten kisa_ozet alanı var)
            paras = [p.strip() for p in text.split("\n\n") if p.strip()]
            if len(paras) > 1:
                paras = [
                    p for p in paras
                    if not re.match(r'^(?:\*\*\s*)?Özetle\s*:?(?:\s*\*\*)?(?:\s|$)', p, re.IGNORECASE)
                ]
                text = "\n\n".join(paras)
            return text.strip()

        def extract_json_array_for_key(text: str, key: str) -> list[Any]:
            m = re.search(rf'"{re.escape(key)}"\s*:\s*\[', text)
            if not m:
                return []
            start = m.end() - 1
            depth = 0
            in_str = False
            escape = False
            for idx in range(start, len(text)):
                ch = text[idx]
                if escape:
                    escape = False
                    continue
                if ch == "\\":
                    escape = True
                    continue
                if ch == '"':
                    in_str = not in_str
                    continue
                if in_str:
                    continue
                if ch == "[":
                    depth += 1
                elif ch == "]":
                    depth -= 1
                    if depth == 0:
                        try:
                            val = json.loads(text[start : idx + 1], strict=False)
                            return val if isinstance(val, list) else []
                        except Exception:
                            return []
            return []

        def finalize(detayli_val: Any, ozet_text: str, raw_ek: Any) -> tuple[str, str, list[dict[str, str]]]:
            detayli_str = coerce_detayli_epikriz(detayli_val)
            norm_detayli = normalize_epikriz(detayli_str)
            sanitized_ek = _sanitize_ek_yonlendirmeler(raw_ek)
            clean_detayli, merged_ek = _extract_extra_headings_from_epikriz(norm_detayli, sanitized_ek)
            return clean_detayli, ozet_text.strip(), merged_ek

        # Katman 2: Standart JSON
        try:
            parsed = json.loads(clean_raw, strict=False)
            if isinstance(parsed, dict):
                detayli = parsed.get("detayli_epikriz", "") or ""
                ozet = parsed.get("kisa_ozet", "") or ""
                raw_ek = parsed.get("ek_yonlendirmeler", [])
                if detayli or ozet or raw_ek:
                    return finalize(detayli, str(ozet), raw_ek)
        except Exception as json_err:
            print(f"[LLM] JSON parse uyarısı: {json_err}. Akıllı kurtarma uygulanıyor...")

        # Katman 3: Escape-bilinçli + lookahead Regex kurtarma
        detayli_match = re.search(
            r'"detayli_epikriz"\s*:\s*"((?:\\.|[^"\\])*)"',
            clean_raw, re.DOTALL,
        ) or re.search(
            r'"detayli_epikriz"\s*:\s*"(.*?)(?:"\s*,\s*"(?:kisa_ozet|ek_yonlendirmeler)"|\s*"\s*\}|\Z)',
            clean_raw, re.DOTALL,
        )
        detayli_array = [] if detayli_match else extract_json_array_for_key(clean_raw, "detayli_epikriz")
        ozet_match = re.search(
            r'"kisa_ozet"\s*:\s*"((?:\\.|[^"\\])*)"',
            clean_raw, re.DOTALL,
        ) or re.search(
            r'"kisa_ozet"\s*:\s*"(.*?)(?:"\s*,\s*"(?:detayli_epikriz|ek_yonlendirmeler)"|\s*"\s*\}|\Z)',
            clean_raw, re.DOTALL,
        )
        rescued_ek = extract_json_array_for_key(clean_raw, "ek_yonlendirmeler")

        if detayli_match or detayli_array or ozet_match or rescued_ek:
            def safe_unescape(s: str) -> str:
                s = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), s)
                s = s.replace(r'\"', '"').replace(r"\n", "\n").replace(r"\t", "\t")
                return s

            if detayli_match:
                detayli_val: Any = safe_unescape(detayli_match.group(1).rstrip('"')).strip()
            else:
                detayli_val = detayli_array
            ozet = safe_unescape(ozet_match.group(1).rstrip('"')).strip() if ozet_match else ""
            return finalize(detayli_val, ozet, rescued_ek)

        # Katman 4: Ham metin kurtarma
        detayli = clean_raw.replace('{"detayli_epikriz":', "").replace('"}', "").strip()
        return finalize(detayli, "", [])

    def _extract_ek_via_focused_ollama(
        self,
        *,
        etkili_hekim_notu: str,
        psoriazis_tipi: Optional[str] = None,
        pasi: Optional[float] = None,
        bsa: Optional[float] = None,
        dlqi: Optional[float] = None,
        vki: Optional[float] = None,
        ldl: Optional[float] = None,
        sabah_turuklugu: bool = False,
        tirnak_tutulumu: bool = False,
        eklem_bulgulari: Optional[bool] = None,
        yas: Optional[int] = None,
    ) -> list[dict[str, str]]:
        """
        Yerel/küçük modeller (ör. Qwen2.5 7B) ilk geçişte uzun epikriz + atıf yükü altında
        hekimin serbest notundaki ek branş ihtiyacını atladığında, düşük token'lı ve sıkı
        JSON Schema'lı ikinci odaklanmış triyaj çağrısı çalıştırır.
        """
        import json

        triage_prompt = _build_focused_triage_prompt(
            hekim_notu=etkili_hekim_notu,
            psoriazis_tipi=psoriazis_tipi,
            pasi=pasi,
            bsa=bsa,
            dlqi=dlqi,
            vki=vki,
            ldl=ldl,
            sabah_turuklugu=sabah_turuklugu,
            tirnak_tutulumu=tirnak_tutulumu,
            eklem_bulgulari=eklem_bulgulari,
            yas=yas,
        )
        try:
            print("[LLM] Yerel Ollama odaklanmış ek-branş triyajı (Pass 2) çalıştırılıyor...")
            raw_triage = self.ollama_client.generate(
                prompt=triage_prompt,
                system=_EK_ONLY_SYSTEM_PROMPT,
                format=_EK_ONLY_OLLAMA_SCHEMA,
                temperature=self.temperature,
                max_tokens=450,
                num_ctx=4096,
            )
            if not raw_triage:
                return []
            try:
                parsed = json.loads(raw_triage, strict=False)
                if isinstance(parsed, dict):
                    return _sanitize_ek_yonlendirmeler(parsed.get("ek_yonlendirmeler", []))
            except Exception:
                _, _, recovered = self._parse_json_response(raw_triage)
                return recovered
        except Exception as exc:
            print(f"[LLM] ⚠️ Odaklanmış ek-branş triyajı (Pass 2) atlandı ({exc}).")
        return []

    def _run_ollama_pipeline(
        self,
        *,
        prompt: str,
        neutral_note: bool,
        etkili_hekim_notu: str,
        psoriazis_tipi: Optional[str] = None,
        pasi: Optional[float] = None,
        bsa: Optional[float] = None,
        dlqi: Optional[float] = None,
        vki: Optional[float] = None,
        ldl: Optional[float] = None,
        sabah_turuklugu: bool = False,
        tirnak_tutulumu: bool = False,
        eklem_bulgulari: Optional[bool] = None,
        yas: Optional[int] = None,
    ) -> Optional[tuple[str, str, list[dict[str, str]]]]:
        """Ollama Pass 1 (JSON Schema + num_ctx) + gerektiğinde Pass 2 triyaj."""
        raw = self.ollama_client.generate(
            prompt=prompt,
            system=SYSTEM_PROMPT,
            format=_MAIN_OLLAMA_SCHEMA,
            temperature=self.temperature,
            max_tokens=min(self.max_tokens, 1600),
            num_ctx=6144,
        )
        if not raw:
            return None
        detayli, ozet, ek_yonlendirmeler = self._parse_json_response(raw)
        if not (detayli or ozet):
            return None

        if not neutral_note and not _is_hekim_notu_addressed(etkili_hekim_notu, ek_yonlendirmeler):
            focused_extras = self._extract_ek_via_focused_ollama(
                etkili_hekim_notu=etkili_hekim_notu,
                psoriazis_tipi=psoriazis_tipi,
                pasi=pasi,
                bsa=bsa,
                dlqi=dlqi,
                vki=vki,
                ldl=ldl,
                sabah_turuklugu=sabah_turuklugu,
                tirnak_tutulumu=tirnak_tutulumu,
                eklem_bulgulari=eklem_bulgulari,
                yas=yas,
            )
            if focused_extras:
                ek_yonlendirmeler = _merge_ek_yonlendirmeler(ek_yonlendirmeler, focused_extras)

        return detayli, ozet, ek_yonlendirmeler

    def _apply_objective_guardrails(
        self,
        ek_yonlendirmeler: list[dict[str, str]],
        *,
        neutral_note: bool,
        etkili_hekim_notu: str,
        psoriazis_tipi: Optional[str] = None,
        pasi: Optional[float] = None,
        bsa: Optional[float] = None,
        dlqi: Optional[float] = None,
        vki: Optional[float] = None,
        sabah_turuklugu: bool = False,
        eklem_bulgulari: Optional[bool] = None,
    ) -> list[dict[str, str]]:
        """
        Klinik kılavuz nesnel eşiklerini (Eritrodermik, eklem bulguları, morbid/obez VKİ, DLQI > 15)
        tüm sağlayıcılarda deterministik birleştirir; hekim notu henüz adreslenmemişse acil
        kırmızı bayrak güvenlik ağını da uygular.
        """
        note_needed = (not neutral_note) and (not _is_hekim_notu_addressed(etkili_hekim_notu, ek_yonlendirmeler))
        guardrail_extras = build_fallback_supplementary_referrals(
            psoriazis_tipi=psoriazis_tipi,
            pasi=pasi,
            bsa=bsa,
            dlqi=dlqi,
            vki=vki,
            sabah_turuklugu=sabah_turuklugu,
            eklem_bulgulari=eklem_bulgulari,
            hekim_notu=etkili_hekim_notu if note_needed else None,
        )
        return _merge_ek_yonlendirmeler(ek_yonlendirmeler, guardrail_extras)

    def explain(
        self,
        prediction: PredictionResult,
        shap_explanation: dict,
        hekim_notu: Optional[str] = None,
        # Hasta parametreleri — kılavuz atıf seçimi ve ham klinik doğrulama için
        pasi: Optional[float] = None,
        bsa: Optional[float] = None,
        dlqi: Optional[float] = None,
        vki: Optional[float] = None,
        ldl: Optional[float] = None,
        tirnak_tutulumu: bool = False,
        sabah_turuklugu: bool = False,
        eklem_bulgulari: Optional[bool] = None,
        sigara: bool = False,
        psoriazis_tipi: Optional[str] = None,
        yas: Optional[int] = None,
        cinsiyet: Optional[str] = None,
        hastalik_suresi_ay: Optional[int] = None,
        onceki_sistemik_yanit: Optional[str] = None,
        provider: Optional[str] = None,
    ) -> tuple[str, str, bool, list[str], str, list[dict[str, str]]]:
        """
        ML kararını detaylı epikriz, kısa özet ve ek branş önerileri olarak Türkçeye çevirir.
        Kullanıcı isteğine göre Gemini veya Yerel Ollama üzerinden çalışır.

        Returns:
            (detayli_epikriz, kisa_ozet, is_fallback, kilavuz_atiflar, provider_used, ek_yonlendirmeler)
        """
        secilen_atiflar = guidelines_kb.get_relevant_citations(
            ftr_karari=prediction.labels.ftr,
            sistemik_karari=prediction.labels.sistemik_tedavi,
            aile_hek_karari=prediction.labels.aile_hekimligi,
            pasi=pasi, bsa=bsa, dlqi=dlqi, vki=vki, ldl=ldl,
            tirnak_tutulumu=tirnak_tutulumu,
            sabah_turuklugu=sabah_turuklugu,
            eklem_bulgulari=eklem_bulgulari,
            sigara=sigara,
        )
        kilavuz_atiflar = guidelines_kb.format_citations_for_api(secilen_atiflar)

        ham_hekim_notu = (
            hekim_notu.strip()
            if (hekim_notu and hekim_notu.strip())
            else _DEFAULT_NEUTRAL_HEKIM_NOTU
        )
        etkili_hekim_notu = _sanitize_hekim_notu(ham_hekim_notu)
        neutral_note = _is_neutral_hekim_notu(etkili_hekim_notu)

        target_provider = (provider or self.default_provider or "gemini").lower()
        prompt = build_explanation_prompt(
            prediction, shap_explanation,
            hekim_notu=hekim_notu,
            pasi=pasi, bsa=bsa, dlqi=dlqi, vki=vki, ldl=ldl,
            tirnak_tutulumu=tirnak_tutulumu,
            sabah_turuklugu=sabah_turuklugu,
            eklem_bulgulari=eklem_bulgulari,
            sigara=sigara,
            psoriazis_tipi=psoriazis_tipi,
            yas=yas,
            cinsiyet=cinsiyet,
            hastalik_suresi_ay=hastalik_suresi_ay,
            onceki_sistemik_yanit=onceki_sistemik_yanit,
        )

        # ─── YOL 1: Yerel Ollama (Lenovo RTX A2000) ──────────────────────────
        if target_provider == "ollama":
            try:
                print(f"[LLM] Yerel Ollama çağrılıyor ({self.ollama_client.model} @ {self.ollama_client.base_url})...")
                ollama_out = self._run_ollama_pipeline(
                    prompt=prompt,
                    neutral_note=neutral_note,
                    etkili_hekim_notu=etkili_hekim_notu,
                    psoriazis_tipi=psoriazis_tipi,
                    pasi=pasi,
                    bsa=bsa,
                    dlqi=dlqi,
                    vki=vki,
                    ldl=ldl,
                    sabah_turuklugu=sabah_turuklugu,
                    tirnak_tutulumu=tirnak_tutulumu,
                    eklem_bulgulari=eklem_bulgulari,
                    yas=yas,
                )
                if ollama_out is not None:
                    detayli, ozet, ek_yonlendirmeler = ollama_out
                    ek_yonlendirmeler = self._apply_objective_guardrails(
                        ek_yonlendirmeler,
                        neutral_note=neutral_note,
                        etkili_hekim_notu=etkili_hekim_notu,
                        psoriazis_tipi=psoriazis_tipi,
                        pasi=pasi,
                        bsa=bsa,
                        dlqi=dlqi,
                        vki=vki,
                        sabah_turuklugu=sabah_turuklugu,
                        eklem_bulgulari=eklem_bulgulari,
                    )
                    print("[LLM] Yerel Ollama yanıtı başarıyla üretildi.")
                    return detayli, ozet, False, kilavuz_atiflar, "ollama", ek_yonlendirmeler
            except Exception as ex:
                print(f"[LLM] ⚠️ Yerel Ollama çağrısı başarısız ({ex}). Gemini'ye fallback deneniyor...")

        # ─── YOL 2: Google Gemini (Bulut) ───────────────────────────────────
        if self.gemini_enabled and self._model_names:
            raw = ""
            last_err = None
            for m_name in self._model_names:
                try:
                    m = self._get_model(m_name)
                    response = m.generate_content(
                        prompt,
                        request_options={"timeout": 15.0},
                    )
                    raw = response.text.strip()
                    if raw:
                        last_err = None
                        break
                except Exception as ex:
                    last_err = ex
                    print(f"[LLM] Model {m_name} çağrısı başarısız ({ex}). Sıradaki model deneniyor...")
                    continue

            if raw:
                detayli, ozet, ek_yonlendirmeler = self._parse_json_response(raw)
                ek_yonlendirmeler = self._apply_objective_guardrails(
                    ek_yonlendirmeler,
                    neutral_note=neutral_note,
                    etkili_hekim_notu=etkili_hekim_notu,
                    psoriazis_tipi=psoriazis_tipi,
                    pasi=pasi,
                    bsa=bsa,
                    dlqi=dlqi,
                    vki=vki,
                    sabah_turuklugu=sabah_turuklugu,
                    eklem_bulgulari=eklem_bulgulari,
                )
                return detayli, ozet, False, kilavuz_atiflar, "gemini", ek_yonlendirmeler
            else:
                print(f"[LLM] Gemini modelleri yanıt veremedi (Son hata: {last_err}).")

        # ─── YOL 3: Eğer ilk tercih Gemini idi ve başarısız olduysa Ollama'yı dene ─
        if target_provider != "ollama":
            try:
                print("[LLM] Gemini başarısız oldu, yerel Ollama yedek olarak deneniyor...")
                ollama_out = self._run_ollama_pipeline(
                    prompt=prompt,
                    neutral_note=neutral_note,
                    etkili_hekim_notu=etkili_hekim_notu,
                    psoriazis_tipi=psoriazis_tipi,
                    pasi=pasi,
                    bsa=bsa,
                    dlqi=dlqi,
                    vki=vki,
                    ldl=ldl,
                    sabah_turuklugu=sabah_turuklugu,
                    tirnak_tutulumu=tirnak_tutulumu,
                    eklem_bulgulari=eklem_bulgulari,
                    yas=yas,
                )
                if ollama_out is not None:
                    detayli, ozet, ek_yonlendirmeler = ollama_out
                    ek_yonlendirmeler = self._apply_objective_guardrails(
                        ek_yonlendirmeler,
                        neutral_note=neutral_note,
                        etkili_hekim_notu=etkili_hekim_notu,
                        psoriazis_tipi=psoriazis_tipi,
                        pasi=pasi,
                        bsa=bsa,
                        dlqi=dlqi,
                        vki=vki,
                        sabah_turuklugu=sabah_turuklugu,
                        eklem_bulgulari=eklem_bulgulari,
                    )
                    return detayli, ozet, False, kilavuz_atiflar, "ollama", ek_yonlendirmeler
            except Exception as e:
                print(f"[LLM] Yedek Ollama da başarısız: {e}")

        # ─── YOL 4: Şablon Tabanlı Güvenli Fallback ───────────────────────────
        print("[LLM] Tüm yapay zeka motorları erişilemez. Şablon tabanlı fallback devrede.")
        fallback = build_fallback_explanation(prediction)
        fallback_extras = build_fallback_supplementary_referrals(
            psoriazis_tipi=psoriazis_tipi,
            pasi=pasi,
            bsa=bsa,
            dlqi=dlqi,
            vki=vki,
            sabah_turuklugu=sabah_turuklugu,
            eklem_bulgulari=eklem_bulgulari,
            hekim_notu=None if neutral_note else etkili_hekim_notu,
        )
        return fallback, "", True, kilavuz_atiflar, "fallback", fallback_extras

    @classmethod
    def from_settings(cls) -> "LLMExplainer":
        """settings.py'den otomatik yapılandır."""
        return cls(
            api_key=settings.gemini_api_key,
            enabled=settings.llm_enabled,
            temperature=settings.llm_temperature,
            max_tokens=settings.llm_max_tokens,
            model_name=getattr(settings, "llm_model", "gemini-3.1-flash-lite-preview"),
            default_provider=getattr(settings, "llm_provider", "gemini"),
        )
