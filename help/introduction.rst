============
Introduction
============

What is Chord Notepad?
----------------------

Chord Notepad is a text editor that recognizes chord symbols. You write your
lyrics with the chords on the line above them, the way you'd jot a song on the
back of an envelope or find it written online. As you type, the application
highlights the chords and can play them back using synthesized instruments.

.. platform-figure:: editor-main-window
   :alt: The Chord Notepad main window: a chord sheet with chord symbols
         highlighted in blue above the lyrics, directives in braces, the chord
         that is playing in yellow, a player bar across the top and the chord
         sheet below the text.
   :android-alt: Chord Notepad on a phone, in the Play tab: a song with blue
                 chords above the lyrics, the chord that is playing in yellow,
                 the chord sheet below the text and the player at the bottom.
   :align: center
   :width: 100%
   :android-caption: A song playing in Chord Notepad. Chord symbols are blue
      above the lyric lines, the chord that sounds right now is yellow, and
      ``{directives}`` and ``// comments`` are colored differently and never
      play. Below the text are the chord sheet and the player.

   A song playing in Chord Notepad. Chord symbols are highlighted in blue
   above the lyric lines, the chord that sounds right now is yellow, and
   ``{directives}`` and ``// comments`` are colored differently and never
   play. Below the text is the chord sheet.

.. only:: desktop

   It works like a regular text editor, but with chord detection and audio
   playback built in. You don't mark up your text or press a "detect" button:
   Chord Notepad reads each line and works out on its own which lines are chords
   and which are lyrics, so a word like *Am* in a sentence isn't mistaken for a
   chord. Click any highlighted chord to hear it, or press **Play** to run through
   the whole sheet in time.

.. only:: android

   It works like a regular text editor, but with chord detection and audio
   playback built in. You don't mark up your text or press a "detect" button:
   Chord Notepad reads each line and works out on its own which lines are chords
   and which are lyrics, so a word like *Am* in a sentence isn't mistaken for a
   chord. In the Play tab, tap any highlighted chord to hear it, or press **▶** to
   run through the whole sheet in time.

See :doc:`getting_started` to make your first chord sheet, and
:doc:`writing_chords` for the full notation.

Who is it for?
--------------

Chord Notepad is useful for:

* **Songwriters** sketching out chord progressions
* **Musicians** practicing chord changes with audio feedback
* **Teachers** creating chord sheets for students
* **Band members** sharing chord charts

No music theory knowledge is required. If you can write ``C  F  G``, you can
use the application.

Key Features
------------

Automatic Chord Detection
~~~~~~~~~~~~~~~~~~~~~~~~~~~

Chord Notepad recognizes chord symbols as you write. Valid chords appear in
blue with an underline; a word that looks like a chord but isn't one turns gray,
and lyrics stay in the normal text colour. Detection works line by
line, so a chord line like ``C  Am  F  G`` lights up while the lyric under it
is left alone even when it contains chord-like words (an *Am* in a sentence, a
*La* or a *Si*). See :doc:`writing_chords` for what counts as a valid chord.

Multiple Notation Systems
~~~~~~~~~~~~~~~~~~~~~~~~~~~

Use the notation you're comfortable with:

* **American notation**: C, D, E, F, G, A, B
* **European notation** (solfège): Do, Re, Mi, Fa, Sol, La, Si
* **Roman numerals**: I, IV, V, vi -- played relative to the current key

.. only:: desktop

   The **AB / Do** switch in the Edit toolbar sets the notation the text is read
   in: American or European note names, for the song you have open (new songs
   start in the notation chosen in Settings):

.. only:: android

   The **AB / Do** switch in the Edit ribbon sets the notation the text is read
   in: American or European note names, for the song you have open (new songs
   start in the notation chosen in Settings). **Convert**, right next to it,
   rewrites the chords themselves from one notation to the other.

.. platform-figure:: notation-toggle
   :alt: The AB / Do notation switch in the Edit toolbar, with AB
         (American) selected.
   :android-alt: The AB / Do switch and the Convert button in the Edit ribbon,
                 with AB (American) selected.
   :align: center
   :android-caption: The notation switch and Convert. **AB** is American, **Do**
      is European.

   The notation switch. **AB** is American, **Do** is European.

.. only:: desktop

   Roman numerals are **not** part of this toggle -- they are always recognized,
   in either mode, and are resolved against the current ``{key: ...}``. Switching
   the toggle only changes how the editor reads and shows note names; it does not
   rewrite text you have already typed (use **Convert** in the Edit toolbar, or
   :menuselection:`Tools --> Convert to ...`, for that). All three notations are covered in :doc:`writing_chords`.

.. only:: android

   Roman numerals are **not** part of this toggle -- they are always recognized,
   in either mode, and are resolved against the current ``{key: ...}``. Switching
   the toggle only changes how the editor reads and shows note names; it does not
   rewrite text you have already typed (use **Convert** in the Edit ribbon for
   that). All three notations are covered in :doc:`writing_chords`.

Playback
~~~~~~~~

The application plays chords using:

* **Piano voicing** - keyboard-style chord arrangements
* **Guitar voicing** - fingerings for various tunings (standard, drop D, etc.)
* **128 instruments** - the full General MIDI instrument set

The playback engine applies *voice leading* -- it moves as little as possible
from one chord to the next instead of jumping around the keyboard -- which is
explained in :doc:`playback`.

Song Control
~~~~~~~~~~~~

Build complete songs with directives (see :doc:`directives`):

* **Tempo control** - set the BPM, and change it mid-song
* **Time signatures** - 4/4, 3/4, 6/8, and more
* **Labels and loops** - mark sections and repeat them
* **Chord duration** - hold some chords longer than others

Add Comments
~~~~~~~~~~~~

Use ``//`` to add section markers, reminders, or performance notes that are
shown but never played:

.. code-block:: chord

   C    Am   F    G    // Verse - play softly
   F    G    C         // Chorus - build up here

Lyrics do **not** need comment markers -- write them on their own line below
the chords and Chord Notepad keeps them out of playback automatically.

Limitations
-----------

Chord Notepad is a chord editor, not a full music production tool. It does not:

* Record audio or add effects (not a DAW)
* Write melodies or rhythms in standard notation (not sheet music software)
* Edit guitar tablature by hand (not a tab editor)

For those features, you would need different software.

The chord sheet strip does show your chords on a staff, as fret diagrams, or as
tab (see :doc:`chord_sheet`), but those views are drawn from the chords you
type and the voicing that plays them. You can't place individual notes or
frets yourself.

System Requirements
-------------------

.. only:: desktop

   Chord Notepad runs on:

   * **Linux** (requires libfluidsynth)
   * **Windows** 10 or newer
   * **macOS** 14.4 (Sonoma) or newer, on Apple silicon or Intel

   Audio playback requires a working sound system. The application uses FluidSynth
   for instrument synthesis.

   .. rubric:: Installing on macOS

   #. Download ``ChordNotepad-macos-arm64.dmg`` if your Mac has Apple silicon
      (M1 or later), or ``ChordNotepad-macos-x64.dmg`` if it has an Intel
      processor. To check, open the Apple menu and choose **About This Mac**:
      the **Chip** line names an Apple chip, the **Processor** line an Intel
      one.
   #. Open the ``.dmg`` file and drag Chord Notepad onto the Applications
      folder next to it. Then eject the disk image.
   #. Open Chord Notepad from Applications. The app isn't notarized by Apple,
      so the first time macOS says it can't check it for malicious software
      and doesn't open it. Click **Done**.
   #. Open System Settings, go to **Privacy & Security** and scroll down to
      **Security**. Next to the line about Chord Notepad, click
      **Open Anyway**, then confirm with your password or Touch ID.

   From then on it opens like any other app. FluidSynth and the instruments
   are built in, so there's nothing else to install.

   If macOS says Chord Notepad "is damaged and can't be opened", the download
   was changed on the way and macOS refuses it without offering
   **Open Anyway**. Download it again. If the message stays, open Terminal and
   run:

   .. code-block:: console

      xattr -cr "/Applications/Chord Notepad.app"

   This removes the "downloaded from the internet" mark from the app, so macOS
   opens it without checking. Please also report it as a bug.

.. only:: android

   .. only:: not ios

      The Android app needs Android 7.0 or newer on a 64-bit phone or tablet. It
      works offline: the instruments, this guide and everything else are built in,
      and the app doesn't ask for internet access.

      This edition of the guide describes the Android app. Chord Notepad also runs
      on Linux, Windows and macOS. Songs are plain text files, and the chord
      notation is the same on every platform, so a song written on your phone
      plays the same on your computer.

   .. only:: ios

      The iOS app needs iOS 17 or newer, on an iPhone or iPad. It works offline:
      the instruments, this guide and everything else are built in, and the app
      doesn't ask for internet access.

      This edition of the guide describes the iOS app. Chord Notepad also runs on
      Android, Linux, Windows and macOS. Songs are plain text files, and the chord
      notation is the same on every platform, so a song written on your iPhone plays
      the same on your computer.

Getting Chord Notepad
---------------------

.. only:: desktop

   Chord Notepad is free and open source. Downloads for every platform are on the
   `GitHub releases page <https://github.com/chibicitiberiu/chord-notepad/releases>`_.

   It is also available from:

   * **Snap Store** (Linux): https://snapcraft.io/chord-notepad, or run
     ``sudo snap install chord-notepad``
   * **Microsoft Store** (Windows): https://apps.microsoft.com/detail/9nb07qdfwjf4.
     This is a paid supporter edition. It is the same app as the free download and
     updates automatically. Buying it helps support development.
   * **Google Play** (Android phones and tablets):
     https://play.google.com/store/apps/details?id=com.tibich.chordnotepad

.. only:: android

   Chord Notepad is free and open source. The source code, and the downloads
   for every platform, are on
   `GitHub <https://github.com/chibicitiberiu/chord-notepad/releases>`_.

   .. only:: not ios

      Every feature is free, wherever you got the app. The version from
      `Google Play <https://play.google.com/store/apps/details?id=com.tibich.chordnotepad>`_
      offers an optional one-time purchase that supports development: from
      a week after you install it, the app asks about it at most once a day, when
      you open the app itself (never when you open a song from another app). Tap
      **Not now** to carry on. After you buy it, the app stops asking and
      **☰ → Settings** shows a supporter badge. The purchase is tied to your
      Google account, so it comes back when you reinstall or change phones.

   .. only:: ios

      Every feature is free.
