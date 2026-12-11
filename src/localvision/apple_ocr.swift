import CoreGraphics
import CoreImage
import Foundation
import ImageIO
import Vision

struct TextLine: Encodable {
    let text: String
    let confidence: Float
    let box: [Double]
}

struct Recognition: Encodable {
    let lines: [TextLine]
    let coordinateOrientation: Int
    let readingCorrection: Int?

    var orientation: Int {
        return (coordinateOrientation + (readingCorrection ?? 0)) % 360
    }

    var score: Double {
        return lines.reduce(0) { total, line in
            total + Double(line.text.count) * (0.25 + Double(line.confidence))
        }
    }

    func encode(to encoder: Encoder) throws {
        var values = encoder.container(keyedBy: CodingKeys.self)
        try values.encode(lines, forKey: .lines)
        try values.encode(orientation, forKey: .orientation)
        try values.encode(coordinateOrientation, forKey: .coordinateOrientation)
    }

    private enum CodingKeys: String, CodingKey {
        case lines, orientation, coordinateOrientation
    }
}

enum InputError: LocalizedError {
    case imagePath
    case imageDecoding
    case unsupportedLanguages([String])

    var errorDescription: String? {
        switch self {
        case .imagePath:
            return "Provide a local image file."
        case .imageDecoding:
            return "ImageIO could not decode the image."
        case .unsupportedLanguages(let languages):
            return "This macOS Vision version does not support: \(languages.joined(separator: ", "))."
        }
    }
}

func loadImage(from url: URL) throws -> CGImage {
    guard let source = CGImageSourceCreateWithURL(url as CFURL, nil) else {
        throw InputError.imageDecoding
    }
    let properties = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [String: Any]
    let width = properties?[kCGImagePropertyPixelWidth as String] as? Int ?? 0
    let height = properties?[kCGImagePropertyPixelHeight as String] as? Int ?? 0
    let largestDimension = max(width, height)
    let maxSize = largestDimension > 0 ? min(largestDimension, 8000) : 8000
    let options: [CFString: Any] = [
        kCGImageSourceCreateThumbnailFromImageAlways: true,
        kCGImageSourceCreateThumbnailWithTransform: true,
        kCGImageSourceThumbnailMaxPixelSize: maxSize,
    ]
    // ImageIO applies EXIF rotation and mirroring before any extra OCR rotation.
    guard let image = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary) else {
        throw InputError.imageDecoding
    }
    return image
}

func readsRightToLeft(_ text: String) -> Bool {
    guard let firstLetter = text.unicodeScalars.first(where: { $0.properties.isAlphabetic }) else {
        return false
    }
    switch firstLetter.value {
    case 0x0590...0x08FF, 0xFB1D...0xFDFF, 0xFE70...0xFEFC:
        return true
    default:
        return false
    }
}

func correctionFromWordPositions(_ text: VNRecognizedText, image: CGImage) -> Int? {
    let string = text.string
    let words = string.split(whereSeparator: { $0.isWhitespace })
    guard words.count >= 2, !readsRightToLeft(string),
          let firstWord = words.first, let lastWord = words.last,
          let first = try? text.boundingBox(for: firstWord.startIndex..<firstWord.endIndex),
          let last = try? text.boundingBox(for: lastWord.startIndex..<lastWord.endIndex) else {
        return nil
    }
    let dx = (last.boundingBox.midX - first.boundingBox.midX) * CGFloat(image.width)
    let dy = (last.boundingBox.midY - first.boundingBox.midY) * CGFloat(image.height)
    if abs(dx) >= 1.5 * abs(dy) && abs(dx) > 5 {
        return dx > 0 ? 0 : 180
    }
    if abs(dy) >= 1.5 * abs(dx) && abs(dy) > 5 {
        return dy > 0 ? 90 : 270
    }
    return nil
}

func correctionFromLineOrder(_ lines: [TextLine], image: CGImage) -> Int? {
    let wideLines = lines.filter { line in
        line.text.count >= 4 && line.box[2] * Double(image.width) > 1.5 * line.box[3] * Double(image.height)
    }
    let tallLines = lines.filter { line in
        line.text.count >= 4 && line.box[3] * Double(image.height) > 1.5 * line.box[2] * Double(image.width)
    }
    // Reading order between nearby lines helps when individual identifiers have only one word.
    if wideLines.count > tallLines.count, let first = wideLines.first, let last = wideLines.last {
        let dy = last.box[1] + last.box[3] / 2 - first.box[1] - first.box[3] / 2
        if abs(dy) > max(first.box[3], last.box[3]) {
            return dy > 0 ? 0 : 180
        }
    }
    if tallLines.count > wideLines.count, let first = tallLines.first, let last = tallLines.last {
        let dx = last.box[0] + last.box[2] / 2 - first.box[0] - first.box[2] / 2
        if abs(dx) > max(first.box[2], last.box[2]) {
            return dx > 0 ? 90 : 270
        }
    }
    return nil
}

func recognizeText(in image: CGImage, request: VNRecognizeTextRequest, degrees: Int) throws -> Recognition {
    let handler = VNImageRequestHandler(cgImage: image, orientation: .up, options: [:])
    try handler.perform([request])
    var lines: [TextLine] = []
    var votes: [Int: Int] = [:]
    for observation in request.results ?? [] {
        guard let candidate = observation.topCandidates(1).first else { continue }
        let box = observation.boundingBox
        lines.append(TextLine(
            text: candidate.string,
            confidence: candidate.confidence,
            box: [Double(box.minX), Double(1 - box.maxY), Double(box.width), Double(box.height)]
        ))
        if let correction = correctionFromWordPositions(candidate, image: image) {
            votes[correction, default: 0] += candidate.string.count
        }
    }
    let count = votes.values.reduce(0, +)
    let majority = votes.first { $0.value * 2 > count }?.key
    let correction = majority ?? correctionFromLineOrder(lines, image: image)
    return Recognition(lines: lines, coordinateOrientation: degrees, readingCorrection: correction)
}

func bestRecognition(in image: CGImage, request: VNRecognizeTextRequest) throws -> Recognition {
    let original = try recognizeText(in: image, request: request, degrees: 0)
    if original.readingCorrection == 0 { return original }
    var best = original
    let turns: [(CGImagePropertyOrientation, Int)] = [(.right, 90), (.down, 180), (.left, 270)]
    let source = CIImage(cgImage: image)
    let context = CIContext()
    for (orientation, degrees) in turns where original.readingCorrection == nil || original.readingCorrection == degrees {
        // Rotate the pixels before recognition so all reported positions share the supplied image's axes.
        let rotated = source.oriented(orientation)
        guard let pixels = context.createCGImage(rotated, from: rotated.extent) else { continue }
        let candidate = try recognizeText(in: pixels, request: request, degrees: degrees)
        if candidate.readingCorrection == 0 && candidate.score >= 0.75 * original.score {
            if best.coordinateOrientation == 0 || candidate.score > best.score {
                best = candidate
            }
        } else if original.lines.isEmpty && best.lines.isEmpty && !candidate.lines.isEmpty {
            best = candidate
        }
    }
    return best
}

func run() throws {
    let arguments = Array(CommandLine.arguments.dropFirst())
    guard let imagePath = arguments.first else { throw InputError.imagePath }
    let image = try loadImage(from: URL(fileURLWithPath: imagePath))
    let languages = Array(arguments.dropFirst())
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    // Preserve serials and other identifiers by avoiding dictionary corrections.
    request.usesLanguageCorrection = false
    if !languages.isEmpty {
        if #available(macOS 12.0, *) {
            let supported = try request.supportedRecognitionLanguages()
            let unsupported = languages.filter { !supported.contains($0) }
            if !unsupported.isEmpty { throw InputError.unsupportedLanguages(unsupported) }
        }
        request.recognitionLanguages = languages
    } else if #available(macOS 13.0, *) {
        request.automaticallyDetectsLanguage = true
    }
    let best = try bestRecognition(in: image, request: request)
    let encoded = try JSONEncoder().encode(best)
    FileHandle.standardOutput.write(encoded)
}

do {
    try run()
} catch {
    FileHandle.standardError.write(Data("\(error.localizedDescription)\n".utf8))
    exit(EXIT_FAILURE)
}
