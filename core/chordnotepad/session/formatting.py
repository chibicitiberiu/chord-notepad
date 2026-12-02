"""User-facing strings the session builds, so every UI words things the same.

The status-line texts of playback, the editing commands and the document
flows; the window title; the audio, playback and file error messages and the
unsaved-changes question; the Voicing and Instrument menu models.
"""

from typing import Any, Iterable, Mapping, Optional, Sequence, Tuple, Union

from chordnotepad.models.ensemble_spec import BUILTIN_ENSEMBLES
from chordnotepad.models.fretboard_spec import BUILTIN_FRETBOARDS
from chordnotepad.services.appdata_service import failure_reason
from chordnotepad.session.platform import ANDROID, DESKTOP, pick
from chordnotepad.session.state import InstrumentFamily, MenuItem

READY = "Ready"
PAUSED = "Paused playback"
RESUMED = "Resumed playback"
STOPPED = "Stopped playback"
AUDIO_UNAVAILABLE_STATUS = "Audio is not available"
PLAYBACK_FAILED = "Playback failed"

PLAYBACK_ERROR_TITLE = "Playback Error"
AUDIO_ERROR_TITLE = "Audio Error"


def playback_started_status(chord_count: int, from_cursor: bool) -> str:
    """The status after Play started a song.

    Args:
        chord_count: Valid chords in the text.
        from_cursor: Whether playback started at the cursor (Shift+Play).
    """
    if from_cursor:
        return f"Playing from cursor ({chord_count} chords)..."
    return f"Playing {chord_count} chords..."


def nothing_to_play_status(from_cursor: bool) -> str:
    """The status when Play found no chords (after the cursor, with Shift)."""
    return "No chords to play from cursor" if from_cursor else "No chords to play"


def playing_chord_status(bar: int, total_bars: int, bpm: Union[int, float, None],
                         beats: int, unit: int, key: Optional[str], chord: str) -> str:
    """The status while a song plays, e.g. ``Bar 2/8 | 120 BPM | 4/4 | Key: C | Playing: G``.

    Args:
        bar: The current bar, 1-based.
        total_bars: Bars in the song.
        bpm: The effective tempo.
        beats: Time-signature numerator.
        unit: Time-signature denominator.
        key: The current key, or None (then the key part is left out).
        chord: The chord sounding now, as written.
    """
    parts = [f"Bar {bar}/{total_bars}", f"{bpm} BPM", f"{beats}/{unit}"]
    if key:
        parts.append(f"Key: {key}")
    parts.append(f"Playing: {chord}")
    return " | ".join(parts)


def tempo_clamped_warning(bpm: int, line: int) -> str:
    """The status note while a clamped relative tempo change plays:
    ``Tempo clamped to 400 BPM at line 5``."""
    return f"Tempo clamped to {bpm} BPM at line {line}"


def with_tempo_clamp(status: str, tempo_clamp, separator: str) -> str:
    """``status`` with the clamped-tempo note appended when ``tempo_clamp``
    (``(bpm, line)``) is set."""
    if not tempo_clamp:
        return status
    return f"{status}{separator}{tempo_clamped_warning(*tempo_clamp)}"


def tapped_chord_status(chord: str) -> str:
    """The status after a tapped chord was played."""
    return f"Playing: {chord}"


# -- the Android player's status line ----------------------------------------------
#
# Android shows the status inside the player, so while something plays (or
# a playhead is set) it holds only the position and what is happening:
# "Bar 6/24 · Playing Em". The desktop keeps its longer texts above.

#: Between the position and the activity in the player's status.
POSITION_SEPARATOR = " · "
#: Android's status while a song is being rendered before its first chord.
STARTING = "Starting…"
#: Why the voicing can't change while a song plays (it is rendered up front).
VOICING_LOCKED_REASON = "Pause to change the voicing"
#: Why the song defaults (tempo, time signature, key, "Write into song") are
#: off while a song plays: it is rendered up front, and the text is locked.
#: Paused, they work and the next Play renders again from the paused chord.
SONG_DEFAULTS_LOCKED_REASON = "Pause to change the playback settings"


def position_status(bar: int, total_bars: int, activity: Optional[str] = None) -> str:
    """The player's status: ``Bar 6/24``, or ``Bar 6/24 · Playing Em``.

    Args:
        bar: The bar, 1-based; 0 when unknown (then only the activity, or
            :data:`READY` without one).
        total_bars: Bars in the song.
        activity: What is happening (``Playing Em``, ``Paused``), or None.
    """
    if bar <= 0 or total_bars <= 0:
        return activity or READY
    position = f"Bar {bar}/{total_bars}"
    return f"{position}{POSITION_SEPARATOR}{activity}" if activity else position


def playing_activity(chord: str) -> str:
    """The player's activity while ``chord`` sounds: ``Playing Em``."""
    return f"Playing {chord}"


#: The player's activity while paused.
PAUSED_ACTIVITY = "Paused"

#: Between a directive's reason and its syntax in a one-line hint.
HINT_REASON_SEPARATOR = " — "


def directive_hint_status(message: str, syntax: str) -> str:
    """A directive hint (``DirectiveHint``) on one line, for a status bar:
    ``Tempo must be 20-400 — {bpm: 120} · {bpm: +10} · …``.

    The reason (invalid, or has no effect) goes first; the syntax's lines
    (one per directive a half-typed keyword could become) are joined with
    " · ". "" when there is no hint (``syntax`` is "").

    Args:
        message: Why the directive is invalid or has no effect, or "".
        syntax: The directive's correct syntax, one line per directive.
    """
    if not syntax:
        return ""
    examples = POSITION_SEPARATOR.join(line for line in syntax.splitlines() if line)
    return f"{message}{HINT_REASON_SEPARATOR}{examples}" if message else examples


def directive_hint_tooltip(message: str, syntax: str) -> str:
    """A directive hint for a hover tooltip: the reason, then the syntax on
    its own line(s). "" when there is neither."""
    return "\n".join(part for part in (message, syntax) if part)


def playback_error_message(reason: str) -> str:
    """The message for a song that couldn't be rendered for playback."""
    return f"Could not play the song.\n\n{reason}"


_CLICKS_SILENT = {
    DESKTOP: "\n\nClicked chords won't play until this is fixed.",
    ANDROID: "\n\nTapped chords won't play until this is fixed.",
}


def audio_unavailable_message(reason: str, from_click: bool, platform: str = DESKTOP) -> str:
    """The message for audio that couldn't be started.

    Args:
        reason: Why, usually the ``AudioInitializationError`` text; empty for
            a generic message.
        from_click: True for click-to-hear actions, which are reported only
            once per session, so the message says clicks (taps) stay silent.
        platform: One of ``session.platform.PLATFORMS``.
    """
    message = reason or "Audio is not available."
    if from_click:
        message += pick(_CLICKS_SILENT, platform)
    return message


# -- documents -------------------------------------------------------------------

APP_TITLE = "Chord Notepad"
UNTITLED = "Untitled"
#: The name Save As suggests for a document that was never saved, renamed,
#: or given a lyric line to be named by (``session.song_name``).
UNTITLED_FILE_NAME = "Untitled.txt"
NEW_DOCUMENT_STATUS = "New file created"

FILE_ERROR_TITLE = "Error"
OPEN_FAILED = "Failed to open file"
SAVE_FAILED = "Failed to save file"
EXPORT_FAILED = "Failed to export MIDI file"
#: Export MIDI on a song without chords (said before any file is asked for).
NO_CHORDS_TO_EXPORT_MESSAGE = f"{EXPORT_FAILED}:\nThere are no chords to export."

AUDIO_EXPORT_FAILED = "Failed to export audio file"
#: Export Audio on a song without chords (said before any file is asked for).
NO_CHORDS_TO_EXPORT_AUDIO_MESSAGE = f"{AUDIO_EXPORT_FAILED}:\nThere are no chords to export."


PDF_EXPORT_FAILED = "Failed to export PDF file"


def export_left_file_note(display_name: str) -> str:
    """After an audio or PDF export failed on Android: its picker made the
    file already, and the document store can't delete it."""
    return (f"Android made {display_name} when you picked it, so it may be empty or "
            "incomplete. Delete it in your files app if you don't need it.")


#: Export Audio while an audio export is still being written (said before
#: the picker: on Android picking a name already makes the file).
AUDIO_EXPORT_BUSY_TITLE = "Export Audio"
AUDIO_EXPORT_BUSY_MESSAGE = ("An audio export is still running. "
                             "Wait for it to finish, then export again.")

CONFIRM_DISCARD_TITLE = "Unsaved Changes"
CONFIRM_DISCARD_MESSAGE = "Do you want to save your changes?"

# The desktop's file pickers (Tk's and the Qt window's), by what they pick
# for: the title, the extension a typed name without one gets, and the
# filters as (label, pattern) pairs. The Save As name comes with its
# extension (``PickDocumentRequest.suggested_name``): the Flatpak's portal
# only grants access to the exact name chosen.
OPEN_PICKER_TITLE = "Open File"
SAVE_PICKER_TITLE = "Save File As"
EXPORT_PICKER_TITLE = "Export MIDI"
TEXT_FILE_TYPES = (("Text Files", "*.txt"), ("All Files", "*.*"))
MIDI_FILE_TYPES = (("MIDI files", "*.mid"), ("All files", "*.*"))
MIDI_EXTENSION = ".mid"
AUDIO_EXPORT_PICKER_TITLE = "Export Audio"
WAV_FILE_TYPES = (("WAV audio", "*.wav"), ("All files", "*.*"))
WAV_EXTENSION = ".wav"
PDF_EXPORT_PICKER_TITLE = "Export PDF"
PDF_FILE_TYPES = (("PDF files", "*.pdf"), ("All files", "*.*"))
PDF_EXTENSION = ".pdf"
#: A name picked without an extension got one, and that file exists already
#: (the picker only asked about the name as typed).
CONFIRM_REPLACE_TITLE = "Confirm Save As"


def confirm_replace_message(file_name: str) -> str:
    """Asks whether to replace ``file_name`` (the name with its extension)."""
    return f"{file_name} already exists.\nDo you want to replace it?"


#: Between a recent file's name and the folder that tells it apart.
RECENT_FOLDER_SEPARATOR = " — "
#: The Recent Files menu with nothing in it.
NO_RECENT_FILES = "(No recent files)"


def _folders(location: str) -> Tuple[Tuple[str, ...], str]:
    """The folders of a file's user-facing ``location``, outermost first,
    and the separator it uses ("\\" for a Windows path, else "/")."""
    separator = "\\" if "\\" in location and "/" not in location else "/"
    parts = [p for p in location.replace("\\", "/").split("/")]
    folders = tuple(p for p in parts[:-1] if p)
    if location.startswith(("/", "\\")) and not folders:
        folders = (separator,)          # a file at the root
    return folders, separator


def recent_file_folders(refs: Sequence[Any]) -> Tuple[str, ...]:
    """For each recent document, the folder that tells it apart from the
    others with the same name, or "" when its name is the only one.

    The shortest end of its folder path that no other same-named document
    shares: ``Band`` for ``~/Music/Band/song.txt`` next to
    ``~/Music/Solo/song.txt``, ``A/Band`` and ``B/Band`` when those match
    too. Names are compared ignoring case (they look the same in a menu).
    A document with no folder in its location (Android's, or a portal file
    shown by name) gets its whole location, or "" when that is the name.

    Args:
        refs: ``DocumentRef`` s (``display_name``, ``location``), in menu
            order.
    """
    names = [ref.display_name.casefold() for ref in refs]
    split = [_folders(ref.location) for ref in refs]
    out = []
    for i, ref in enumerate(refs):
        others = [split[j][0] for j in range(len(refs)) if j != i and names[j] == names[i]]
        if not others:
            out.append("")
            continue
        folders, separator = split[i]
        hint = ""
        for k in range(1, len(folders) + 1):
            tail = folders[-k:]
            if all(other[-k:] != tail for other in others):
                hint = separator.join(tail)
                break
        else:
            hint = separator.join(folders)
        if not hint and ref.location != ref.display_name:
            hint = ref.location
        out.append(hint)
    return tuple(out)


def recent_file_labels(refs: Sequence[Any]) -> Tuple[str, ...]:
    """The Recent Files menu's labels: each name, with its folder after
    :data:`RECENT_FOLDER_SEPARATOR` when another one has the same name."""
    return tuple(ref.display_name + (RECENT_FOLDER_SEPARATOR + folder if folder else "")
                 for ref, folder in zip(refs, recent_file_folders(refs)))


def window_title(display_name: Optional[str], is_modified: bool) -> str:
    """The window title, e.g. ``song.txt* - Chord Notepad``.

    Args:
        display_name: The document's name, or None for a new one (``Untitled``).
        is_modified: Whether it has unsaved changes (marked with ``*``).
    """
    marker = "*" if is_modified else ""
    return f"{display_name or UNTITLED}{marker} - {APP_TITLE}"


def midi_export_name(stem: Optional[str]) -> str:
    """The name Export MIDI suggests, e.g. ``song.mid`` (``Untitled.mid`` without a name)."""
    return f"{stem or UNTITLED}.mid"


def audio_export_name(stem: Optional[str]) -> str:
    """The name Export Audio suggests, e.g. ``song.wav`` (``Untitled.wav`` without a name)."""
    return f"{stem or UNTITLED}.wav"


def opened_status(location: str) -> str:
    """The status after a document was opened."""
    return f"Opened: {location}"


def recovered_status(display_name: str) -> str:
    """The status after a recovery copy was opened (File > Backups)."""
    return f"Recovered: {display_name}"


def saved_status(location: str, note: Optional[str] = None) -> str:
    """The status after the document was saved, with what the store said
    about it (``Saved: song.txt. Saved in UTF-8: ...``)."""
    return f"Saved: {location}. {note}" if note else f"Saved: {location}"


def exporting_midi_status(location: str) -> str:
    """The status while a MIDI file is being rendered."""
    return f"Exporting MIDI: {location}..."


#: The status after an export was saved. On iOS it comes once the export
#: picker saved the file (``AppSession.export_finished``), with the place the
#: user picked; elsewhere once the file is written where the picker chose.
_EXPORTED = {
    DESKTOP: {"midi": "Exported MIDI: {}", "audio": "Exported audio: {}", "pdf": "Exported PDF: {}"},
}


def exported_midi_status(location: str, platform: str = DESKTOP) -> str:
    """The status after a MIDI file was exported."""
    return pick(_EXPORTED, platform)["midi"].format(location)


def exporting_audio_status(fraction: float) -> str:
    """The status while an audio file is being rendered: ``Exporting audio… 40%``."""
    return f"Exporting audio… {int(round(max(0.0, min(1.0, fraction)) * 100))}%"


def exported_audio_status(location: str, platform: str = DESKTOP) -> str:
    """The status after an audio file was exported."""
    return pick(_EXPORTED, platform)["audio"].format(location)


def pdf_export_name(stem: Optional[str]) -> str:
    """The name Export PDF suggests, e.g. ``song.pdf`` (``Untitled.pdf`` without a name)."""
    return f"{stem or UNTITLED}.pdf"


def exported_pdf_status(location: str, platform: str = DESKTOP) -> str:
    """The status after a PDF file was exported."""
    return pick(_EXPORTED, platform)["pdf"].format(location)


def file_error_message(action: str, location: str, reason: Optional[str]) -> str:
    """The message for a failed open, save or export.

    Args:
        action: What failed, e.g. :data:`OPEN_FAILED`.
        location: The document, as the user sees it.
        reason: Why (the store's or the renderer's message), if known.
    """
    message = f"{action}:\n{location}"
    if reason:
        # A store may end its reason with the name too ("File not found:
        # song.txt (Downloads)"); the message names it once.
        for tail in (f": {location}", f" {location}"):
            if reason.endswith(tail) and len(reason) > len(tail):
                reason = reason[:-len(tail)]
                break
        message += f"\n\n{reason}"
    return message


def renamed_status(display_name: str) -> str:
    """The status after the document was renamed (or an untitled one named)."""
    return f"Renamed to {display_name}"


#: The extension a never-saved document gets with its name.
DEFAULT_EXTENSION = ".txt"
#: The longest document name accepted, in UTF-8 bytes (common file systems).
MAX_NAME_BYTES = 255
NAME_EMPTY = "Please enter a name."
NAME_HAS_SEPARATOR = "A name can't contain / or \\."
NAME_RESERVED = "That name isn't allowed."
NAME_CONTROL = "A name can't contain control characters."
NAME_TOO_LONG = "That name is too long."
NOTHING_TO_WRITE_STATUS = "The song already sets its tempo, time signature and key"


# -- editing commands ------------------------------------------------------------

#: An edit refused while a song plays or is paused (``EditRefused``): the
#: text is locked until playback stops.
EDIT_REFUSED_MESSAGE = "Stop playback to edit the song"


def _scope(has_selection: bool) -> str:
    return "selection" if has_selection else "whole song"


def transposed_status(semitones: int, has_selection: bool) -> str:
    """The status after Transpose, e.g. ``Transposed whole song by +2 semitones``
    (``+1 semitone`` for one)."""
    unit = "semitone" if abs(semitones) == 1 else "semitones"
    return f"Transposed {_scope(has_selection)} by {semitones:+d} {unit}"


def nothing_to_transpose_status(notation: str, has_selection: bool) -> str:
    """The status when Transpose found nothing to move in the song's
    ``notation``, e.g. ``No European chords to transpose``."""
    where = " in the selection" if has_selection else ""
    return f"No {notation.capitalize()} chords to transpose{where}"


def converted_status(notation: str) -> str:
    """The status after converting the text to ``american`` or ``european`` notation."""
    return f"Converted to {notation.capitalize()} notation"


def nothing_to_convert_status(source: str) -> str:
    """The status when a convert from ``source`` notation changed nothing,
    e.g. ``No American chords to convert``."""
    return f"No {source.capitalize()} chords to convert"


def inserted_status(text: str) -> str:
    """The status after a directive was inserted, e.g. ``Inserted: {bpm: 90}``."""
    return f"Inserted: {text}"


def replaced_status(count: int) -> str:
    """The status after Replace all, e.g. ``Replaced 3 matches``."""
    return f"Replaced {count} match" + ("" if count == 1 else "es")


def no_matches_status(query: str) -> str:
    """The status when Replace all found nothing, e.g. ``No matches for “Am”``."""
    return f"No matches for \u201c{query}\u201d"


def inserted_chord_status(chord: str) -> str:
    """The status after the chord identifier inserted ``chord``."""
    return f"Inserted chord: {chord}"


def capo_suggested_status(capo: int, has_selection: bool, voicing: str) -> str:
    """The status after Suggest Capo inserted ``{capo: N}``.

    Args:
        capo: The suggested fret.
        has_selection: Whether only the selection was scored.
        voicing: The voicing's display name.
    """
    return f"Suggested capo {capo} for the {_scope(has_selection)} on {voicing}"


def capo_scope_text(has_selection: bool) -> str:
    """The Suggest Capo dialog's line on where the capo goes."""
    if has_selection:
        return ("Fitted to the selected part's chords: inserted at the start of the selection, "
                "and in force from there on.")
    return "Applies to the whole song: inserted at the top of the song, replacing a capo there."


def capo_shapes_text(shapes: Sequence[str]) -> str:
    """A Suggest Capo row's shapes, ``G D Em C``. A cut-off list's "…" is
    bound to the last shape with a no-break space, so a list that wraps never
    leaves it alone on the next line."""
    text = " ".join(shapes)
    if len(shapes) > 1 and shapes[-1] == "\u2026":
        text = text[:-2] + "\u00a0\u2026"
    return text


def capo_row_label(capo: int, shapes: Sequence[str], ease: str) -> str:
    """A Suggest Capo row in words: ``Capo 3 · G D Em C · Easier``, or
    ``No capo · Bb F Gm Eb`` for capo 0."""
    parts = [f"Capo {capo}" if capo else "No capo"]
    if shapes:
        parts.append(" ".join(shapes))
    if capo:
        parts.append(ease)
    return " \u00b7 ".join(parts)


def capo_failed_message(error: BaseException) -> str:
    """The Suggest Capo dialog's line when scoring the capos failed."""
    reason = str(error) or type(error).__name__
    return f"Couldn't score the capos: {reason}"


#: The Suggest Capo dialog's line next to its spinner.
CAPO_FINDING = "Finding the easiest capo\u2026"
#: The Suggest Capo dialog's line when the song (or selection) has no chords.
CAPO_NO_CHORDS = "No chords in this range"
#: The Suggest Capo dialog's line when there is no fretboard voicing to score for.
CAPO_NO_VOICING = "No fretboard voicing to score the capos for"
#: The hint by Suggest Capo's disabled Apply while a song plays or is paused.
CAPO_STOP_TO_APPLY = "Stop playback to apply"


# -- settings ------------------------------------------------------------------------

#: The title of the error naming the first invalid voicing at Save.
INVALID_VOICING_TITLE = "Invalid Voicing"
#: The title of the notice that the voicing in use was replaced by Piano.
UNUSABLE_VOICING_TITLE = "Voicing Not Used"
SETTINGS_TITLE = "Settings"


def settings_save_failed(reason: str) -> str:
    """The message for a config that couldn't be written at Save."""
    return f"Could not save settings.\n\n{reason}"


#: The title of the startup notice that the data folder couldn't be created.
DATA_FOLDER_TITLE = "Data Folder"


def data_folder_unwritable(folder: Any, error: BaseException) -> str:
    """The startup notice for a data folder (``AppDataService
    .data_folder_problem``) that couldn't be created."""
    return (f"Files can't be written to {folder} ({failure_reason(error)}), so the log and "
            "the other files the app keeps there won't be saved this session.")


# -- chord identifier --------------------------------------------------------------

IDENTIFIER_TITLE = "Identify Chord"
#: What the identifier shows before any note is selected.
IDENTIFIER_PROMPT = "Select notes to identify chords..."


def identifier_not_notes(tokens: Sequence[str]) -> str:
    """The typed-notes error naming what wasn't a note, e.g. ``Not a note: H, x7``."""
    label = "Not a note" if len(tokens) == 1 else "Not notes"
    return f"{label}: {', '.join(tokens)}"


# -- menus -------------------------------------------------------------------------

#: The built-in fretboard tunings, in menu order.
BUILTIN_FRETBOARD_ORDER = ("standard", "drop_d", "dadgad", "open_g", "ukulele")
#: The built-in ensembles, in menu order.
BUILTIN_ENSEMBLE_ORDER = ("satb", "ttbb", "ssa", "quartet")

#: General MIDI's instrument families: (first program, last program, name).
INSTRUMENT_FAMILIES = (
    (0, 7, "Piano"),
    (8, 15, "Chromatic Percussion"),
    (16, 23, "Organ"),
    (24, 31, "Guitar"),
    (32, 39, "Bass"),
    (40, 47, "Strings"),
    (48, 55, "Ensemble"),
    (56, 63, "Brass"),
    (64, 71, "Reed"),
    (72, 79, "Pipe"),
    (80, 87, "Synth Lead"),
    (88, 95, "Synth Pad"),
    (96, 103, "Synth Effects"),
    (104, 111, "Ethnic"),
    (112, 119, "Percussive"),
    (120, 127, "Sound Effects"),
)


def voicing_menu_groups(voicings: Mapping[str, Mapping]) -> Tuple[Tuple[MenuItem, ...], ...]:
    """The Voicing menu's choices, in separated groups.

    Piano; the built-in fretboards; the built-in ensembles; then the user's
    voicings (the registry), grouped by model and sorted by name, if any.

    Args:
        voicings: The voicings registry, ``{name: {"model": ..., ...}}``.
    """
    groups = [
        (MenuItem("Piano", "piano"),),
        tuple(MenuItem(BUILTIN_FRETBOARDS[key].label, f"guitar:{key}")
              for key in BUILTIN_FRETBOARD_ORDER),
        tuple(MenuItem(BUILTIN_ENSEMBLES[key].label, f"ensemble:{key}")
              for key in BUILTIN_ENSEMBLE_ORDER),
    ]
    if voicings:
        names = sorted(voicings, key=lambda n: (voicings[n].get("model", ""), n.lower()))
        groups.append(tuple(MenuItem(name, f"voicing:{name}") for name in names))
    return tuple(groups)


def instrument_label(program: int, name: str) -> str:
    """An Instrument menu entry, e.g. `` 24 - Nylon Guitar``."""
    return f"{program:3d} - {name}"


def instrument_families(instruments: Iterable[Sequence], current: int
                        ) -> Tuple[InstrumentFamily, ...]:
    """The Instrument menu: the soundfont's programs by General MIDI family.

    Args:
        instruments: ``(program, name)`` pairs from the soundfont.
        current: The program in use; its family is marked current.
    """
    available = [(int(program), str(name)) for program, name in instruments]
    return tuple(
        InstrumentFamily(
            name=family,
            is_current=first <= current <= last,
            items=tuple(MenuItem(instrument_label(program, name), str(program))
                        for program, name in available if first <= program <= last),
        )
        for first, last, family in INSTRUMENT_FAMILIES
    )
