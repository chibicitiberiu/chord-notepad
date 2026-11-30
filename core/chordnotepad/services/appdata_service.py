"""Application data directory management service."""

import logging
import os
import sys
from pathlib import Path
from typing import List, Optional, Tuple

from chordnotepad.constants import APP_ID, CONFIG_FILENAME, LOG_FILENAME

logger = logging.getLogger(__name__)


def failure_reason(error: BaseException) -> str:
    """Why a file operation failed, for a notice that names the path itself:
    an OSError's own words ("Permission denied"), anything else's text."""
    if isinstance(error, OSError) and error.strerror:
        return error.strerror
    return str(error) or type(error).__name__


def _xdg_dir(variable: str, default: Path) -> Path:
    """Return the XDG base directory from the environment, or the default.

    The spec says relative paths are invalid and must be ignored. Flatpak sets
    these to the app's private folders under ~/.var/app.
    """
    value = os.environ.get(variable, "")
    return Path(value) if os.path.isabs(value) else default


class AppDataService:
    """Manages application data directories and paths.

    Provides platform-specific directory resolution for config, logs, and cache.
    """

    def __init__(self, root: Optional[Path] = None):
        """Create the service.

        Args:
            root: A private directory the host gives the app (Android's
                ``filesDir``). Data then lives in ``root/data/chord-notepad``
                and the config in ``root/config/chord-notepad``, the layout
                the platform rules below give Linux with ``XDG_*`` pointed at
                ``root``. None (desktop) follows the platform rules; on iOS (the host
                gives Application Support) None raises ``ValueError``.
        """
        if root is None and sys.platform == "ios":
            raise ValueError("On iOS the host must give the app's Application Support "
                             "folder as root; the XDG rules below don't apply there")
        self._root: Optional[Path] = Path(root) if root is not None else None
        self._app_data_dir: Optional[Path] = None
        self._config_dir: Optional[Path] = None
        self._logs_dir: Optional[Path] = None
        self._cache_dir: Optional[Path] = None
        #: The folders the last :meth:`ensure_directories_exist` couldn't
        #: create, and why.
        self.not_created: List[Tuple[Path, OSError]] = []

    def get_app_data_dir(self) -> Path:
        """Get the main application data directory.

        Returns:
            Path to the application data directory based on platform:
            - Linux: $XDG_DATA_HOME/chord-notepad (default ~/.local/share)
            - macOS: ~/Library/Application Support/ChordNotepad
            - Windows: %APPDATA%/ChordNotepad
        """
        if self._app_data_dir is None:
            if self._root is not None:
                self._app_data_dir = self._root / "data" / APP_ID
            elif sys.platform == "win32":
                base = Path.home() / "AppData" / "Roaming"
                self._app_data_dir = base / "ChordNotepad"
            elif sys.platform == "darwin":
                base = Path.home() / "Library" / "Application Support"
                self._app_data_dir = base / "ChordNotepad"
            else:  # Linux and other Unix-like systems
                base = _xdg_dir("XDG_DATA_HOME", Path.home() / ".local" / "share")
                self._app_data_dir = base / APP_ID

        return self._app_data_dir

    def get_config_dir(self) -> Path:
        """Get the configuration directory.

        Returns:
            Path to the config directory based on platform:
            - Linux: $XDG_CONFIG_HOME/chord-notepad (default ~/.config)
            - macOS: ~/Library/Application Support/ChordNotepad
            - Windows: %APPDATA%/ChordNotepad
        """
        if self._config_dir is None:
            if self._root is not None:
                self._config_dir = self._root / "config" / APP_ID
            elif sys.platform == "win32" or sys.platform == "darwin":
                # On Windows and macOS, config is in the same location as app data
                self._config_dir = self.get_app_data_dir()
            else:  # Linux
                base = _xdg_dir("XDG_CONFIG_HOME", Path.home() / ".config")
                self._config_dir = base / APP_ID

        return self._config_dir

    def get_logs_dir(self) -> Path:
        """Get the logs directory.

        Returns:
            Path: {app_data_dir}/logs
        """
        if self._logs_dir is None:
            self._logs_dir = self.get_app_data_dir() / "logs"

        return self._logs_dir

    def get_cache_dir(self) -> Path:
        """Get the cache directory.

        Returns:
            Path: {app_data_dir}/cache
        """
        if self._cache_dir is None:
            self._cache_dir = self.get_app_data_dir() / "cache"

        return self._cache_dir

    def ensure_directories_exist(self) -> List[Tuple[Path, OSError]]:
        """Create the app's folders that don't exist yet.

        A folder that can't be created (no permission, a read-only disk, a
        file in its place) is logged and skipped, never raised: the app runs
        without it and says so. The config's save at load fails and sets its
        notice; the session reports :meth:`data_folder_problem`. The other
        folders are still created.

        Returns:
            The folders that couldn't be created and why (also in
            :attr:`not_created`).
        """
        directories = [
            self.get_app_data_dir(),
            self.get_config_dir(),
            self.get_logs_dir(),
            self.get_cache_dir(),
        ]

        self.not_created = []
        for directory in directories:
            try:
                directory.mkdir(parents=True, exist_ok=True)
            except OSError as e:
                logger.error("Could not create the folder %s: %s", directory, e)
                self.not_created.append((directory, e))
        return list(self.not_created)

    def data_folder_problem(self) -> Optional[Tuple[Path, OSError]]:
        """The first of the data, logs and cache folders that
        :meth:`ensure_directories_exist` couldn't create, and why; None if
        it made them all. A folder that is the config folder or inside it
        (Windows and macOS keep both in one) is left out: the settings
        notice already names it."""
        config_dir = self.get_config_dir()
        for directory, error in self.not_created:
            if directory != config_dir and config_dir not in directory.parents:
                return directory, error
        return None

    def get_config_file_path(self, filename: str = CONFIG_FILENAME) -> Path:
        """Get the full path to a config file.

        Args:
            filename: Name of the config file (default: settings.json)

        Returns:
            Path: Full path to the config file
        """
        return self.get_config_dir() / filename

    def get_log_file_path(self, filename: str = LOG_FILENAME) -> Path:
        """Get the full path to a log file.

        Args:
            filename: Name of the log file (default: chord-notepad.log)

        Returns:
            Path: Full path to the log file
        """
        return self.get_logs_dir() / filename
