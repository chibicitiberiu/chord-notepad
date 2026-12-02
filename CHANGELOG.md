# Changelog

<!--
This file holds release notes for the *next* full release.
Write entries here as you work. When a full release is published, the contents
of this file are used as the GitHub release description, then automatically
moved to CHANGELOG_HISTORY.md and this file is reset.
-->

- macOS: sound follows the Mac's output device. Switching from headphones to the speakers (or the other way) while the app is open used to leave the sound on the old device, so you heard nothing; the app now moves to the new output within a second, even mid-song.
- macOS: the window's text and controls are the same size as on Windows and Linux; they were a quarter smaller, and looked small next to the chord sheet.
- Android: in Identify Chord, a double tap on a result no longer inserts it. A tap picks the chord and plays it; Insert puts the picked one in your song. A tap also plays at once now, without waiting to see whether a second tap follows.
- Android: Quick Start's examples fit on a narrow phone. A long chord line used to run past the box's right edge (it only scrolled sideways); the example's text now shrinks a little so the whole line shows, and chords still sit over their lyrics.
- Undo right after New no longer fills the new, untitled song with the previous song's text. New now starts an empty undo history, as Open does (desktop and Android).
- Chord sheet, Staff view with an ensemble voicing: the voice legend ("Soprano / Alto / ...") no longer runs into the first chord's name and the playhead; the first chord starts after it (desktop and Android).
- Android: in Suggest Capo, a long chord list that wraps keeps its "…" with the last chord instead of leaving it alone on the next line.
- Linux (snap): the app starts when your session sets `XDG_CONFIG_HOME` (or `XDG_DATA_HOME`) to `~/.config`. The snap can't write there, so it showed "Chord Notepad couldn't start" every time; it now keeps its settings in its own folder under `~/snap/chord-notepad`, as it does for everyone else.
- If the settings folder can't be created or written to (no permission, a full or read-only disk), the app starts anyway and tells you where your settings can't be saved. It used to refuse to start, or, when the folder existed, start without saying that nothing would be kept. A data folder that can't be written to (the log file, recovery copies) gets the same notice.
- A message about an edit ("Transposed whole song by +2 semitones", "Inserted chord: Am") clears once you type, undo or redo, instead of staying there after the edit is gone (desktop and Android).
- Transpose by one step says "+1 semitone" in the status, not "+1 semitones".
- The app talks to FluidSynth through its own small binding instead of the pyFluidSynth package; nothing changes in how it sounds.
