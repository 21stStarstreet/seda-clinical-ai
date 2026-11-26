using System.Globalization;
using System.Text.RegularExpressions;
using cdss_web.Models;

namespace cdss_web.Services;

/// <summary>
/// Arayüz (Predict, AuditLogs) ve PDF raporlama arasında eşik yorumları,
/// model özellik adları, LLM motor etiketleri ve tarih formatlaması için
/// tek doğruluk kaynağı (Single Source of Truth).
/// </summary>
public static class ClinicalInterpretationHelper
{
    public static readonly CultureInfo TrCulture = new("tr-TR");

    // ── Model Özellik Görüntüleme Adları (explainability/feature_labels.py ile 1:1) ──
    public static readonly Dictionary<string, string> FeatureDisplayMap = new(StringComparer.OrdinalIgnoreCase)
    {
        ["tirnak_tutulumu"]   = "Tırnak tutulumu bulgusu",
        ["sabah_turuklugu"]   = "Klinik sabah tutukluğu (>30 dk)",
        ["vki"]               = "Vücut Kitle İndeksi (VKİ) tablosu",
        ["ldl"]               = "LDL Kolesterol seviyesi",
        ["pasi_skoru"]        = "Hesaplanan PASI Skoru",
        ["sigara"]            = "Aktif sigara kullanımı öyküsü",
        ["vki_obez"]          = "Klinik Obezite Bulgusu (VKİ > 30)",
        ["vki_asiri_obez"]    = "Morbid Obezite Riski (VKİ > 35)",
        ["ldl_yuksek"]        = "Yüksek LDL Profili (>130 mg/dL)",
        ["ldl_cok_yuksek"]    = "Çok Yüksek LDL (>160 mg/dL)",
        ["pasi_orta"]         = "Orta Şiddetli Hastalık Tablosu (PASI 5-10)",
        ["pasi_siddetli"]     = "Şiddetli Hastalık Bulgusu (PASI > 10)",
        ["dlqi"]              = "Dermatoloji Yaşam Kalite İndeksi (DLQI)",
        ["dlqi_yuksek"]       = "Ciddi Yaşam Kalitesi Bozukluğu (DLQI > 10)",
        ["bsa"]               = "Vücut Yüzey Alanı (BSA) Tutulum Oranı",
        ["bsa_genis"]         = "Yaygın Vücut Tutulumu (BSA > %10)",
        ["yas"]               = "Hasta Yaş Faktörü",
        ["genc_hasta"]        = "Erken Başlangıçlı Psoriazis Profili (<40 yaş)",
        ["eklem_bulgulari"]   = "Artüler (Eklem) Bulguları",
        ["tip_plak"]          = "Psoriazis Tipi: Plak",
        ["tip_gutat"]         = "Psoriazis Tipi: Guttat",
        ["tip_inverz"]        = "Psoriazis Tipi: İnvers",
        ["tip_pustular"]      = "Psoriazis Tipi: Püstüler",
        ["tip_eritrodermik"]  = "Psoriazis Tipi: Eritrodermik",
        ["tip_unknown"]       = "Psoriazis Tipi: Bilinmiyor",
        ["onceki_iyi"]        = "Önceki Sistemik Tedavi Yanıtı: İyi",
        ["onceki_kotu"]       = "Önceki Sistemik Tedavi Yanıtı: Kötü",
        ["onceki_yok"]        = "Önceki Sistemik Tedavi: Yok",
    };

    public static string GetFeatureDisplayName(string code)
    {
        if (string.IsNullOrWhiteSpace(code)) return "Bilinmeyen Özellik";
        if (FeatureDisplayMap.TryGetValue(code, out var display)) return display;
        return CultureInfo.CurrentCulture.TextInfo.ToTitleCase(code.Replace('_', ' '));
    }

    // ── Klinik Eşik Yorumları (ClinicalThresholds ile uyumlu) ───────────────────

    public static string InterpretPasi(double v) => v switch
    {
        <= 5  => "Hafif psoriazis",
        <= 10 => "Orta şiddetli",
        _     => "Şiddetli (eşik: >10)"
    };

    public static string InterpretVki(double v) => v switch
    {
        < 18.5 => "Zayıf",
        < 25   => "Normal",
        < 30   => "Fazla kilolu",
        < 35   => "Obez I (eşik: >30)",
        _      => "Morbid obez (eşik: >35)"
    };

    public static string InterpretLdl(double v) => v switch
    {
        < 100 => "Optimal",
        < 130 => "Normal üst sınır",
        < 160 => "Yüksek (eşik: >130)",
        _     => "Çok yüksek (eşik: >160)"
    };

    public static string InterpretDlqi(double v) => v switch
    {
        <= 1  => "Etki yok",
        <= 5  => "Hafif etki",
        <= 10 => "Orta dereceli etki",
        _     => "Çok büyük / Kritik etki (eşik: >10)"
    };

    public static string InterpretBsa(double v) => v switch
    {
        < 3   => "Sınırlı tutulum",
        <= 10 => "Orta tutulum",
        _     => "Yaygın tutulum (eşik: >%10)"
    };

    public static string InterpretYas(int v) => v switch
    {
        < 18 => "Pediatrik hasta (<18 yaş)",
        < 40 => "Erken başlangıçlı psoriazis (<40 yaş)",
        _    => "Geç başlangıçlı / Yetişkin"
    };

    public static string InterpretPsoriazisTipi(string? tip) => (tip ?? "Plak").Trim() switch
    {
        "Plak"         => "Klasik kronik plak tipi",
        "Guttat"       => "Damlacık (akut/enfeksiyon tetikli olabilir)",
        "Ters" or "İnvers" => "İnvers (Ters) — özel lokalizasyon (kıvrım bölgeleri)",
        "Püstüler"     => "Püstüler — yakın takip gerektirir",
        "Eritrodermik" => "Eritrodermik — yaygın sistemik/acil değerlendirme riski",
        _              => "—"
    };

    public static string FormatHastalikSuresi(int ay)
    {
        if (ay < 12) return $"{ay} ay";
        var yil = ay / 12;
        var kalan = ay % 12;
        return kalan == 0 ? $"{ay} ay ({yil} yıl)" : $"{ay} ay ({yil} yıl {kalan} ay)";
    }

    public static string InterpretHastalikSuresi(int ay) => ay switch
    {
        < 12  => "Kısa süreli / yeni başlangıç (<1 yıl)",
        < 120 => "Kronik seyir",
        _     => "Uzun süreli kronik hastalık (≥10 yıl)"
    };

    public static (string Deger, string Yorum) FormatEklemBulgulari(bool? eklem) => eklem switch
    {
        true  => ("Var", "Eklem şişliği/hassasiyeti mevcut — PsA kuşkusu"),
        false => ("Yok", "Aktif periferik eklem bulgusu bildirilmedi"),
        null  => ("Belirtilmedi", "Opsiyonel alan — modelde eksik (NaN)")
    };

    public static (string Deger, string Yorum) FormatOncekiSistemikYanit(string? yanit) =>
        (yanit ?? "").Trim().ToLowerInvariant() switch
        {
            "yok"        => ("Almadı", "Daha önce sistemik tedavi öyküsü yok"),
            "iyi"        => ("İyi yanıt", "Önceki sistemik tedaviye olumlu yanıt öyküsü"),
            "kotu"       => ("Yetersiz yanıt", "Önceki sistemik tedaviye yetersiz yanıt / intolerans"),
            "bilinmiyor" => ("Bilinmiyor", "Önceki sistemik tedavi yanıtı belirsiz"),
            _            => ("Belirtilmedi", "Opsiyonel alan — modelde eksik (NaN)")
        };

    // ── Sistem & Zaman Formatlayıcılar ───────────────────────────────────────────

    public static string FormatModelVersion(string? version)
    {
        if (string.IsNullOrWhiteSpace(version)) return "CDSS v1.0";
        var clean = version.Trim().TrimStart('v', 'V');
        return $"CDSS v{clean}";
    }

    public static string FormatLlmProviderDisplay(string? provider, bool fallbackUsed)
    {
        var norm = (provider ?? "").Trim().ToLowerInvariant();
        if (norm == "fallback" || (string.IsNullOrEmpty(norm) && fallbackUsed))
            return "Şablon Modu (Yedek)";

        var baseName = norm switch
        {
            "ollama" => "Yerel LLM (Ollama Qwen)",
            "gemini" => "Google Gemini (Bulut)",
            ""       => "Belirtilmemiş",
            _        => provider!
        };

        return fallbackUsed ? $"{baseName} (Şablon Yedeği Devrede)" : baseName;
    }

    public static DateTime ParseEvaluationTimestamp(string? isoTimestamp)
    {
        if (!string.IsNullOrWhiteSpace(isoTimestamp) &&
            DateTimeOffset.TryParse(
                isoTimestamp,
                CultureInfo.InvariantCulture,
                DateTimeStyles.AssumeUniversal,
                out var dto))
        {
            return dto.ToLocalTime().DateTime;
        }
        return DateTime.Now;
    }

    // ── Epikriz Paragraf Ayrıştırma ─────────────────────────────────────────────

    public record ParsedEpikrizSection(string Title, string Content);

    public static List<ParsedEpikrizSection> ParseEpikrizSections(string? rawText)
    {
        var list = new List<ParsedEpikrizSection>();
        if (string.IsNullOrWhiteSpace(rawText)) return list;

        var normalized = rawText.Trim().Replace("\r\n", "\n");

        const string knownUnitHeadersPattern =
            @"(?:Fizik Tedavi ve Rehabilitasyon(?:\s*\(FTR\))?|FTR|Aile Hekimliği|Sistemik Tedavi|Psikiyatri(?:\s*/\s*Psikososyal Destek)?|Romatoloji|Beslenme ve Diyet(?:\s*\(Diyetisyen\))?|Diyetisyen|Acil Dermatoloji(?:\s*/\s*Dahili Triyaj)?|Acil Tıp(?:\s*/\s*(?:İç Hastalıkları|Dahiliye))?|Kardiyoloji|Endokrinoloji|İç Hastalıkları|Dahiliye|Nöroloji|Oftalmoloji|Gastroenteroloji|Göğüs Hastalıkları)";

        normalized = Regex.Replace(
            normalized,
            $@"^(?!\*\*)({knownUnitHeadersPattern})[ \t]*:[ \t]*",
            "**$1:** ",
            RegexOptions.Multiline
        );

        normalized = Regex.Replace(
            normalized,
            $@"(?<=[.!?])[ \t]*(?!\*\*)({knownUnitHeadersPattern})[ \t]*:[ \t]*",
            "\n\n**$1:** "
        );

        normalized = Regex.Replace(
            normalized,
            @"(\*\*[^*\n]+?\*\*[: \t]*)\n+",
            "$1 "
        );

        normalized = Regex.Replace(
            normalized,
            @"(?<!\n)\n(?=\*\*[^*\n]{2,90}?\*\*[: \t])",
            "\n\n"
        );

        normalized = Regex.Replace(
            normalized,
            @"(?<=[.!?])[ \t]*(?=\*\*[^*\n]{2,90}?(?::[ \t]*\*\*|\*\*[ \t]*:))",
            "\n\n"
        );

        normalized = Regex.Replace(
            normalized,
            @"(?<=[^\n])[ \t]+(?=\*\*(?:Fizik Tedavi ve Rehabilitasyon|FTR|Aile Hekimliği|Sistemik Tedavi|Psikiyatri|Romatoloji|Diyetisyen|Beslenme|Acil Tıp|Kardiyoloji|Endokrinoloji|İç Hastalıkları|Dahiliye)[^*\n]{0,60}?\*\*[: \t])",
            "\n\n"
        );

        normalized = Regex.Replace(normalized, @"\n{3,}", "\n\n");

        var paragraphs = normalized.Split(["\n\n"], StringSplitOptions.RemoveEmptyEntries);
        for (int i = 0; i < paragraphs.Length; i++)
        {
            var trimmed = paragraphs[i].Trim();
            if (string.IsNullOrWhiteSpace(trimmed)) continue;

            string title = "";
            string content = trimmed;

            if (trimmed.StartsWith("**") && trimmed.IndexOf("**", 2, StringComparison.Ordinal) is int firstEnd && firstEnd > 2)
            {
                title = trimmed.Substring(2, firstEnd - 2).Trim().TrimEnd(':');
                content = trimmed.Substring(firstEnd + 2).Trim().TrimStart(':').Trim();
            }

            if (title.Contains("özetle", StringComparison.OrdinalIgnoreCase)
                || (string.IsNullOrEmpty(title) && paragraphs.Length > 1 && content.StartsWith("Özetle:", StringComparison.OrdinalIgnoreCase)))
                continue;

            if (string.IsNullOrWhiteSpace(content) && i + 1 < paragraphs.Length)
            {
                i++;
                content = paragraphs[i].Trim();
            }

            if (string.IsNullOrWhiteSpace(content)) continue;

            if (string.IsNullOrWhiteSpace(title))
                title = InferSectionTitle(content);

            list.Add(new ParsedEpikrizSection(title, content));
        }

        if (list.Count == 0 && !string.IsNullOrWhiteSpace(rawText))
            list.Add(new ParsedEpikrizSection("Klinik Değerlendirme", rawText.Trim()));

        return list;
    }

    private static string InferSectionTitle(string content)
    {
        var lower = content.ToLowerInvariant();
        if (lower.Contains("ftr") || lower.Contains("fizik tedavi") || lower.Contains("sabah tutuklu"))
            return "Fizik Tedavi ve Rehabilitasyon (FTR)";
        if (lower.Contains("aile hekimli") || lower.Contains("birincil basamak"))
            return "Aile Hekimliği";
        if (lower.Contains("sistemik") || lower.Contains("biyolojik") || lower.Contains("pasi") || lower.Contains("bsa"))
            return "Sistemik Tedavi";
        if (lower.Contains("komorbidite") || lower.Contains("kardiyometabolik"))
            return "Aile Hekimliği";
        return "Klinik Değerlendirme";
    }

    // ── Ek Branş / Konsültasyon Yardımcıları ───────────────────────────────────

    public record EkReferralStyle(
        string IconClass,
        string CardCssClass,
        string StatusPillCss,
        string PriorityPillCss,
        string PdfBorderHex,
        string PdfBadgeHex,
        string PdfBgHex
    );

    public static string NormalizeEkDurum(string? durum)
    {
        var norm = (durum ?? "").Trim().ToLowerInvariant();
        if (norm is "oncelikli_degil" or "gerekli_degil" or "onerilmiyor" or "pasif")
            return "oncelikli_degil";
        if (norm is "izlem" or "takip" or "gozlem")
            return "izlem";
        return "onerilir";
    }

    public static string FormatEkDurumBadge(string? durum) => NormalizeEkDurum(durum) switch
    {
        "onerilir"        => "ÖNERİLİYOR",
        "izlem"           => "İZLEM ÖNERİLİR",
        _                 => "ÖNCELİKLİ DEĞİL"
    };

    public static List<EkYonlendirmeItem> SortEkYonlendirmeler(IEnumerable<EkYonlendirmeItem>? items)
    {
        if (items is null) return [];
        static int Rank(EkYonlendirmeItem x)
        {
            var d = NormalizeEkDurum(x.Durum);
            var p = (x.Oncelik ?? "").ToLowerInvariant();
            if (d == "onerilir" && p.Contains("acil")) return 0;
            if (d == "onerilir") return 1;
            if (d == "izlem") return 2;
            return 3;
        }
        return items
            .Where(x => !string.IsNullOrWhiteSpace(x.Birim))
            .OrderBy(Rank)
            .ThenBy(x => x.Birim, StringComparer.Create(TrCulture, false))
            .ToList();
    }

    public static EkReferralStyle GetEkReferralStyle(string? birim, string? durum, string? oncelik)
    {
        var b = (birim ?? "").ToLowerInvariant();
        var d = NormalizeEkDurum(durum);
        var o = (oncelik ?? "").ToLowerInvariant();

        string icon = "ph-bold ph-stethoscope";
        if (b.Contains("psikiyatri") || b.Contains("psikolog") || b.Contains("psikososyal"))
            icon = "ph-bold ph-brain";
        else if (b.Contains("romatoloji") || b.Contains("artrit") || b.Contains("ortopedi"))
            icon = "ph-bold ph-bone";
        else if (b.Contains("diyetisyen") || b.Contains("beslenme"))
            icon = "ph-bold ph-fork-knife";
        else if (b.Contains("acil"))
            icon = "ph-bold ph-siren";
        else if (b.Contains("kardiyoloji") || b.Contains("endokrinoloji") || b.Contains("dahiliye") || b.Contains("iç hastalık"))
            icon = "ph-bold ph-heartbeat";

        if (d == "oncelikli_degil")
        {
            return new EkReferralStyle(
                icon,
                "ek-card-muted",
                "ek-pill-muted",
                "ek-prio-muted",
                "#64748B",
                "#475569",
                "#F8FAFC"
            );
        }

        if (o.Contains("acil"))
        {
            return new EkReferralStyle(
                icon,
                "ek-card-urgent",
                "ek-pill-urgent",
                "ek-prio-urgent",
                "#DC2626",
                "#DC2626",
                "#FEF2F2"
            );
        }

        if (d == "izlem")
        {
            return new EkReferralStyle(
                icon,
                "ek-card-watch",
                "ek-pill-watch",
                "ek-prio-watch",
                "#D97706",
                "#B45309",
                "#FFFBEB"
            );
        }

        return new EkReferralStyle(
            icon,
            "ek-card-active",
            "ek-pill-active",
            "ek-prio-active",
            "#0D9488",
            "#0F766E",
            "#F0FDFA"
        );
    }
}
