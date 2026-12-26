"""Retry cleanup of temporary team trees with pending deletions on Windows."""
import tempfile
import time


class TeamTempDirectory(tempfile.TemporaryDirectory):
    def cleanup(self):
        for attempt in range(3):
            try:
                return super().cleanup()
            except OSError as error:
                if getattr(error, 'winerror', None) != 145 or attempt == 2:
                    raise
                time.sleep(.05)
