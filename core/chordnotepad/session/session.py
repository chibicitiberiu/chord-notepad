"""AppSession: the Tk-free application layer the views drive.

The session composes the existing viewmodels and is their observer; views send
it primitive-typed commands and get back one stream of frozen DTOs (see
``docs/architecture/session.md``). It is being built up step by step: so far
it owns the text mirror, debounced chord detection, the highlight spans, the
chord-sheet feed, playback (transport, playing chord, status line, editor
lock, audio-failure reporting), the programmatic edits (transpose, capo,
convert notation, inserts), which it sends to the views as ``TextEdited``,
the toolbar, the menus, settings, and the document flows (new, open, save,
save as, export MIDI, audio and PDF, close; the recent list and the
window title). Renders the user waits for (MIDI export, Suggest Capo) run on a
background worker; an audio export runs on one of its own.
The Qt window talks to nothing else (``tests/test_desktop_view_guard.py``,
``tests/qt/test_qt_session_store.py``).

Every public command and every callback the session schedules runs inside
:meth:`Emitter.batch`, so output is delivered at the outermost exit and never
in the middle of a command. All of it runs on the session thread.
"""

import contextlib
import copy
import dataclasses
import functools
import logging
import math
import os
import tempfile
import weakref
from pathlib import Path
from typing import (
    TYPE_CHECKING, Any, Callable, Dict, Generator, Iterator, List, Mapping, Optional, Sequence,
    Tuple, TypeVar,
)

from chordnotepad.constants import (
    CHORD_DETECTION_DEBOUNCE_MS, DEFAULT_CHORD_SHEET_HEIGHT, MAX_FONT_SIZE, MIN_FONT_SIZE,
    UI_SCALE_MAX, UI_SCALE_MIN, UI_THEMES,
)
from chordnotepad.constants import (
    DEFAULT_SIDEBAR, DEFAULT_SIDEBAR_WIDTH, SIDEBAR_WIDTH_MAX, SIDEBAR_WIDTH_MIN, SIDEBARS,
)
from chordnotepad.exceptions import (
    AudioInitializationError, ChordNotepadError, ConfigurationError, FileOperationError,
    RenameNotSupported,
)
from chordnotepad.models.notation import Notation
from chordnotepad.models.playback_event import PlaybackEventArgs, PlaybackEventType
from chordnotepad.session import directives, formatting, quick_start, song_defaults, support, toolbar
from chordnotepad.session.platform import (
    COUNTS_SONG_BARS, DESKTOP, PICKER_CREATES_FILE, POSITION_STATUS, SAVES_EXPORT_AFTER_WRITE,
    STOP_REWINDS, TRACKS_PLAYHEAD, check_platform, pick,
)
from chordnotepad.session.audio_policy import AudioFailurePolicy
from chordnotepad.session.emitter import Emitter, Listener
from chordnotepad.session.documents import DocumentRef
from chordnotepad.session.events import (
    AudioUnavailable, CloseApproved, ConfirmDiscardRequest, DiscardChoice,
    InsertDirectiveRequest, PaintPdfRequest, PickDocumentRequest, PickMode, QuickStartBlock,
    QuickStartContent, DirectiveCheck, DirectiveHint, EditRefused, QuickStartPage, RenameFailed,
    TextEdited, UndoPolicy, UnexpectedError,
    UserError, VoicingEditorSchema,
)
from chordnotepad.audio import volume as volume_curve
from chordnotepad.models.window_geometry import WindowGeometry, check_scale
from chordnotepad.session import pickers, print_layout, snippets, song_name
from chordnotepad.session import text_ops
from chordnotepad.session.flows import Flow, FlowRunner
from chordnotepad.session.pickers import DirectivePicker
from chordnotepad.session.highlighting import (
    chord_at, compute_spans, directive_hint, first_chord, nearest_chord)
from chordnotepad.session.host import Cancellable, Host
from chordnotepad.session.settings import (
    MAX_RECENT_LIMIT, NUMBER_SETTINGS, TIME_SIGNATURE_UNITS, SettingsValues, values_type,
)
from chordnotepad.session.settings_edit import SettingsEdit
from chordnotepad.session.settings_staging import SettingsStaging
from chordnotepad.session.workers import BackgroundWorker, Job, Outcome
from chordnotepad.session.state import (
    CAPO_COMPUTING, CAPO_ERROR, CAPO_READY, INACTIVE_CAPO_ADVICE, CapoAdviceState, CapoRow,
    ChordSheetState, ChordSheetView, DocumentState, EditorState, ExportState, HighlightState,
    IdentifierNote, IdentifierState, InstrumentMenuState, MenuItem, PlayAction, PlaybackState,
    INACTIVE_VOICING_EDITOR, PlaybackStatus, RecentDocumentsState, SettingsState,
    SongDefaultsState, Span, SpanKind, StartupScreen, StartupState, StatusState,
    TimelineSection, ToolbarState, VoicingMenuState,
)
from chordnotepad.session import timeline
from chordnotepad.session.timeline import TimelinePosition, song_sections

if TYPE_CHECKING:
    # Type-only: the chord-sheet viewmodel still imports PIL (see the core
    # import guard), so the session must not import it at run time.
    from chordnotepad.models.chord import ChordInfo
    from chordnotepad.services.licence_catalog import LicenceCatalog
    from chordnotepad.session.bootstrap import CoreServices
    from chordnotepad.viewmodels.chord_identifier_viewmodel import ChordIdentifierViewModel
    from chordnotepad.viewmodels.chord_sheet_viewmodel import ChordSheetViewModel
    from chordnotepad.viewmodels.main_window_viewmodel import MainWindowViewModel
    from chordnotepad.viewmodels.settings_viewmodel import SettingsChanges, SettingsViewModel
    from chordnotepad.viewmodels.text_editor_viewmodel import TextEditorViewModel

logger = logging.getLogger(__name__)

#: How long shutdown waits for a running audio export to stop.
AUDIO_EXPORT_STOP_WAIT_S = 2.0

F = TypeVar("F", bound=Callable[..., Any])

Selection = Optional[Sequence[int]]

# A step of a document flow that reports whether it went through (the
# unsaved-changes question, a save): ``ok = yield from self._save_flow()``.
SubFlow = Generator[Any, Any, bool]

# The viewmodel properties the toolbar shows (besides the notation).
_TOOLBAR_INPUTS = ("bpm", "bpm_multiplier", "metronome_enabled", "key",
                   "time_signature_beats", "time_signature_unit")

# The viewmodel properties a song is rendered with when Play starts it. A
# change while it is paused makes the next Play render again (see play_pause).
_RENDER_INPUTS = ("voicing", "bpm", "key", "time_signature_beats", "time_signature_unit")

# The main viewmodel values a chord-sheet render depends on (besides the
# parsed song): the key, the voicing and the time signature.
_SHEET_SONG_INPUTS = ("key", "voicing", "time_signature_beats", "time_signature_unit")

# The chord-sheet viewmodel properties ChordSheetState mirrors (besides the
# rendered song, which bumps its revision).
_CHORD_SHEET_INPUTS = ("visible", "active_view", "available_views", "zoom", "current_index")

_PLAY_ACTIONS = {
    PlaybackStatus.IDLE: PlayAction.PLAY,
    PlaybackStatus.PLAYING: PlayAction.PAUSE,
    PlaybackStatus.PAUSED: PlayAction.RESUME,
}


def _common_prefix(a: str, b: str) -> int:
    """The length of the longest common prefix of ``a`` and ``b``."""
    n = min(len(a), len(b))
    i, step = 0, 256
    while i + step <= n and a[i:i + step] == b[i:i + step]:
        i += step
    while i < n and a[i] == b[i]:
        i += 1
    return i


def _beat_number(beat: Optional[float]) -> int:
    """The 1-based beat a chord starting at ``beat`` (beats from 1) is on; 0 if unknown."""
    if beat is None:
        return 0
    return max(1, math.floor(beat + 1e-9))


def _shift_offset(old: str, new: str, offset: int) -> int:
    """Where ``offset`` into ``old`` lands in ``new`` (one edited range assumed).

    The edit is the span between the common prefix and suffix. An offset at
    or after its end moves by the length difference; one inside it goes to
    the edit's start; one before it stays.
    """
    prefix = _common_prefix(old, new)
    limit = min(len(old), len(new)) - prefix
    suffix = _common_prefix(old[::-1][:limit], new[::-1][:limit]) if limit > 0 else 0
    old_end = len(old) - suffix
    if offset >= old_end:
        return offset + len(new) - len(old)
    return min(offset, prefix)


def _same_place(old: str, new: str, offset: int) -> int:
    """Where the cursor at ``offset`` into ``old`` goes in ``new`` when a
    command rewrote the lines in place (transpose, convert): the same line
    and column, or the end of that line when it got shorter."""
    line = old.count("\n", 0, offset)
    column = offset - (old.rfind("\n", 0, offset) + 1)
    starts = [0] + [i + 1 for i, c in enumerate(new) if c == "\n"]
    if line >= len(starts):
        return len(new)
    end = new.find("\n", starts[line])
    end = len(new) if end < 0 else end
    return min(starts[line] + column, end)


def _same_chord(source: Any, chord: Any) -> bool:
    """Whether a rendered chord's source token is ``chord`` of the text:
    the same span and the same name."""
    return (source is not None and source.start == chord.start
            and source.end == chord.end and source.chord == chord.chord)


def _same_pass(chords: Sequence[Any], a: int, b: int) -> bool:
    """Whether strip chords ``a`` and ``b`` of a loop-unrolled song are in
    the same pass: from one to the other the song never goes back in the
    text (a loop's next pass starts over at its first chord, an inner
    loop's too), so their source offsets only go up."""
    lo, hi = min(a, b), max(a, b)
    starts = [c.chord_info.start for c in chords[lo:hi + 1] if c.chord_info is not None]
    return all(x < y for x, y in zip(starts, starts[1:]))


def _label_names(parsed: Sequence[Any], before: Optional[int] = None) -> Tuple[str, ...]:
    """The valid labels of parsed directives in song order (only those
    starting before ``before``, if given)."""
    from chordnotepad.models.directive import DirectiveType

    return tuple(d.label for d in parsed
                 if d.type == DirectiveType.LABEL and d.is_valid and d.label
                 and (before is None or d.start < before))


def _number_texts(value: Any) -> Dict[str, str]:
    """``commit_settings``'s ``invalid_numbers``, checked."""
    if not isinstance(value, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in value.items()):
        raise ValueError(f"invalid_numbers must be an object of strings, not {value!r}")
    unknown = sorted(set(value) - set(NUMBER_SETTINGS))
    if unknown:
        raise ValueError(f"invalid_numbers names unknown settings: {unknown}")
    return dict(value)


def _command(method: F) -> F:
    """Run a public method as a session command (thread check, batched output)."""

    @functools.wraps(method)
    def wrapper(self: "AppSession", *args: Any, **kwargs: Any) -> Any:
        self._require_session_thread(method.__name__)
        with self._emitter.batch():
            return method(self, *args, **kwargs)

    return wrapper  # type: ignore[return-value]


class _PendingExport:
    """An export whose file the app saves after it is written (iOS): from the
    picked file until ``export_finished`` or a failure."""

    def __init__(self, ref: DocumentRef, kind: str) -> None:
        self.ref = ref
        self.kind = kind
        # The render's job, while it runs (MIDI and audio).
        self.job: Optional[Job] = None
        # Audio: the fraction rendered so far.
        self.progress: Optional[float] = 0.0 if kind == "audio" else None
        self.written = False


class _CapoAdvice:
    """The open Suggest Capo dialog: what it scores and what it shows."""

    def __init__(self, region: Optional[Tuple[int, int]], voicings: Tuple[MenuItem, ...],
                 voicing: str) -> None:
        self.region = region
        self.voicings = voicings
        self.voicing = voicing
        self.status = CAPO_COMPUTING
        self.message = ""
        self.rows: Tuple[CapoRow, ...] = ()
        # The text revision the rows are (being) scored for.
        self.revision = -1


class AppSession:
    """The application layer shared by the Tk and the mobile UIs."""

    def __init__(self, host: Host, *,
                 main_window_viewmodel: "MainWindowViewModel",
                 text_editor_viewmodel: "TextEditorViewModel",
                 chord_sheet_viewmodel: Optional["ChordSheetViewModel"] = None,
                 detection_delay_s: float = CHORD_DETECTION_DEBOUNCE_MS / 1000,
                 audio_failure_policy: Optional[AudioFailurePolicy] = None,
                 worker: Optional[BackgroundWorker] = None,
                 services: Optional["CoreServices"] = None,
                 platform: str = DESKTOP,
                 audio_export_worker: Optional[BackgroundWorker] = None,
                 export_temp_dir: Optional[str] = None) -> None:
        """Create the session. Nothing is delivered or scheduled until used.

        Args:
            host: Runs the session's callbacks and timers on the session thread.
            main_window_viewmodel: Keeps the document text, its modified flag,
                the open document and the notation preference (until those
                move here), does the document I/O through its store (which
                the session's recent list uses too), and runs playback.
            text_editor_viewmodel: The chord-detection component; only the
                session drives it.
            chord_sheet_viewmodel: The chord-sheet strip, fed the parsed song
                once the session is started and moved along by playback;
                None without a strip.
            detection_delay_s: How long typing must pause before the text is
                re-detected.
            audio_failure_policy: Decides which audio failures are reported;
                a new one (nothing reported yet) by default.
            worker: Runs the renders the user waits for (MIDI export,
                Suggest Capo) off the session thread; a new one on ``host``
                by default. Shut down with the session.
            services: The core services the viewmodels were built over
                (``session.bootstrap.create_session`` passes them). The
                dialog-scoped models (:meth:`settings_model`,
                :meth:`chord_identifier_model`), the settings commands and
                :meth:`save_config` need them; tests that don't use those
                leave them out.
            platform: ``desktop`` (Tk), ``android`` or ``desktop_qt``
                (``session.platform``): picks the variant of the texts that
                name gestures or menus, whether the playhead follows playback
                and taps (``TRACKS_PLAYHEAD``) and, on Android, the player's
                short status texts.
            audio_export_worker: Runs audio exports (a render and a synth
                run of up to a few seconds per song minute, then a copy),
                so a MIDI export or Suggest Capo doesn't wait behind one; a
                new one on ``host`` by default. Shut down with the session.
            export_temp_dir: Where an audio export renders its temp file;
                by default the cache folder (``services.appdata``), else the
                system's temp folder.

        Raises:
            ValueError: For an unknown platform.
        """
        self._platform = check_platform(platform)
        self._position_status_texts = POSITION_STATUS[self._platform]
        self._picker_creates_file = PICKER_CREATES_FILE[self._platform]
        self._saves_export_after_write = SAVES_EXPORT_AFTER_WRITE[self._platform]
        self._settings_type = values_type(self._platform)
        self._host = host
        self._emitter = Emitter()
        self._main = main_window_viewmodel
        self._detector = text_editor_viewmodel
        self._chord_sheet = chord_sheet_viewmodel
        self._services = services
        self._started = False
        self._detection_delay_s = detection_delay_s

        # The session's copy of the editor text, and its revision.
        self._text = self._main.current_text
        # The text the detected lines were found in (their offsets point
        # into it; the session's copy may have moved on since).
        self._detected_text = ""
        self._revision = 0
        self._client_token = 0
        self._detect_timer: Optional[Cancellable] = None
        self._spans: Tuple[Span, ...] = ()

        # The viewmodel replaces the whole text for open and new (and for the
        # transpose, convert and capo commands the session runs through it).
        # The undo policy of the resulting edit is the running command's.
        self._edit_undo = UndoPolicy.PLAIN
        # The view's cursor while a command rewrites the whole text (see
        # _cursor_kept); None: the cursor goes after the edit.
        self._kept_cursor: Optional[int] = None
        self._on_replaced = self._entry(self._on_text_replaced)
        self._main.observe("current_text", self._on_replaced)

        # Dialog-driven commands (insert directive, the document flows).
        self._flows = FlowRunner(self._emitter.emit)

        # Renders the user waits for run here; the outcome comes back as a
        # posted callback. A newer Suggest Capo scoring supersedes an older one.
        self._worker = worker if worker is not None else BackgroundWorker(host)
        self._capo_job: Optional[Job] = None
        # The open Suggest Capo dialog (CapoAdviceState), or None.
        self._capo: Optional[_CapoAdvice] = None
        # Audio export: its own worker, one export at a time. The job's
        # handle while one runs, and the folder its temp file goes in.
        self._audio_worker = (audio_export_worker if audio_export_worker is not None
                              else BackgroundWorker(host, name="AudioExport"))
        self._audio_job: Optional[Job] = None
        # Where the app saves an export after it is written (iOS): the
        # exports it hasn't finished with, by store id, oldest first
        # (ExportState shows the newest).
        self._exports: Dict[str, _PendingExport] = {}
        if export_temp_dir is None:
            export_temp_dir = (str(services.appdata.get_cache_dir()) if services is not None
                               else tempfile.gettempdir())
        self._export_temp_dir = export_temp_dir

        # Documents: the viewmodel reads and writes them through its store;
        # the session keeps the recent list there (the flows are its only
        # writer) and publishes the title.
        self._documents = self._main.documents
        self._on_document = self._entry(self._publish_document)
        self._main.observe("current_document", self._on_document)
        self._main.observe("is_modified", self._on_document)

        # Detection follows the notation preference.
        self._detector.set_notation(self._main.notation.value)
        self._on_notation = self._entry(self._on_notation_changed)
        self._main.observe("notation", self._on_notation)

        # The toolbar mirrors the viewmodel's tempo, key, time signature and
        # metronome, whoever changed them (a command, New/Open going back to
        # the defaults, a whole-song transpose), with the song's own
        # directives on top (see _publish_toolbar).
        self._on_toolbar_input = self._entry(self._on_toolbar_value)
        for name in _TOOLBAR_INPUTS:
            self._main.observe(name, self._on_toolbar_input)

        # The chord sheet re-renders when the parsed song, the key (roman
        # numerals), the voicing (fingerings, view gating) or the time
        # signature (the bars) changes. A time signature changed in the
        # player bar left the strip on the old bars (Tibi, 2026-11-15).
        self._on_song_input = self._entry(self._feed_chord_sheet)
        if self._chord_sheet is not None:
            self._detector.observe("detected_lines", self._on_song_input)
            for name in _SHEET_SONG_INPUTS:
                self._main.observe(name, self._on_song_input)

        # The editor font and the Voicing menu follow the viewmodel (the
        # Settings dialog changes them too, through apply_settings).
        self._on_editor_input = self._entry(self._publish_editor)
        self._main.observe("font_family", self._on_editor_input)
        self._main.observe("font_size", self._on_editor_input)
        self._main.observe("word_wrap", self._on_editor_input)
        self._on_voicing = self._entry(self._publish_voicing_menu)
        self._main.observe("voicing", self._on_voicing)
        self._on_voicing_used = self._entry(self._report_voicing_failure)
        self._main.observe("voicing", self._on_voicing_used)
        # A voicing, tempo, key or time-signature change while a song is
        # paused: it was rendered with the old values, so Play re-renders
        # from the paused chord.
        self._render_stale = False
        self._voicing_locked = False
        self._on_render_input = self._entry(self._on_render_input_changed)
        for name in _RENDER_INPUTS:
            self._main.observe(name, self._on_render_input)

        # The strip's own state (visibility, view, zoom, playhead) and a
        # revision that goes up with every song it rendered. What the op
        # buffer is packed from is kept as one tuple, replaced (never
        # mutated) on the session thread, so other threads can read it.
        self._sheet_revision = 0
        self._sheet_snapshot: Optional[Tuple[Any, str, float, Any, str]] = None
        # Whether the strip has had a playback ping since it was last cleared.
        self._sheet_pinged = False
        self._on_sheet_change = self._entry(self._publish_chord_sheet)
        self._on_sheet_song = self._entry(self._on_chord_sheet_song)
        if self._chord_sheet is not None:
            for name in _CHORD_SHEET_INPUTS:
                self._chord_sheet.observe(name, self._on_sheet_change)
            self._chord_sheet.observe("rendered_song", self._on_sheet_song)

        # The playhead: the start of the chord Play starts from (None: the
        # top). Kept on a chord across edits; on Android it also follows
        # playback and taps (TRACKS_PLAYHEAD).
        self._tracks_playhead = pick(TRACKS_PLAYHEAD, self._platform)
        self._stop_rewinds = pick(STOP_REWINDS, self._platform)
        self._playhead: Optional[int] = None
        # Which pass of a loop over the playhead's chord it is on (0: the
        # first): the n-th occurrence of that chord in the chord sheet's
        # loop-unrolled song. The text has one chord for every pass, so the
        # offset alone can't say; a seek on the timeline or the sheet and
        # playback's pings set it, everything else that moves the playhead
        # (and every edit) puts it back to 0. Only where the playhead
        # follows playback (TRACKS_PLAYHEAD) does it become anything but 0.
        self._playhead_pass = 0
        # PlaybackState.bar/beat from the top of the song (COUNTS_SONG_BARS).
        self._song_bars = pick(COUNTS_SONG_BARS, self._platform)
        # The timeline's sections, from the strip's song (PlaybackState.sections).
        self._sections: Tuple[TimelineSection, ...] = ()
        # Android's status line holds the playhead's position while idle; it
        # is refreshed only while the status still shows a position.
        self._position_status = False
        # The status reports what an edit command just did ("Transposed ...",
        # "Inserted ..."): the user's next change to the text (typing, or the
        # views' Undo and Redo, which reach set_text) makes it stale, so it
        # goes back to the idle status then.
        self._edit_status = False
        # Bars of chords seen in playback pings, by chord start, for the
        # idle position when the strip hasn't rendered (same text revision).
        self._ping_bars: Dict[int, Tuple[int, int]] = {}
        self._ping_bars_revision = -1
        # The position of the chord the last ping started (timeline_position).
        self._ping_position: Optional[TimelinePosition] = None
        self._playing_chord: Optional[str] = None
        # The name an untitled document takes when it is first saved.
        self._pending_name: Optional[str] = None
        # The id of a document opened without write access (Save asks for a
        # copy's location instead); None when the open one is writable.
        self._read_only_id: Optional[str] = None

        # The startup screen: decided by the first app_started (Android).
        self._startup_decided = False
        self._startup_screen = StartupScreen.NONE
        self._startup_today: Optional[str] = None

        # Playback: the viewmodel runs it, the session turns its transport
        # flags and progress pings into states.
        self._audio_policy = audio_failure_policy or AudioFailurePolicy()
        self._playback = PlaybackState(self._playback_status())
        # The tempo of the chord sounding (directives applied); None when
        # idle and before the first chord.
        self._effective_bpm: Optional[int] = None
        self._on_transport = self._entry(self._on_transport_changed)
        self._on_progress = self._entry(self._on_playback_event)
        self._on_render_error = self._entry(self._on_playback_error)
        self._main.observe("is_playing", self._on_transport)
        self._main.observe("is_paused", self._on_transport)
        self._main.observe("current_playback_event", self._on_progress)
        self._main.observe("playback_error", self._on_render_error)

        # The chord identifier (Android's screen; the desktop dialog keeps a
        # model of its own): created on first use, since it needs services.
        self._identifier_model: Optional["ChordIdentifierViewModel"] = None
        self._identifier_error: Optional[str] = None
        # Every identifier model handed out, so all of them show names in
        # the song's notation when it changes.
        self._identifier_models: "weakref.WeakSet[ChordIdentifierViewModel]" = weakref.WeakSet()
        self._on_identifier_notation = self._entry(self._respell_identifier)
        self._main.observe("notation", self._on_identifier_notation)
        # A Settings screen's working copy (Android), while one is open.
        self._settings_edit: Optional[SettingsEdit] = None
        self._staging: Optional[SettingsStaging] = None

        with self._emitter.batch():
            self._emitter.set_state(HighlightState(0, 0, ()))
            self._emitter.set_state(self._playback)
            self._emitter.set_state(StatusState(formatting.READY))
            self._publish_editor()
            self._publish_toolbar()
            self._publish_voicing_menu()
            self._publish_instrument_menu()
            self._publish_chord_sheet()
            self._publish_document()
            self._publish_recent()
            self._publish_song_defaults()
            self._emitter.set_state(INACTIVE_CAPO_ADVICE)
            if services is not None:
                # The screens that need the services (Android's identifier
                # and Settings).
                self._publish_identifier()
                self._publish_settings()
                self._emitter.set_state(INACTIVE_VOICING_EDITOR)
        if services is not None:
            # Several viewmodels write the config (the toolbar, the font,
            # Quick Start's preference), none notifies: re-read it at the
            # end of every command (an unchanged value is dropped).
            self._emitter.set_before_flush(self._publish_settings)

    # -- lifecycle ------------------------------------------------------------

    @_command
    def subscribe(self, listener: Listener) -> Cancellable:
        """Add a listener for the session's output.

        The listener first gets the current value of every state, then
        everything published after; it is only ever called on the session
        thread, between commands.

        Returns:
            A handle whose ``cancel()`` removes the listener.
        """
        return self._emitter.subscribe(listener)

    @_command
    def start(self) -> None:
        """Detect the current text, publish the result and seed the chord sheet.

        Call once the host can run timers (on desktop: after
        ``TkHost.attach``); the chord sheet is fed only from here on, because
        feeding it arms its debounce timer.
        """
        self._detect_now()
        # Started after detecting, so the strip is seeded exactly once.
        self._started = True
        self._feed_chord_sheet()
        self._report_unreadable_settings()
        self._report_unwritable_data_folder()
        self._report_voicing_failure()
        # An audio export's temp file left by a crash (a newer one may be
        # another window's export in progress).
        from chordnotepad.services.audio_export import remove_stale_temp_files
        remove_stale_temp_files(self._export_temp_dir)

    def _report_unreadable_settings(self) -> None:
        """Tell the user, once, that the settings file couldn't be read and
        the app started on the defaults (the file was kept aside), or that
        the settings can't be saved (``ConfigService.load_notice``)."""
        if self._services is None:
            return
        take = getattr(self._services.config, "take_load_notice", None)
        notice = take() if callable(take) else None
        if isinstance(notice, str) and notice:
            logger.warning("Settings notice: %s", notice)
            self._emitter.emit(UserError(formatting.SETTINGS_TITLE, notice))

    def _report_unwritable_data_folder(self) -> None:
        """Tell the user that the data folder (the log, recovery copies,
        export temp files) couldn't be created, so nothing is kept there.
        The settings' own folder is :meth:`_report_unreadable_settings`'s."""
        if self._services is None:
            return
        problem = getattr(self._services.appdata, "data_folder_problem", None)
        found = problem() if callable(problem) else None
        if isinstance(found, tuple):
            folder, error = found
            notice = formatting.data_folder_unwritable(folder, error)
            logger.warning("Data folder notice: %s", notice)
            self._emitter.emit(UserError(formatting.DATA_FOLDER_TITLE, notice))

    def shutdown(self) -> None:
        """Cancel pending work and stop observing; drops every listener."""
        self._started = False
        self._cancel_detection()
        self._flows.cancel()
        # Outcomes still on their way are dropped (an export not written yet
        # is lost; the app is closing). A running audio export stops and
        # deletes its temp file.
        self._worker.shutdown()
        self._audio_worker.shutdown()
        if self._audio_job is not None:
            # A moment for it to stop and delete its temp file (it checks
            # between blocks); one that doesn't is removed at a later start.
            if self._audio_worker.join(AUDIO_EXPORT_STOP_WAIT_S):
                logger.info("Stopped the running audio export")
            else:
                logger.warning("The audio export didn't stop within %.0f s; its temp file "
                               "is removed at a later start", AUDIO_EXPORT_STOP_WAIT_S)
        self._audio_job = None
        self._main.unobserve("current_text", self._on_replaced)
        self._main.unobserve("current_document", self._on_document)
        self._main.unobserve("is_modified", self._on_document)
        self._main.unobserve("notation", self._on_notation)
        self._main.unobserve("notation", self._on_identifier_notation)
        for name in _TOOLBAR_INPUTS:
            self._main.unobserve(name, self._on_toolbar_input)
        self._main.unobserve("font_family", self._on_editor_input)
        self._main.unobserve("font_size", self._on_editor_input)
        self._main.unobserve("word_wrap", self._on_editor_input)
        self._main.unobserve("voicing", self._on_voicing)
        self._main.unobserve("voicing", self._on_voicing_used)
        for name in _RENDER_INPUTS:
            self._main.unobserve(name, self._on_render_input)
        if self._chord_sheet is not None:
            for name in _CHORD_SHEET_INPUTS:
                self._chord_sheet.unobserve(name, self._on_sheet_change)
            self._chord_sheet.unobserve("rendered_song", self._on_sheet_song)
        self._detector.unobserve("detected_lines", self._on_song_input)
        for name in _SHEET_SONG_INPUTS:
            self._main.unobserve(name, self._on_song_input)
        self._main.unobserve("is_playing", self._on_transport)
        self._main.unobserve("is_paused", self._on_transport)
        self._main.unobserve("current_playback_event", self._on_progress)
        self._main.unobserve("playback_error", self._on_render_error)
        # The session is the viewmodels' only observer; drop whatever is
        # left (the Tk chord-sheet panel observes the strip for repaints).
        self._main.clear_observers()
        if self._chord_sheet is not None:
            self._chord_sheet.clear_observers()
        self._emitter.close()

    # -- editing ----------------------------------------------------------------

    @_command
    def set_text(self, text: str, client_token: int = 0) -> None:
        """The user changed the text; re-detect once typing pauses.

        Several lines put into an empty document at once (a pasted song)
        switch it to the notation their chords are written in, as Open does,
        unless the notation was switched by hand.

        Args:
            text: The editor's whole text.
            client_token: An opaque number the view picks (e.g. its own edit
                counter); it comes back in the :class:`HighlightState` for this
                text.
        """
        if text == self._text:
            if client_token != self._client_token:
                self._client_token = client_token
                if self._detect_timer is None:
                    # The spans are current; re-send them under the new token.
                    self._emitter.set_state(
                        HighlightState(self._revision, client_token, self._spans))
            return
        pasted_song = not self._text.strip() and "\n" in text.strip()
        self._replace_mirror(text, client_token)
        if self._edit_status:
            self._set_idle_status()
        if pasted_song and not self._main.notation_chosen:
            self._main.notation_from_text(text)
        self._arm_detection()

    @_command
    def insert_text(self, at: int, text: str) -> None:
        """Insert ``text`` at offset ``at`` and re-detect immediately.

        For inserts that don't come from typing (the chord identifier). The
        views get it as a plain :class:`TextEdited` with the cursor after the
        inserted text. Refused (logged, nothing changes) while a song plays
        or is paused, like every programmatic edit.

        Raises:
            ValueError: If ``at`` is outside the text.
        """
        if not 0 <= at <= len(self._text):
            raise ValueError(f"insert offset {at} outside the text (length {len(self._text)})")
        if not self._edits_allowed("insert"):
            return
        self._splice(at, at, text)

    @_command
    def insert_chord(self, at: int, chord: str) -> None:
        """Insert ``chord`` and a space at offset ``at`` (the chord identifier).

        Right after a chord or a word (``F|``), a space goes in front too, so
        the new chord doesn't join it (``F G7``, not ``FG7``).

        Like :meth:`insert_text`, and says "Inserted chord: X" in the status
        line when it went in (refused while a song plays or is paused).

        Raises:
            ValueError: If ``at`` is outside the text.
        """
        if not 0 <= at <= len(self._text):
            raise ValueError(f"insert offset {at} outside the text (length {len(self._text)})")
        if not self._edits_allowed("insert chord"):
            return
        self._splice(at, at, self._spaced_before(at, chord) + " ")
        self._set_edit_status(formatting.inserted_chord_status(chord))

    @_command
    def transpose(self, semitones: int, selection: Selection = None,
                  cursor: Optional[int] = None) -> None:
        """Transpose the chords (and key directives) by ``semitones``.

        One undo step in the views. A whole-song transpose also shifts the
        toolbar key, so roman numerals keep sounding the same. With nothing
        to move in the song's notation nothing changes, not even the key,
        and the status says so.

        Args:
            semitones: Positive is up; 0 does nothing.
            selection: ``(start, end)`` to transpose only the chords that
                overlap it; None (or an empty range) for the whole song.
            cursor: The view's cursor. The edit puts it back on the same
                line and column (the nearest one if the line got shorter).
                Without it, the cursor goes to the start of the first line
                that changed (the selection's end, for a selection).

        Raises:
            ValueError: If the selection or the cursor is outside the text.
        """
        if semitones == 0 or not self._edits_allowed("transpose"):
            return
        region = self._region(selection)
        if cursor is None and region is not None:
            cursor = region[1]
        with self._undo_policy(UndoPolicy.GROUP), self._cursor_kept(cursor):
            moved = self._main.transpose(semitones, region)
        if moved:
            self._set_edit_status(formatting.transposed_status(semitones, region is not None))
        else:
            # Nothing in the song's notation (Do selected over C G Am F):
            # the text and the key stay, and the status says why.
            self._set_edit_status(formatting.nothing_to_transpose_status(
                self._main.notation.value, region is not None))

    @_command
    def convert_notation(self, target: str, cursor: Optional[int] = None) -> None:
        """Rewrite the chords in ``target`` notation and switch detection to it.

        When the text has no chords in the other notation nothing changes
        (text, notation, modified flag) and the status says so.

        Args:
            target: ``american`` or ``european``.
            cursor: The view's cursor, kept on its line and column as by
                :meth:`transpose`.

        Raises:
            ValueError: For any other notation, or a cursor outside the text.
        """
        notation = Notation(target)
        if not self._edits_allowed("convert"):
            return
        source = Notation.EUROPEAN if notation is Notation.AMERICAN else Notation.AMERICAN
        # The detector's lines can be reused when they are of the current
        # text in the source notation; otherwise the converter parses.
        lines = None
        if self._detect_timer is None and self._detector.current_notation == source.value:
            lines = self._detector.detected_lines or None
        with self._cursor_kept(cursor):
            if notation is Notation.AMERICAN:
                converted = self._main.convert_text_to_american(lines)
            else:
                converted = self._main.convert_text_to_european(lines)
        if converted:
            self._set_edit_status(formatting.converted_status(notation.value))
        else:
            # Nothing in the source notation (e.g. Android's Convert on a
            # solfège song with the AB switch on): say so, change nothing.
            self._set_edit_status(formatting.nothing_to_convert_status(source.value))

    @_command
    def request_insert_directive(self, kind: str, at: int) -> None:
        """Ask the view for a directive's fields, then insert it at ``at``.

        Emits :class:`InsertDirectiveRequest`; ``respond`` with the fields
        inserts the directive (and a space; one in front too right after a
        chord or a word) as a plain edit, or emits a
        :class:`UserError` if they don't validate. Refused at answer time
        while a song plays.

        Args:
            kind: ``bpm``, ``time``, ``key``, ``label``, ``loop`` or ``capo``.
            at: Where to insert (the cursor), in code points.

        Raises:
            ValueError: For an unknown kind, or ``at`` outside the text.
        """
        kind = directives.DirectiveKind(kind).value
        if not 0 <= at <= len(self._text):
            raise ValueError(f"insert offset {at} outside the text (length {len(self._text)})")
        self._flows.start(self._insert_directive_flow(kind, at))

    # -- the Directives palette and the ▾ pickers (Qt desktop) -----------------------

    @_command
    def insert_snippet(self, offset: int, text: str, snap: bool = False) -> None:
        """Insert a palette snippet at ``offset``, as one undo step, and select
        its value (``TextEdited.anchor``: a directive's value, a comment's
        words), so typing or the ▾ picker replaces it.

        The template is made valid where it goes first
        (:func:`session.snippets.fill_snippet`: a key in the song's notation,
        a label the song doesn't have, a loop to a label above it), and every
        directive in it is checked like the Insert dialogs' values
        (``check_directive``) and must parse as valid there; if one doesn't,
        nothing is inserted and a :class:`UserError` says why. A space goes in
        front when the character before isn't whitespace, and after when the
        one after isn't. Refused while a song plays or is paused.

        Args:
            offset: Where (the caret, or where it was dropped).
            text: The snippet (``Snippet.text``), or any text.
            snap: Move ``offset`` out of the middle of a directive, word or
                chord to its nearer edge first (a drop,
                :func:`session.snippets.drop_offset`).

        Raises:
            ValueError: If ``offset`` is outside the text or ``text`` is empty.
        """
        offset = int(offset)
        if not 0 <= offset <= len(self._text):
            raise ValueError(f"insert offset {offset} outside the text (length {len(self._text)})")
        if not isinstance(text, str) or not text:
            raise ValueError("insert_snippet needs some text")
        if not self._edits_allowed("insert snippet"):
            return
        if snap:
            offset = snippets.drop_offset(self._text, offset)
        parsed = self._parsed_directives(self._text)
        filled = snippets.fill_snippet(
            text, notation=self._main.notation.value, labels=_label_names(parsed),
            labels_above=_label_names(parsed, before=offset))
        before = " " if offset > 0 and not self._text[offset - 1].isspace() else ""
        after = " " if offset < len(self._text) and not self._text[offset].isspace() else ""
        inserted = before + filled + after
        start = offset + len(before)
        problem = (self._directive_value_problem(filled, own_label=None)
                   or self._parse_problem(self._text[:offset] + inserted + self._text[offset:],
                                          start, start + len(filled)))
        if problem is not None:
            self._emitter.emit(UserError(problem[0], problem[1]))
            return
        selection = snippets.select_range(filled)
        if selection is None:
            cursor, anchor = start + len(filled), None
        else:
            anchor, cursor = start + selection[0], start + selection[1]
        self._splice(offset, offset, inserted, UndoPolicy.GROUP, cursor=cursor, anchor=anchor)
        self._set_edit_status(formatting.inserted_status(filled))

    @_command
    def replace_directive_value(self, span: Tuple[int, int], value: str) -> None:
        """Give the directive at ``span`` a new value (a ▾ picker's pick), as
        one undo step; the keyword and spacing stay as typed, the cursor goes
        after the directive.

        The value is checked like the Insert dialogs' values (``check_directive``,
        in the song's notation and against the song's other labels) and the
        directive must parse as valid with it; if not, nothing changes and a
        :class:`UserError` says why. Refused while a song plays or is paused.

        Args:
            span: ``(start, end)`` of the whole directive, ``{`` to ``}``
                (``DirectivePicker.start``/``end``, ``DirectiveHint``).
            value: The new value (``3/4``, ``Db``, ``chorus 3``, ``+10``).

        Raises:
            ValueError: If ``span`` isn't one directive of the text, its
                keyword isn't a directive's, or ``value`` is empty or holds
                a brace or a newline.
        """
        if span is None:
            raise ValueError("replace_directive_value needs the directive's span")
        start, end = (int(x) for x in span)
        if not 0 <= start < end <= len(self._text):
            raise ValueError(f"span {start}-{end} outside the text (length {len(self._text)})")
        parts = snippets.split_directive(self._text[start:end])
        kind = directives.KIND_OF_KEYWORD.get(parts[0].lower()) if parts else None
        if parts is None or kind is None:
            raise ValueError(f"no directive at {start}-{end}: {self._text[start:end]!r}")
        value = str(value).strip()
        if not value or any(c in value for c in "{}\n"):
            raise ValueError(f"not a directive value: {value!r}")
        if not self._edits_allowed("replace directive value"):
            return
        _, value_start, value_end = parts
        value_start, value_end = start + value_start, start + value_end
        old_value = self._text[value_start:value_end]
        directive = self._text[start:value_start] + value + self._text[value_end:end]
        problem = (self._directive_value_problem(
                        directive, own_label=old_value if kind == "label" else None)
                   or self._parse_problem(
                        self._text[:start] + directive + self._text[end:],
                        start, start + len(directive)))
        if problem is not None:
            self._emitter.emit(UserError(problem[0], problem[1]))
            return
        self._splice(value_start, value_end, value, UndoPolicy.GROUP,
                     cursor=start + len(directive))

    # -- the text editor's operations (the Qt desktop's Edit menu and find bar) ------
    # Each is one undo step (a GROUP edit) with the selection text_ops says,
    # refused while a song plays or is paused. Selections come as (anchor,
    # cursor): where the selection started and where the caret is.

    @_command
    def replace_match(self, span: Tuple[int, int], query: str, replacement: str,
                      match_case: bool = False, whole_word: bool = False) -> None:
        """Replace the find match at ``span`` with ``replacement`` (the find
        bar's Replace), the cursor after it. Nothing happens when ``span``
        is no longer a match of ``query`` (the text changed meanwhile).

        Raises:
            ValueError: If ``span`` is outside the text.
        """
        start, end = self._checked_span(span)
        if not self._edits_allowed("replace"):
            return
        op = text_ops.replace_match(self._text, (start, end), str(query), str(replacement),
                                    match_case, whole_word)
        if op is None:
            logger.info("Not replacing %d-%d: no longer a match of %r", start, end, query)
            return
        self._apply_text_op(op)

    @_command
    def replace_all(self, query: str, replacement: str, match_case: bool = False,
                    whole_word: bool = False, cursor: Optional[int] = None) -> None:
        """Replace every match of ``query`` (the find bar's Replace all), as
        one undo step; the status says how many. ``cursor`` (the view's)
        stays where it was in the text around the matches.

        Raises:
            ValueError: If ``cursor`` is outside the text.
        """
        cursor = self._checked_offset(0 if cursor is None else cursor)
        if not self._edits_allowed("replace all"):
            return
        op, count = text_ops.replace_all(self._text, str(query), str(replacement),
                                         match_case, whole_word, cursor)
        if op is None:
            self._set_status(formatting.no_matches_status(str(query)))
            return
        self._apply_text_op(op)
        self._set_edit_status(formatting.replaced_status(count))

    @_command
    def duplicate_lines(self, anchor: int, cursor: int) -> None:
        """Duplicate the selection, or the caret's line without one (Ctrl+D)."""
        self._line_op("duplicate", text_ops.duplicate, anchor, cursor)

    @_command
    def move_lines(self, anchor: int, cursor: int, offset: int) -> None:
        """Move the lines the selection touches up (``offset`` -1) or down (+1)."""
        if int(offset) not in (-1, 1):
            raise ValueError(f"move_lines offset must be -1 or 1, not {offset}")
        self._line_op("move lines", lambda t, a, c: text_ops.move_lines(t, a, c, int(offset)),
                      anchor, cursor)

    @_command
    def delete_lines(self, anchor: int, cursor: int) -> None:
        """Delete the lines the selection touches (Ctrl+Shift+K)."""
        self._line_op("delete lines", text_ops.delete_lines, anchor, cursor)

    @_command
    def toggle_comment(self, anchor: int, cursor: int) -> None:
        """Comment the lines the selection touches with ``// ``, or uncomment
        them when they all are comments (Ctrl+/)."""
        self._line_op("toggle comment", text_ops.toggle_comment, anchor, cursor)

    @_command
    def indent_lines(self, anchor: int, cursor: int, outdent: bool = False) -> None:
        """Indent the lines the selection touches with a tab, or unindent
        them (Tab and Shift+Tab over several lines)."""
        self._line_op("indent", lambda t, a, c: text_ops.indent_lines(t, a, c, bool(outdent)),
                      anchor, cursor)

    def _line_op(self, what: str, make: Callable[[str, int, int], Optional[text_ops.TextOp]],
                 anchor: int, cursor: int) -> None:
        anchor, cursor = self._checked_offset(anchor), self._checked_offset(cursor)
        if not self._edits_allowed(what):
            return
        op = make(self._text, anchor, cursor)
        if op is not None:
            self._apply_text_op(op)

    def _apply_text_op(self, op: "text_ops.TextOp") -> None:
        self._splice(op.start, op.end, op.replacement, UndoPolicy.GROUP, cursor=op.cursor,
                     anchor=None if op.anchor == op.cursor else op.anchor)

    def _checked_offset(self, offset: int) -> int:
        offset = int(offset)
        if not 0 <= offset <= len(self._text):
            raise ValueError(f"offset {offset} outside the text (length {len(self._text)})")
        return offset

    def _checked_span(self, span: Tuple[int, int]) -> Tuple[int, int]:
        if span is None:
            raise ValueError("a span is needed")
        start, end = (int(x) for x in span)
        if not 0 <= start <= end <= len(self._text):
            raise ValueError(f"span {start}-{end} outside the text (length {len(self._text)})")
        return start, end

    def picker_at(self, offset: int) -> Optional[DirectivePicker]:
        """The ▾ picker for the directive at ``offset`` (inside it, or just
        after its ``}``), or None when there is no directive with a picker
        there (or it is in a comment). Cheap enough for every caret move.
        """
        offset = int(offset)
        for d in self._parsed_directives(self._text):
            if not d.start <= offset <= d.end:
                continue
            parts = snippets.split_directive(self._text[d.start:d.end])
            kind = pickers.KIND_OF_KEYWORD.get(parts[0].lower()) if parts else None
            if kind is None:
                return None
            _, value_start, value_end = parts
            current = self._text[d.start + value_start:d.start + value_end]
            labels = _label_names(self._parsed_directives(self._text), before=d.start)
            context = pickers.PickerContext(self._main.notation.value, labels, current)
            return DirectivePicker(kind, d.start, d.end, d.start + value_start,
                                   d.start + value_end, pickers.picker_options(kind, context))
        return None

    def _parsed_directives(self, text: str) -> list:
        """The directives of ``text``: the last detection's when it is of this
        text, else parsed afresh (a fraction of a millisecond)."""
        if text == self._text and self._detected_text == self._text:
            return [d for line in self._detector.detected_lines for d in line.directives]
        from chordnotepad.services.song_parser_service import SongParserService
        return SongParserService().parse_directives(text)

    def _directive_value_problem(self, text: str,
                                 own_label: Optional[str]) -> Optional[Tuple[str, str]]:
        """Why a single directive (``text``) can't go in, as ``(title,
        message)`` from ``check_directive``; None for other text or when it
        is fine. ``own_label``: the label being renamed (not a clash)."""
        parts = snippets.split_directive(text)
        if parts is None:
            return None
        keyword, value_start, value_end = parts
        kind = directives.KIND_OF_KEYWORD.get(keyword.lower())
        if kind is None:
            return None
        labels = list(_label_names(self._parsed_directives(self._text)))
        if own_label is not None and own_label in labels:
            labels.remove(own_label)
        problem = directives.check_directive(
            kind, directives.directive_fields(kind, text[value_start:value_end]),
            existing_labels=labels, notation=self._main.notation.value)
        return None if problem is None else (problem.title, problem.message)

    def _parse_problem(self, text: str, start: int, end: int) -> Optional[Tuple[str, str]]:
        """Why a directive in ``[start, end)`` of ``text`` (the text after the
        edit) would be invalid there (a loop to a label below it...), or None."""
        for d in self._parsed_directives(text):
            if start <= d.start and d.end <= end and not d.is_valid:
                return directives.INVALID_INPUT, d.message or "This directive isn't valid here."
        return None

    @_command
    def write_song_defaults(self) -> None:
        """Write the starting values the song doesn't set into its top.

        Inserts the missing ``{bpm}``, ``{time}`` and ``{key}`` directives
        (:class:`SongDefaultsState`'s values; no key directive without a key)
        as one line at the top, one undo step, highlighted at once. Refused
        while a song plays. While paused, the paused song is dropped (the
        edit moves its chords) and the playhead stays on the chord it was
        paused on, so Play starts there.
        """
        status = self._playback_status()
        if status is PlaybackStatus.PLAYING:
            logger.info("Ignoring write song defaults while a song is playing")
            return
        state = self._song_defaults()
        missing = song_defaults.missing_directives(state)
        if not missing:
            self._set_status(formatting.NOTHING_TO_WRITE_STATUS)
            return
        if status is PlaybackStatus.PAUSED:
            span = self._playback.playing_span
            paused_on = span.start if span is not None else self._playhead
            logger.info("Writing song defaults while paused: stopping")
            self._main.stop_playback()
            # The edit below carries the playhead along with its chord.
            self._move_playhead(paused_on)
        text = " ".join(missing)
        self._splice(0, 0, text + "\n", UndoPolicy.GROUP)
        self._set_edit_status(formatting.inserted_status(text))

    # -- Suggest Capo (CapoAdviceState) ------------------------------------------

    @_command
    def capo_advice_open(self, selection: Selection = None) -> None:
        """Open the Suggest Capo dialog and start scoring the capo positions.

        The dialog (:class:`CapoAdviceState`) scores the selection's chords
        (or the whole song's) on the background worker for the active
        fretboard voicing (standard guitar when the active voicing isn't
        one): ``computing`` meanwhile, then the ranked rows. Opening it
        again starts over. It opens while a song plays too; only Apply
        waits for the song to stop.

        Args:
            selection: ``(start, end)`` to score only the chords that overlap
                it; None (or an empty range) for the whole song.

        Raises:
            ValueError: If the selection is outside the text.
        """
        region = self._region(selection)
        options = tuple(MenuItem(label, value)
                        for label, value in self._main.capo_voicing_options())
        values = [o.value for o in options]
        default = self._main.default_capo_voicing()
        if default not in values:
            default = values[0] if values else ""
        self._capo = _CapoAdvice(region, options, default)
        self._score_capos()

    @_command
    def capo_advice_voicing(self, voicing: str) -> None:
        """Score the open Suggest Capo dialog's capos for another voicing.

        Args:
            voicing: A value of ``CapoAdviceState.voicings``. Anything else,
                or no open dialog, is ignored.
        """
        dialog = self._capo
        if dialog is None or voicing not in [o.value for o in dialog.voicings]:
            logger.info("Ignoring capo voicing %r: no dialog or not one of its voicings", voicing)
            return
        dialog.voicing = voicing
        self._score_capos()

    @_command
    def capo_advice_apply(self, capo: int) -> None:
        """Put the chosen row's capo in the song and close the dialog.

        Inserts ``{capo: N}`` at the start of the selection's line (the top
        without one), or rewrites the ``{capo}`` already there before the
        first chord, as one undo step. Choosing the capo already in force
        changes nothing; "No capo" with a capo in force writes
        ``{capo: 0}``. Refused while a song plays or is paused
        (``CapoAdviceState.playing``; :class:`EditRefused`). When the text
        changed since the rows were scored, they are scored again and
        nothing is inserted yet.

        Args:
            capo: A row's ``capo``. Ignored when no dialog is open, the rows
                aren't in yet, or no row has it.
        """
        dialog = self._capo
        capo = int(capo)
        if (dialog is None or dialog.status != CAPO_READY
                or capo not in [row.capo for row in dialog.rows]):
            logger.info("Ignoring capo apply %r: no dialog, not scored, or not a row", capo)
            return
        if not self._edits_allowed("apply capo"):
            return
        if dialog.revision != self._revision:
            logger.info("The text changed since the capos were scored; scoring again")
            self._score_capos()
            return
        region = dialog.region
        if capo != self._main.current_capo(region):
            with self._undo_policy(UndoPolicy.GROUP):
                self._main.insert_capo(capo, region)
            recommended = next(row.recommended for row in dialog.rows if row.capo == capo)
            if capo and recommended:
                label = next(o.label for o in dialog.voicings if o.value == dialog.voicing)
                self._set_edit_status(formatting.capo_suggested_status(capo, region is not None, label))
            else:
                self._set_edit_status(formatting.inserted_status(f"{{capo: {capo}}}"))
        self._close_capo_advice()

    @_command
    def capo_advice_close(self) -> None:
        """Close the Suggest Capo dialog without changing the song (Cancel).

        A scoring still running is called off.
        """
        self._close_capo_advice()

    @_command
    def respond(self, request_id: int, value: object) -> None:
        """Answer a request the session emitted.

        Args:
            request_id: The request's ``request_id``.
            value: The answer (see each request type); None cancels.
                Answers to a request that is no longer pending are ignored.
        """
        self._flows.respond(request_id, value)

    @_command
    def restore_draft(self, text: str, document: Optional[DocumentRef], modified: bool,
                      read_only: bool = False) -> None:
        """Put back the editor a killed process had (Android draft restore).

        The text replaces the session's as a ``reset`` edit (a fresh undo
        history), ``document`` becomes the open document without being
        read (its saved content may differ from the draft) and the modified
        flag is set as given. A pending request is dropped. Refused while a
        song plays, like every programmatic edit.

        Args:
            text: The draft text.
            document: The document it belongs to, or None for a new one.
            modified: Whether the draft has unsaved changes.
            read_only: The document was open read-only
                (``DocumentState.read_only``).

        Raises:
            TypeError: If ``document`` isn't a DocumentRef or None.
        """
        document = self._as_ref(document)
        if not self._edits_allowed("restore draft"):
            return
        self._flows.cancel()
        self._close_capo_advice()
        self._pending_name = None
        self._read_only_id = document.id if document is not None and read_only else None
        revision = self._revision
        with self._undo_policy(UndoPolicy.RESET):
            self._main.restore_document(str(text), document, bool(modified))
        self._publish_document()
        if self._revision == revision:
            # Same text as the session's: still a new undo history in the views.
            self._splice(0, len(self._text), self._text, UndoPolicy.RESET)

    @_command
    def open_recovered(self, text: str, document: Optional[DocumentRef],
                       name: Optional[str] = None) -> None:
        """Open a recovery copy (the Qt desktop's File > Backups).

        Asks about unsaved changes first, like Open. The text then replaces
        the editor's as a ``reset`` edit and the document is modified,
        bound to ``document`` without reading it (Save writes there), or
        untitled. A song playing or paused stops. The status says
        "Recovered: <name>". The recent list doesn't change.

        Args:
            text: The copy's text.
            document: The document it was a copy of, or None for a song that
                was never saved.
            name: An untitled song's name (from Rename), which Save then
                suggests; ignored with a ``document``.

        Raises:
            TypeError: If ``document`` isn't a DocumentRef or None.
        """
        document = self._as_ref(document)
        self._flows.start(self._recover_flow(str(text), document,
                                             str(name) if name else None))

    @_command
    def report_unexpected(self, message: str, context: Optional[str] = None) -> None:
        """Emit an :class:`UnexpectedError` (for hosts whose error handler
        reports through the session, and for the bridge's own failures)."""
        self._emitter.emit(UnexpectedError(str(message), context))

    @_command
    def save_config(self) -> None:
        """Write the settings to disk now (Android: when the app leaves the
        screen, as the process may be killed afterwards).

        Raises:
            RuntimeError: If the session was built without services.
            ConfigurationError: If the config can't be written.
        """
        self._require_services("saving the config").config.save_config()

    @_command
    def suspend_audio(self) -> None:
        """Release the audio output (Android: the app left the screen).

        Does nothing while a song is playing or rendering. The next play,
        tap or audition reopens the output lazily.
        """
        released = self._require_services("suspending the audio").playback.suspend_audio()
        logger.info("Audio output suspended" if released else "Audio output left open")

    @_command
    def resume_audio(self) -> None:
        """Reopen the audio output released by :meth:`suspend_audio`.

        A failure isn't reported here; the next play reports it.
        """
        reopened = self._require_services("resuming the audio").playback.resume_audio()
        if not reopened:
            logger.warning("The audio output could not be reopened")

    # -- documents ----------------------------------------------------------------
    #
    # Each command is a flow (see session.flows): the unsaved-changes question
    # is a ConfirmDiscardRequest, file pickers are PickDocumentRequests the
    # view answers with a DocumentRef. Send the editor's text with set_text
    # first, so the modified flag and what gets saved are current. Starting
    # one while another flow waits for an answer closes that one.

    @_command
    def new_document(self) -> None:
        """Start a new, empty document.

        Asks about unsaved changes first. A song playing or paused stops.
        The text is cleared with a plain edit (Undo brings the old text
        back, as it always has).
        """
        self._flows.start(self._new_flow())

    @_command
    def open_document(self, ref: Optional[DocumentRef] = None, read_only: bool = False) -> None:
        """Open a document: ``ref``, or one the user picks.

        Asks about unsaved changes first, then (without ``ref``) emits a
        :class:`PickDocumentRequest` in ``open`` mode. The opened text
        replaces the editor's with a ``reset`` edit (the undo history starts
        over) and its first tempo, key and time-signature directives set the
        toolbar. A song playing or paused stops, so Play starts the new one
        at its first chord. A failure is a :class:`UserError` (the song
        playing goes on).

        Args:
            ref: The document, or None to ask for one.
            read_only: ``ref`` can be read but not written (Android: a file
                another app opened with a read-only grant). Save then runs
                Save As. Ignored without ``ref``.

        Raises:
            TypeError: If ``ref`` isn't a DocumentRef.
        """
        ref = self._as_ref(ref)
        self._flows.start(self._open_flow(ref, bool(read_only) and ref is not None))

    @_command
    def open_recent(self, ref: DocumentRef) -> None:
        """Open an entry of :class:`RecentDocumentsState` (like :meth:`open_document`).

        Raises:
            TypeError: If ``ref`` isn't a DocumentRef.
        """
        ref = self._as_ref(ref)
        if ref is None:
            raise TypeError("open_recent needs a DocumentRef")
        self._flows.start(self._open_flow(ref))

    @_command
    def save(self) -> None:
        """Save the document; one that was never saved, or that was opened
        read-only, asks where to save first (Save As)."""
        self._flows.start(self._as_flow(self._save_flow()))

    @_command
    def save_as(self, name: Optional[str] = None) -> None:
        """Save the document under a name the user picks (it becomes the open document).

        The picker suggests the document's name; for an untitled song the
        name it was given with Rename, else its first lyric line with
        ``.txt`` (``session.song_name``), else ``Untitled.txt``.

        Args:
            name: The name to suggest instead of the document's, as typed
                (without the extension; the document's, or ``.txt``, is
                added): Android's way out of a :class:`RenameFailed`.

        Raises:
            ValueError: If ``name`` isn't a valid document name.
        """
        suggested = None
        if name is not None:
            problem = self._name_problem(name)
            if problem is not None:
                raise ValueError(problem)
            suggested = self._with_extension(name)
        self._flows.start(self._as_flow(self._save_as_flow(suggested)))

    @_command
    def rename_document(self, name: str) -> None:
        """Rename the open document to ``name`` (the title's Rename dialog).

        ``name`` is typed without the extension; the document's own is kept
        (``.txt`` for an untitled one), and a name that already ends with it
        isn't doubled. The document is renamed where it is
        (``DocumentStore.rename``); it stays open under the new ref, the
        recent list and :class:`DocumentState` follow and the status says
        "Renamed to X". An untitled document only takes the name: Save
        suggests it, and the title shows it. A name that isn't valid, or a
        storage that refuses (a name in use, no rename support), emits
        :class:`RenameFailed`; nothing changes then.
        """
        name = str(name)
        problem = self._name_problem(name)
        if problem is not None:
            self._emitter.emit(RenameFailed(name, problem, False))
            return
        display_name = self._with_extension(name)
        current = self._main.current_document
        if current is None:
            self._pending_name = display_name
            self._publish_document()
            self._set_status(formatting.renamed_status(display_name))
            return
        if display_name == current.display_name:
            return
        try:
            renamed = self._documents.rename(current, display_name)
        except RenameNotSupported as e:
            logger.info("Rename refused by the storage: %s", e)
            self._emitter.emit(RenameFailed(name, str(e), True))
            return
        except FileOperationError as e:
            logger.warning("Rename failed: %s", e)
            self._emitter.emit(RenameFailed(name, str(e), True))
            return
        if self._read_only_id == current.id:
            self._read_only_id = renamed.id
        self._main.document_renamed(renamed)
        self._remember(renamed)
        self._set_status(formatting.renamed_status(renamed.display_name))

    @_command
    def export_midi(self) -> None:
        """Render the song and write it as a MIDI file the user picks.

        Suggests ``<document name>.mid``; for an untitled song the name it
        was given with Rename, else its first lyric line
        (``session.song_name``), else ``Untitled.mid``. The song as it is
        when the user picks the file is rendered on the background worker
        ("Exporting MIDI: ..." meanwhile) and written when the render
        arrives. Exports don't join the recent list and don't change the
        open document. A failure (no chords, a render or write error) is a
        :class:`UserError`.
        """
        self._flows.start(self._export_flow())

    @_command
    def export_audio(self) -> None:
        """Render the song as Play sounds it and write it as a WAV file the
        user picks.

        Suggests ``<document name>.wav`` (named as :meth:`export_midi`
        names its file). The whole song, from the top with its repeats, at
        the voicing, instrument, music volume, metronome (on or off) and
        speed multiplier Play uses now, is rendered on the audio export's
        worker; the status line counts the percentage ("Exporting audio…
        40%") and then says where it went. One export at a time: another
        while one runs is refused before the picker (an Android picker makes
        the file). A failure (no chords, a render, synth or write error) is
        a :class:`UserError`.
        """
        self._flows.start(self._audio_export_flow())

    @_command
    def export_pdf(self, page: str) -> None:
        """Write the song's text as a PDF file the user picks.

        Suggests ``<document name>.pdf`` (named as :meth:`export_midi`
        names its file). The text prints as it is, each directive as a
        dimmer label, with the song's name on top of every page and the page
        numbers at the bottom (:mod:`session.print_layout`). A song without
        chords exports too. The session lays the pages out from the text as
        it is when the file is picked; the front end paints and writes them
        (:class:`PaintPdfRequest`).

        Args:
            page: ``a4`` or ``letter`` (the front end's locale,
                :func:`print_layout.page_for_territory`).

        Raises:
            ValueError: For another page size.
        """
        if page not in print_layout.PAGE_SIZES:
            raise ValueError(f"Unknown page size {page!r}")
        self._flows.start(self._pdf_export_flow(page))

    @_command
    def export_finished(self, document_id: str, saved: bool, location: Optional[str]) -> None:
        """The app is done with the export whose file is ``document_id``
        (iOS: its export picker saved the file or was cancelled, or the user
        cancelled "Preparing export…"). An id that isn't a pending export (an
        old one, or a platform whose picker comes before the export) is
        ignored.

        Saved: the status says where it went ("Exported MIDI: song.mid
        (iCloud Drive)"; the file's name when the app knows no place). Not
        saved: nothing is said and the status goes back to Ready; an export
        still rendering stops (its job is cancelled, so it writes nothing).

        Args:
            document_id: The store id the export was written to.
            saved: Whether the user saved it.
            location: Where, as the store names places (``describe``), or None.
        """
        export = self._exports.pop(document_id, None)
        if export is None:
            logger.info("export_finished for an export that isn't pending: %s", document_id)
            return
        self._publish_export()
        if saved:
            # The app saves only a written file; the write's own outcome may
            # still be on its way here (the audio job's, the PDF's answer),
            # and then says nothing.
            status = {"midi": formatting.exported_midi_status,
                      "audio": formatting.exported_audio_status,
                      "pdf": formatting.exported_pdf_status}[export.kind]
            self._set_status(status(location or export.ref.display_name, self._platform))
            return
        if export.job is not None:
            # Still rendering (or its outcome not delivered yet): stop it. A
            # cancelled job's outcome is never delivered, so the audio
            # export's busy flag is cleared here.
            export.job.cancel()
            if export.job is self._audio_job:
                self._audio_job = None
        if not self._exports:
            # Back to what the status line shows at rest (iOS: the playhead's bar).
            self._set_idle_status()

    @_command
    def request_close(self) -> None:
        """The user wants to quit: asks about unsaved changes, then emits
        :class:`CloseApproved` unless they cancelled (or a save failed)."""
        self._flows.start(self._close_flow())

    # -- playback ---------------------------------------------------------------

    @_command
    def play_pause(self, from_offset: Optional[int] = None) -> None:
        """The Play/Pause button: start, pause or resume.

        Args:
            from_offset: When idle, start at the first chord ending after this
                code-point offset (the cursor) instead of at the playhead
                (``PlaybackState.playhead_offset``), or at the top without
                one. Ignored while playing or paused.
        """
        status = self._playback_status()
        if status is PlaybackStatus.PLAYING:
            logger.info("Pausing playback")
            self._main.pause_playback()
            self._set_paused_status()
        elif status is PlaybackStatus.PAUSED and self._render_stale:
            # The paused song was rendered with the old voicing, tempo, key or
            # time signature: start again from the chord it stopped on,
            # rendered with the new ones.
            span = self._playback.playing_span
            from_offset = span.start if span is not None else self._playhead
            # In the pass it was paused in (the pings keep the playhead's).
            start_pass = self._playback_pass() if from_offset == self._playhead else 0
            logger.info("Resuming playback re-rendered (a playback setting changed while paused)")
            self._main.stop_playback()
            self._start_playback(from_offset, False if self._tracks_playhead else None,
                                 start_pass)
        elif status is PlaybackStatus.PAUSED:
            logger.info("Resuming playback")
            self._main.resume_playback()
            if self._position_status_texts and self._playing_chord is not None:
                self._set_status(formatting.position_status(
                    self._playback.bar, self._playback.total_bars,
                    formatting.playing_activity(self._playing_chord)))
            else:
                self._set_status(formatting.RESUMED)
        else:
            # Only an offset the caller gave is "from cursor": a start at the
            # playhead isn't (where the playhead moves on its own it nearly
            # always has one).
            from_cursor = from_offset is not None
            start_pass = 0
            if from_offset is None and self._playhead is not None:
                from_offset = self._playhead
                start_pass = self._playback_pass()
            self._start_playback(from_offset, from_cursor if self._tracks_playhead else None,
                                 start_pass)

    @_command
    def stop(self) -> None:
        """Stop playback (also silences notes still ringing when idle).

        The playhead stays on the chord that was sounding when it follows
        playback, in that chord's first pass of a loop (as before passes were
        kept; ``test_chord_sheet_playhead``), except on the Qt desktop, where
        it goes back to the first chord (``STOP_REWINDS``).
        """
        self._main.stop_playback()
        if self._stop_rewinds:
            chord = first_chord(self._detector.detected_lines)
            self._move_playhead(chord.start if chord is not None else None)
        else:
            self._move_playhead(self._playhead, 0)
        if self._position_status_texts:
            self._set_idle_status()
        else:
            self._set_status(formatting.STOPPED)

    @_command
    def rewind(self) -> None:
        """The player's ⏮: stop if a song plays or is paused, and put the
        playhead on the first chord (no playhead without chords)."""
        if self._playback_status() is not PlaybackStatus.IDLE:
            logger.info("Rewinding: stopping playback")
            self._main.stop_playback()
        chord = first_chord(self._detector.detected_lines)
        self._move_playhead(chord.start if chord is not None else None)
        self._set_idle_status()

    @_command
    def set_playhead(self, offset: int) -> None:
        """Put the playhead on the chord a tap at ``offset`` means.

        The chord covering ``offset``, else the nearest one on its line,
        else on the nearest line with chords (``highlighting.nearest_chord``).
        Silent. While paused, the paused song is dropped (stopped), so Play
        starts at the new playhead; while playing, playback jumps there
        (it restarts from that chord). Nothing happens without chords.
        A chord a loop repeats is the text's, so the playhead goes to its
        first pass (:meth:`seek_to_bar` and the chord sheet reach the others).

        Args:
            offset: A code-point offset into the text (clamped to it).
        """
        chord = nearest_chord(self._detector.detected_lines, self._text, offset)
        if chord is None:
            return
        self._seek(chord.start)

    @_command
    def pause(self) -> None:
        """Pause if a song is playing; otherwise do nothing.

        For interruptions rather than the Play/Pause button (Android: audio
        focus lost, headphones unplugged, the app left the screen), which
        must never start or resume playback.
        """
        if self._playback_status() is PlaybackStatus.PLAYING:
            logger.info("Pausing playback (interrupted)")
            self._main.pause_playback()
            self._set_paused_status()

    @_command
    def tap_chord_at(self, offset: int, rolled: bool = False) -> None:
        """Play the chord under ``offset`` once, if there is a valid one;
        ``rolled`` plays it one note at a time from the lowest up (the Qt
        desktop's Shift+click; Android never sends it).

        Works while a song plays too. If audio can't start, the first tap in
        a session emits :class:`AudioUnavailable`; later ones only log.

        Where the playhead follows taps (Android) the tapped chord also
        becomes the playhead, like :meth:`set_playhead`: idle or paused it
        moves there (a paused song is dropped) and the chord sounds; while a
        song plays, playback jumps there instead of sounding the chord over
        it.

        With the ``click_plays_chart_voicing`` setting on (the default) the
        chord sounds the notes the chord sheet shows for it, which are the
        ones Play sounds (:meth:`_chart_index_of_tap`); a chord a loop
        repeats sounds as in the pass a paused (or, on the Tk desktop,
        playing) song is in, else as in its first pass, and where the
        playhead follows taps it lands on that pass. Without a current
        render of that chord, and with the setting off, it is voiced by
        click-to-hear's own picker, from the chord clicked before it.
        """
        chord = chord_at(self._detector.detected_lines, offset)
        if chord is None or not chord.is_valid:
            return
        if self._tracks_playhead and self._playback_status() is PlaybackStatus.PLAYING:
            self._seek(chord.start)
            return
        # Picked before the seek below drops a paused song (and its pass).
        index = self._chart_index_of_tap(chord)
        if self._tracks_playhead:
            self._seek(chord.start, self._pass_of_strip(index) if index is not None else 0)
        try:
            if index is not None:
                if rolled:
                    self._chord_sheet.audition(index, rolled=True)
                else:
                    self._chord_sheet.audition(index)
            else:
                # Roman numerals resolve in the key in force where the chord
                # is (a {key: D} above it), not only the document's key (Tibi,
                # 2026-11-15: a song in D sounded in C when its chords were
                # clicked).
                key = song_defaults.key_at(self._detector.detected_lines, chord.start,
                                           self._main.key)
                if rolled:
                    self._main.on_chord_clicked(chord, rolled=True, key=key)
                else:
                    self._main.on_chord_clicked(chord, key=key)
        except AudioInitializationError as e:
            self._set_status(formatting.AUDIO_UNAVAILABLE_STATUS)
            self._report_audio_failure(str(e), from_click=True)
            return
        if self._position_status_texts:
            self._set_idle_status()
        else:
            self._set_status(formatting.tapped_chord_status(chord.chord))

    @_command
    def report_audio_failure(self, reason: str, from_click: bool = True) -> None:
        """Report audio that failed to start for something played outside the session.

        For the click-to-hear sources whose audio a dialog-scoped viewmodel
        plays (the chord identifier). The failure goes through the session's
        reporting policy like a chord tap: emits :class:`AudioUnavailable` the
        first time in a session, later ones are only logged.

        Args:
            reason: Why, usually the ``AudioInitializationError`` text.
            from_click: True for click-to-hear actions.
        """
        self._report_audio_failure(reason, from_click)

    # -- chord identifier ---------------------------------------------------------
    #
    # The identifier's notes and candidates are an IdentifierState. Inserting
    # a candidate is insert_chord. Audio that can't start is reported by the
    # click-to-hear policy, like a chord tap. Names are shown in the song's
    # notation (MainWindowViewModel.notation); identification is American.

    @_command
    def identifier_toggle_note(self, note: str, octave: int) -> None:
        """Select or deselect a piano key; a key that became selected sounds.

        Args:
            note: A note name (``C``, ``C#``, ``Db``...).
            octave: Its octave (C4 is middle C).

        Raises:
            ValueError: For something that isn't a note, or a note outside MIDI.
        """
        octave = int(octave)
        name = self._identifier_note(note, octave)
        model = self._identifier()
        selecting = (name, octave) not in model.selected_notes
        model.toggle_note(name, octave)
        self._identifier_error = None
        self._publish_identifier()
        if selecting:
            self._play_identifier_note(name, octave)

    @_command
    def identifier_set_notes_text(self, text: str) -> None:
        """The typed-notes field changed: select the notes it names.

        Parsed forgivingly (``"C E G"``, ``"C4, E4, G4"``, ``"Do Mi Sol"``:
        either notation; octave 4 when left out); what isn't a note is
        skipped and named in ``IdentifierState.typed_text_error``. Nothing
        sounds.
        """
        from chordnotepad.viewmodels.chord_identifier_viewmodel import parse_notes, spelling_preference

        notes, not_understood = parse_notes(str(text))
        self._identifier().set_notes(notes, spelling_preference(str(text)))
        self._identifier_error = (formatting.identifier_not_notes(not_understood)
                                  if not_understood else None)
        self._publish_identifier()

    @_command
    def identifier_clear(self) -> None:
        """Deselect every note (the Clear button; also a fresh identifier)."""
        if self._identifier_model is not None:
            self._identifier_model.clear_selection()
        self._identifier_error = None
        self._publish_identifier()

    @_command
    def play_note(self, note: str, octave: int) -> None:
        """Sound one note without selecting it (right-click, long-press).

        Raises:
            ValueError: For something that isn't a note, or a note outside MIDI.
        """
        octave = int(octave)
        name = self._identifier_note(note, octave)
        self._play_identifier_note(name, octave)

    @_command
    def play_identified_chord(self, chord: str, rolled: bool = False) -> None:
        """Sound a chord by name (a candidate the user tapped).

        A chord whose notes can't be worked out is a :class:`UserError`.
        The notes that sound are published as ``IdentifierState.sounding``.

        Args:
            chord: The candidate, as ``IdentifierState.candidates`` spells
                it (or in American).
            rolled: One note at a time from the lowest up (a long press).
        """
        try:
            self._identifier().play_chord(str(chord), duration=2.0, rolled=bool(rolled))
        except AudioInitializationError as e:
            self._report_audio_failure(str(e), from_click=True)
        except ChordNotepadError as e:
            self._emitter.emit(UserError(formatting.IDENTIFIER_TITLE, str(e)))
        else:
            self._publish_identifier()

    @_command
    def identifier_play_selection(self, rolled: bool = False) -> None:
        """Sound the selected keys in their octaves (the Play button);
        nothing with no keys selected. Published like a candidate.

        Args:
            rolled: One note at a time from the lowest up (a long press).
        """
        model = self._identifier()
        if not model.selected_notes:
            return
        try:
            model.play_selected_notes(duration=2.0, rolled=bool(rolled))
        except AudioInitializationError as e:
            self._report_audio_failure(str(e), from_click=True)
        else:
            self._publish_identifier()

    # -- toolbar ----------------------------------------------------------------

    @_command
    def set_notation(self, notation: str) -> None:
        """Detect chords in ``notation`` in the current song (the text is not
        rewritten). For this song only, like the tempo: the default notation
        is a setting, and New goes back to it. Open, a restored draft and a
        song pasted into an empty document take the notation their chords
        are written in (the default when that isn't clear).

        The toolbar key is respelled in the new notation and the key list
        swapped; the text is re-detected at once.

        Args:
            notation: ``american`` or ``european``.

        Raises:
            ValueError: For any other notation.
        """
        self._main.set_notation(Notation(notation))

    @_command
    def set_bpm(self, bpm: float) -> None:
        """Set the current document's tempo (not the default in Settings).

        Ignored while a song plays (allowed while paused: Play then renders
        again from the paused chord), and when the song sets its starting
        tempo with a directive (``ToolbarState.bpm_set_by``). The value is
        clamped to 20-400 and snapped like the toolbar's tempo control
        (``toolbar.BPM_SCALE``). New and Open go back to the default.
        """
        if self._playback_status() is PlaybackStatus.PLAYING:
            logger.info("Ignoring a tempo change while a song is playing")
            return
        if self._setting_directives().tempo is not None:
            logger.info("Ignoring a tempo change: the song sets its tempo")
            return
        self._main.set_bpm(toolbar.normalize_bpm(bpm))

    @_command
    def set_multiplier_pct(self, pct: float) -> None:
        """Set the speed multiplier, in percent (100 = as written).

        Applies during playback too. The value is clamped to 12.5-400
        (``toolbar.MULTIPLIER_SCALE``) and otherwise played as given.
        """
        self._main.set_bpm_multiplier(toolbar.MULTIPLIER_SCALE.normalize(pct) / 100.0)

    @_command
    def set_bpm_text(self, text: str) -> None:
        """Set the base tempo from typed text; bad input is ignored.

        Parsed like the desktop scrubber (``toolbar.parse_bpm``), then
        behaves like :meth:`set_bpm`.
        """
        try:
            bpm = toolbar.parse_bpm(text)
        except (ValueError, TypeError, OverflowError):
            logger.info("Ignoring an unreadable tempo: %r", text)
            return
        self.set_bpm(bpm)

    @_command
    def set_multiplier_text(self, text: str) -> None:
        """Set the speed multiplier from typed text ("150", "150%", "1.5x");
        bad input is ignored. Otherwise like :meth:`set_multiplier_pct`."""
        try:
            pct = toolbar.parse_multiplier_pct(text)
        except (ValueError, TypeError, OverflowError):
            logger.info("Ignoring an unreadable speed: %r", text)
            return
        self.set_multiplier_pct(pct)

    @_command
    def reset_bpm(self) -> None:
        """Reset the tempo to its default (the scrubber's middle-click);
        ignored while a song plays, like :meth:`set_bpm`."""
        self.set_bpm(toolbar.BPM_SCALE.default)

    @_command
    def reset_multiplier(self) -> None:
        """Reset the speed multiplier to its default (100%)."""
        self.set_multiplier_pct(toolbar.MULTIPLIER_SCALE.default)

    @_command
    def set_key(self, key: Optional[str]) -> None:
        """Set the current document's key, which roman numerals resolve in
        (None or empty: no key). Not the default in Settings; ignored while
        a song plays (like :meth:`set_bpm`) and when the song sets its
        starting key (``ToolbarState.key_set_by``)."""
        if self._playback_status() is PlaybackStatus.PLAYING:
            logger.info("Ignoring a key change while a song is playing")
            return
        if self._setting_directives().key is not None:
            logger.info("Ignoring a key change: the song sets its key")
            return
        self._main.set_key(key or None)

    @_command
    def set_time_signature(self, beats: int, unit: int) -> None:
        """Set the current document's time signature (not the default in
        Settings); invalid values are logged and ignored, and so is any
        change while a song plays (like :meth:`set_bpm`) or when the song
        sets its time signature (``ToolbarState.time_set_by``).

        Args:
            beats: Beats per bar, 1-16.
            unit: The beat unit: 1, 2, 4, 8 or 16.
        """
        if self._playback_status() is PlaybackStatus.PLAYING:
            logger.info("Ignoring a time-signature change while a song is playing")
            return
        if self._setting_directives().time is not None:
            logger.info("Ignoring a time-signature change: the song sets it")
            return
        self._main.set_time_signature(int(beats), int(unit))

    @_command
    def toggle_metronome(self) -> None:
        """Turn the click track on or off."""
        self._main.toggle_metronome()

    # -- volume (the Qt player bar) -------------------------------------------------
    #
    # Desktop only: Android plays at the phone's volume, so none of this is on
    # the bridge or in a state; the Qt bar reads volume and muted.

    @property
    def volume(self) -> float:
        """The volume slider's position, 0.0-1.0 (config ``volume``; 1.0 is
        the loudness the app always had)."""
        return self._main.volume

    @property
    def muted(self) -> bool:
        """Whether the output is muted. Not saved: every run starts unmuted."""
        return self._main.muted

    @_command
    def set_volume(self, volume: float) -> None:
        """Set the volume, 0.0-1.0, and save it; live, also while a song
        plays (``audio/volume.py`` has the curve). Mute stays as it is.

        Raises:
            ValueError: For a volume outside 0.0-1.0.
        """
        self._main.set_volume(volume)

    @_command
    def step_volume(self, steps: int) -> None:
        """Move the volume by ``steps`` of 5% (the wheel over the slider),
        within 0-100%, and unmute: turning it up or down means "I want to
        hear this"."""
        target = round(self._main.volume + int(steps) * volume_curve.VOLUME_STEP, 2)
        self._main.set_volume(min(volume_curve.MAX_VOLUME, max(volume_curve.MIN_VOLUME, target)))
        self._main.set_muted(False)

    @_command
    def set_muted(self, muted: bool) -> None:
        """Mute or unmute; the slider keeps its place. Not saved."""
        self._main.set_muted(bool(muted))

    @property
    def metronome_volume(self) -> float:
        """The metronome slider's position, 0.0-1.0 (config
        ``metronome_volume``): the click's level under the volume."""
        return self._main.metronome_volume

    @_command
    def set_metronome_volume(self, volume: float) -> None:
        """Set the click's level, 0.0-1.0, and save it; live, also while a
        song plays. The volume and mute still apply to the click too.

        Raises:
            ValueError: For a level outside 0.0-1.0.
        """
        self._main.set_metronome_volume(volume)

    # -- the Qt window's chrome ----------------------------------------------------
    #
    # Desktop only, like the volume: kept in the config, read back by the Qt
    # window as direct calls (ui_scale, menu_bar_shown); Android sends none
    # of these.

    @property
    def ui_scale(self) -> float:
        """The Qt window's whole-window zoom (config ``ui_scale``; 1.0 = 100%)."""
        return float(self._require_services("ui scale").config.get("ui_scale", 1.0))

    @_command
    def set_ui_scale(self, scale: float) -> None:
        """Keep the Qt window's zoom, UI_SCALE_MIN-UI_SCALE_MAX, rounded to
        whole percent.

        Raises:
            ValueError: Outside that range.
        """
        value = round(float(scale), 2)
        if not UI_SCALE_MIN <= value <= UI_SCALE_MAX:
            raise ValueError(f"UI scale must be between {UI_SCALE_MIN} and {UI_SCALE_MAX}, "
                             f"got {scale}")
        self._require_services("ui scale").config.set("ui_scale", value)

    @property
    def menu_bar_shown(self) -> bool:
        """Whether the Qt window keeps its menu bar shown ("Show menu bar")."""
        return self._require_services("menu bar").config.get("menu_bar_shown", False) is True

    @_command
    def set_menu_bar_shown(self, shown: bool) -> None:
        """Keep the Qt window's menu bar shown, or hidden until Alt."""
        self._require_services("menu bar").config.set("menu_bar_shown", bool(shown))

    @_command
    def set_ui_theme(self, theme: str) -> None:
        """Set the Qt window's colours (``system``, ``light`` or ``dark``; the
        ☰ menu's Dark theme), as Settings › General would, and publish
        :class:`SettingsState` so the window and Settings follow.

        Raises:
            ValueError: For another value.
        """
        if theme not in UI_THEMES:
            raise ValueError(f"UI theme must be one of {UI_THEMES}, got {theme!r}")
        self._require_services("ui theme").config.set("ui_theme", theme)
        self._publish_settings()

    # -- playback menu, fonts, settings -------------------------------------------

    @_command
    def set_voicing(self, voicing: str) -> None:
        """Voice chords with ``voicing`` (a value from :class:`VoicingMenuState`).

        Choosing the voicing in use again re-applies it (the chord sheet
        re-renders).

        Raises:
            ValueError: If it isn't one of the menu's values.
        """
        values = {item.value for group in self._voicing_groups() for item in group}
        if voicing not in values:
            raise ValueError(f"unknown voicing {voicing!r}")
        if self._playback_status() is PlaybackStatus.PLAYING:
            # The song is pre-rendered with the voicing it started with.
            logger.info("Not changing the voicing while a song plays")
            self._set_status(formatting.VOICING_LOCKED_REASON)
            return
        self._main.set_voicing(voicing)

    @_command
    def set_instrument(self, program: int) -> None:
        """Play with General MIDI ``program`` (0-127).

        Raises:
            ValueError: For a program outside 0-127.
        """
        program = int(program)
        if not 0 <= program <= 127:
            raise ValueError(f"MIDI program {program} outside 0-127")
        self._main.set_instrument(program)
        self._publish_instrument_menu()

    @_command
    def set_font(self, family: str, size: int) -> None:
        """Set the editor font (a size outside 6-72 is logged and ignored)."""
        self._main.set_font_family(family)
        self._main.set_font_size(int(size))

    @_command
    def step_font_size(self, delta: int) -> None:
        """Grow (positive) or shrink the editor font, within 6-72 points."""
        size = self._main.font_size + int(delta)
        self._main.set_font_size(max(MIN_FONT_SIZE, min(MAX_FONT_SIZE, size)))

    @_command
    def reset_font_size(self) -> None:
        """Put the editor font back to its default size."""
        self._main.reset_font_size()

    @_command
    def set_word_wrap(self, on: bool) -> None:
        """Wrap long lines at the editor's edge, or (False) scroll sideways
        so chord lines stay over their lyrics (``EditorState.word_wrap``)."""
        self._main.set_word_wrap(bool(on))

    @_command
    def apply_settings(self, changes: "SettingsChanges | SettingsValues") -> None:
        """Bring the running app in line with new settings.

        Desktop: the Settings dialog writes the config itself
        (``SettingsViewModel.commit``) and hands over what changed. Bridge
        views send a whole :class:`SettingsValues` instead (start from
        :meth:`settings_values`); the session checks it and commits it
        through a ``SettingsViewModel``, so the config writes are the same.

        Then a new font and word wrap are applied, the Voicing menu is rebuilt from the
        edited registry, and the voicing in use is re-applied when it was
        renamed or removed (the new value) or may have been edited in place
        (a user voicing). A new default notation also switches the current
        song when it is still on the default (not switched from the
        toolbar). Otherwise ``general_changed`` and ``audio_changed`` are
        ignored, as they always were: those settings are defaults for the
        next song or start (the dialog says so where it matters).

        Args:
            changes: What :meth:`SettingsViewModel.commit` reported, or the
                new values.

        Raises:
            ValueError: If a :class:`SettingsValues` is out of range
                (nothing is written then).
        """
        if isinstance(changes, SettingsValues):
            changes = self._commit_settings(changes)
        self._apply_changes(changes)

    def _apply_changes(self, changes: "SettingsChanges") -> None:
        """Bring the app in line with committed settings (see :meth:`apply_settings`)."""
        if changes.font_changed:
            self._main.reload_font_settings()
        if changes.wrap_changed:
            self._main.reload_word_wrap()
        if changes.general_changed:
            self._main.follow_default_notation()
        if changes.voicings_changed:
            self._publish_voicing_menu()
        if changes.new_active_voicing is not None:
            self._main.set_voicing(changes.new_active_voicing)
        elif changes.voicings_changed and self._main.get_voicing().startswith("voicing:"):
            # Possibly edited in place: rebuild the picker from the new values.
            self._main.set_voicing(self._main.get_voicing())

    # -- the Settings screen (bridge views) ---------------------------------------
    #
    # Android's Settings screen edits a working copy the session keeps, like
    # the desktop dialog's SettingsViewModel: begin_settings_edit opens it,
    # the voicing commands edit it (VoicingEditorState shows it), and
    # save_settings validates every voicing, commits and applies, or
    # cancel_settings_edit drops it. SettingsState carries the plain values.
    # Android saves as it goes: commit_settings after every change writes
    # what is valid and keeps the edit open; the wrong values stay in the
    # working copy and in a staging file (settings_staging) until they are
    # fixed, or dropped with discard_settings_problems / cancel_settings_edit.

    @_command
    def begin_settings_edit(self) -> None:
        """Open a settings working copy (dropping one already open).

        Wrong values staged last time (the app went away before they were
        fixed or discarded) come back into it, not applied:
        ``VoicingEditorState.restored`` says so. A staged voicing that no
        longer exists, or that is no longer wrong, is dropped.

        Raises:
            RuntimeError: If the session was built without services.
        """
        edit = SettingsEdit(self.settings_model())
        disk = self._require_services("settings").config.config.voicings
        voicings, numbers = self._settings_staging().load()
        for name, data in voicings.items():
            if edit.saved_voicing(name, disk) is not None:
                edit.model.set_voicing_data(name, data)
        for name, plan in edit.plans(disk).items():
            if not plan.problems:
                edit.model.set_voicing_data(name, copy.deepcopy(disk[name]))
        edit.staged_numbers = dict(numbers)
        plans = edit.plans(disk)
        edit.restored = bool(edit.staged_voicings(plans) or edit.staged_numbers)
        self._settings_edit = edit
        self._stage_settings(edit, plans)
        self._publish_voicing_editor()

    @_command
    def cancel_settings_edit(self) -> None:
        """End the edit: what is valid is saved already, the wrong values
        are dropped (also from the staging file); nothing is written."""
        self._settings_edit = None
        if self._services is not None:
            self._settings_staging().clear()
        self._emitter.set_state(INACTIVE_VOICING_EDITOR)

    @_command
    def discard_settings_problems(self) -> None:
        """Drop the wrong values and keep editing: every voicing with one goes
        back to its saved version, the number texts are forgotten, and the
        staging file goes.

        Raises:
            RuntimeError: If no settings edit is open.
        """
        edit = self._require_settings_edit()
        edit.discard_problems(self._require_services("settings").config.config.voicings)
        edit.bump()
        self._settings_staging().clear()
        self._publish_voicing_editor()

    @_command
    def set_settings_notation(self, notation: str) -> None:
        """The notation chosen in a Settings window that saves on Save (the
        Qt desktop), not saved yet: the voicing form shows its note names in
        it from now on. ``save_settings`` writes it; ``cancel_settings_edit``
        drops it with the rest.

        Raises:
            RuntimeError: If no settings edit is open.
            ValueError: For a notation that isn't "american" or "european".
        """
        if notation not in ("american", "european"):
            raise ValueError(f"unknown notation {notation!r}")
        edit = self._require_settings_edit()
        if edit.model.notation == notation:
            return
        edit.model.notation = notation
        edit.respell()
        edit.bump()
        self._publish_voicing_editor()

    @_command
    def save_settings(self, values: Optional[SettingsValues] = None) -> None:
        """Save the working copy: the voicings, plus ``values`` if given.

        Like the desktop dialog's Save: if a voicing is invalid, a
        :class:`UserError` names the first one, it is selected, and the edit
        stays open. Otherwise everything is committed (one config write) and
        applied like :meth:`apply_settings`, and the edit ends
        (``VoicingEditorState.active`` goes False). A config that can't be
        written is a :class:`UserError` and the edit stays open.

        Args:
            values: The General/Playback settings; None keeps them as the
                config has them now.

        Raises:
            RuntimeError: If no settings edit is open.
            ValueError: If ``values`` are out of range (nothing is written).
        """
        edit = self._require_settings_edit()
        if values is None:
            values = self._settings_type.read(self._require_services("settings").config.config)
        values.check()
        for name, value in values.as_dict().items():
            setattr(edit.model, name, value)
        problem = edit.first_invalid()
        if problem is not None:
            name, message = problem
            edit.select(name)
            edit.bump()
            self._emitter.emit(UserError(formatting.INVALID_VOICING_TITLE, f"{name}: {message}"))
            self._publish_voicing_editor()
            return
        try:
            changes = edit.model.commit()
        except ConfigurationError as e:
            logger.error(f"Could not save settings: {e}")
            self._emitter.emit(UserError(formatting.SETTINGS_TITLE,
                                         formatting.settings_save_failed(str(e))))
            return
        self._settings_edit = None
        self._emitter.set_state(INACTIVE_VOICING_EDITOR)
        self._apply_changes(changes)

    @_command
    def commit_settings(self, values: Optional[SettingsValues] = None,
                        invalid_numbers: Optional[Mapping[str, str]] = None) -> None:
        """Save what is valid in the working copy now and keep editing (autosave).

        ``values`` (the General/Playback settings) are written and applied
        whenever they differ from the config. Each voicing that differs from
        the config is written field by field: a field that is wrong (it
        doesn't parse, or a rule across fields blames it) keeps its value on
        disk, a new voicing's default if it isn't there yet, and the rest is
        written if it validates (``settings_forms.voicing_autosave``). The
        wrong values stay in the working copy, show as problems
        (``VoicingEditorState.problems``), and are kept in the staging file
        with ``invalid_numbers`` in case the app goes away. Nothing is said
        about them here: the form shows them. With nothing to write, nothing
        is written. What is written is applied like :meth:`apply_settings`.
        A config that can't be written is a :class:`UserError`; the edit
        stays open either way.

        Args:
            values: The General/Playback settings; None keeps them as the
                config has them now.
            invalid_numbers: ``{setting: text}`` for the number fields whose
                text isn't valid (``NUMBER_SETTINGS``), all of them; None
                keeps the ones sent last.

        Raises:
            RuntimeError: If no settings edit is open.
            ValueError: If ``values`` are out of range, or ``invalid_numbers``
                names an unknown setting (nothing is written).
        """
        edit = self._require_settings_edit()
        config = self._require_services("settings").config.config
        # Read as the values sent are: plain SettingsValues leave the Qt
        # desktop's extra fields alone.
        on_disk = (self._settings_type if values is None else type(values)).read(config)
        if values is None:
            values = on_disk
        values.check()
        if invalid_numbers is not None:
            edit.staged_numbers = _number_texts(invalid_numbers)
        notation = edit.notation
        for name, value in values.as_dict().items():
            setattr(edit.model, name, value)
        if edit.notation != notation:
            # The voicing form shows note names in the Settings notation.
            edit.respell()
            edit.bump()
        plans = edit.plans(config.voicings)
        registry = edit.registry(plans, config.voicings)
        changes = None
        if values != on_disk or registry != config.voicings:
            try:
                changes = edit.model.commit(registry)
            except ConfigurationError as e:
                logger.error(f"Could not save settings: {e}")
                self._emitter.emit(UserError(formatting.SETTINGS_TITLE,
                                             formatting.settings_save_failed(str(e))))
            else:
                # A fresh working copy of what was just written, so the next
                # commit's change flags and renames start from here.
                edit.rebase(self.settings_model(),
                            keep=[name for name, plan in plans.items() if plan.problems])
        self._stage_settings(edit, plans)
        if changes is not None:
            self._apply_changes(changes)
        self._publish_voicing_editor()

    @_command
    def check_directive(self, kind: str, fields: Any, request_id: int) -> None:
        """Check an Insert dialog's fields as the user types (:class:`DirectiveCheck`).

        Uses the same check as the final insert, with the pending request's
        labels and notation.
        """
        request = self.pending_request
        if (request is None or request.request_id != request_id
                or not isinstance(request, InsertDirectiveRequest) or request.kind != kind):
            return
        values = {str(k): str(v) for k, v in fields.items()} if isinstance(fields, dict) else {}
        problem = directives.check_directive(
            kind, values, existing_labels=request.existing_labels, notation=request.notation)
        errors = {problem.field: problem.message} if problem and problem.field else {}
        form_error = problem.message if problem and not problem.field else ""
        self._emitter.emit(DirectiveCheck(kind, request_id, values, errors, form_error))

    def directive_hint_at(self, offset: int) -> DirectiveHint:
        """The directive at ``offset`` (or being typed there) with its syntax
        hint and, when invalid, the reason; ``syntax`` is "" when there is no
        directive there. For a tooltip while typing.

        Cheap enough for every cursor move: nothing is detected again. When
        the last detection is for the current text its directives are used
        (with the "has no effect" reasons, which need the chords); while the
        text is newer (detection is debounced) the directives are parsed
        afresh on their own, which takes a fraction of a millisecond, and a
        redundant directive's reason arrives with the next detection."""
        if self._detected_text == self._text:
            directives = [d for line in self._detector.detected_lines for d in line.directives]
        else:
            from chordnotepad.services.song_parser_service import SongParserService
            directives = SongParserService().parse_directives(self._text)
        hint = directive_hint(self._text, offset, self._main.notation.value, directives)
        return hint or DirectiveHint(offset, offset, offset, "", "", "")

    @_command
    def request_directive_hint(self, offset: int) -> None:
        """Emit :meth:`directive_hint_at` for ``offset`` (a bridge view's way
        to ask; the reply is a :class:`DirectiveHint` event)."""
        self._emitter.emit(self.directive_hint_at(offset))

    @_command
    def request_voicing_editor_schema(self) -> None:
        """Emit the voicings editor's form schemas (:class:`VoicingEditorSchema`)."""
        from chordnotepad.settings_forms.voicing_form import SCHEMA_VERSION, editor_schema

        self._emitter.emit(VoicingEditorSchema(SCHEMA_VERSION, editor_schema(self._platform)))

    @_command
    def select_voicing(self, name: str) -> None:
        """Show voicing ``name`` in the form.

        Raises:
            RuntimeError: If no settings edit is open.
            ValueError: If there is no such voicing.
        """
        self._edit_voicings(lambda edit: edit.select(name))

    @_command
    def add_voicing(self) -> None:
        """Add a voicing (a guitar fretboard, named "New voicing", "New voicing 2"...)
        and select it."""
        self._edit_voicings(lambda edit: edit.add())

    @_command
    def add_voicing_from(self, group: str, label: str) -> None:
        """Add a voicing that starts as a preset and select it, in one state.

        ``group`` and ``label`` name a ``VoicingEditorState.presets`` entry,
        a built-in (``VoicingGroup.builtins``) or a voicing of the user's
        (group ``custom``, the selected one too). A blank is named "New
        fretboard voicing", "New piano voicing" or "New ensemble voicing";
        a copy "New <label>"; either gets " 2", " 3"... when the name is
        taken (ignoring case) or a built-in's.

        Raises:
            RuntimeError: If no settings edit is open.
            ValueError: If there is no such preset.
        """
        self._edit_voicings(lambda edit: edit.add_from(group, label))

    @_command
    def select_builtin(self, group: str, label: str) -> None:
        """Show built-in voicing ``label`` of model ``group`` in the form,
        read-only (``VoicingEditorState.read_only``): every edit command is
        refused until a voicing of the user's is selected or added.

        Raises:
            RuntimeError: If no settings edit is open.
            ValueError: If there is no such built-in.
        """
        self._edit_voicings(lambda edit: edit.select_builtin(group, label))

    @_command
    def remove_voicing(self, name: str) -> None:
        """Remove a voicing from the working copy (the view asks first)."""
        self._edit_voicings(lambda edit: edit.remove(name))

    @_command
    def rename_voicing(self, old: str, new: str) -> None:
        """Rename a voicing; an empty or taken name is a :class:`UserError`
        and nothing changes (the state's ``revision`` still goes up)."""
        def rename(edit: SettingsEdit) -> None:
            try:
                edit.rename(old, new)
            except ValueError as e:
                from chordnotepad.settings_forms.voicing_texts import EDITOR_TEXTS

                self._emitter.emit(UserError(EDITOR_TEXTS["rename_error_title"], str(e)))

        self._edit_voicings(rename)

    @_command
    def set_voicing_values(self, values: Any) -> None:
        """The form changed: ``values`` are the changed fields (or all of them).

        Merged into the form's values and parsed forgivingly into the
        voicing; the state comes back with the field and form errors.

        Raises:
            RuntimeError: If no settings edit is open or nothing is selected.
            TypeError: If ``values`` isn't an object.
        """
        self._edit_voicings(lambda edit: edit.set_values(values))

    @_command
    def set_voicing_model(self, model: str) -> None:
        """Switch the selected voicing to ``model`` with its defaults (the view
        confirms first when ``dirty``)."""
        self._edit_voicings(lambda edit: edit.set_model(model))

    @_command
    def add_voicing_record(self, field_id: str = "voices") -> None:
        """Add a row to a records field of the form (an ensemble voice)."""
        self._edit_voicings(lambda edit: edit.add_record(field_id))

    @_command
    def remove_voicing_record(self, index: int, field_id: str = "voices") -> None:
        """Remove row ``index`` of a records field of the form."""
        self._edit_voicings(lambda edit: edit.remove_record(int(index), field_id))

    @_command
    def duplicate_voicing_record(self, index: int, field_id: str = "voices") -> None:
        """Copy row ``index`` of a records field of the form right below it
        (an ensemble voice, named "<name> 2", "<name> 3"...)."""
        self._edit_voicings(lambda edit: edit.duplicate_record(int(index), field_id))

    @_command
    def move_voicing_record(self, index: int, offset: int, field_id: str = "voices") -> None:
        """Move row ``index`` of a records field of the form by ``offset`` rows
        (-1 up, +1 down); a voice keeps its gap to the next voice."""
        self._edit_voicings(lambda edit: edit.move_record(int(index), int(offset), field_id))

    @_command
    def load_voicing_preset(self, group: str, label: str) -> None:
        """Replace the selected voicing's parameters with a "Load config" entry
        (a ``VoicingEditorState.presets`` item; the view confirms first)."""
        self._edit_voicings(lambda edit: edit.load_preset(group, label))

    # -- startup screen (Android) ------------------------------------------------

    @_command
    def app_started(self, launch_kind: str, today: str, installed_on: str,
                    can_ask_for_support: bool) -> None:
        """The app's screen came up: decide what opens over the editor.

        Only the first call of a session counts (a rotation or a second
        activity sends it again); it always publishes :class:`StartupState`.
        A ``document`` or ``restore`` launch shows nothing. A ``direct`` one
        shows the support prompt when :func:`support.should_show_support_prompt`
        allows it, else Quick Start if it opens at startup, else nothing.

        Args:
            launch_kind: ``direct``, ``document`` or ``restore``
                (:class:`support.LaunchKind`).
            today: Today's local date (ISO, ``"2026-10-30"``).
            installed_on: The local date the app was first installed (ISO).
            can_ask_for_support: Billing works, the price is known and the
                user hasn't bought the supporter purchase.

        Raises:
            ValueError: For an unknown ``launch_kind``.
            RuntimeError: If the session was built without services.
        """
        kind = support.LaunchKind(launch_kind)
        if self._startup_decided:
            logger.debug("app_started(%s) after the startup screen was decided; ignored", kind.value)
            return
        config = self._require_services("the startup screen").config.config
        self._startup_decided = True
        self._startup_today = str(today)
        screen = StartupScreen.NONE
        if kind == support.LaunchKind.DIRECT:
            if support.should_show_support_prompt(str(today), str(installed_on),
                                                  config.support_prompt_last_shown,
                                                  bool(can_ask_for_support)):
                screen = StartupScreen.SUPPORT_PROMPT
            elif self.show_quick_start_on_startup:
                screen = StartupScreen.QUICK_START
        logger.info("Startup (%s): %s", kind.value, screen.value)
        self._set_startup_screen(screen)

    @_command
    def dismiss_startup_screen(self) -> None:
        """The startup screen was closed. For the support prompt, today is
        remembered as the day it was last shown and the config saved at once
        (the process may be killed before the next autosave). Ignored before
        ``app_started``."""
        if not self._startup_decided:
            return
        if self._startup_screen == StartupScreen.SUPPORT_PROMPT:
            services = self._require_services("the support prompt")
            services.config.config.support_prompt_last_shown = self._startup_today
            try:
                services.config.save_config()
            except ConfigurationError as e:
                # The date stays in memory; the prompt is closed all the same.
                logger.error(f"Could not save the support prompt's date: {e}")
        self._set_startup_screen(StartupScreen.NONE)

    def _set_startup_screen(self, screen: StartupScreen) -> None:
        self._startup_screen = screen
        self._emitter.set_state(StartupState(screen))

    # -- Quick Start ----------------------------------------------------------------

    @_command
    def request_quick_start(self) -> None:
        """Emit the Quick Start tour for this platform (:class:`QuickStartContent`).

        Raises:
            RuntimeError: If the session was built without services.
        """
        parser = self._require_services("Quick Start").song_parser
        pages = []
        for page in quick_start.pages(self._platform):
            blocks = []
            for block in page["blocks"]:
                kind = block[0]
                if kind == "snippet":
                    text, notation = block[1], block[2]
                    lines = parser.detect_chords_in_text(text, notation)
                    blocks.append(QuickStartBlock("snippet", text, notation,
                                                  compute_spans(lines, text), None))
                elif kind == "image":
                    blocks.append(QuickStartBlock("image", "", None, (), block[1]))
                else:
                    blocks.append(QuickStartBlock("text", block[1], None, (), None))
            pages.append(QuickStartPage(page["title"], tuple(blocks)))
        self._emitter.emit(QuickStartContent(tuple(pages), self.show_quick_start_on_startup))

    # -- chord sheet ------------------------------------------------------------

    @_command
    def set_chord_sheet_visible(self, visible: bool) -> None:
        """Show or hide the chord sheet, and remember it (config
        ``chord_sheet_visible``). It renders only while on screen: while
        shown, unless :meth:`set_chord_sheet_on_screen` says otherwise."""
        if self._chord_sheet is not None:
            self._chord_sheet.set_visible(bool(visible))

    @_command
    def set_chord_sheet_on_screen(self, on_screen: Optional[bool]) -> None:
        """Say whether the chord sheet is on screen apart from whether it is
        shown (Qt desktop; not remembered). The Play workspace always shows
        its strip: send True there, and None in Edit, where the F9 panel
        (``set_chord_sheet_visible``) decides; False while the window is
        minimized. The sheet renders only while on screen, and the
        timeline's ``PlaybackState.sections`` come from its renders."""
        if self._chord_sheet is not None:
            self._chord_sheet.set_on_screen(None if on_screen is None else bool(on_screen))

    @_command
    def set_chord_sheet_height(self, px: int) -> None:
        """Remember the chord sheet's height, in pixels (desktop)."""
        if self._chord_sheet is not None:
            self._chord_sheet.set_height(int(px))
            self._publish_chord_sheet()

    @_command
    def set_chord_sheet_view(self, view_id: str) -> None:
        """Show the chord sheet as ``view_id``; an unavailable view is ignored."""
        if self._chord_sheet is not None:
            self._chord_sheet.set_active_view(view_id)

    @_command
    def chord_sheet_zoom(self, step: int) -> None:
        """Zoom the active chord-sheet view in (positive) or out (negative)
        by ``|step|`` steps at once (a pinch sends one command); ignored for
        views that don't zoom. ``step`` 0 does nothing."""
        if self._chord_sheet is None or step == 0:
            return
        self._chord_sheet.zoom_steps(int(step))

    @_command
    def chord_sheet_zoom_reset(self) -> None:
        """Put the active chord-sheet view back at its default zoom (1.0),
        persisted like :meth:`chord_sheet_zoom`; ignored for views that
        don't zoom."""
        if self._chord_sheet is not None:
            self._chord_sheet.reset_zoom()

    @_command
    def audition(self, index: int, rolled: bool = False) -> None:
        """Play chord ``index`` of the chord sheet's song once (click-to-hear);
        ``rolled`` plays it one note at a time from the lowest up (the Qt
        desktop's Shift+click; Android never sends it).

        If audio can't start, the first click-to-hear failure in a session
        emits :class:`AudioUnavailable`; later ones only log.

        Where the playhead follows taps (Android, the Qt desktop) the chord
        also becomes the playhead, like a tap on it in the text
        (:meth:`tap_chord_at`): idle or paused it moves there and the chord
        sounds; while a song plays, playback jumps there instead. A slot in a
        later pass of a loop puts the playhead on that pass. A chord the text
        no longer has at the same place (the strip hasn't caught up with an
        edit) only sounds.
        """
        if self._chord_sheet is None:
            return
        chord = self._text_chord_of_strip(int(index)) if self._tracks_playhead else None
        if chord is not None:
            playing = self._playback_status() is PlaybackStatus.PLAYING
            self._seek(chord.start, self._pass_of_strip(int(index)))
            if playing:
                return
        try:
            if rolled:
                self._chord_sheet.audition(int(index), rolled=True)
            else:
                self._chord_sheet.audition(int(index))
        except AudioInitializationError as e:
            self._report_audio_failure(str(e), from_click=True)

    @_command
    def seek_to_bar(self, bar: int) -> None:
        """The timeline's seek: put the playhead on the chord a seek to ``bar``
        (counted from the top of the song) lands on (:meth:`timeline_offset`),
        in the pass of a loop that bar is in.

        The position, the chord sheet and Play then follow that pass; the
        editor marks the chord in the text, which is the same for every pass.
        Otherwise like :meth:`set_playhead`: paused, the paused song is
        dropped; playing, playback jumps there. Nothing happens before the
        sheet has rendered this text or for a song without chords.
        """
        found = self._timeline_chord(int(bar))
        if found is None:
            return
        index, chord = found
        self._seek(chord.start, self._pass_of_strip(index) if self._tracks_playhead else 0)

    # -- the Qt player bar's timeline (direct calls, no state) --------------------

    def timeline_offset(self, bar: int) -> Optional[int]:
        """Where a seek on the timeline to ``bar`` (counted from the top of the
        song) goes: the start of the first chord in that bar or later, else
        the last chord, of the chord sheet's song, as an offset into the text.
        None before the sheet has rendered this text or for a song without
        chords (the player bar checks this before it seeks).

        A loop's later passes are the same chords in the text, so the offset
        doesn't say which pass: :meth:`seek_to_bar` seeks to the bar's pass.
        """
        found = self._timeline_chord(int(bar))
        return found[1].start if found is not None else None

    def _timeline_chord(self, bar: int) -> Optional[Tuple[int, "ChordInfo"]]:
        """``(strip index, text chord)`` a seek to ``bar`` lands on, or None."""
        sheet = self._chord_sheet
        song = sheet.rendered_song if sheet is not None else None
        if song is None:
            return None
        index = timeline.chord_at_bar(
            song, bar, lambda i: self._text_chord_of_strip(i) is not None)
        chord = self._text_chord_of_strip(index) if index is not None else None
        return (index, chord) if chord is not None else None

    def timeline_position(self) -> Optional[TimelinePosition]:
        """Where the player's bar:beat stands: while a song plays or is paused,
        the chord the last progress ping started; while idle, the playhead's
        chord in the chord sheet's song. None when neither is known (no
        chords, or the sheet hasn't rendered this text). Idle, in the
        playhead's pass of a loop."""
        if self._playback.status is not PlaybackStatus.IDLE:
            return self._ping_position
        found = self._playhead_strip_chord()
        if found is None:
            return None
        return timeline.chord_position(self._chord_sheet.rendered_song, found[0])

    def setting_directive_start(self, value: str) -> Optional[int]:
        """Where the directive that sets the song's starting ``value``
        (``tempo``, ``time`` or ``key``) starts in the text, or None when the
        song doesn't set it (the player bar's song values link to it).

        Raises:
            ValueError: For any other ``value``.
        """
        setting = self._setting_directives()
        if value not in setting._fields:
            raise ValueError(f"no song value {value!r}; expected one of {setting._fields}")
        directive = getattr(setting, value)
        return directive.start if directive is not None else None

    # -- desktop window preferences --------------------------------------------

    @property
    def window_geometry(self) -> str:
        """The saved main-window geometry (Tk ``WxH+X+Y``)."""
        return self._main.get_window_geometry()

    @_command
    def set_window_geometry(self, geometry: str) -> None:
        """Remember the main window's geometry for the next start (Tk's
        string; the Qt window's neutral form is dropped, see
        ``models/window_geometry.py``)."""
        self._main.set_window_geometry(str(geometry))

    def logical_window_geometry(self, scale: float) -> WindowGeometry:
        """The Qt window's saved normal geometry and maximized flag, in
        logical pixels: what it saved last, or, when Tk saved last (or
        nothing is saved), Tk's geometry divided by ``scale``.

        Args:
            scale: How many Tk pixels make one logical pixel: the screen's
                device pixel ratio on X11 and Windows, 1.0 on macOS.

        Raises:
            ValueError: For a scale that isn't a number above 0.
        """
        return self._main.get_logical_window_geometry(scale)

    @_command
    def set_logical_window_geometry(self, geometry: WindowGeometry, scale: float) -> None:
        """Remember the Qt window's normal geometry (logical pixels) and
        whether it is maximized, on an approved close. Tk's string is
        written too (in Tk's pixels, ``scale`` as for
        :meth:`logical_window_geometry`), so a Tk version opens in the same
        place; when it already converts to ``geometry`` it stays as it was.

        Raises:
            ValueError: For a side below 1, half a place, or a bad scale.
        """
        self._main.set_logical_window_geometry(geometry, scale)

    def logical_chord_sheet_height(self, scale: float) -> int:
        """The Qt Edit sheet's height in logical pixels: what Qt saved last,
        or Tk's height (``ChordSheetState.height``) divided by ``scale`` (as
        for :meth:`logical_window_geometry`). The default without a sheet."""
        if self._chord_sheet is None:
            check_scale(scale)
            return DEFAULT_CHORD_SHEET_HEIGHT
        return self._chord_sheet.logical_height(scale)

    @_command
    def set_logical_chord_sheet_height(self, height: int, scale: float) -> None:
        """Remember the Qt Edit sheet's height (logical pixels); Tk's
        height follows, as for :meth:`set_logical_window_geometry`."""
        if self._chord_sheet is not None:
            self._chord_sheet.set_logical_height(int(height), check_scale(scale))
            self._publish_chord_sheet()

    # -- the Qt window's Edit sidebars ---------------------------------------------
    #
    # Desktop only, like the volume: the Directives palette or the chord
    # identifier, kept in the config and read back by the Qt window as direct
    # calls; Android sends none of these.

    @property
    def sidebar(self) -> str:
        """The Qt Edit sidebar that is open (``constants.SIDEBARS``), "" when collapsed."""
        return str(self._require_services("the sidebars").config.get("sidebar", DEFAULT_SIDEBAR))

    @_command
    def set_sidebar(self, sidebar: str) -> None:
        """Keep which Qt Edit sidebar is open ("" for none).

        Raises:
            ValueError: For something that isn't one of ``constants.SIDEBARS`` or "".
        """
        if sidebar not in SIDEBARS + ("",):
            raise ValueError(f"sidebar must be one of {SIDEBARS} or empty, got {sidebar!r}")
        self._require_services("the sidebars").config.set("sidebar", sidebar)

    @property
    def sidebar_width(self) -> float:
        """The Qt Edit sidebar's width in the window's layout units."""
        return float(self._require_services("the sidebars").config.get(
            "sidebar_width", DEFAULT_SIDEBAR_WIDTH))

    @_command
    def set_sidebar_width(self, width: float) -> None:
        """Keep the Qt Edit sidebar's width (layout units), clamped to
        ``SIDEBAR_WIDTH_MIN``-``SIDEBAR_WIDTH_MAX`` and rounded to a tenth.

        Raises:
            ValueError: For something that isn't a finite number.
        """
        value = float(width)
        if not math.isfinite(value):
            raise ValueError(f"sidebar width must be a number, got {width!r}")
        value = round(min(max(value, SIDEBAR_WIDTH_MIN), SIDEBAR_WIDTH_MAX), 1)
        self._require_services("the sidebars").config.set("sidebar_width", value)

    @property
    def dismissed_notices(self) -> Tuple[str, ...]:
        """The ids of the one-off notices dismissed for good (the Qt staff
        view's ``staff_rhythm``), oldest first."""
        return tuple(self._require_services("the notices").config.get("dismissed_notices") or ())

    @_command
    def dismiss_notice(self, notice_id: str) -> None:
        """Hide a one-off notice for good: its id is kept in the config.

        Raises:
            ValueError: For an empty id.
        """
        notice_id = str(notice_id)
        if not notice_id:
            raise ValueError("a notice id can't be empty")
        config = self._require_services("the notices").config
        notices = list(config.get("dismissed_notices") or ())
        if notice_id not in notices:
            config.set("dismissed_notices", notices + [notice_id])

    @property
    def show_quick_start_on_startup(self) -> bool:
        """Whether Quick Start opens when the app starts."""
        return bool(self._main.get_show_quick_start_on_startup())

    @_command
    def set_show_quick_start_on_startup(self, show: bool) -> None:
        """Open Quick Start at startup (or not) from now on."""
        self._main.set_show_quick_start_on_startup(bool(show))

    # -- dialog-scoped models ---------------------------------------------------
    #
    # The Settings dialog and the chord identifier keep a viewmodel of their
    # own for as long as they are open (desktop). The session hands them out
    # so the window needn't reach the services; what they change comes back
    # through commands (apply_settings, insert_chord, report_audio_failure).

    def settings_model(self) -> "SettingsViewModel":
        """A new working copy of the settings for a Settings dialog.

        Commit it with ``SettingsViewModel.commit()`` and hand the changes to
        :meth:`apply_settings`.

        Raises:
            RuntimeError: If the session was built without services.
        """
        from chordnotepad.viewmodels.settings_viewmodel import SettingsViewModel

        return SettingsViewModel(self._require_services("the Settings dialog").config)

    def licence_catalog(self, licenses_dir: Path) -> "LicenceCatalog":
        """The licences of this build, for the Licences window (desktop).

        Args:
            licenses_dir: The licence data, ``resources/licenses``
                (``AppPaths.licenses``).

        Raises:
            OSError, ValueError: The licence data is missing or malformed.
        """
        from chordnotepad.services.licence_catalog import load_for_this_app

        return load_for_this_app(licenses_dir)

    def chord_identifier_model(self) -> "ChordIdentifierViewModel":
        """A new model for a chord identifier window.

        Raises:
            RuntimeError: If the session was built without services.
        """
        from chordnotepad.viewmodels.chord_identifier_viewmodel import ChordIdentifierViewModel

        services = self._require_services("the chord identifier")
        model = ChordIdentifierViewModel(
            song_parser_service=services.song_parser, audio_service=services.playback)
        # Names in the song's notation, now and when it changes.
        model.set_notation(self._main.notation.value)
        self._identifier_models.add(model)
        return model

    def settings_values(self) -> SettingsValues:
        """The current settings as plain values (for :meth:`apply_settings`).

        On the Qt desktop they are :class:`~session.settings.DesktopSettingsValues`
        (with the SoundFont, audio driver, log level and colour scheme).

        Raises:
            RuntimeError: If the session was built without services.
        """
        return self._settings_type.read(self._require_services("settings").config.config)

    def chord_sheet_buffer(self, height: float) -> Optional[bytes]:
        """The active chord-sheet view packed as draw ops, for Android.

        Safe to call from any thread, and meant to be called off the
        session thread: it packs (10-40 ms on the emulator) the song the
        strip rendered last, in the view and zoom it shows, from a snapshot
        the session thread replaces whenever ``ChordSheetState`` changes.
        Refetch when ``song_revision``, ``active_view``, ``zoom`` or the
        height changes (a notation switch bumps ``song_revision``). Format: docs/ANDROID.md, "Chord sheet op buffer".

        Args:
            height: The strip's content height in dp (marker lane excluded).

        Returns:
            The buffer, or None without a chord sheet or a rendered song.
        """
        snapshot = self._sheet_snapshot
        if snapshot is None or snapshot[0] is None:
            return None
        from chordnotepad.chord_sheet.pack import pack_view

        song, view_id, zoom, renderers, notation = snapshot
        return pack_view(song, view_id, zoom, float(height), renderers=renderers,
                         notation=notation)

    @property
    def has_chord_sheet(self) -> bool:
        """Whether there is a chord sheet (a ``ChordSheetState`` is published)."""
        return self._chord_sheet is not None

    @property
    def chord_sheet_model(self) -> Optional["ChordSheetViewModel"]:
        """The chord-sheet strip, for the Tk panel's painting only.

        Interim (desktop): the panel replays the strip's renderers over its
        rendered song, which are live objects, so it reads them here and
        observes the strip for repaints. Its commands go through the session.
        Android paints from draw ops sent over the bridge instead.
        """
        return self._chord_sheet

    @property
    def audio_failure_policy(self) -> AudioFailurePolicy:
        """The policy the session reports audio failures by."""
        return self._audio_policy

    # -- queries ----------------------------------------------------------------

    def document_ref(self, document_id: str) -> DocumentRef:
        """The :class:`DocumentRef` for a document the view's picker chose.

        Args:
            document_id: The store's id for it (desktop: the file's path).
        """
        return self._documents.ref_for(document_id)

    @property
    def pending_request(self) -> Optional[object]:
        """The request waiting for an answer, or None (the bridge decodes
        ``respond``'s value by its type)."""
        return self._flows.pending_request

    @property
    def text(self) -> str:
        """The session's copy of the editor text."""
        return self._text

    @property
    def text_revision(self) -> int:
        """The revision of :attr:`text`; it goes up on every change."""
        return self._revision

    def chord_at(self, offset: int) -> Optional[Span]:
        """The chord under ``offset``, from the latest detection.

        Returns:
            A ``CHORD`` or ``CHORD_INVALID`` span, or None.
        """
        chord = chord_at(self._detector.detected_lines, offset)
        if chord is None:
            return None
        kind = SpanKind.CHORD if chord.is_valid else SpanKind.CHORD_INVALID
        return Span(chord.start, chord.end, kind)

    # -- internals --------------------------------------------------------------

    def _require_services(self, what: str) -> "CoreServices":
        if self._services is None:
            raise RuntimeError(f"the session was built without services, which {what} needs")
        return self._services

    def _require_settings_edit(self) -> SettingsEdit:
        if self._settings_edit is None:
            raise RuntimeError("no settings edit is open (begin_settings_edit first)")
        return self._settings_edit

    def _edit_voicings(self, change: Callable[[SettingsEdit], Any]) -> None:
        """Run one voicings-editor command and publish the editor."""
        edit = self._require_settings_edit()
        try:
            change(edit)
        finally:
            edit.bump()
            self._publish_voicing_editor()

    def _publish_voicing_editor(self) -> None:
        if self._settings_edit is not None:
            disk = self._require_services("settings").config.config.voicings
            self._emitter.set_state(self._settings_edit.state(disk))

    def _settings_staging(self) -> SettingsStaging:
        if self._staging is None:
            config_path = self._require_services("settings").appdata.get_config_file_path()
            self._staging = SettingsStaging.beside(Path(config_path))
        return self._staging

    def _stage_settings(self, edit: SettingsEdit, plans: Mapping[str, Any]) -> None:
        """Keep the edit's wrong values in the staging file (or remove it)."""
        voicings = edit.staged_voicings(plans)
        if not voicings and not edit.staged_numbers:
            edit.restored = False
        self._settings_staging().save(voicings, edit.staged_numbers)

    def _publish_settings(self) -> None:
        if self._services is None:
            return
        self._emitter.set_state(SettingsState(
            values=self._settings_type.read(self._services.config.config),
            american_keys=toolbar.key_options("american"),
            european_keys=toolbar.key_options("european"),
            font_size_min=MIN_FONT_SIZE,
            font_size_max=MAX_FONT_SIZE,
            bpm_min=int(toolbar.BPM_SCALE.min_value),
            bpm_max=int(toolbar.BPM_SCALE.max_value),
            max_recent_files_max=MAX_RECENT_LIMIT,
            time_signature_units=TIME_SIGNATURE_UNITS,
        ))

    def _identifier(self) -> "ChordIdentifierViewModel":
        if self._identifier_model is None:
            self._identifier_model = self.chord_identifier_model()
        return self._identifier_model

    @staticmethod
    def _identifier_note(note: str, octave: int) -> str:
        """``note`` spelled as the identifier spells it, checked."""
        from chordnotepad.viewmodels.chord_identifier_viewmodel import (
            NOTE_NAMES, normalize_note_name, note_to_midi,
        )

        name = normalize_note_name(str(note).strip())
        if name not in NOTE_NAMES:
            raise ValueError(f"not a note name: {note!r}")
        if not 0 <= note_to_midi(name, int(octave)) <= 127:
            raise ValueError(f"{name}{octave} is outside the MIDI range")
        return name

    def _play_identifier_note(self, name: str, octave: int) -> None:
        try:
            self._identifier().play_note(name, octave, duration=1.0)
        except AudioInitializationError as e:
            self._report_audio_failure(str(e), from_click=True)

    def _respell_identifier(self, notation: Notation) -> None:
        """The song's notation changed: every identifier shows its names in it."""
        for model in list(self._identifier_models):
            model.set_notation(notation.value)
        if self._services is not None:
            self._publish_identifier()

    def _publish_identifier(self) -> None:
        from chordnotepad.viewmodels.chord_identifier_viewmodel import (
            SOUNDING_SECONDS, note_to_midi, outside_piano, spell,
        )

        notation = self._main.notation.value
        model = self._identifier_model
        if model is None:
            self._emitter.set_state(IdentifierState(
                (), "", None, (), formatting.IDENTIFIER_PROMPT, notation=notation))
            return
        below, above = outside_piano(model.sounding, notation=notation)
        notes = sorted(
            (IdentifierNote(name, octave, note_to_midi(name, octave))
             for name, octave in model.selected_notes),
            key=lambda n: n.midi)
        names = []
        for note in sorted(notes, key=lambda n: n.midi % 12):
            name = spell(note.name, notation)
            if name not in names:
                names.append(name)
        info = model.info_lines
        self._emitter.set_state(IdentifierState(
            notes=tuple(notes),
            notes_text=" ".join(names),
            typed_text_error=self._identifier_error,
            candidates=tuple(model.candidates),
            message="\n".join(info) if info else None,
            sounding=tuple(model.sounding),
            sounding_token=model.sounding_token,
            sounding_seconds=SOUNDING_SECONDS,
            sounding_below=below,
            sounding_above=above,
            notation=notation,
        ))

    def _commit_settings(self, values: SettingsValues) -> "SettingsChanges":
        """Write ``values`` to the config like the Settings dialog does."""
        from chordnotepad.viewmodels.settings_viewmodel import SettingsViewModel

        values.check()
        model = SettingsViewModel(self._require_services("applying settings").config)
        for name, value in values.as_dict().items():
            setattr(model, name, value)
        return model.commit()

    def _require_session_thread(self, name: str) -> None:
        if not self._host.is_session_thread():
            raise RuntimeError(f"AppSession.{name} must be called on the session thread")

    def _entry(self, fn: Callable[..., None]) -> Callable[..., None]:
        """Wrap a callback the session doesn't call itself (timer, observer)
        so its output is batched like a command's."""

        @functools.wraps(fn)
        def run(*args: Any) -> None:
            with self._emitter.batch():
                fn(*args)

        return run

    def _replace_mirror(self, text: str, client_token: int) -> None:
        """Take a new text: bump the revision and keep the viewmodel in step.

        The playhead moves with the text around it (re-snapped to a chord at
        the next detection).
        """
        if self._playhead is not None:
            moved = _shift_offset(self._text, text, self._playhead)
            if moved != self._playhead:
                self._playhead = moved
                self._publish_playback(self._playback)
        # An edit may change the loops: the playhead goes back to its chord's
        # first pass rather than keep a pass the new song may not have.
        if self._playhead_pass:
            self._playhead_pass = 0
            self._publish_chord_sheet()
        self._text = text
        self._revision += 1
        self._client_token = client_token
        # The main viewmodel still holds the document text (playback, save,
        # export read it) and raises the modified flag.
        self._main.on_text_changed(text)

    def _arm_detection(self) -> None:
        self._cancel_detection()
        self._detect_timer = self._host.call_later(
            self._detection_delay_s, self._entry(self._on_detection_due))

    def _cancel_detection(self) -> None:
        timer, self._detect_timer = self._detect_timer, None
        if timer is not None:
            timer.cancel()

    def _on_detection_due(self) -> None:
        self._detect_timer = None
        self._detect_now()

    def _detect_now(self, publish_toolbar: bool = True) -> None:
        """Detect the text now. The toolbar follows (the song's directives
        set its values) unless the caller publishes it itself, later."""
        self._cancel_detection()
        self._detector.on_text_changed(self._text)
        self._detected_text = self._text
        self._publish_highlight()
        self._publish_song_defaults()
        if publish_toolbar:
            self._publish_toolbar()
        self._snap_playhead()

    def _publish_highlight(self) -> None:
        self._spans = compute_spans(self._detector.detected_lines, self._text)
        self._emitter.set_state(HighlightState(self._revision, self._client_token, self._spans))

    # -- editing internals ------------------------------------------------------

    def _edits_allowed(self, what: str) -> bool:
        """Programmatic edits wait for playback to stop (the editor is locked)."""
        if self._playback_status() is PlaybackStatus.IDLE:
            return True
        logger.info("Ignoring %s while a song is playing", what)
        self._emitter.emit(EditRefused(formatting.EDIT_REFUSED_MESSAGE))
        return False

    def _region(self, selection: Selection) -> Optional[Tuple[int, int]]:
        """A command's selection as ``(start, end)``, or None for none/empty.

        Raises:
            ValueError: If it is outside the text or reversed.
        """
        if selection is None:
            return None
        start, end = (int(x) for x in selection)
        if not 0 <= start <= end <= len(self._text):
            raise ValueError(f"selection {start}-{end} outside the text (length {len(self._text)})")
        return (start, end) if start < end else None

    @contextlib.contextmanager
    def _undo_policy(self, policy: UndoPolicy) -> Iterator[None]:
        """Give the edits the viewmodel makes meanwhile ``policy``."""
        previous, self._edit_undo = self._edit_undo, policy
        try:
            yield
        finally:
            self._edit_undo = previous

    @contextlib.contextmanager
    def _cursor_kept(self, cursor: Optional[int]) -> Iterator[None]:
        """While a command rewrites the text in place (transpose, convert),
        the view's cursor at ``cursor`` stays on its line and column; with
        None, it goes to the start of the first line that changed.

        Raises:
            ValueError: If ``cursor`` is outside the text.
        """
        if cursor is not None and not 0 <= cursor <= len(self._text):
            raise ValueError(f"cursor {cursor} outside the text (length {len(self._text)})")
        previous, self._kept_cursor = self._kept_cursor, (-1 if cursor is None else cursor)
        try:
            yield
        finally:
            self._kept_cursor = previous

    def _splice(self, start: int, end: int, replacement: str,
                undo: UndoPolicy = UndoPolicy.PLAIN, cursor: Optional[int] = None,
                anchor: Optional[int] = None) -> None:
        """Make an edit: update the copies, tell the views, re-detect at once.

        A ``reset`` edit is delivered even if it changes nothing (a document
        with the same text was opened): the views still start a new undo
        history. The cursor goes after the replacement unless ``cursor``
        (an offset into the new text) says otherwise; with ``anchor`` the
        view selects from it to the cursor.
        """
        dropped_playhead = undo is UndoPolicy.RESET and self._playhead is not None
        if undo is UndoPolicy.RESET:
            # Another document (or a restored draft): its playhead starts over.
            self._playhead = None
        if start != end or replacement or undo is UndoPolicy.RESET:
            old = self._text
            self._replace_mirror(old[:start] + replacement + old[end:], 0)
            self._emitter.emit(TextEdited(
                self._revision, start, end, replacement, undo,
                start + len(replacement) if cursor is None else cursor, anchor))
        if dropped_playhead:
            # The views hear it too (New's empty text has no chord to snap to).
            self._publish_playback(self._playback)
        self._detect_now()

    def _on_text_replaced(self, text: str) -> None:
        """The viewmodel replaced the document text (open, new, or a command)."""
        if text != self._text:
            cursor = None
            if self._kept_cursor is not None:
                # A command rewrote the lines in place: the cursor stays put.
                if self._kept_cursor < 0:
                    # Not told: the start of the first line that changed.
                    cursor = text.rfind("\n", 0, _common_prefix(self._text, text)) + 1
                else:
                    cursor = _same_place(self._text, text, self._kept_cursor)
            self._splice(0, len(self._text), text, self._edit_undo, cursor)
        else:
            self._detect_now()

    def _labels(self) -> Tuple[str, ...]:
        """The labels in the current text (parsed afresh if detection is pending)."""
        lines = (self._detector.detected_lines if self._detect_timer is None
                 else self._detector.detect_chords(self._text))
        return directives.existing_labels(lines)

    def _insert_directive_flow(self, kind: str, at: int) -> Flow:
        """Ask for a directive's fields, check them and insert the directive."""
        notation = self._main.notation.value
        keys = toolbar.insert_key_options(notation) if kind == "key" else ()
        fields = yield InsertDirectiveRequest(0, kind, self._labels(), notation, keys)
        if fields is None:
            return
        try:
            # Checked against the labels now: the text may have changed.
            text = directives.build_directive(
                kind, fields, existing_labels=self._labels(), notation=notation)
        except directives.InvalidDirective as e:
            self._emitter.emit(UserError(e.problem.title, e.problem.message))
            return
        if not self._edits_allowed("insert directive"):
            return
        # The text may have changed while the user was answering.
        at = min(at, len(self._text))
        self._splice(at, at, self._spaced_before(at, text) + " ")
        self._set_edit_status(formatting.inserted_status(text))

    def _spaced_before(self, at: int, text: str) -> str:
        """``text`` with a space in front when the character before ``at``
        isn't whitespace, so an insert doesn't join the chord or word there."""
        if at > 0 and not self._text[at - 1].isspace():
            return " " + text
        return text

    def _score_capos(self) -> None:
        """Score the open Suggest Capo dialog's capos on the worker (``computing``)."""
        dialog = self._capo
        if self._capo_job is not None:
            self._capo_job.cancel()  # superseded: its result would be stale anyway
            self._capo_job = None
        if dialog.region is not None and dialog.region[1] > len(self._text):
            dialog.region = None  # the text changed under the selection
        dialog.revision = self._revision
        dialog.rows = ()
        dialog.message = ""
        job = self._main.capo_job(dialog.voicing, dialog.region)
        if job is None:
            # Not a fretboard voicing (there were none to offer).
            dialog.status = CAPO_ERROR
            dialog.message = formatting.CAPO_NO_VOICING
            self._publish_capo_advice()
            return
        dialog.status = CAPO_COMPUTING
        self._capo_job = self._worker.submit(
            job, self._entry(functools.partial(self._on_capos_ranked, dialog)), pass_abort=True)
        self._publish_capo_advice()

    def _on_capos_ranked(self, dialog: "_CapoAdvice", outcome: Outcome) -> None:
        """The worker ranked the capos for ``dialog`` (or failed to)."""
        if self._capo is not dialog:
            return  # closed or opened again since
        self._capo_job = None
        if not outcome.ok:
            error = outcome.error
            logger.error("Suggest Capo couldn't score the capos: %s", error,
                         exc_info=(type(error), error, error.__traceback__))
            dialog.status = CAPO_ERROR
            dialog.message = formatting.capo_failed_message(error)
        elif not outcome.value:
            dialog.status = CAPO_READY
            dialog.message = formatting.CAPO_NO_CHORDS
        else:
            current = self._main.current_capo(dialog.region)
            dialog.status = CAPO_READY
            dialog.rows = tuple(
                CapoRow(capo=choice.capo,
                        label=formatting.capo_row_label(choice.capo, choice.shapes, choice.ease),
                        shapes=formatting.capo_shapes_text(choice.shapes), ease=choice.ease,
                        recommended=choice.recommended, current=choice.capo == current)
                for choice in outcome.value)
        self._publish_capo_advice()

    def _close_capo_advice(self) -> None:
        """Close the Suggest Capo dialog (if open), calling off its scoring."""
        if self._capo_job is not None:
            self._capo_job.cancel()
            self._capo_job = None
        if self._capo is None:
            return
        self._capo = None
        self._publish_capo_advice()

    def _publish_capo_advice(self) -> None:
        dialog = self._capo
        if dialog is None:
            self._emitter.set_state(INACTIVE_CAPO_ADVICE)
            return
        self._emitter.set_state(CapoAdviceState(
            active=True,
            scope=formatting.capo_scope_text(dialog.region is not None),
            voicings=dialog.voicings,
            voicing=dialog.voicing,
            status=dialog.status,
            message=dialog.message,
            playing=self._playback_status() is not PlaybackStatus.IDLE,
            rows=dialog.rows,
        ))

    # -- document internals -----------------------------------------------------

    @staticmethod
    def _name_problem(name: str) -> Optional[str]:
        """Why ``name`` can't name a document, or None if it can."""
        stripped = name.strip()
        if not stripped:
            return formatting.NAME_EMPTY
        if "/" in name or "\\" in name:
            return formatting.NAME_HAS_SEPARATOR
        if any(ord(c) < 32 or ord(c) == 127 for c in name):
            return formatting.NAME_CONTROL
        if stripped in (".", ".."):
            return formatting.NAME_RESERVED
        if len(name.encode("utf-8")) > formatting.MAX_NAME_BYTES:
            return formatting.NAME_TOO_LONG
        return None

    def _with_extension(self, name: str) -> str:
        """``name`` (stripped) with the open document's extension (``.txt``
        for a new one), unless it already ends with it."""
        name = name.strip()
        current = self._main.current_document
        source = current.display_name if current is not None else formatting.UNTITLED_FILE_NAME
        extension = os.path.splitext(source)[1]
        if extension and not name.lower().endswith(extension.lower()):
            name += extension
        return name

    @staticmethod
    def _as_ref(value: object) -> Optional[DocumentRef]:
        """A document a view handed over (a command argument or an answer)."""
        if value is None or isinstance(value, DocumentRef):
            return value
        raise TypeError(f"expected a DocumentRef or None, not {value!r}")

    @staticmethod
    def _as_flow(step: SubFlow) -> Flow:
        """Run a step that reports success as a flow of its own."""
        yield from step

    def _confirm_discard(self) -> SubFlow:
        """With unsaved changes, ask whether to save them; True to go on."""
        if not self._main.is_modified:
            return True
        answer = yield ConfirmDiscardRequest(0)
        if answer == DiscardChoice.SAVE:
            # A failed or cancelled save stops what was being done, so the
            # changes aren't lost.
            return (yield from self._save_flow())
        if answer == DiscardChoice.DISCARD:
            return True
        if answer not in (None, DiscardChoice.CANCEL):
            logger.warning("Unknown answer %r to the unsaved-changes question; cancelling",
                           answer)
        return False

    def _save_flow(self) -> SubFlow:
        """Save to the open document, or ask for a name if there is none or
        it is read-only."""
        ref = self._main.current_document
        if ref is None or self._is_read_only(ref):
            return (yield from self._save_as_flow())
        return self._write_document(ref)

    def _save_as_flow(self, suggested: Optional[str] = None) -> SubFlow:
        """Ask where to save (suggesting ``suggested``), then save there."""
        current = self._main.current_document
        # A name with its extension: the Flatpak's portal dialog only grants
        # access to the exact name chosen, so ".txt" can't be added later.
        if suggested is None:
            # An untitled song that wasn't renamed: its first lyric line.
            suggested = (current.display_name if current is not None
                         else self._pending_name
                         or song_name.song_file_name(self._text, self._main.notation.value))
        ref = self._as_ref((yield PickDocumentRequest(0, PickMode.SAVE, suggested)))
        if ref is None:
            return False
        return self._write_document(ref)

    def _write_document(self, ref: DocumentRef) -> bool:
        """Write the text to ``ref``; it becomes the open, unmodified document."""
        if not self._main.save_file_as(ref):
            self._file_error(formatting.SAVE_FAILED, ref)
            return False
        self._pending_name = None
        # Written, so writable (Save As may pick the same document).
        self._read_only_id = None
        self._publish_document()
        self._remember(ref)
        self._set_status(formatting.saved_status(ref.location, self._main.save_note))
        return True

    def _new_flow(self) -> Flow:
        if not (yield from self._confirm_discard()):
            return
        self._pending_name = None
        self._close_capo_advice()
        # Another document: the views start a new undo history, so Undo
        # can't bring the old song's text into the new one.
        revision = self._revision
        with self._undo_policy(UndoPolicy.RESET):
            self._main.new_file()
        self._publish_document()
        if self._revision == revision:
            # The text was already empty: still a new undo history.
            self._splice(0, len(self._text), self._text, UndoPolicy.RESET)
        self._set_status(formatting.NEW_DOCUMENT_STATUS)

    def _open_flow(self, ref: Optional[DocumentRef], read_only: bool = False) -> Flow:
        if not (yield from self._confirm_discard()):
            return
        if ref is None:
            ref = self._as_ref((yield PickDocumentRequest(0, PickMode.OPEN, "")))
            if ref is None:
                return
        # The text arrives through the viewmodel (_on_text_replaced) as one
        # reset edit, highlighted at once; the directives then set the toolbar.
        revision = self._revision
        previous_read_only = self._read_only_id
        self._read_only_id = ref.id if read_only else None
        with self._undo_policy(UndoPolicy.RESET):
            opened = self._main.open_file(ref)
        if not opened:
            self._read_only_id = previous_read_only
            self._file_error(formatting.OPEN_FAILED, ref)
            # A recent document that has gone leaves the list now (reading
            # the list prunes it), not at the next open or save.
            self._publish_recent()
            return
        if self._revision == revision:
            # Same text as before: still a new undo history in the views.
            self._splice(0, len(self._text), self._text, UndoPolicy.RESET)
        self._close_capo_advice()
        self._pending_name = None
        self._remember(ref)
        self._set_status(formatting.opened_status(ref.location))

    def _recover_flow(self, text: str, ref: Optional[DocumentRef], name: Optional[str]) -> Flow:
        if not (yield from self._confirm_discard()):
            return
        revision = self._revision
        self._close_capo_advice()
        self._pending_name = name if ref is None else None
        self._read_only_id = None
        with self._undo_policy(UndoPolicy.RESET):
            self._main.restore_document(text, ref, True)
        self._publish_document()
        if self._revision == revision:
            # Same text as before: still a new undo history in the views.
            self._splice(0, len(self._text), self._text, UndoPolicy.RESET)
        shown = ref.display_name if ref is not None else name or formatting.UNTITLED
        self._set_status(formatting.recovered_status(shown))

    def _export_stem(self) -> str:
        """The name an export suggests, without its extension: the
        document's, else the name an untitled song was given, else its first
        lyric line (``session.song_name``)."""
        current = self._main.current_document
        if current is not None:
            return current.stem
        if self._pending_name:
            return os.path.splitext(self._pending_name)[0]
        return song_name.lyric_name(self._text, self._main.notation.value)

    def _export_flow(self) -> Flow:
        if not self._main.has_chords_to_export():
            # Before the picker: on Android picking a name already makes the file.
            self._emitter.emit(UserError(
                formatting.FILE_ERROR_TITLE, formatting.NO_CHORDS_TO_EXPORT_MESSAGE))
            return
        suggested = formatting.midi_export_name(self._export_stem())
        ref = self._as_ref((yield PickDocumentRequest(0, PickMode.EXPORT_MIDI, suggested)))
        if ref is None:
            return
        # Rendered off the session thread from a snapshot of the song now.
        job = self._main.midi_export_job()
        export = self._begin_export(ref, "midi")
        self._set_status(formatting.exporting_midi_status(ref.location))
        handle = self._worker.submit(job, self._entry(functools.partial(self._on_midi_rendered, ref)))
        if export is not None:
            export.job = handle

    def _on_midi_rendered(self, ref: DocumentRef, outcome: Outcome) -> None:
        """The worker rendered (or failed to render) a MIDI export: write it."""
        # Not remembered as recent: exports aren't documents to reopen here.
        if self._main.finish_midi_export(ref, outcome.value, outcome.error):
            if not self._export_written(ref):
                self._set_status(formatting.exported_midi_status(ref.location, self._platform))
        else:
            self._export_ended(ref)
            self._set_status(formatting.READY)
            self._file_error(formatting.EXPORT_FAILED, ref)

    def _audio_export_flow(self) -> Flow:
        # Both checks before the picker: on Android picking a name already
        # makes the file.
        if self._audio_job is not None:
            self._emitter.emit(UserError(
                formatting.AUDIO_EXPORT_BUSY_TITLE, formatting.AUDIO_EXPORT_BUSY_MESSAGE))
            return
        if not self._main.has_chords_to_export():
            self._emitter.emit(UserError(
                formatting.FILE_ERROR_TITLE, formatting.NO_CHORDS_TO_EXPORT_AUDIO_MESSAGE))
            return
        problem = self._main.audio_export_problem()
        if problem:
            self._emitter.emit(UserError(
                formatting.FILE_ERROR_TITLE, f"{formatting.AUDIO_EXPORT_FAILED}:\n{problem}"))
            return
        suggested = formatting.audio_export_name(self._export_stem())
        ref = self._as_ref((yield PickDocumentRequest(0, PickMode.EXPORT_AUDIO, suggested)))
        if ref is None or self._audio_job is not None:
            return
        # The song and Play's sound as they are now; rendered, played and
        # written to ref off the session thread.
        handle: List[Job] = []
        worker = self._audio_worker

        def progress(fraction: float) -> None:
            # On the job's thread: the status follows on the session thread.
            if not worker.is_shut_down:
                self._host.post(self._entry(
                    functools.partial(self._on_audio_progress, handle, fraction)))

        job = self._main.audio_export_job(ref, self._export_temp_dir, progress)
        export = self._begin_export(ref, "audio")
        self._set_status(formatting.exporting_audio_status(0.0))
        self._audio_job = worker.submit(
            job, self._entry(functools.partial(self._on_audio_exported, ref)), pass_abort=True)
        handle.append(self._audio_job)
        if export is not None:
            export.job = self._audio_job

    def _on_audio_progress(self, handle: List[Job], fraction: float) -> None:
        """The audio export rendered ``fraction`` of the song (it's still running)."""
        if not handle or handle[0] is not self._audio_job or fraction >= 1.0:
            return      # another export's, or the end (its own status follows)
        if self._saves_export_after_write:
            export = next((e for e in self._exports.values() if e.job is handle[0]), None)
            if export is None:
                return  # the app finished with it already (saved or cancelled)
            export.progress = fraction
            self._publish_export()
        self._set_status(formatting.exporting_audio_status(fraction))

    def _on_audio_exported(self, ref: DocumentRef, outcome: Outcome) -> None:
        """The audio export wrote its file to ``ref``, or failed."""
        self._audio_job = None
        # Not remembered as recent: exports aren't documents to reopen here.
        if self._main.finish_audio_export(ref, outcome.error):
            if not self._export_written(ref):
                self._set_status(formatting.exported_audio_status(ref.location, self._platform))
            return
        self._export_ended(ref)
        self._set_status(formatting.READY)
        message = formatting.file_error_message(
            formatting.AUDIO_EXPORT_FAILED, ref.location, self._main.last_error)
        if self._picker_creates_file:
            # The picker made the file, and the store can't delete it.
            message += "\n\n" + formatting.export_left_file_note(ref.display_name)
        self._emitter.emit(UserError(formatting.FILE_ERROR_TITLE, message))

    def _pdf_export_flow(self, page: str) -> Flow:
        stem = self._export_stem()
        suggested = formatting.pdf_export_name(stem)
        ref = self._as_ref((yield PickDocumentRequest(0, PickMode.EXPORT_PDF, suggested)))
        if ref is None:
            return
        layout = print_layout.layout_song(
            self._text, self._main.notation.value, stem or formatting.UNTITLED, page)
        self._begin_export(ref, "pdf")
        answer = yield PaintPdfRequest(0, ref, layout)
        # Not remembered as recent: exports aren't documents to reopen here.
        if answer == "":
            if not self._export_written(ref):
                self._set_status(formatting.exported_pdf_status(ref.location, self._platform))
            return
        if self._saves_export_after_write and ref.id not in self._exports:
            return      # the app called the export off (export_finished) meanwhile
        self._export_ended(ref)
        reason = answer if isinstance(answer, str) else None
        message = formatting.file_error_message(
            formatting.PDF_EXPORT_FAILED, ref.location, reason)
        if self._picker_creates_file:
            # The picker made the file, and the store can't delete it.
            message += "\n\n" + formatting.export_left_file_note(ref.display_name)
        self._emitter.emit(UserError(formatting.FILE_ERROR_TITLE, message))

    # -- exports the app saves after they are written (iOS) -----------------------

    def _begin_export(self, ref: DocumentRef, kind: str) -> Optional[_PendingExport]:
        """Remember an export whose file the app saves once it is written
        (``SAVES_EXPORT_AFTER_WRITE``) and publish it; None elsewhere."""
        if not self._saves_export_after_write:
            return None
        export = _PendingExport(ref, kind)
        self._exports.pop(ref.id, None)
        self._exports[ref.id] = export
        self._publish_export()
        return export

    def _export_written(self, ref: DocumentRef) -> bool:
        """``ref``'s file is written. Where the app saves it afterwards, it
        now waits for the export picker: True, and the status says nothing
        yet. False where the export is done."""
        if not self._saves_export_after_write:
            return False
        export = self._exports.get(ref.id)
        if export is not None:
            export.written = True
            export.job = None
            if export.progress is not None:
                export.progress = 1.0
                # Rendered and written; the status still says it isn't saved.
                self._set_status(formatting.exporting_audio_status(1.0))
            self._publish_export()
        # An export the app already finished with (it can report a save
        # before the write's outcome reaches this thread) says nothing more.
        return True

    def _export_ended(self, ref: DocumentRef) -> None:
        """``ref``'s export failed: it is no longer pending."""
        if self._exports.pop(ref.id, None) is not None:
            self._publish_export()

    def _publish_export(self) -> None:
        if not self._saves_export_after_write:
            return
        if not self._exports:
            self._emitter.set_state(ExportState())
            return
        export = next(reversed(self._exports.values()))
        self._emitter.set_state(ExportState(
            document_id=export.ref.id, kind=export.kind, progress=export.progress,
            written=export.written))

    def _close_flow(self) -> Flow:
        if not (yield from self._confirm_discard()):
            return
        self._emitter.emit(CloseApproved())

    def _remember(self, ref: DocumentRef) -> None:
        """Put ``ref`` at the front of the recent list (the one place that does)."""
        self._documents.add_recent(ref)
        self._publish_recent()

    def _file_error(self, action: str, ref: DocumentRef) -> None:
        self._emitter.emit(UserError(
            formatting.FILE_ERROR_TITLE,
            formatting.file_error_message(action, ref.location, self._main.last_error)))

    def _is_read_only(self, ref: Optional[DocumentRef]) -> bool:
        """Whether ``ref`` was opened without write access."""
        return ref is not None and ref.id == self._read_only_id

    def _publish_document(self, _changed: Any = None) -> None:
        ref = self._main.current_document
        modified = self._main.is_modified
        name = ref.display_name if ref is not None else self._pending_name
        self._emitter.set_state(DocumentState(
            display_name=name or formatting.UNTITLED,
            location=ref.location if ref is not None else None,
            is_modified=modified,
            title=formatting.window_title(name, modified),
            document_id=ref.id if ref is not None else None,
            read_only=self._is_read_only(ref),
        ))

    def _publish_recent(self) -> None:
        """Publish the recent list (reading it prunes documents that are gone)."""
        self._emitter.set_state(RecentDocumentsState(tuple(self._documents.recent())))

    def _feed_chord_sheet(self, _changed: Any = None) -> None:
        """Send the parsed song and key to the chord sheet (it debounces)."""
        if self._chord_sheet is None or not self._started:
            return
        self._chord_sheet.set_song(self._detector.detected_lines, self._main.key)

    def _on_notation_changed(self, notation: Notation) -> None:
        """Detect in the new notation and respell the key in it.

        Also reached from convert, whose ``TextEdited`` is already queued, so
        the views get the edit first and then its highlight.
        """
        self._detector.set_notation(notation.value)
        self._detect_now(publish_toolbar=False)
        self._publish_editor()
        key = self._main.key
        if key:
            converted = toolbar.convert_key(key, notation.value)
            if converted != key:
                self._main.set_key(converted)
        self._publish_toolbar()
        # The sheet draws note names in the notation: a new revision makes
        # the views refetch their buffers.
        if self._chord_sheet is not None:
            self._sheet_revision += 1
            self._publish_chord_sheet()

    def _publish_editor(self, _changed: Any = None) -> None:
        self._emitter.set_state(EditorState(
            font_family=self._main.font_family,
            font_size=self._main.font_size,
            read_only=self._playback.status is not PlaybackStatus.IDLE,
            notation=self._main.notation.value,
            word_wrap=self._main.word_wrap,
        ))

    def _voicing_groups(self) -> Tuple[Tuple[MenuItem, ...], ...]:
        return formatting.voicing_menu_groups(self._main.get_voicings())

    def _report_voicing_failure(self, _changed: Any = None) -> None:
        """Tell the user when the voicing just chosen or loaded couldn't be
        built and playback fell back to Piano (once per choice or load)."""
        reason = self._main.voicing_failure
        if isinstance(reason, str) and reason:
            self._emitter.emit(UserError(formatting.UNUSABLE_VOICING_TITLE, reason))

    def _publish_voicing_menu(self, _changed: Any = None) -> None:
        locked = self._voicing_locked = self._playback_status() is PlaybackStatus.PLAYING
        self._emitter.set_state(VoicingMenuState(
            selected=self._main.get_voicing(), groups=self._voicing_groups(),
            locked_reason=formatting.VOICING_LOCKED_REASON if locked else None))

    def _on_render_input_changed(self, _changed: Any = None) -> None:
        if self._playback_status() is PlaybackStatus.PAUSED:
            self._render_stale = True

    def _publish_instrument_menu(self) -> None:
        current = self._main.get_instrument()
        self._emitter.set_state(InstrumentMenuState(
            current=current,
            families=formatting.instrument_families(
                self._main.get_available_instruments(), current),
        ))

    def _on_chord_sheet_song(self, song: Any) -> None:
        self._sheet_revision += 1
        self._publish_chord_sheet()
        sections = song_sections(song)
        if sections != self._sections:
            self._sections = sections
            self._publish_playback(self._playback)
        # The new song may know the playhead's bar.
        if self._position_status and self._playback.status is PlaybackStatus.IDLE:
            self._set_idle_status()

    def _cursor_index(self) -> Optional[int]:
        """The strip's index of the playhead's chord (in its pass)."""
        found = self._playhead_strip_chord()
        return found[0] if found is not None else None

    def _strip_chord(self, start: Optional[int],
                     occurrence: int = 0) -> Optional[Tuple[int, int, int]]:
        """``(index, bar, total_bars)`` of the strip chord starting at ``start``,
        its ``occurrence``-th (0: the first) in the loop-unrolled song."""
        sheet = self._chord_sheet
        song = sheet.rendered_song if sheet is not None else None
        if start is None or song is None:
            return None
        seen = 0
        for index, rendered in enumerate(song.chords):
            source = rendered.chord_info
            if source is not None and source.start == start and not rendered.skipped:
                if seen == occurrence:
                    return index, rendered.song_bar or rendered.bar, song.total_bars
                seen += 1
        return None

    def _playhead_strip_chord(self) -> Optional[Tuple[int, int, int]]:
        """:meth:`_strip_chord` of the playhead in its pass; its first pass
        when the strip's song doesn't have that pass."""
        found = None
        if self._playhead_pass:
            found = self._strip_chord(self._playhead, self._playhead_pass)
        return found if found is not None else self._strip_chord(self._playhead)

    def _playback_pass(self) -> int:
        """The pass Play starts the playhead's chord in: the playhead's, if
        the strip's song has it, else the first (0)."""
        if self._playhead_pass and self._strip_chord(
                self._playhead, self._playhead_pass) is not None:
            return self._playhead_pass
        return 0

    def _pass_of_strip(self, index: int) -> int:
        """Which pass strip chord ``index`` is of its text chord: how many
        times the same chord comes before it in the loop-unrolled song."""
        sheet = self._chord_sheet
        song = sheet.rendered_song if sheet is not None else None
        if song is None or not 0 <= index < len(song.chords):
            return 0
        source = song.chords[index].chord_info
        if source is None:
            return 0
        return sum(1 for rendered in song.chords[:index]
                   if rendered.chord_info is not None and not rendered.skipped
                   and rendered.chord_info.start == source.start)

    def _pass_of_ping(self, chord: "ChordInfo", chord_index: Optional[int]) -> int:
        """The pass a ping's chord is in, from its index in the played song
        (which indexes as the strip's does); 0 when the strip's song doesn't
        have that chord there."""
        sheet = self._chord_sheet
        song = sheet.rendered_song if sheet is not None else None
        if song is None or chord_index is None or not 0 <= chord_index < len(song.chords):
            return 0
        source = song.chords[chord_index].chord_info
        if source is None or source.start != chord.start:
            return 0
        return self._pass_of_strip(chord_index)

    def _chart_index_of_tap(self, chord: "ChordInfo") -> Optional[int]:
        """The chord sheet's chord whose notes a tap on text chord ``chord``
        sounds (``click_plays_chart_voicing``), or None for click-to-hear's
        own picker.

        Only from a render of the text as it is now: detection is up to
        date (``_detected_text``), the sheet's song is the render of the
        latest song it was fed (``render_is_current``: the lines, the key and
        the voicing), and the strip chord has the tapped chord's span and
        name. Of a chord a loop repeats, the occurrence in the pass the
        paused (or playing) song is in when that pass has it, else the
        first. Logs which way the tap goes.
        """
        if not self._main.click_plays_chart_voicing:
            logger.debug("Click-to-hear: %s with the click picker (setting off)", chord.chord)
            return None
        sheet = self._chord_sheet
        song = sheet.rendered_song if sheet is not None else None
        if song is None:
            logger.debug("Click-to-hear: %s with the click picker (no chord sheet render)",
                         chord.chord)
            return None
        if self._detected_text != self._text or not sheet.render_is_current:
            logger.debug("Click-to-hear: %s with the click picker (the chord sheet's render "
                         "is older than the text)", chord.chord)
            return None
        occurrences = [
            i for i, rendered in enumerate(song.chords)
            if not rendered.skipped and getattr(rendered, "midi_notes", None)
            and _same_chord(rendered.chord_info, chord)]
        if not occurrences:
            logger.debug("Click-to-hear: %s with the click picker (not in the chord sheet)",
                         chord.chord)
            return None
        index = occurrences[0]
        current = self._sounding_strip_index()
        if current is not None:
            index = next((i for i in occurrences if _same_pass(song.chords, i, current)), index)
        logger.debug("Click-to-hear: %s as the chord sheet shows it (chord %d, pass %d)",
                     chord.chord, index, self._pass_of_strip(index) + 1)
        return index

    def _sounding_strip_index(self) -> Optional[int]:
        """The strip index of the chord a paused or playing song is on, or
        None when idle (or the strip doesn't have it there)."""
        if self._playback_status() is PlaybackStatus.IDLE:
            return None
        if self._tracks_playhead:
            # Pings keep the playhead on the sounding chord in its pass.
            found = self._playhead_strip_chord()
            return found[0] if found is not None else None
        sheet = self._chord_sheet
        song = sheet.rendered_song if sheet is not None else None
        index, span = self._playback.chord_index, self._playback.playing_span
        if song is None or index is None or span is None or not 0 <= index < len(song.chords):
            return None
        source = song.chords[index].chord_info
        return index if source is not None and source.start == span.start else None

    def _text_chord_of_strip(self, index: int) -> Optional["ChordInfo"]:
        """The valid chord of the current text that strip chord ``index`` is
        (same span and name), or None (a rest, out of range, or a strip
        rendered from other text)."""
        sheet = self._chord_sheet
        song = sheet.rendered_song if sheet is not None else None
        if song is None or not 0 <= index < len(song.chords):
            return None
        rendered = song.chords[index]
        source = rendered.chord_info
        if source is None or rendered.skipped:
            return None
        chord = chord_at(self._detector.detected_lines, source.start)
        if (chord is None or not chord.is_valid or chord.start != source.start
                or chord.end != source.end or chord.chord != source.chord):
            return None
        return chord

    def _publish_chord_sheet(self, _changed: Any = None) -> None:
        sheet = self._chord_sheet
        if sheet is None:
            return
        available = set(sheet.available_views)
        # The notation is read here, on the session thread: the buffer is
        # packed off it and must not read the main viewmodel.
        self._sheet_snapshot = (sheet.rendered_song, sheet.active_view,
                                sheet.zoom, tuple(sheet.renderers),
                                self._main.notation.value)
        self._emitter.set_state(ChordSheetState(
            visible=sheet.visible,
            height=sheet.height,
            active_view=sheet.active_view,
            views=tuple(ChordSheetView(r.id, r.label, r.id in available)
                        for r in sheet.renderers),
            disabled_reason=sheet.fretted_views_unavailable_reason,
            zoom=sheet.zoom,
            zoom_supported=sheet.zoom_supported,
            current_index=sheet.current_index,
            song_revision=self._sheet_revision,
            cursor_index=self._cursor_index(),
        ))

    def _on_toolbar_value(self, _changed: Any = None) -> None:
        """A toolbar value changed: the toolbar and the song's defaults follow."""
        self._publish_toolbar()
        self._publish_song_defaults()

    def _song_defaults(self) -> SongDefaultsState:
        locked = self._playback_status() is PlaybackStatus.PLAYING
        return song_defaults.song_defaults(
            self._detector.detected_lines, self._main.bpm,
            (self._main.time_signature_beats, self._main.time_signature_unit),
            self._main.key,
            formatting.SONG_DEFAULTS_LOCKED_REASON if locked else None)

    def _publish_song_defaults(self) -> None:
        self._emitter.set_state(self._song_defaults())

    def _setting_directives(self) -> song_defaults.SettingDirectives:
        """The directives with which the song sets its starting values."""
        return song_defaults.setting_directives(self._detector.detected_lines)

    def _directive_text(self, directive: Any) -> Optional[str]:
        """``directive`` as written in the song, or None."""
        if directive is None:
            return None
        return self._detected_text[directive.start:directive.end]

    def _publish_toolbar(self, _changed: Any = None) -> None:
        status = self._playback.status
        idle = status is PlaybackStatus.IDLE
        playing = status is PlaybackStatus.PLAYING
        notation = self._main.notation.value
        # What the song starts with: its directives over the document's values.
        start = self._song_defaults()
        setting = self._setting_directives()
        bpm = int(start.tempo.value)
        beats, unit = (int(v) for v in start.time.value.split("/"))
        if idle:
            # PlaybackState shows the song's starting key and time while
            # nothing plays: an edit or a toolbar change moves them.
            key = start.key.value or None
            if (self._playback.key, self._playback.time_signature) != (key, (beats, unit)):
                self._playback = dataclasses.replace(
                    self._playback, key=key, time_signature=(beats, unit), tempo_clamped=None)
                self._emitter.set_state(self._playback)
        self._emitter.set_state(ToolbarState(
            notation=notation,
            bpm=bpm,
            bpm_display=(self._effective_bpm
                         if not idle and self._effective_bpm is not None else bpm),
            bpm_editable=not playing and setting.tempo is None,
            multiplier_pct=round(self._main.bpm_multiplier * 100.0, 6),
            key=toolbar.shown_key(start.key.value or None, notation),
            key_options=toolbar.key_options(notation),
            beats=beats,
            unit=unit,
            metronome=self._main.metronome_enabled,
            play_action=_PLAY_ACTIONS[status],
            bpm_set_by=self._directive_text(setting.tempo),
            time_set_by=self._directive_text(setting.time),
            key_set_by=self._directive_text(setting.key),
        ))

    # -- playback internals -----------------------------------------------------

    def _playback_status(self) -> PlaybackStatus:
        if not self._main.is_playing:
            return PlaybackStatus.IDLE
        return PlaybackStatus.PAUSED if self._main.is_paused else PlaybackStatus.PLAYING

    def _set_status(self, text: str) -> None:
        self._position_status = False
        self._edit_status = False
        self._emitter.set_state(StatusState(text))

    def _set_edit_status(self, text: str) -> None:
        """A status that reports what an edit command did; the user's next
        change to the text clears it (see ``set_text``)."""
        self._set_status(text)
        self._edit_status = True

    def _set_idle_status(self) -> None:
        """The status while nothing plays: Android shows the playhead's bar
        (``Bar 6/24``) when it is known, else (and on desktop) "Ready"."""
        if not self._position_status_texts:
            self._set_status(formatting.READY)
            return
        bar, total = self._playhead_bar()
        self._set_status(formatting.position_status(bar, total))
        self._position_status = True

    def _set_paused_status(self) -> None:
        if self._position_status_texts:
            self._set_status(formatting.position_status(
                self._playback.bar, self._playback.total_bars, formatting.PAUSED_ACTIVITY))
        else:
            self._set_status(formatting.PAUSED)

    def _playhead_bar(self) -> Tuple[int, int]:
        """``(bar, total_bars)`` of the playhead's chord, ``(0, 0)`` if unknown.

        From the strip's song when it has rendered this text, else from the
        pings of the last run over the same text.
        """
        found = self._playhead_strip_chord()
        if found is not None:
            return found[1], found[2]
        if self._playhead is not None and self._ping_bars_revision == self._revision:
            return self._ping_bars.get(self._playhead, (0, 0))
        return 0, 0

    def _start_song_values(self) -> Tuple[Optional[str], Tuple[int, int]]:
        """The key (None: unset) and time signature the song starts with,
        as the toolbar's (``ToolbarState``) come from."""
        start = self._song_defaults()
        beats, unit = (int(v) for v in start.time.value.split("/"))
        return start.key.value or None, (beats, unit)

    def _publish_playback(self, playback: PlaybackState) -> None:
        playback = dataclasses.replace(playback, playhead_offset=self._playhead,
                                       sections=self._sections)
        if playback.status is PlaybackStatus.IDLE:
            # Nothing sounds: the values the song starts with.
            key, time_signature = self._start_song_values()
            playback = dataclasses.replace(playback, key=key, time_signature=time_signature,
                                           tempo_clamped=None)
        self._playback = playback
        if playback.status is PlaybackStatus.IDLE:
            self._effective_bpm = None
            self._playing_chord = None
            self._ping_position = None
        self._emitter.set_state(playback)
        self._publish_editor()
        self._publish_toolbar()

    def _move_playhead(self, start: Optional[int], start_pass: int = 0) -> None:
        """Put the playhead at ``start`` (a chord's start, or None), in pass
        ``start_pass`` of a loop over it (0: the first)."""
        if start is None:
            start_pass = 0
        if start == self._playhead and start_pass == self._playhead_pass:
            return
        self._playhead = start
        self._playhead_pass = start_pass
        self._publish_playback(self._playback)
        self._publish_chord_sheet()

    def _seek(self, start: int, start_pass: int = 0) -> None:
        """Move the playhead to the chord at ``start`` (set_playhead, a tap),
        in pass ``start_pass`` of a loop over it (a timeline or sheet seek).

        Paused: the paused song is dropped, so Play starts here. Playing:
        playback restarts here.
        """
        status = self._playback_status()
        if status is not PlaybackStatus.IDLE:
            logger.info("Moving the playhead %s", "while playing: restarting there"
                        if status is PlaybackStatus.PLAYING else "while paused: stopping")
            self._main.stop_playback()
        self._move_playhead(start, start_pass)
        if status is PlaybackStatus.PLAYING:
            self._start_playback(start, False if self._tracks_playhead else None,
                                 self._playback_pass())
        else:
            self._set_idle_status()

    def _snap_playhead(self) -> None:
        """Keep the playhead on a chord of the text just detected.

        A playhead the edits left off a chord snaps to the nearest one;
        where the playhead follows playback (Android) a song with chords
        always has one (the first chord by default). Not while a song plays:
        playback moves it then.
        """
        if self._playback.status is not PlaybackStatus.IDLE:
            return
        lines = self._detector.detected_lines
        if self._playhead is not None:
            chord = nearest_chord(lines, self._text, self._playhead)
        elif self._tracks_playhead:
            chord = first_chord(lines)
        else:
            return
        before = self._playhead
        start = chord.start if chord is not None else None
        # A detection that leaves the playhead on its chord (a notation
        # change) keeps its pass; edits have already dropped it.
        self._move_playhead(start, self._playhead_pass if start == before else 0)
        if self._playhead != before and self._position_status:
            self._set_idle_status()

    def _start_playback(self, from_offset: Optional[int],
                        from_cursor: Optional[bool] = None, start_pass: int = 0) -> None:
        """Start a song at ``from_offset`` (None: the top), in pass
        ``start_pass`` of a loop over the chord there (0: the first).

        ``from_cursor`` picks the "from cursor" status texts; None means
        "whenever there is an offset", which is all the Tk desktop has.
        """
        if from_cursor is None:
            from_cursor = from_offset is not None
        logger.info("Playing from %s", "the cursor" if from_cursor
                    else "the start" if from_offset is None else "the playhead")
        self._playing_chord = None
        try:
            started = self._main.start_playback(from_char_offset=from_offset or 0,
                                                start_pass=start_pass)
        except AudioInitializationError as e:
            self._set_status(formatting.AUDIO_UNAVAILABLE_STATUS)
            self._report_audio_failure(str(e), from_click=False)
            return
        if started and self._position_status_texts:
            self._set_status(formatting.STARTING)
        elif started:
            # Counted from the latest detection, as the status always has.
            count = sum(1 for c in self._detector.get_all_chords() if c.is_valid)
            self._set_status(formatting.playback_started_status(count, from_cursor))
        else:
            self._set_status(formatting.nothing_to_play_status(from_cursor))

    def _report_audio_failure(self, reason: str, from_click: bool) -> None:
        if not self._audio_policy.should_report(from_click):
            logger.warning(f"Audio unavailable (already reported): {reason}")
            return
        message = formatting.audio_unavailable_message(reason, from_click, self._platform)
        self._emitter.emit(AudioUnavailable(message, from_click))

    def _on_transport_changed(self, _value: Any = None) -> None:
        """The viewmodel started, paused, resumed or stopped playback."""
        status = self._playback_status()
        if status is self._playback.status:
            return
        if status is PlaybackStatus.IDLE:
            # A stop (unlike the song ending) posts no "finished" ping, so the
            # chord sheet's playhead would stay on the last chord.
            self._clear_playhead()
            self._render_stale = False
            self._publish_playback(PlaybackState(PlaybackStatus.IDLE))
            self._publish_song_defaults()
            self._set_idle_status()
        else:
            self._publish_playback(dataclasses.replace(self._playback, status=status))
            # The song defaults are locked only while a song plays.
            self._publish_song_defaults()
        # The voicing menu is locked only while a song plays.
        if self._voicing_locked != (status is PlaybackStatus.PLAYING):
            self._publish_voicing_menu()
        # Suggest Capo's Apply waits for the song to stop.
        if self._capo is not None:
            self._publish_capo_advice()

    def _clear_playhead(self) -> None:
        """Take the chord sheet's playhead off the last chord (once).

        Also when the strip shows none (its song rendered after the last ping
        or not at all): it remembers the ping for its next song until told.
        """
        if self._chord_sheet is not None and (
                self._sheet_pinged or self._chord_sheet.current_index is not None):
            self._sheet_pinged = False
            self._chord_sheet.on_playback_chord(None)

    def _on_playback_event(self, event: Optional[PlaybackEventArgs]) -> None:
        """A progress ping from the player, or None when a song finished."""
        if event is None:
            # The song finished.
            self._clear_playhead()
            if self._tracks_playhead:
                chord = first_chord(self._detector.detected_lines)
                self._move_playhead(chord.start if chord is not None else None)
            self._set_idle_status()
            return
        if self._playback.status is PlaybackStatus.IDLE:
            # Posted by the player before a Stop reached it.
            logger.debug("Dropping a playback event that arrived after stopping")
            return
        is_chord_start = event.event_type == PlaybackEventType.CHORD_START
        if is_chord_start and self._chord_sheet is not None:
            # chord_index keeps the strip's playhead right on loop passes.
            self._chord_sheet.on_playback_chord(event.chord_info, event.chord_index)
            self._sheet_pinged = True
        if event.bpm is not None:
            self._effective_bpm = int(event.bpm)
        chord = event.chord_info
        if not (is_chord_start and chord is not None):
            self._publish_toolbar()
            return
        # Android and the Qt desktop count bars from the top of the song even
        # when playback started later (the Tk desktop's status restarts at
        # bar 1 there).
        bar, beat = event.current_bar, event.current_beat
        if self._song_bars and event.song_bar:
            bar, beat = event.song_bar, event.song_beat
            if self._ping_bars_revision != self._revision:
                self._ping_bars = {}
                self._ping_bars_revision = self._revision
            self._ping_bars.setdefault(chord.start, (event.song_bar, event.total_bars))
        self._playing_chord = chord.chord
        self._ping_position = TimelinePosition(
            bar=max(1, int(event.song_bar or event.current_bar or 1)),
            beat=float(event.song_beat or event.current_beat or 1.0),
            beats_per_bar=int(event.time_signature_beats),
            bpm=int(event.bpm),
            total_bars=int(event.total_bars))
        if self._tracks_playhead:
            # The pass too, so a pause in a loop's second pass resumes, shows
            # and (after Stop on Android) plays from that pass.
            start_pass = self._pass_of_ping(chord, event.chord_index)
            if self._playhead != chord.start or self._playhead_pass != start_pass:
                self._playhead = chord.start
                self._playhead_pass = start_pass
                self._publish_chord_sheet()
        time_signature = self._playback.time_signature
        if event.time_signature_beats and event.time_signature_unit:
            time_signature = (int(event.time_signature_beats), int(event.time_signature_unit))
        self._publish_playback(dataclasses.replace(
            self._playback,
            playing_span=Span(chord.start, chord.end, SpanKind.CHORD),
            chord_index=event.chord_index,
            bar=bar,
            beat=_beat_number(beat),
            total_bars=event.total_bars,
            key=event.key or None,
            time_signature=time_signature,
            tempo_clamped=(formatting.tempo_clamped_warning(*event.tempo_clamp)
                           if event.tempo_clamp else None),
        ))
        if self._position_status_texts:
            self._set_status(formatting.with_tempo_clamp(formatting.position_status(
                bar, event.total_bars, formatting.playing_activity(chord.chord)),
                event.tempo_clamp, formatting.POSITION_SEPARATOR))
        else:
            self._set_status(formatting.with_tempo_clamp(formatting.playing_chord_status(
                bar, event.total_bars, event.bpm,
                event.time_signature_beats, event.time_signature_unit, event.key, chord.chord),
                event.tempo_clamp, " | "))

    def _on_playback_error(self, message: str) -> None:
        """Rendering the song failed on the render thread (posted here)."""
        self._set_status(formatting.PLAYBACK_FAILED)
        self._emitter.emit(UserError(formatting.PLAYBACK_ERROR_TITLE,
                                     formatting.playback_error_message(message)))
