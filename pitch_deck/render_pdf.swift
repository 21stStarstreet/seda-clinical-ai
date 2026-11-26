import Foundation
import AppKit
import WebKit
import PDFKit

final class DeckRenderer: NSObject, WKNavigationDelegate {
    let slideCount = 12
    let slideWidth: CGFloat = 1280
    let slideHeight: CGFloat = 720
    let htmlURL: URL
    let pdfOutURL: URL
    let previewDirURL: URL

    var webView: WKWebView!
    let finalPDF = PDFDocument()

    init(htmlPath: String, pdfOutPath: String, previewDirPath: String) {
        self.htmlURL = URL(fileURLWithPath: htmlPath)
        self.pdfOutURL = URL(fileURLWithPath: pdfOutPath)
        self.previewDirURL = URL(fileURLWithPath: previewDirPath)
        super.init()
    }

    func start() {
        let config = WKWebViewConfiguration()
        config.preferences.setValue(true, forKey: "developerExtrasEnabled")
        let fullHeight = CGFloat(slideCount) * slideHeight
        webView = WKWebView(frame: CGRect(x: 0, y: 0, width: slideWidth, height: fullHeight), configuration: config)
        webView.navigationDelegate = self
        webView.setValue(false, forKey: "drawsBackground")
        webView.loadFileURL(htmlURL, allowingReadAccessTo: htmlURL.deletingLastPathComponent())
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) { [weak self] in
            self?.captureSlide(index: 0)
        }
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        fputs("Navigation failed: \(error.localizedDescription)\n", stderr)
        exit(1)
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        fputs("Provisional navigation failed: \(error.localizedDescription)\n", stderr)
        exit(1)
    }

    private func captureSlide(index: Int) {
        if index >= slideCount {
            finalizeOutputs()
            return
        }

        let pdfConfig = WKPDFConfiguration()
        pdfConfig.rect = CGRect(
            x: 0,
            y: CGFloat(index) * slideHeight,
            width: slideWidth,
            height: slideHeight
        )

        webView.createPDF(configuration: pdfConfig) { [weak self] result in
            guard let self = self else { return }
            switch result {
            case .success(let data):
                guard let singleDoc = PDFDocument(data: data), singleDoc.pageCount > 0 else {
                    fputs("Empty PDF page at index \(index)\n", stderr)
                    exit(1)
                }
                for p in 0..<singleDoc.pageCount {
                    if let page = singleDoc.page(at: p) {
                        self.finalPDF.insert(page, at: self.finalPDF.pageCount)
                    }
                }
                print("Captured slide \(index + 1)/\(self.slideCount) (PDF total pages so far: \(self.finalPDF.pageCount))")
                self.captureSlide(index: index + 1)
            case .failure(let err):
                fputs("createPDF failed at slide \(index + 1): \(err.localizedDescription)\n", stderr)
                exit(1)
            }
        }
    }

    private func finalizeOutputs() {
        let ok = finalPDF.write(to: pdfOutURL)
        if !ok {
            fputs("Failed to write PDF to \(pdfOutURL.path)\n", stderr)
            exit(1)
        }
        print("Wrote PDF: \(pdfOutURL.path) | Pages: \(finalPDF.pageCount)")

        // Render 1280x720 PNG previews from the generated PDF
        for i in 0..<finalPDF.pageCount {
            guard let page = finalPDF.page(at: i) else { continue }
            let bounds = page.bounds(for: .mediaBox)
            guard let rep = NSBitmapImageRep(
                bitmapDataPlanes: nil,
                pixelsWide: Int(slideWidth),
                pixelsHigh: Int(slideHeight),
                bitsPerSample: 8,
                samplesPerPixel: 4,
                hasAlpha: true,
                isPlanar: false,
                colorSpaceName: .deviceRGB,
                bytesPerRow: 0,
                bitsPerPixel: 0
            ) else {
                fputs("Bitmap allocation failed for page \(i)\n", stderr)
                exit(1)
            }
            rep.size = NSSize(width: slideWidth, height: slideHeight)
            NSGraphicsContext.saveGraphicsState()
            NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
            NSColor.white.setFill()
            NSRect(x: 0, y: 0, width: slideWidth, height: slideHeight).fill()
            if let ctx = NSGraphicsContext.current?.cgContext, bounds.width > 0, bounds.height > 0 {
                ctx.scaleBy(x: slideWidth / bounds.width, y: slideHeight / bounds.height)
                page.draw(with: .mediaBox, to: ctx)
            }
            NSGraphicsContext.restoreGraphicsState()

            if let pngData = rep.representation(using: .png, properties: [:]) {
                let name = String(format: "slide_%02d.png", i + 1)
                let outURL = previewDirURL.appendingPathComponent(name)
                try? pngData.write(to: outURL)
            }
        }
        print("Rendered \(finalPDF.pageCount) PNG previews to \(previewDirURL.path)")
        exit(0)
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.prohibited)

let renderer = DeckRenderer(
    htmlPath: "/Users/mustafatiras/Projects/dermatology_project/pitch_deck/SEDA_Pitch_Deck.html",
    pdfOutPath: "/Users/mustafatiras/Projects/dermatology_project/pitch_deck/SEDA_Pitch_Deck.pdf",
    previewDirPath: "/Users/mustafatiras/.gemini/antigravity/brain/2fd484ca-4717-4479-b5c2-3cd9508830ee/scratch"
)
renderer.start()
app.run()
