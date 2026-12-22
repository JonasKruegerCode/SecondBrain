"""Check the managed Git launch policy using a local synthetic remote."""

import tempfile
import unittest
from pathlib import Path

from second_brain.wiki.remote import ManagedGitSync
from second_brain.wiki.store import WikiStore


class GitLifecycleTest(unittest.TestCase):
    def test_repeated_inspection_keeps_maintenance_in_foreground(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = WikiStore(root / "source")
            source.save_page("Alpha", "# Alpha\nSynthetic content", None, "create")
            sync = ManagedGitSync(WikiStore(root / "reader"), str(source.repo), "wiki", "notes")
            for _ in range(3):
                self.assertEqual(sync.inspect()["observed_remote_revision"], source._head())
            for key in ("maintenance.autoDetach", "gc.autoDetach"):
                self.assertEqual(sync._run("config", "--get", key, check=False).strip(), b"false")
                self.assertEqual(source._git("config", "--get", key).strip(), b"false")
