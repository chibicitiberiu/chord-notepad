import ChordNotepadKit
import SwiftUI
import UIKit
import XCTest

@testable import ChordNotepad

/// The chord sheet's views in a window, from a recorded scene (no Python):
/// a view the core can't show is a dimmed segment of the system's control;
/// a tap on it, or VoiceOver's activation, keeps the view that shows and
/// says the core's reason; an available one is chosen. A finger can't be
/// put down from here, so the tap goes in at the recognizer's handler.
@MainActor
final class ChordSheetTabsTests: XCTestCase {
    func testADimmedViewKeepsTheViewAndSaysWhy() async throws {
        let scene = PreviewCatalog.scene("play_with_chord_sheet")
        let state = try XCTUnwrap(scene.snapshot.chordSheet)
        let reason = try XCTUnwrap(state.disabledReason)
        XCTAssertEqual(state.views.map(\.viewId), ["keyboard", "staff", "fret", "tab"])
        XCTAssertEqual(state.views.map(\.available), [true, true, false, false], "a piano has no fret cards or tab")
        XCTAssertEqual(state.activeView, "keyboard")

        var selected: [String] = []
        var explained: [String] = []
        let actions = ChordSheetActions(selectView: { selected.append($0) }, explain: { explained.append($0) },
                                        zoom: { _ in }, audition: { _ in }, setHeight: { _ in })
        let windowScene = try XCTUnwrap(UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first)
        let window = UIWindow(windowScene: windowScene)
        window.frame = CGRect(x: 0, y: 0, width: 402, height: 200)
        let host = UIHostingController(rootView: ChordSheetPane(state: state, source: scene.chordSheet, height: 200,
                                                                actions: actions))
        host.view.frame = window.bounds
        window.rootViewController = host
        window.isHidden = false
        defer {
            window.isHidden = true
            window.rootViewController = nil
        }
        host.view.layoutIfNeeded()
        try? await Task.sleep(for: .milliseconds(150))

        let control = try XCTUnwrap(Self.first(ViewPickerControl.self, in: host.view), "the views' segmented control")
        XCTAssertEqual((0..<control.numberOfSegments).map { control.titleForSegment(at: $0) ?? "" },
                       state.views.map(\.label))
        XCTAssertEqual((0..<control.numberOfSegments).map { control.isEnabledForSegment(at: $0) },
                       [true, true, false, false], "Fret cards and Tab dimmed")
        XCTAssertEqual(control.selectedSegmentIndex, 0)
        // As wide as the header gives it (as the Picker was), and no taller than the header.
        XCTAssertGreaterThan(control.bounds.width, 250)
        XCTAssertLessThanOrEqual(control.bounds.height, ChordSheetPaneMetrics.headerHeight)

        // UIKit drops a tap on a dimmed segment; the recognizer takes only those.
        let tap = control.gestureRecognizers?.compactMap { $0 as? UITapGestureRecognizer }
            .first { $0.delegate is ChordSheetViewPicker.Coordinator }
        XCTAssertNotNil(tap, "the dimmed segments' tap recognizer")
        XCTAssertEqual(tap?.cancelsTouchesInView, false, "it leaves the control's own tracking alone")
        let quarter = control.bounds.width / 4
        let y = control.bounds.midY
        XCTAssertNil(control.dimmedSegment(at: CGPoint(x: quarter * 0.5, y: y)), "Piano roll")
        XCTAssertNil(control.dimmedSegment(at: CGPoint(x: quarter * 1.5, y: y)), "Staff")
        XCTAssertEqual(control.dimmedSegment(at: CGPoint(x: quarter * 2.5, y: y)), 2, "Fret cards")
        XCTAssertEqual(control.dimmedSegment(at: CGPoint(x: quarter * 3.5, y: y)), 3, "Tab")

        // A tap on Fret cards: the piano roll stays, and the core's reason is the notice.
        control.tapped(at: CGPoint(x: quarter * 2.5, y: y))
        XCTAssertEqual(explained, [reason])
        XCTAssertEqual(selected, [])
        XCTAssertEqual(control.selectedSegmentIndex, 0, "still the piano roll")

        // VoiceOver: one element per segment, a dimmed one with the reason as its hint.
        let elements = try XCTUnwrap(control.accessibilityElements as? [UIAccessibilityElement])
        XCTAssertEqual(elements.map { $0.accessibilityLabel ?? "" }, state.views.map(\.label))
        XCTAssertEqual(elements.map { $0.accessibilityTraits.contains(.notEnabled) }, [false, false, true, true])
        XCTAssertEqual(elements.map { $0.accessibilityTraits.contains(.selected) }, [true, false, false, false])
        XCTAssertTrue(elements.allSatisfy { $0.accessibilityTraits.contains(.button) })
        XCTAssertEqual(elements.map { $0.accessibilityHint }, [nil, nil, reason, reason])
        let frames = elements.map { $0.accessibilityFrame }
        let onScreen = control.convert(control.bounds, to: nil).insetBy(dx: -1, dy: -1)
        XCTAssertTrue(frames.allSatisfy { onScreen.contains($0) }, "\(frames) in \(onScreen)")
        XCTAssertEqual(frames.map(\.minX), frames.map(\.minX).sorted(), "left to right")
        XCTAssertTrue(elements[3].accessibilityActivate())
        XCTAssertEqual(explained, [reason, reason], "Tab activated says why too")
        XCTAssertEqual(control.selectedSegmentIndex, 0)

        // Staff chosen: UIKit selects it, and the session is asked for it.
        control.selectedSegmentIndex = 1
        control.sendActions(for: .valueChanged)
        XCTAssertEqual(selected, ["staff"])
        XCTAssertEqual(explained.count, 2)
    }

    private static func first<View: UIView>(_ type: View.Type, in view: UIView) -> View? {
        if let found = view as? View { return found }
        for child in view.subviews {
            if let found = first(type, in: child) { return found }
        }
        return nil
    }
}
