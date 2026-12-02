import Foundation

// The ☰ menu (Android's ui/main/AppDrawer.kt): Documents (New song, Open…,
// the recent songs, Save as…, the exports) and App (Settings, Examples, User
// guide, Quick start, About), plus Diagnostics on iOS. Entries whose screens
// the iOS app doesn't have yet are listed, greyed, with "Coming soon": the
// user guide, the Quick Start tour and Export PDF (the session sends the
// pages' layout, `PaintPdfRequest`, and Android paints it itself; iOS has no
// painter yet).

/// What a menu entry does.
public enum MenuAction: Sendable, Hashable {
    case newSong
    case open
    case openRecent(DocumentRef)
    case saveAs
    case exportMidi
    case exportAudio
    case exportPdf
    case settings
    case examples
    case userGuide
    case quickStart
    case about
    /// The self-test and "Export diagnostics" (iOS only).
    case diagnostics
}

extension DocumentRef: Hashable {
    public func hash(into hasher: inout Hasher) {
        hasher.combine(id)
    }
}

/// Android's per-entry icon tints (`IconTints`), as RGB. Save as is
/// Android's `IconTints.Save`, the same blue as Open.
public enum MenuTint: UInt32, Sendable {
    case newSong = 0x2E7D32
    case open = 0x1E88E5
    case recent = 0x8E24AA
    case export = 0xEF6C00
    case settings = 0x546E7A
    case examples = 0xC62828
    case guide = 0x00897B
    case quickStart = 0xF9A825
    case about = 0x5C6BC0

    public var color: SheetColor { SheetColor(argb: 0xFF00_0000 | rawValue) }
}

/// One row of the menu.
public struct MenuEntry: Sendable, Hashable {
    public var action: MenuAction
    public var label: String
    /// The icon: an SF Symbol's name (`AppSymbols`).
    public var icon: String
    /// The icon's colour: Android's tint for the entry, or nil for the
    /// accent (Diagnostics, which Android's drawer hasn't).
    public var tint: SheetColor?
    /// False: listed but not built on iOS yet.
    public var enabled: Bool

    public init(_ action: MenuAction, _ label: String, icon: String, tint: SheetColor?, enabled: Bool) {
        self.action = action
        self.label = label
        self.icon = icon
        self.tint = tint
        self.enabled = enabled
    }
}

/// One part of the menu, under an optional heading.
public enum MenuSection: Sendable, Hashable {
    case entries([MenuEntry])
    /// The recent songs, or "No recent songs".
    case recent([MenuEntry])
    case separator
}

/// The menu's contents, top to bottom.
public enum AppMenu {
    /// What the iOS app can do from the menu: every entry (Android's drawer's).
    public static let available: Set<String> = [
        "new", "open", "recent", "saveAs", "exportMidi", "exportAudio", "exportPdf", "settings", "examples",
        "userGuide", "quickStart", "about", "diagnostics",
    ]

    public static func sections(recent: [DocumentRef]) -> [MenuSection] {
        func entry(_ action: MenuAction, _ key: String, _ label: String, _ icon: String, _ tint: MenuTint) -> MenuEntry {
            MenuEntry(action, label, icon: icon, tint: tint.color, enabled: available.contains(key))
        }
        return [
            .entries([
                entry(.newSong, "new", "New song", AppSymbols.newSong, .newSong),
                entry(.open, "open", "Open…", AppSymbols.open, .open),
            ]),
            .recent(recent.map {
                MenuEntry(.openRecent($0), $0.displayName, icon: AppSymbols.recent, tint: MenuTint.recent.color,
                          enabled: available.contains("recent"))
            }),
            .separator,
            .entries([
                entry(.saveAs, "saveAs", "Save as…", AppSymbols.saveAs, .open),
                entry(.exportMidi, "exportMidi", "Export MIDI…", AppSymbols.exportMidi, .export),
                entry(.exportAudio, "exportAudio", "Export audio…", AppSymbols.exportAudio, .export),
                entry(.exportPdf, "exportPdf", "Export PDF…", AppSymbols.exportPdf, .export),
            ]),
            .separator,
            .entries([
                entry(.settings, "settings", "Settings", AppSymbols.settings, .settings),
                entry(.examples, "examples", "Examples", AppSymbols.examples, .examples),
                entry(.userGuide, "userGuide", "User guide", AppSymbols.guide, .guide),
                entry(.quickStart, "quickStart", "Quick start", AppSymbols.quickStart, .quickStart),
                entry(.about, "about", "About", AppSymbols.about, .about),
                MenuEntry(.diagnostics, "Diagnostics", icon: AppSymbols.diagnostics, tint: nil, enabled: true),
            ]),
        ]
    }
}

/// What is open over the main screen. One at a time, as Android's `SheetRoute`.
public enum MainRoute: Sendable, Hashable {
    case none
    case menu
    case rename
    /// The storage refused a rename.
    case renameFailed(name: String, reason: String, canSaveAs: Bool)
    case diagnostics
    /// The bundled example songs (Android's Examples sheet).
    case examples
    case voicing
    /// The families (`family` nil) or one family's programs.
    case instrument(family: Int?)
    /// The speed sheet; `manual` is the typed-value dialog on top of it.
    case speed(manual: Bool)
    /// The song pill's Playback settings.
    case songDefaults
    /// The ribbon's ＋ Insert.
    case insert
    /// Transpose, for the selection or the whole song.
    case transpose(selection: Bool)
    /// The chord identifier.
    case identify
    /// ☰ › Settings, full screen (its pages are the settings controller's;
    /// ``AppModel`` keeps one while this is open).
    case settings
    /// ☰ › About, full screen.
    case about
    /// About › Open source licences.
    case licences
    /// One licence's text: from the licences list, or from About itself (the
    /// app's own licence), so ← goes back where it came from (Android's P7).
    case licence(id: String, fromAbout: Bool)
    /// ☰ › User guide, full screen (the bundled guide in a web view).
    case userGuide
    /// ☰ › Quick start, or the tour opened at startup, full screen.
    case quickStart

    /// Where a full-screen page's ← goes (Android's `Pages.parent`): a
    /// licence to its list (or to About), the list to About, the rest to the
    /// main screen.
    public var parent: MainRoute {
        switch self {
        case .licence(_, let fromAbout): return fromAbout ? .about : .licences
        case .licences: return .about
        default: return .none
        }
    }

    /// Settings, About, the licences or a licence's text: a page that covers
    /// the whole screen.
    public var isFullPage: Bool {
        switch self {
        case .settings, .about, .licences, .licence, .userGuide, .quickStart: return true
        default: return false
        }
    }

    /// The licence entry id of a licence's page, else nil.
    public var licenceId: String? {
        if case .licence(let id, _) = self { return id }
        return nil
    }

    /// What a song that was asked to open (from Files or another app) does
    /// to what is open: it lands on the main screen (Android's P1).
    public var onSongOpened: SongOpened {
        switch self {
        case .none: return .stay
        case .settings: return .leaveSettings
        default: return .close
        }
    }
}

/// See ``MainRoute/onSongOpened``.
public enum SongOpened: Sendable, Equatable {
    /// Already on the main screen.
    case stay
    /// Close what is open.
    case close
    /// Leave Settings as ← does: it asks first while a value is wrong.
    case leaveSettings
}

/// The main screen's own state, which the session doesn't keep: the tab, what
/// is open over it and the keyboard. The live app keeps one on the main actor;
/// the preview catalog makes one per scene.
public struct MainUiState: Sendable, Equatable {
    public var modes: ModeController
    public var route: MainRoute = .none
    /// The software keyboard's height over the screen (0: down).
    public var keyboardHeight = 0.0
    /// A name the session refused stays in the rename dialog with its reason.
    public var renameRefusal: String?
    /// The rename dialog's field (the catalog's scene shows one typed).
    public var renameInput: String?
    /// The sheets' and the tools' dialogs' fields (``handle(_:snapshot:editor:)``).
    public var tools = ToolsUiState()
    /// The app is starting (``launchBegan()``): until the song it opens
    /// arrives, the screen shows a neutral launch state, not the session's
    /// empty untitled song (which, on a slow device, reads as a lost song).
    public private(set) var launching = false

    public var mode: AppMode { modes.mode }

    /// The app's launch began: the launch state shows until the first song opens.
    public mutating func launchBegan() {
        launching = true
    }

    /// The session's document changed (``ModeController/onDocument(_:)``);
    /// the launch is over once the song asked for at launch has arrived, or
    /// once something else was asked for meanwhile (New, a save: Command-N
    /// works before the screen does), so the launch state never waits for an
    /// open that was given up.
    public mutating func documentChanged(_ document: DocumentState) {
        modes.onDocument(document)
        if modes.opened > 0 || !modes.expectingOpen { launching = false }
    }

    /// The session reported an error. While the launch state waits for the
    /// launch's song, that is the open failing (the last song's file gone,
    /// a song from Files that can't be read): the screen shows the empty
    /// song with the error, and nothing is expected any more.
    public mutating func errorArrived() {
        guard launching, modes.expectingOpen else { return }
        modes.openFailed()
        launching = false
    }

    /// The launch is over without that song (start failed, nothing to open,
    /// or it took too long): the screen shows what there is.
    public mutating func launchEnded() {
        launching = false
    }

    public init(mode: AppMode? = nil, route: MainRoute = .none, keyboardHeight: Double = 0) {
        modes = ModeController(mode)
        self.route = route
        self.keyboardHeight = keyboardHeight
    }

    /// The session refused a rename: a storage that can't rename closes the
    /// dialog and offers Save As; any other reason stays in the dialog.
    public mutating func renameFailed(_ failure: RenameFailure) {
        if failure.canSaveAs {
            route = .renameFailed(name: failure.name, reason: failure.reason, canSaveAs: true)
            renameRefusal = nil
        } else {
            renameRefusal = failure.reason
        }
    }

    /// The document's name changed: a rename that was waiting went through.
    public mutating func documentRenamed() {
        if route == .rename {
            route = .none
            renameRefusal = nil
            renameInput = nil
        }
    }
}
