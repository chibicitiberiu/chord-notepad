"""Starts the Qt Quick front end.

Run the app with ``python -m chordnotepad_desktop`` (the entry point every
build runs, :mod:`chordnotepad_desktop.launcher`); :func:`run` gets the
paths the entry point resolved and the command line without ``--ui``.

:func:`run` names the app (window class, desktop file, icon), then hands
over to :class:`~chordnotepad_desktop.application.QtApplication`, which
builds the core and the window in the order the Tk app did. This module
keeps the window loading itself: the text renderer, the application font
and the style are set before the engine loads any QML, and the main
window's :class:`~chordnotepad_desktop.dpr.DprWatcher` starts as soon as the
window exists (its content stays hidden until the ratio has settled).

A path on the command line (``chord-notepad song.txt``) opens that song once
the session is up, as File › Open would (:func:`song_path`): the first
argument that isn't an option, after Qt has taken its own (``-platform
offscreen``...). Only the first counts; a file that can't be read gets
Open's error message and the app starts all the same.

``--smoke`` loads the window, waits until its content is shown and quits:
exit code 0 when the QML loaded without a warning, 1 otherwise. The
packaging tracer (plan C5) runs it inside each build. An error that stops
the start goes to stderr (exit code 1), not to the "couldn't start" window,
which would wait for a click that never comes.
``--software-rendering`` draws without the GPU (see ``rendering.py``).
"""

import argparse
import logging
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, QTimer, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickWindow
from PySide6.QtQuickControls2 import QQuickStyle

from chordnotepad.app_paths import AppPaths
from chordnotepad_desktop import chord_sheet, chrome, editor_font, fonts
from chordnotepad_desktop.alt_watcher import AltWatcher
from chordnotepad_desktop.dpr import DprWatcher
from chordnotepad_desktop.icons import PROVIDER_ID, IconProvider, icon_folders
from chordnotepad_desktop.rendering import SOFTWARE_FLAG

logger = logging.getLogger(__name__)

#: The QML, shipped inside this package: CNTheme, CNStyle and app/.
QML_DIR = Path(__file__).resolve().parent / "qml"
#: The main window.
MAIN_QML = QML_DIR / "app" / "Main.qml"
#: The Controls style (qml/CNStyle), the one look on every OS.
STYLE = "CNStyle"
#: ``--smoke`` quits this long after the content is shown (a few frames).
SMOKE_LINGER_MS = 200


def parse_args(argv):
    """The Qt front end's own options, and the rest (for QGuiApplication)."""
    parser = argparse.ArgumentParser(prog="chord-notepad", add_help=False)
    parser.add_argument("--smoke", action="store_true",
                        help="load and show the window, then quit (exit 1 on a QML warning)")
    parser.add_argument(SOFTWARE_FLAG, dest="software_rendering", action="store_true",
                        help="draw without the GPU (Qt Quick's software renderer)")
    return parser.parse_known_args(argv)


def song_path(arguments) -> Optional[str]:
    """The song named on the command line: the first argument that isn't an
    option (everything after ``--`` is a name), or None.

    Args:
        arguments: The command line after the program name, once
            QGuiApplication has removed its own options and their values
            (``app.arguments()[1:]``) and ``parse_args`` the app's.
    """
    names_only = False
    for argument in arguments:
        if not names_only and argument == "--":
            names_only = True
        elif names_only or not argument.startswith("-"):
            return argument
    return None


_prepared: dict = {}


def prepare_application(app: QGuiApplication, paths: AppPaths) -> list:
    """Process-wide set-up, before any QML is loaded; once per application.

    Native text rendering, the unhinted application font, the bundled Inter
    and Noto Sans Mono (the editor's), and the CNStyle style (it can't change
    once a Controls type is created).
    A second call for the same application returns the first one's result.

    Returns:
        The font families loaded from resources/fonts.
    """
    if _prepared.get("app") is app:
        return _prepared["families"]
    fonts.use_native_text_rendering()
    fonts.set_application_font(app)
    families = fonts.load_bundled_fonts(fonts.font_folder(paths))
    editor_font.load_mono_font(fonts.font_folder(paths))
    QQuickStyle.setStyle(STYLE)
    chrome.configure_menu_bar()
    _prepared.update(app=app, families=families)
    return families


def create_engine(paths: AppPaths, parent: Optional[QObject] = None) -> QQmlApplicationEngine:
    """An engine that finds CNTheme, CNStyle and CNSheet (the chord sheet's
    painted item, registered here) and serves ``image://icons``."""
    chord_sheet.register_types()
    engine = QQmlApplicationEngine(parent)
    engine.addImportPath(str(QML_DIR))
    engine.addImageProvider(PROVIDER_ID, IconProvider(icon_folders(paths)))
    return engine


@dataclass
class MainWindow:
    """The loaded main window and the Python helpers that watch it."""

    window: QQuickWindow
    dpr: DprWatcher
    alt: AltWatcher


def load_window(engine: QQmlApplicationEngine, app: QGuiApplication, qml_file: Path,
                properties: Optional[dict] = None) -> Optional[MainWindow]:
    """Load a window with the main window's plumbing; None if it made no window.

    The window gets ``altWatcher`` (plus ``properties``) as initial
    properties and a DprWatcher; it isn't shown (the caller shows it, after
    sizing it). Loaded from its file: an ``inline:`` or data URL hangs
    ``engine.load`` (Qt Quick pitfall 24), and relative imports need a file.
    """
    alt = AltWatcher(parent=app)
    engine.setInitialProperties({"altWatcher": alt, **(properties or {})})
    engine.load(QUrl.fromLocalFile(str(qml_file)))
    roots = engine.rootObjects()
    if not roots or not isinstance(roots[-1], QQuickWindow):
        alt.deleteLater()
        return None
    window = roots[-1]
    app.installEventFilter(alt)
    return MainWindow(window=window, dpr=DprWatcher(window, parent=window), alt=alt)


def load_main_window(engine: QQmlApplicationEngine, app: QGuiApplication, *,
                     store: QObject, errors: QObject, editor: QObject, status: QObject,
                     pickers: QObject, dialogs: QObject, player: QObject,
                     chrome: QObject, sheet: QObject, sidebars: QObject,
                     identifier: QObject) -> Optional[MainWindow]:
    """Load Main.qml over ``store`` (the session), ``errors`` (the error
    presenter), ``editor`` (the editor's EditorBridge), ``status`` (the
    status bar's StatusBarModel), ``pickers`` (the ▾ pickers'
    ValuePickerModel), ``dialogs`` (the dialogs' and the Settings
    window's DialogsModel), ``player`` (the player bar's PlayerBarModel),
    ``chrome`` (the kept zoom and menu bar, the File menu's documents:
    ChromeModel), ``sheet`` (the chord sheet's ChordSheetModel), ``sidebars``
    (the rail's SidebarModel) and ``identifier`` (the chord identifier's
    IdentifierModel); None if it created no window. Not shown yet."""
    return load_window(engine, app, MAIN_QML, {"store": store, "errors": errors, "editor": editor,
                                               "status": status, "pickers": pickers,
                                               "dialogs": dialogs, "player": player,
                                               "chrome": chrome, "sheet": sheet,
                                               "sidebars": sidebars, "identifier": identifier})


def run(paths: AppPaths, argv, build_info: Optional[dict] = None) -> int:
    """Start the Qt window and run the event loop.

    Args:
        paths: Where the app's files are (``chordnotepad_desktop.desktop_paths``).
        argv: The command line after the program name, without ``--ui``.
        build_info: About's build fields (``dialogs.BUILD_FIELDS``), read by
            the entry point from ``build_info.py`` (CI writes it); None for
            the dev-local values.

    Returns:
        The exit code.
    """
    from chordnotepad_desktop.application import QtApplication, set_identity
    from chordnotepad_desktop.error_presenter import show_fatal_error

    options, qt_args = parse_args(argv)
    chrome.prefer_portal_file_dialogs(os.environ)
    app = QGuiApplication([sys.argv[0], *qt_args])
    set_identity(app, paths)
    qt = QtApplication(paths, software_rendering=options.software_rendering,
                       build_info=build_info, open_path=song_path(app.arguments()[1:]))
    try:
        main = qt.start(app)
    except Exception as e:
        logger.critical("Fatal error: %s", e, exc_info=True)
        qt.shutdown()
        # --smoke: nobody would close the window, so it would wait forever.
        show_fatal_error(e, qt.log_path, window=not options.smoke)
        return 1
    if options.smoke:
        main.dpr.revealed.connect(lambda: QTimer.singleShot(SMOKE_LINGER_MS, app.quit))
    code = app.exec()
    qt.shutdown()
    warnings = list(qt.warnings)
    del main, qt
    if options.smoke and warnings:
        return 1
    return code

