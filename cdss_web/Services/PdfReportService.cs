using QuestPDF.Fluent;
using QuestPDF.Helpers;
using QuestPDF.Infrastructure;
using cdss_web.Models;

namespace cdss_web.Services;

public class PdfReportService
{
    static PdfReportService()
    {
        QuestPDF.Settings.License = LicenseType.Community;
    }

    // ── Renk Paleti ──────────────────────────────────────────────────────────
    private const string AccentBlue  = "#4F46E5";
    private const string AccentGreen = "#059669";
    private const string AccentRed   = "#DC2626";
    private const string AccentTeal  = "#0D9488";
    private const string TextDark    = "#111827";
    private const string TextMid     = "#374151";
    private const string TextLight   = "#6B7280";
    private const string TextMuted   = "#9CA3AF";
    private const string BgGray      = "#F3F4F6";
    private const string BgTeal      = "#F0FDFA";
    private const string BgBlue      = "#EEF2FF";
    private const string BorderColor = "#E5E7EB";

    private const string ShapPositive = "#059669";
    private const string ShapNegative = "#DC2626";

    private static readonly string[] TargetOrder = ["ftr", "aile_hekimligi", "sistemik_tedavi"];

    public byte[] GenerateReport(PredictionResponse result, PatientInputModel patient, string doktorAdi)
    {
        var evalTime = ClinicalInterpretationHelper.ParseEvaluationTimestamp(result.DegerlendirmeTarihi);

        var doc = Document.Create(container =>
        {
            container.Page(page =>
            {
                page.Size(PageSizes.A4);
                page.Margin(34);
                page.DefaultTextStyle(x => x.FontFamily("Arial").FontSize(9f).FontColor(TextDark));
                page.Header().Element(c => BuildHeader(c, evalTime));
                page.Content().PaddingTop(12).Column(col =>
                {
                    col.Spacing(10);
                    BuildPatientInfo(col, result, patient, doktorAdi, evalTime);

                    if (patient.PasiSkoru > 20)
                        BuildUrgencyAlert(col);

                    BuildInputParameters(col, patient);
                    BuildPhysicianNote(col, patient);
                    BuildShapAndDecisions(col, result);
                    BuildLlmExplanations(col, result);
                    BuildSupplementaryReferrals(col, result);
                    BuildReferences(col, result);
                    BuildFullShapAuditTable(col, result);
                    BuildDisclaimer(col);
                });
                page.Footer().Element(BuildFooter);
            });
        });
        return doc.GeneratePdf();
    }

    // ── HEADER ───────────────────────────────────────────────────────────────
    private void BuildHeader(IContainer c, DateTime evalTime)
    {
        c.Column(col =>
        {
            col.Item().Height(4).Background(AccentBlue);
            col.Item().PaddingTop(9).PaddingBottom(9).Row(row =>
            {
                row.RelativeItem().Column(inner =>
                {
                    inner.Item().Text("KLİNİK KARAR RAPORU")
                        .Bold().FontSize(15.5f).FontColor(TextDark);
                    inner.Item().PaddingTop(2).Text("Psoriazis • CDSS Otomatik Sevk Yönlendirmesi (Tam Denetim Raporu)")
                        .FontSize(8.5f).FontColor(TextLight);
                });
                row.ConstantItem(140).AlignRight().Column(inner =>
                {
                    inner.Item().Text(evalTime.ToString("dd.MM.yyyy  HH:mm", ClinicalInterpretationHelper.TrCulture))
                        .FontSize(9).FontColor(TextMid);
                    inner.Item().PaddingTop(3).Text("KLİNİK KULLANIM")
                        .Bold().FontSize(8).FontColor(AccentRed);
                });
            });
            col.Item().Height(1).Background(BorderColor);
        });
    }

    // ── FOOTER ───────────────────────────────────────────────────────────────
    private void BuildFooter(IContainer c)
    {
        c.PaddingTop(6).Row(row =>
        {
            row.RelativeItem().Text("Bu rapor yapay zeka destekli CDSS tarafından otomatik üretilmiştir. Klinik karar hekimin sorumluluğundadır.")
                .FontSize(7.5f).FontColor(TextMuted);
            row.ConstantItem(65).AlignRight().Text(text =>
            {
                text.Span("Sayfa ").FontSize(7.5f).FontColor(TextMuted);
                text.CurrentPageNumber().FontSize(7.5f).FontColor(TextMuted);
                text.Span(" / ").FontSize(7.5f).FontColor(TextMuted);
                text.TotalPages().FontSize(7.5f).FontColor(TextMuted);
            });
        });
    }

    // ── HASTA & SİSTEM BİLGİLERİ ──────────────────────────────────────────────
    private void BuildPatientInfo(
        ColumnDescriptor col,
        PredictionResponse result,
        PatientInputModel patient,
        string doktorAdi,
        DateTime evalTime)
    {
        var hekimGosterim = !string.IsNullOrWhiteSpace(result.HekimAdi)
            ? result.HekimAdi
            : doktorAdi;

        col.Item().Background(BgGray).Padding(11).Row(row =>
        {
            row.RelativeItem().Column(c =>
            {
                c.Item().Text("Hasta Bilgileri").Bold().FontSize(8).FontColor(TextLight);
                InfoRow(c, "Hasta Adı", string.IsNullOrWhiteSpace(patient.HastaAdi) ? "Belirtilmemiş" : patient.HastaAdi, boldValue: true);
                InfoRow(c, "Hasta ID", MaskHastaId(result.HastaId));
                InfoRow(c, "Cinsiyet", string.IsNullOrWhiteSpace(patient.Cinsiyet) ? "Belirtilmemiş" : patient.Cinsiyet);
                InfoRow(c, "Hekim", hekimGosterim, boldValue: true);
                InfoRow(c, "Değerlendirme", evalTime.ToString("dd MMMM yyyy, HH:mm", ClinicalInterpretationHelper.TrCulture));
            });

            row.ConstantItem(1).Background(BorderColor);
            row.ConstantItem(10);

            row.RelativeItem().Column(c =>
            {
                c.Item().Text("Sistem Bilgileri").Bold().FontSize(8).FontColor(TextLight);
                InfoRow(c, "Model", ClinicalInterpretationHelper.FormatModelVersion(result.ModelVersiyonu), boldValue: true);
                InfoRow(c, "Audit ID", $"#{result.AuditId}", boldValue: true);
                InfoRow(c, "İşlem Süresi", $"{(result.IslemSuresiMs ?? 0):F1} ms");
                InfoRow(c, "LLM Motoru", ClinicalInterpretationHelper.FormatLlmProviderDisplay(result.LlmProviderUsed, result.LlmFallbackUsed));
            });
        });
    }

    private static void InfoRow(ColumnDescriptor col, string label, string value, bool boldValue = false)
    {
        col.Item().PaddingTop(3).Row(r =>
        {
            r.ConstantItem(92).Text(label).FontSize(8.5f).FontColor(TextLight);
            var cell = r.RelativeItem().Text(value).FontSize(8.5f).FontColor(TextDark);
            if (boldValue) cell.Bold();
        });
    }

    private void BuildUrgencyAlert(ColumnDescriptor col)
    {
        col.Item().ShowEntire().Background("#FEF2F2").BorderLeft(4).BorderColor(AccentRed).Padding(11).Column(c =>
        {
            c.Item().Text("ACİL DERMATOLOJİ UYARISI").Bold().FontSize(11).FontColor(AccentRed);
            c.Item().PaddingTop(4).Text("Hastanın PASI skoru oldukça yüksek (>20). Eritrodermik veya çok şiddetli psoriazis şüphesi olabilir. Acil tıbbi müdahale ve/veya sistemik tedaviye hızlı başlangıç gerekebilir. Lütfen hastayı önceliklendiriniz.")
                .FontSize(8.5f).FontColor(TextDark);
        });
    }

    // ── KLİNİK GİRDİ PARAMETRELERİ ───────────────────────────────────────────
    private void BuildInputParameters(ColumnDescriptor col, PatientInputModel patient)
    {
        col.Item().Column(section =>
        {
            SectionLabel(section, "Klinik Girdi Parametreleri");
            section.Item().Table(table =>
            {
                table.ColumnsDefinition(c =>
                {
                    c.RelativeColumn(3);
                    c.RelativeColumn(2);
                    c.RelativeColumn(3.5f);
                });

                table.Header(h =>
                {
                    foreach (var title in new[] { "Parametre", "Değer", "Klinik Yorum" })
                    {
                        h.Cell().Background(AccentBlue).PaddingVertical(5.5f).PaddingHorizontal(8)
                            .Text(title).Bold().FontSize(8.5f).FontColor("#FFFFFF");
                    }
                });

                int idx = 0;
                void Row(string p, string v, string y)
                {
                    var bg = idx++ % 2 == 0 ? "#FFFFFF" : BgGray;
                    table.Cell().Background(bg).BorderBottom(1).BorderColor(BorderColor)
                        .PaddingVertical(4.5f).PaddingHorizontal(8).Text(p).FontSize(8.5f).FontColor(TextDark);
                    table.Cell().Background(bg).BorderBottom(1).BorderColor(BorderColor)
                        .PaddingVertical(4.5f).PaddingHorizontal(8).Text(v).Bold().FontSize(8.5f).FontColor(TextDark);
                    table.Cell().Background(bg).BorderBottom(1).BorderColor(BorderColor)
                        .PaddingVertical(4.5f).PaddingHorizontal(8).Text(y).FontSize(8.5f).FontColor(TextMid);
                }

                Row("PASI Skoru",
                    patient.PasiSkoru.HasValue ? $"{patient.PasiSkoru.Value:F1}" : "—",
                    patient.PasiSkoru.HasValue ? ClinicalInterpretationHelper.InterpretPasi(patient.PasiSkoru.Value) : "Girilmedi");

                Row("Psoriazis Tipi",
                    string.IsNullOrWhiteSpace(patient.PsoriazisTipi) ? "Plak" : patient.PsoriazisTipi,
                    ClinicalInterpretationHelper.InterpretPsoriazisTipi(patient.PsoriazisTipi));

                Row("VKİ (kg/m²)",
                    patient.Vki.HasValue ? $"{patient.Vki.Value:F1}" : "—",
                    patient.Vki.HasValue ? ClinicalInterpretationHelper.InterpretVki(patient.Vki.Value) : "Girilmedi");

                Row("LDL Kolesterol (mg/dL)",
                    patient.Ldl.HasValue ? $"{patient.Ldl.Value:F0}" : "—",
                    patient.Ldl.HasValue ? ClinicalInterpretationHelper.InterpretLdl(patient.Ldl.Value) : "Girilmedi");

                Row("DLQI Skoru",
                    patient.Dlqi.HasValue ? $"{patient.Dlqi.Value:F0}" : "Girilmedi",
                    patient.Dlqi.HasValue ? ClinicalInterpretationHelper.InterpretDlqi(patient.Dlqi.Value) : "Opsiyonel alan boş bırakıldı");

                Row("BSA (%)",
                    patient.Bsa.HasValue ? $"%{patient.Bsa.Value:F1}" : "Girilmedi",
                    patient.Bsa.HasValue ? ClinicalInterpretationHelper.InterpretBsa(patient.Bsa.Value) : "Opsiyonel alan boş bırakıldı");

                Row("Yaş",
                    patient.Yas.HasValue ? $"{patient.Yas.Value}" : "Girilmedi",
                    patient.Yas.HasValue ? ClinicalInterpretationHelper.InterpretYas(patient.Yas.Value) : "Opsiyonel alan boş bırakıldı");

                Row("Hastalık Süresi",
                    patient.HastalikSuresiAy.HasValue ? ClinicalInterpretationHelper.FormatHastalikSuresi(patient.HastalikSuresiAy.Value) : "Belirtilmedi",
                    patient.HastalikSuresiAy.HasValue ? ClinicalInterpretationHelper.InterpretHastalikSuresi(patient.HastalikSuresiAy.Value) : "İlk tanı tarihi / süre girilmedi");

                Row("Tırnak Tutulumu",
                    patient.TirnakTutulumu ? "Var" : "Yok",
                    patient.TirnakTutulumu ? "Psoriatik artrit açısından erken değerlendirme önerilir" : "Negatif bulgu");

                Row("Sabah Tutukluğu >30dk",
                    patient.SabahTuruklugu30dk ? "Var" : "Yok",
                    patient.SabahTuruklugu30dk ? "İnflamatuvar artrit / PsA açısından anlamlı (eşik: >30 dk)" : "Negatif bulgu");

                var (eklemVal, eklemYorum) = ClinicalInterpretationHelper.FormatEklemBulgulari(patient.EklemBulgulari);
                Row("Eklem Bulguları", eklemVal, eklemYorum);

                Row("Aktif Sigara",
                    patient.Sigara ? "Evet" : "Hayır",
                    patient.Sigara ? "Kardiyovasküler ve inflamatuvar risk artırıcı" : "Negatif risk faktörü");

                var (yanitVal, yanitYorum) = ClinicalInterpretationHelper.FormatOncekiSistemikYanit(patient.OncekiSistemikYanit);
                Row("Önceki Sistemik Yanıt", yanitVal, yanitYorum);
            });
        });
    }

    // ── HEKİMİN KLİNİK GÖZLEM NOTU ───────────────────────────────────────────
    private void BuildPhysicianNote(ColumnDescriptor col, PatientInputModel patient)
    {
        if (string.IsNullOrWhiteSpace(patient.HekimNotu))
            return;

        col.Item().Column(section =>
        {
            SectionLabel(section, "Hekimin Klinik Gözlem Notu");
            section.Item()
                .ShowEntire()
                .BorderLeft(3).BorderColor(AccentBlue)
                .Background(BgBlue)
                .Padding(10)
                .Column(card =>
                {
                    card.Item().Text(patient.HekimNotu.Trim())
                        .FontSize(8.8f).LineHeight(1.45f).FontColor(TextDark);
                    if (patient.HekimNotu.Contains("[GİZLENDİ", StringComparison.Ordinal))
                    {
                        card.Item().PaddingTop(4)
                            .Text("Not: KVKK veri güvenliği (DLP) gereği serbest metindeki olası kişisel tanımlayıcı kalıplar otomatik maskelenmiştir.")
                            .FontSize(7f).FontColor(TextLight).Italic();
                    }
                });
        });
    }

    // ── YAPAY ZEKA KARARLARI & TOP 5 SHAP GRAFİKLERİ ─────────────────────────
    private void BuildShapAndDecisions(ColumnDescriptor col, PredictionResponse result)
    {
        var tahmin = result.Tahmin ?? new();
        if (tahmin.Count == 0) return;

        var shapMap = result.ShapAciklamalari ?? new();

        var aktifList = result.AktifBirimler is { Count: > 0 }
            ? result.AktifBirimler
            : TargetOrder
                .Where(k => tahmin.TryGetValue(k, out var d) && d.Karar)
                .Select(k => tahmin[k].GoruntuAdi)
                .ToList();

        var ozetText = aktifList.Count > 0
            ? $"Önerilen Sevk / Tedavi Birimleri ({aktifList.Count}): {string.Join(", ", aktifList)}"
            : "Önerilen Birim: Doğrudan ek birim sevki önerilmemektedir.";

        col.Item().ShowEntire().Column(section =>
        {
            SectionLabel(section, "Yapay Zeka Karar Analizi — Olasılık, Eşik ve SHAP Faktör Grafikleri");

            // Kısa Sevk Özeti Bandı
            section.Item().PaddingBottom(6).Background(aktifList.Count > 0 ? "#F0FDF4" : BgGray)
                .BorderLeft(3).BorderColor(aktifList.Count > 0 ? AccentGreen : TextLight)
                .PaddingVertical(6).PaddingHorizontal(9)
                .Text(ozetText).Bold().FontSize(8.5f).FontColor(TextDark);

            // 3 Karar Kartı Yan Yana
            section.Item().Row(row =>
            {
                bool ilk = true;
                foreach (var key in TargetOrder)
                {
                    if (!tahmin.TryGetValue(key, out var d)) continue;
                    shapMap.TryGetValue(key, out var shap);

                    if (!ilk) row.ConstantItem(6);
                    ilk = false;

                    var isYes     = d.Karar;
                    var borderCol = isYes ? AccentGreen : "#D1D5DB";
                    var badgeBg   = isYes ? AccentGreen : "#6B7280";
                    var badgeTxt  = isYes ? "ÖNERİLİYOR" : "GEREKLİ DEĞİL";
                    var cardBg    = isYes ? "#F0FDF4" : "#FAFAFA";
                    var guven     = isYes
                        ? (int)Math.Round(d.Olasilik * 100)
                        : (int)Math.Round((1 - d.Olasilik) * 100);

                    var topFaktorler = shap?.TopFaktorler ?? [];
                    var maxAbs = topFaktorler.Count > 0
                        ? topFaktorler.Max(f => Math.Abs(f.ShapDegeri))
                        : 1.0;
                    if (maxAbs == 0) maxAbs = 1.0;

                    row.RelativeItem()
                        .Border(1).BorderColor(borderCol)
                        .Background(cardBg)
                        .Padding(8)
                        .Column(card =>
                        {
                            card.Item().Row(r =>
                            {
                                r.AutoItem()
                                    .Background(badgeBg)
                                    .PaddingHorizontal(5).PaddingVertical(2)
                                    .Text(badgeTxt).Bold().FontSize(6.5f).FontColor("#FFFFFF");
                            });

                            card.Item().PaddingTop(5)
                                .Text(d.GoruntuAdi).Bold().FontSize(8.5f).FontColor(TextDark);

                            // Güven barı
                            card.Item().PaddingTop(4).Column(pb =>
                            {
                                pb.Item().Row(r =>
                                {
                                    r.RelativeItem().Text("Karar Güveni").FontSize(7f).FontColor(TextLight);
                                    r.AutoItem().Text($"%{guven}").Bold().FontSize(7.5f)
                                        .FontColor(isYes ? AccentGreen : "#6B7280");
                                });
                                pb.Item().PaddingTop(2).Height(6.5f).Background("#E5E7EB")
                                    .AlignLeft().Row(r =>
                                    {
                                        if (guven > 0)
                                        {
                                            r.RelativeItem(guven).Background(isYes ? AccentGreen : "#6B7280");
                                            if (guven < 100)
                                                r.RelativeItem(100 - guven).Background("#E5E7EB");
                                        }
                                        else
                                        {
                                            r.RelativeItem().Background("#E5E7EB");
                                        }
                                    });
                            });

                            // Ham Olasılık · Karar Eşiği · Baz Değer
                            var metaParts = new List<string> { $"Ham p: %{d.Olasilik * 100:F1}" };
                            if (d.Esik.HasValue) metaParts.Add($"Eşik: %{d.Esik.Value * 100:F0}");
                            if (shap is not null) metaParts.Add($"Baz: {shap.BaseValue:F3}");
                            card.Item().PaddingTop(4)
                                .Text(string.Join("  ·  ", metaParts))
                                .FontSize(6.7f).FontColor(TextMid);

                            // SHAP Top 5 faktör barları
                            card.Item().PaddingTop(7)
                                .Text("Etkili Faktörler (İlk 5)").FontSize(7f).FontColor(TextLight).Bold();

                            if (topFaktorler.Count == 0)
                            {
                                card.Item().PaddingTop(4)
                                    .Text("Bu birim için SHAP faktör ayrıntısı bulunamadı.")
                                    .FontSize(7f).FontColor(TextMuted).Italic();
                            }
                            else
                            {
                                foreach (var f in topFaktorler.Take(5))
                                {
                                    var isZero     = Math.Abs(f.ShapDegeri) < 0.0005;
                                    var pos        = f.ShapDegeri > 0;
                                    var barColor   = isZero ? TextMuted : (pos ? ShapPositive : ShapNegative);
                                    var arrow      = isZero ? "•" : (pos ? "▲" : "▼");
                                    var barPercent = (float)(Math.Abs(f.ShapDegeri) / maxAbs * 100);

                                    card.Item().PaddingTop(4).Column(fb =>
                                    {
                                        fb.Item().Row(r =>
                                        {
                                            r.RelativeItem().PaddingRight(5).Text(f.Ozellik).FontSize(7.2f).FontColor(TextMid);
                                            r.AutoItem()
                                                .Text($"{arrow} {Math.Abs(f.ShapDegeri):F3}")
                                                .FontSize(7.2f).FontColor(barColor);
                                        });
                                        fb.Item().PaddingTop(1.5f).Height(4.5f).Background("#E5E7EB")
                                            .AlignLeft().Row(r =>
                                            {
                                                if (barPercent > 0.01f)
                                                {
                                                    r.RelativeItem(barPercent).Background(barColor);
                                                    if (barPercent < 100)
                                                        r.RelativeItem(100 - barPercent).Background("#E5E7EB");
                                                }
                                                else
                                                {
                                                    r.RelativeItem().Background("#E5E7EB");
                                                }
                                            });
                                    });
                                }
                            }
                        });
                }
            });

            // SHAP Ölçek Lejantı
            section.Item().PaddingTop(5).Background("#F9FAFB").Border(1).BorderColor(BorderColor)
                .PaddingVertical(5).PaddingHorizontal(8)
                .Text(t =>
                {
                    t.Span("SHAP Ölçek Lejantı: ").Bold().FontSize(7.2f).FontColor(TextMid);
                    t.Span("Değerler modelin log-odds katkısını ifade eder. ").FontSize(7.2f).FontColor(TextLight);
                    t.Span("▲ Yeşil ").Bold().FontSize(7.2f).FontColor(ShapPositive);
                    t.Span("= öneri olasılığını artıran etki  |  ").FontSize(7.2f).FontColor(TextLight);
                    t.Span("▼ Kırmızı ").Bold().FontSize(7.2f).FontColor(ShapNegative);
                    t.Span("= öneri olasılığını azaltan (koruyucu/yokluk) etki. ").FontSize(7.2f).FontColor(TextLight);
                    t.Span("Baz değer: özellikler eklenmeden önceki model temel beklentisidir.").FontSize(7.2f).FontColor(TextLight);
                });
        });
    }

    // ── HIZLI KARAR ÖZETİ & DETAYLI KLİNİK EPİKRİZ ────────────────────────────
    private void BuildLlmExplanations(ColumnDescriptor col, PredictionResponse result)
    {
        if (!string.IsNullOrWhiteSpace(result.LlmOzet))
        {
            col.Item().Column(section =>
            {
                SectionLabel(section, "Hızlı Karar — Aksiyona Yönelik Klinik Özet");
                section.Item().ShowEntire()
                    .BorderLeft(3).BorderColor("#F59E0B")
                    .Background("#FFFBEB")
                    .Padding(9)
                    .Text(result.LlmOzet.Trim())
                    .FontSize(8.6f).LineHeight(1.45f).FontColor(TextDark);
            });
        }

        if (string.IsNullOrWhiteSpace(result.LlmAciklamasi))
            return;

        var sections = ClinicalInterpretationHelper.ParseEpikrizSections(result.LlmAciklamasi);
        if (sections.Count == 0) return;

        col.Item().Column(section =>
        {
            static (string Border, string Title, string Bg) CardPalette(string title)
            {
                var lowerTitle = title.ToLowerInvariant();
                if ((lowerTitle.Contains("fizik tedavi") || lowerTitle.Contains("ftr"))
                    && !lowerTitle.Contains("önerilmeme"))
                    return ("#0891B2", "#0E7490", "#F0FDFA");
                if ((lowerTitle.Contains("sistemik") || lowerTitle.Contains("biyolojik") || lowerTitle.Contains("tedavi planlama"))
                    && !lowerTitle.Contains("önerilmeme"))
                    return ("#7C3AED", "#6D28D9", "#FAF5FF");
                if (lowerTitle.Contains("aile hekimliği") && !lowerTitle.Contains("önerilmeme"))
                    return ("#059669", "#047857", "#F0FDF4");
                if (lowerTitle.Contains("önerilmeme") || lowerTitle.Contains("gerekçe") || lowerTitle.Contains("öncelikli değil"))
                    return ("#64748B", "#475569", "#F8FAFC");
                return (AccentTeal, "#0F766E", BgTeal);
            }

            static void RenderEpikrizCard(ColumnDescriptor parent, ClinicalInterpretationHelper.ParsedEpikrizSection item, string border, string titleColor, string bg)
            {
                parent.Item().PaddingTop(4).ShowEntire()
                    .BorderLeft(3).BorderColor(border)
                    .Background(bg)
                    .Padding(8.5f)
                    .Column(card =>
                    {
                        card.Item().Text(item.Title).Bold().FontSize(8.5f).FontColor(titleColor);
                        card.Item().PaddingTop(2.5f).Text(item.Content)
                            .FontSize(8.4f).LineHeight(1.42f).FontColor(TextDark);
                    });
            }

            // Bölüm başlığı ilk kartla birlikte ShowEntire -> yetim başlık önlenir
            section.Item().ShowEntire().Column(head =>
            {
                SectionLabel(head, "Klinik Karar Epikrizi (Yapay Zeka Patofizyolojik Değerlendirmesi)");
                var first = sections[0];
                var (b0, t0, bg0) = CardPalette(first.Title);
                RenderEpikrizCard(head, first, b0, t0, bg0);
            });

            foreach (var item in sections.Skip(1))
            {
                var (b, t, bg) = CardPalette(item.Title);
                RenderEpikrizCard(section, item, b, t, bg);
            }
        });
    }

    // ── EK BRANŞ VE KONSÜLTASYON ÖNERİLERİ (KLİNİK NOT & KOMORBİDİTE BAZLI) ───
    private void BuildSupplementaryReferrals(ColumnDescriptor col, PredictionResponse result)
    {
        var items = ClinicalInterpretationHelper.SortEkYonlendirmeler(result.EkYonlendirmeler);
        if (items.Count == 0)
            return;

        static void RenderEkCard(ColumnDescriptor parent, EkYonlendirmeItem ek)
        {
            var style = ClinicalInterpretationHelper.GetEkReferralStyle(ek.Birim, ek.Durum, ek.Oncelik);
            var statusLabel = ClinicalInterpretationHelper.FormatEkDurumBadge(ek.Durum);
            bool showPrioPill = !string.IsNullOrWhiteSpace(ek.Oncelik)
                && !ek.Oncelik.Contains("Gerekli Değil", StringComparison.OrdinalIgnoreCase);

            parent.Item().PaddingTop(4).ShowEntire()
                .Border(1).BorderColor(BorderColor)
                .BorderLeft(3.5f).BorderColor(style.PdfBorderHex)
                .Background(style.PdfBgHex)
                .Padding(8.5f)
                .Column(card =>
                {
                    card.Item().Row(row =>
                    {
                        row.RelativeItem().PaddingRight(8).Column(left =>
                        {
                            left.Item().Text(ek.Birim).Bold().FontSize(8.8f).FontColor(style.PdfBadgeHex);
                            if (!string.IsNullOrWhiteSpace(ek.TetikleyenBulgu))
                            {
                                left.Item().PaddingTop(1.5f)
                                    .Text($"Tetikleyen Bulgu: {ek.TetikleyenBulgu}")
                                    .FontSize(7.3f).FontColor(TextMid);
                            }
                        });

                        row.AutoItem().AlignTop().Row(badges =>
                        {
                            badges.AutoItem()
                                .Background(style.PdfBadgeHex)
                                .PaddingHorizontal(6).PaddingVertical(2)
                                .Text(statusLabel).Bold().FontSize(6.5f).FontColor("#FFFFFF");

                            if (showPrioPill)
                            {
                                badges.ConstantItem(4);
                                badges.AutoItem()
                                    .Background("#FFFFFF")
                                    .Border(1).BorderColor(style.PdfBorderHex)
                                    .PaddingHorizontal(5).PaddingVertical(1.5f)
                                    .Text(ek.Oncelik).Bold().FontSize(6.5f).FontColor(style.PdfBadgeHex);
                            }
                        });
                    });

                    if (!string.IsNullOrWhiteSpace(ek.Gerekce))
                    {
                        card.Item().PaddingTop(4)
                            .Text(ek.Gerekce)
                            .FontSize(8.3f).LineHeight(1.42f).FontColor(TextDark);
                    }
                });
        }

        col.Item().Column(section =>
        {
            section.Item().ShowEntire().Column(head =>
            {
                SectionLabel(head, "Ek Branş ve Konsültasyon Önerileri (Klinik Not & Komorbidite Bazlı)");
                head.Item().PaddingBottom(3).Background("#F8FAFC").Border(1).BorderColor(BorderColor)
                    .PaddingVertical(4.5f).PaddingHorizontal(8)
                    .Text("Not: Aşağıdaki yönlendirmeler 3 ana XGBoost modelinden bağımsız olup hekim gözlem notu ve eşlik eden klinik bulgulara dayalı multidisipliner yardımcı değerlendirmelerdir.")
                    .FontSize(7.2f).FontColor(TextLight).Italic();
                RenderEkCard(head, items[0]);
            });

            foreach (var ek in items.Skip(1))
                RenderEkCard(section, ek);
        });
    }

    // ── KLİNİK DAYANAK VE REFERANSLAR ────────────────────────────────────────
    private void BuildReferences(ColumnDescriptor col, PredictionResponse result)
    {
        var details = result.KilavuzDetaylari ?? [];
        var labels  = result.KilavuzAtiflar ?? [];
        if (details.Count == 0 && labels.Count == 0)
            return;

        col.Item().Column(section =>
        {
            SectionLabel(section, "Klinik Dayanak ve Referanslar");

            section.Item()
                .BorderLeft(3).BorderColor(AccentTeal)
                .Background(BgTeal)
                .Padding(10)
                .Column(inner =>
                {
                    inner.Item().PaddingBottom(4)
                        .Text("Bu rapordaki klinik sevk kararları aşağıdaki güncel kılavuzlarla uyumludur:")
                        .FontSize(8).FontColor(TextMid).Italic();

                    bool hasTR2025 = details.Any(d => d.KaynakKodu == "TR2025")
                                  || labels.Any(a => a.StartsWith("TR2025", StringComparison.Ordinal));
                    bool hasEG2025 = details.Any(d => d.KaynakKodu == "EG2025")
                                  || labels.Any(a => a.StartsWith("EG2025", StringComparison.Ordinal));

                    if (hasTR2025)
                    {
                        inner.Item().PaddingTop(3).Row(row =>
                        {
                            row.ConstantItem(16).Text("[1]").FontSize(7.5f).FontColor(AccentTeal).Bold();
                            row.RelativeItem()
                                .Text("Türk Dermatoloji Derneği Psoriasis Çalışma Grubu (PSOKİD). Türkiye Psoriasis Tedavi Kılavuzu 2025. www.psokid.org, Ekim 2025.")
                                .FontSize(7.8f).FontColor(TextDark).LineHeight(1.35f);
                        });
                    }

                    if (hasEG2025)
                    {
                        inner.Item().PaddingTop(3).Row(row =>
                        {
                            row.ConstantItem(16).Text("[2]").FontSize(7.5f).FontColor(AccentTeal).Bold();
                            row.RelativeItem()
                                .Text("Nast A, Spuls PI, et al. EuroGuiDerm Guideline for the Systemic Treatment of Psoriasis Vulgaris. European Dermatology Forum (EDF), Eylül 2023 — Güncelleme Şubat 2025. DOI: 10.1111/jdv.16752.")
                                .FontSize(7.8f).FontColor(TextDark).LineHeight(1.35f);
                        });
                    }

                    if (details.Count > 0)
                    {
                        static void RenderDetailEntry(ColumnDescriptor parent, GuidelineCitationDetail d)
                        {
                            parent.Item().PaddingTop(4).ShowEntire().Column(entry =>
                            {
                                entry.Item().Text($"• {d.KaynakKodu} — {d.Bolum} (s.{d.Sayfa})")
                                    .Bold().FontSize(7.6f).FontColor(TextDark);
                                if (!string.IsNullOrWhiteSpace(d.Icerik))
                                {
                                    entry.Item().PaddingLeft(9).PaddingTop(1)
                                        .Text(d.Icerik)
                                        .FontSize(7.3f).FontColor(TextMid).LineHeight(1.35f);
                                }
                            });
                        }

                        inner.Item().ShowEntire().Column(firstBlock =>
                        {
                            firstBlock.Item().PaddingTop(7)
                                .Text("Kullanılan Bölümler ve Kılavuz Kriterleri:")
                                .FontSize(7.5f).FontColor(TextLight).Bold();
                            RenderDetailEntry(firstBlock, details[0]);
                        });

                        foreach (var d in details.Skip(1))
                            RenderDetailEntry(inner, d);
                    }
                    else
                    {
                        inner.Item().ShowEntire().Column(firstBlock =>
                        {
                            firstBlock.Item().PaddingTop(7)
                                .Text("Kullanılan Bölümler ve Kılavuz Kriterleri:")
                                .FontSize(7.5f).FontColor(TextLight).Bold();
                            if (labels.Count > 0)
                            {
                                firstBlock.Item().PaddingTop(2).Text($"• {labels[0]}")
                                    .FontSize(7.5f).FontColor(TextMid).LineHeight(1.3f);
                            }
                        });

                        foreach (var atif in labels.Skip(1))
                        {
                            inner.Item().PaddingTop(2).Text($"• {atif}")
                                .FontSize(7.5f).FontColor(TextMid).LineHeight(1.3f);
                        }
                    }
                });
        });
    }

    // ── EK: TAM SHAP ÖZELLİK ANALİZİ (28 MODEL ÖZELLİĞİ + BAZ DEĞERLER) ──────
    private void BuildFullShapAuditTable(ColumnDescriptor col, PredictionResponse result)
    {
        var shapMap = result.ShapAciklamalari ?? new();
        if (shapMap.Count == 0) return;

        // Her birim için özellik kodu -> (görünen ad, shap değeri) sözlüğü oluştur
        var byTarget = new Dictionary<string, Dictionary<string, (string Name, double Val)>>();
        var allCodes = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        foreach (var key in TargetOrder)
        {
            var dict = new Dictionary<string, (string Name, double Val)>(StringComparer.OrdinalIgnoreCase);
            if (shapMap.TryGetValue(key, out var exp))
            {
                if (exp.TumFaktorler is { Count: > 0 })
                {
                    foreach (var f in exp.TumFaktorler)
                    {
                        dict[f.OzellikKodu] = (f.Ozellik, f.ShapDegeri);
                        allCodes.Add(f.OzellikKodu);
                    }
                }
                else if (exp.TumShap is { Count: > 0 })
                {
                    foreach (var kv in exp.TumShap)
                    {
                        dict[kv.Key] = (ClinicalInterpretationHelper.GetFeatureDisplayName(kv.Key), kv.Value);
                        allCodes.Add(kv.Key);
                    }
                }
                else
                {
                    foreach (var f in exp.TopFaktorler)
                    {
                        dict[f.OzellikKodu] = (f.Ozellik, f.ShapDegeri);
                        allCodes.Add(f.OzellikKodu);
                    }
                }
            }
            byTarget[key] = dict;
        }

        if (allCodes.Count == 0) return;

        // Mutlak etki maksimumuna göre tüm 28 özelliği sırala
        var orderedRows = allCodes.Select(code =>
        {
            double ftrVal = byTarget["ftr"].TryGetValue(code, out var ftrItem) ? ftrItem.Val : 0.0;
            double ahVal  = byTarget["aile_hekimligi"].TryGetValue(code, out var ahItem) ? ahItem.Val : 0.0;
            double sisVal = byTarget["sistemik_tedavi"].TryGetValue(code, out var sisItem) ? sisItem.Val : 0.0;

            string name =
                (byTarget["ftr"].TryGetValue(code, out var n1) ? n1.Name : null)
                ?? (byTarget["aile_hekimligi"].TryGetValue(code, out var n2) ? n2.Name : null)
                ?? (byTarget["sistemik_tedavi"].TryGetValue(code, out var n3) ? n3.Name : null)
                ?? ClinicalInterpretationHelper.GetFeatureDisplayName(code);

            double maxAbs = Math.Max(Math.Abs(ftrVal), Math.Max(Math.Abs(ahVal), Math.Abs(sisVal)));
            return new { Code = code, Name = name, Ftr = ftrVal, Aile = ahVal, Sistemik = sisVal, MaxAbs = maxAbs };
        })
        .OrderByDescending(x => x.MaxAbs)
        .ThenBy(x => x.Name, StringComparer.Create(ClinicalInterpretationHelper.TrCulture, false))
        .ToList();

        col.Item().Column(section =>
        {
            var tahmin = result.Tahmin ?? new();

            // Başlık + Baz Değer Özet Bandı birlikte (yetim başlık oluşmaz)
            section.Item().ShowEntire().Column(head =>
            {
                SectionLabel(head, $"Ek: Tam SHAP Özellik Analizi ({orderedRows.Count} Model Özelliği & Baz Değerler)");

                head.Item().PaddingBottom(6).Background(BgGray).Padding(7).Row(row =>
                {
                    bool first = true;
                    foreach (var key in TargetOrder)
                    {
                        if (!first) row.ConstantItem(6);
                        first = false;

                        string title = key switch
                        {
                            "ftr"             => "FTR",
                            "aile_hekimligi"  => "Aile Hekimliği",
                            _                 => "Sistemik Tedavi"
                        };

                        var hasShap = shapMap.TryGetValue(key, out var exp);
                        var hasPred = tahmin.TryGetValue(key, out var pred);
                        string line2 = hasShap ? $"Baz Değer (log-odds): {exp!.BaseValue:F4}" : "Baz Değer: —";
                        string line3 = hasPred
                            ? (pred!.Esik.HasValue
                                ? $"Ham Olasılık: %{pred.Olasilik * 100:F2} (Eşik: %{pred.Esik.Value * 100:F0})"
                                : $"Ham Olasılık: %{pred.Olasilik * 100:F2}")
                            : "";

                        row.RelativeItem().Background("#FFFFFF").Border(1).BorderColor(BorderColor).Padding(6).Column(c =>
                        {
                            c.Item().Text(title).Bold().FontSize(7.8f).FontColor(AccentBlue);
                            c.Item().PaddingTop(1.5f).Text(line2).FontSize(7.2f).FontColor(TextDark);
                            if (!string.IsNullOrEmpty(line3))
                                c.Item().PaddingTop(1).Text(line3).FontSize(7f).FontColor(TextLight);
                        });
                    }
                });
            });

            // 28 Özellik Birleşik SHAP Tablosu
            section.Item().Table(table =>
            {
                table.ColumnsDefinition(c =>
                {
                    c.RelativeColumn(4.0f);
                    c.RelativeColumn(1.4f);
                    c.RelativeColumn(1.4f);
                    c.RelativeColumn(1.4f);
                });

                table.Header(h =>
                {
                    var headers = new[] { "Model Özelliği", "FTR (SHAP)", "Aile Hek. (SHAP)", "Sistemik (SHAP)" };
                    for (int i = 0; i < headers.Length; i++)
                    {
                        var cell = h.Cell().Background(AccentBlue).PaddingVertical(4.5f).PaddingHorizontal(6);
                        if (i > 0) cell = cell.AlignRight();
                        cell.Text(headers[i]).Bold().FontSize(7.8f).FontColor("#FFFFFF");
                    }
                });

                int rowIdx = 0;
                foreach (var r in orderedRows)
                {
                    var bg = rowIdx++ % 2 == 0 ? "#FFFFFF" : BgGray;

                    table.Cell().Background(bg).BorderBottom(1).BorderColor(BorderColor)
                        .PaddingVertical(3.2f).PaddingHorizontal(6)
                        .Text($"{r.Name} ({r.Code})")
                        .FontSize(7.3f).FontColor(TextDark);

                    RenderShapValueCell(table.Cell().Background(bg).BorderBottom(1).BorderColor(BorderColor), r.Ftr);
                    RenderShapValueCell(table.Cell().Background(bg).BorderBottom(1).BorderColor(BorderColor), r.Aile);
                    RenderShapValueCell(table.Cell().Background(bg).BorderBottom(1).BorderColor(BorderColor), r.Sistemik);
                }
            });
        });
    }

    private static void RenderShapValueCell(IContainer container, double val)
    {
        var padded = container.PaddingVertical(3.2f).PaddingHorizontal(6).AlignRight();
        if (Math.Abs(val) < 0.0005)
        {
            padded.Text($"{0.0:F3}").FontSize(7.3f).FontColor(TextMuted);
            return;
        }

        if (val > 0)
            padded.Text($"▲ +{val:F3}").Bold().FontSize(7.3f).FontColor(ShapPositive);
        else
            padded.Text($"▼ {val:F3}").Bold().FontSize(7.3f).FontColor(ShapNegative);
    }

    // ── YASAL UYARI ──────────────────────────────────────────────────────────
    private void BuildDisclaimer(ColumnDescriptor col)
    {
        col.Item().ShowEntire()
            .BorderLeft(3).BorderColor(AccentRed)
            .PaddingLeft(10).PaddingVertical(7)
            .Column(c =>
            {
                c.Item().Text("Yasal Uyarı").Bold().FontSize(8.5f).FontColor(AccentRed);
                c.Item().PaddingTop(2.5f).Text(
                    "Bu rapor yalnızca klinik karar destek niteliğindedir. Nihai tanı, sevk ve tedavi sorumluluğu ilgili hekime aittir. " +
                    "KVKK kapsamında korunmakta olup yetkisiz kişilerle paylaşılmamalıdır.")
                    .FontSize(7.8f).FontColor(TextMid).LineHeight(1.38f);
            });
    }

    // ── YARDIMCILAR ──────────────────────────────────────────────────────────
    private static void SectionLabel(ColumnDescriptor col, string label)
    {
        col.Item().PaddingBottom(4).Row(row =>
        {
            row.AutoItem().PaddingRight(8)
                .Text(label).Bold().FontSize(8.4f).FontColor(TextLight);
            row.RelativeItem().AlignMiddle()
                .Height(1).Background(BorderColor);
        });
    }

    private static string MaskHastaId(string? id)
    {
        if (string.IsNullOrEmpty(id)) return "—";
        if (id.Length <= 4) return id;
        return id[..2] + new string('*', Math.Max(1, id.Length - 4)) + id[^2..];
    }
}
