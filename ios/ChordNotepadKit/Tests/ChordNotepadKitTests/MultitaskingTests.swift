import XCTest

@testable import ChordNotepadKit

/// The layouts in the window sizes iPad multitasking gives (Split View, Slide
/// Over, Stage Manager): every rule reads the window's size, so a narrow
/// window on an iPad is laid out as a phone's, at Android's breakpoints
/// (the 600 dp smallest width, the 600 dp Settings panes, the identifier's
/// 600 × 600 dialog). The sizes are an 11-inch iPad Air's (820 × 1180 pt)
/// windows, near enough: the exact Split View widths vary by model.
final class MultitaskingTests: XCTestCase {
    private let third = (width: 375.0, height: 820.0)     // a third on its side, or Slide Over
    private let half = (width: 585.0, height: 820.0)      // half on its side
    private let twoThirds = (width: 795.0, height: 820.0) // two thirds on its side
    private let portraitThird = (width: 320.0, height: 1180.0)
    private let portraitTwoThirds = (width: 490.0, height: 1180.0)

    func testNarrowWindowsAreLaidOutAsAnUprightPhone() {
        for window in [third, half, portraitThird, portraitTwoThirds] {
            let edit = ScreenLayout.of(width: window.width, height: window.height, mode: .edit, sheetVisible: true)
            XCTAssertTrue(edit.phone, "\(window)")
            XCTAssertFalse(edit.landscape)
            XCTAssertFalse(edit.oneLineHeader, "upright: the ribbon has its own line")
            let play = ScreenLayout.of(width: window.width, height: window.height, mode: .play, sheetVisible: true)
            XCTAssertTrue(play.sheetBelow, "\(window): the sheet below the text")
            XCTAssertFalse(play.sideBySide)
            XCTAssertFalse(play.compactPlayer)
        }
    }

    func testTwoThirdsAndTheFullScreenAreATablets() {
        let wide = ScreenLayout.of(width: twoThirds.width, height: twoThirds.height, mode: .play, sheetVisible: true)
        XCTAssertFalse(wide.phone)
        XCTAssertTrue(wide.sheetBelow, "taller than wide")
        let full = ScreenLayout.of(width: 1180, height: 820, mode: .play, sheetVisible: true)
        XCTAssertFalse(full.phone)
        XCTAssertTrue(full.sideBySide)
    }

    func testTheBreakpointIsTheSmallestSideAt600AsAndroidsSw600() {
        XCTAssertTrue(ScreenLayout.of(width: 599, height: 900, mode: .edit, sheetVisible: false).phone)
        XCTAssertFalse(ScreenLayout.of(width: 600, height: 900, mode: .edit, sheetVisible: false).phone)
        // A Stage Manager window wider than tall but under 600 pt high: a phone on its side.
        let short = ScreenLayout.of(width: 900, height: 560, mode: .edit, sheetVisible: false)
        XCTAssertTrue(short.phone && short.landscape && short.oneLineHeader)
        let shortPlay = ScreenLayout.of(width: 900, height: 560, mode: .play, sheetVisible: true)
        XCTAssertTrue(shortPlay.sideBySide)
    }

    func testTheSheetPaneFitsEachSplitWindow() throws {
        for window in [third, half, portraitThird, portraitTwoThirds, twoThirds] {
            for stored in [160, 330] {
                let pane = try XCTUnwrap(MainSheetPane.height(width: window.width, height: window.height, stored: stored))
                let header = MainMetrics.barHeight + MainMetrics.dividerHeight
                XCTAssertGreaterThan(pane, 0, "\(window)")
                XCTAssertLessThan(pane, window.height - header - MainMetrics.playerHeight, "\(window): text keeps room")
            }
        }
    }

    func testSettingsAndTheIdentifierFollowTheWindow() {
        XCTAssertFalse(settingsTwoPane(width: third.width))
        XCTAssertFalse(settingsTwoPane(width: half.width))
        XCTAssertTrue(settingsTwoPane(width: twoThirds.width))
        XCTAssertEqual(identifierLayout(width: third.width, height: third.height), .fullScreen)
        XCTAssertEqual(identifierLayout(width: half.width, height: half.height), .fullScreen)
        XCTAssertEqual(identifierLayout(width: twoThirds.width, height: twoThirds.height), .dialog)
        XCTAssertEqual(identifierLayout(width: 900, height: 560), .sideBySide)
    }

    // -- the keyboard over a window that isn't the whole screen ----------------------------------

    private let screen = PointRect(x: 0, y: 0, width: 1180, height: 820)
    private let keyboard = PointRect(x: 0, y: 422, width: 1180, height: 398)

    func testAFullScreenWindowGetsTheKeyboardsHeight() {
        XCTAssertEqual(keyboardOverlap(window: screen, keyboard: keyboard), 398)
    }

    func testASplitViewWindowGetsWhatLiesOverIt() {
        let right = PointRect(x: 805, y: 0, width: 375, height: 820)
        XCTAssertEqual(keyboardOverlap(window: right, keyboard: keyboard), 398)
    }

    func testAStageManagerWindowAboveTheKeyboardGetsNothingOrPart() {
        let high = PointRect(x: 100, y: 40, width: 700, height: 360)
        XCTAssertEqual(keyboardOverlap(window: high, keyboard: keyboard), 0)
        let low = PointRect(x: 100, y: 300, width: 700, height: 400)
        XCTAssertEqual(keyboardOverlap(window: low, keyboard: keyboard), 278)
    }

    func testAFloatingKeyboardBesideTheWindowOrGoneCoversNothing() {
        let window = PointRect(x: 0, y: 0, width: 585, height: 820)
        let floating = PointRect(x: 700, y: 500, width: 320, height: 260)
        XCTAssertEqual(keyboardOverlap(window: window, keyboard: floating), 0)
        let gone = PointRect(x: 0, y: 820, width: 1180, height: 398)
        XCTAssertEqual(keyboardOverlap(window: screen, keyboard: gone), 0)
        XCTAssertEqual(keyboardOverlap(window: screen, keyboard: PointRect(x: 0, y: 0, width: 0, height: 0)), 0)
    }

    func testAFloatingKeyboardOverTheWindowCoversFromItsTop() {
        let floating = PointRect(x: 100, y: 500, width: 320, height: 260)
        XCTAssertEqual(keyboardOverlap(window: screen, keyboard: floating), 320)
    }

    func testTheKeyboardDoesntTurnAnIPadIntoAPhone() {
        // An iPad Air on its side (its safe area) with the keyboard up, 398 pt left: decided from
        // what was left it was a phone on its side, the header 49 pt and the title capped.
        let visible = 398.0
        XCTAssertTrue(ScreenLayout.of(width: 1180, height: visible, mode: .edit, sheetVisible: false).oneLineHeader)
        let height = keyboardFreeHeight(width: 1180, height: visible, measured: (1180, 776))
        let layout = ScreenLayout.of(width: 1180, height: height, mode: .edit, sheetVisible: false)
        XCTAssertFalse(layout.phone)
        XCTAssertFalse(layout.oneLineHeader)
        XCTAssertEqual(layout.headerHeight(mode: .edit), 97)
        // What the keyboard left still decides the collapse: the text has room.
        let room = textRoom(visibleHeight: visible, header: layout.headerHeight(mode: .edit), findBar: 0)
        XCTAssertFalse(collapseHeader(mode: .edit, keyboardVisible: true, textRoom: room))
    }

    func testRenamesKeyboardKeepsTheChordSheetBelowOnAnUprightIPad() {
        // An upright iPad Air in Play with the chord sheet, Rename's keyboard up (778 of 1136 pt left).
        let visible = 778.0
        XCTAssertTrue(ScreenLayout.of(width: 820, height: visible, mode: .play, sheetVisible: true).sideBySide)
        let height = keyboardFreeHeight(width: 820, height: visible, measured: (820, 1136))
        let layout = ScreenLayout.of(width: 820, height: height, mode: .play, sheetVisible: true)
        XCTAssertTrue(layout.sheetBelow)
        XCTAssertFalse(layout.sideBySide)
        // The sheet aims at its share of the whole window, and fits what the keyboard left.
        let wanted = ChordSheetSplit.wantedHeight(stored: ChordSheetSplit.defaultHeight, windowWidth: 820,
                                                  windowHeight: height)
        XCTAssertEqual(wanted, 1136 * ChordSheetSplit.tabletDefaultFraction, accuracy: 1e-9)
        let available = visible - layout.headerHeight(mode: .play) - MainMetrics.playerHeight
        XCTAssertEqual(ChordSheetSplit.height(wanted: wanted, available: available, windowHeight: height)!, wanted,
                       accuracy: 1e-9)
    }

    func testAnIPhonesLayoutIsTheSameWithTheKeyboard() {
        // iPhone 17 upright and on its side (safe areas), the keyboard's height left: the same layouts as before.
        for (width, height, visible) in [(402.0, 778.0, 476.0), (874.0 - 124, 381.0, 193.0)] {
            for mode in [AppMode.edit, .play] {
                let whole = ScreenLayout.of(width: width, height: keyboardFreeHeight(
                    width: width, height: visible, measured: (width, height)), mode: mode, sheetVisible: true)
                XCTAssertEqual(whole, ScreenLayout.of(width: width, height: visible, mode: mode, sheetVisible: true),
                               "\(width) × \(height), \(mode)")
                XCTAssertEqual(whole, ScreenLayout.of(width: width, height: height, mode: mode, sheetVisible: true))
            }
        }
        // A small upright phone that the keyboard leaves wider than tall keeps its upright layout too
        // (it got the one-line header while typing).
        let small = ScreenLayout.of(width: 375, height: keyboardFreeHeight(width: 375, height: 340, measured: (375, 647)),
                                    mode: .edit, sheetVisible: false)
        XCTAssertFalse(small.landscape)
        XCTAssertFalse(small.oneLineHeader)
        XCTAssertTrue(ScreenLayout.of(width: 375, height: 340, mode: .edit, sheetVisible: false).oneLineHeader)
    }

    func testTheLayoutsHeightIsTheWindowsWithoutTheKeyboardOnceMeasured() {
        // The keyboard up: the measure behind the window still has its whole height.
        XCTAssertEqual(keyboardFreeHeight(width: 1180, height: 398, measured: (1180, 776)), 776)
        // Not measured yet, or measured before a rotation or a resize: the window's own height.
        XCTAssertEqual(keyboardFreeHeight(width: 1180, height: 398, measured: nil), 398)
        XCTAssertEqual(keyboardFreeHeight(width: 820, height: 1136, measured: (1180, 776)), 1136)
        XCTAssertEqual(keyboardFreeHeight(width: 1180, height: 776, measured: (1180, 700)), 776)
    }
}
