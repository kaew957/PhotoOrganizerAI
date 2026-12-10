import Foundation

enum AppLanguage: String, CaseIterable, Identifiable {
    case th = "th"
    case en = "en"
    case zh = "zh"
    case ja = "ja"
    case ko = "ko"

    var id: String { rawValue }

    var displayName: String {
        switch self {
        case .th: return "🇹🇭 ภาษาไทย"
        case .en: return "🇺🇸 English"
        case .zh: return "🇨🇳 中文"
        case .ja: return "🇯🇵 日本語"
        case .ko: return "🇰🇷 한국어"
        }
    }

    var tabScan: String {
        switch self {
        case .th: return "คัดแยก"
        case .en: return "Scan"
        case .zh: return "扫描"
        case .ja: return "スキャン"
        case .ko: return "스캔"
        }
    }

    var tabGallery: String {
        switch self {
        case .th: return "แกลเลอรี"
        case .en: return "Gallery"
        case .zh: return "相册"
        case .ja: return "ギャラリー"
        case .ko: return "갤러리"
        }
    }

    var tabConnect: String {
        switch self {
        case .th: return "เชื่อมต่อ"
        case .en: return "Connect"
        case .zh: return "连接"
        case .ja: return "接続"
        case .ko: return "연결"
        }
    }

    var tabHistory: String {
        switch self {
        case .th: return "ประวัติ"
        case .en: return "History"
        case .zh: return "历史"
        case .ja: return "履歴"
        case .ko: return "기록"
        }
    }
}
