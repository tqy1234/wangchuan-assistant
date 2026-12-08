// Offline OCR helper for local evidence tools (spec 8.25.4, todo G26f).
// Uses the macOS built-in Vision framework; no network or model download.
// Usage: ocr_vision <image> [x,y,w,h ...]   (pixel rects; whole image if none)
// Prints one JSON object per rect: {"rect":[...],"lines":[{"text","confidence","box"}]}
import Foundation
import Vision
import AppKit

func fail(_ message: String) -> Never {
    FileHandle.standardError.write((message + "\n").data(using: .utf8)!)
    exit(2)
}

let args = CommandLine.arguments
guard args.count >= 2 else { fail("usage: ocr_vision <image> [x,y,w,h ...]") }
guard let image = NSImage(contentsOfFile: args[1]),
      let cg = image.cgImage(forProposedRect: nil, context: nil, hints: nil) else { fail("cannot read image") }
let width = cg.width, height = cg.height
var rects: [[Int]] = args.dropFirst(2).map { $0.split(separator: ",").compactMap { Int($0) } }
if rects.isEmpty { rects = [[0, 0, width, height]] }

for rect in rects {
    guard rect.count == 4, let crop = cg.cropping(to: CGRect(x: rect[0], y: rect[1], width: rect[2], height: rect[3])) else {
        fail("bad rect")
    }
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.recognitionLanguages = ["zh-Hans", "en-US"]
    request.usesLanguageCorrection = false
    try? VNImageRequestHandler(cgImage: crop, options: [:]).perform([request])
    var lines: [[String: Any]] = []
    for observation in request.results ?? [] {
        guard let top = observation.topCandidates(1).first else { continue }
        let b = observation.boundingBox
        lines.append(["text": top.string, "confidence": top.confidence,
                      "box": [Int(b.minX * CGFloat(rect[2])), Int((1 - b.maxY) * CGFloat(rect[3])),
                              Int(b.width * CGFloat(rect[2])), Int(b.height * CGFloat(rect[3]))]])
    }
    let data = try! JSONSerialization.data(withJSONObject: ["rect": rect, "lines": lines])
    print(String(data: data, encoding: .utf8)!)
}
