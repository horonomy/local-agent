"""Tests for fixture_dir.py. The file system is mocked: no directory is created or removed."""

from __future__ import annotations

import os
from pathlib import Path
import unittest
from unittest import mock

import fixture_dir

KEEP = "/keep/fixtures"


def keeping() -> mock._patch_dict:
    return mock.patch.dict(os.environ, {fixture_dir.KEEP_ENV: KEEP})


def default() -> mock._patch_dict:
    return mock.patch.dict(os.environ, {}, clear=True)


class DefaultBehaviourTests(unittest.TestCase):
    def test_no_variable_means_the_removed_temporary_directory(self) -> None:
        with default(), mock.patch("tempfile.TemporaryDirectory") as temporary:
            temporary.return_value.__enter__.return_value = "/tmp/x"
            with fixture_dir.fixture_directory("p-") as directory:
                self.assertEqual(directory, "/tmp/x")
            temporary.assert_called_once_with(prefix="p-")
            temporary.return_value.__exit__.assert_called_once()

    def test_an_empty_variable_is_the_default(self) -> None:
        with mock.patch.dict(os.environ, {fixture_dir.KEEP_ENV: ""}):
            self.assertIsNone(fixture_dir.keep_root())

    def test_new_fixture_is_made_in_the_system_temp_dir_and_discarded(self) -> None:
        with default(), mock.patch("tempfile.mkdtemp", return_value="/tmp/y") as make, mock.patch(
            "shutil.rmtree"
        ) as remove:
            path = fixture_dir.new_fixture("q-")
            fixture_dir.discard_fixture(path)
            make.assert_called_once_with(prefix="q-", dir=None)
            remove.assert_called_once_with(Path("/tmp/y"), ignore_errors=True)


class KeepBehaviourTests(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch("pathlib.Path.is_dir", return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_fixture_is_a_unique_subdirectory_and_nothing_is_removed(self) -> None:
        with keeping(), mock.patch(
            "tempfile.mkdtemp", return_value=KEEP + "/p-1"
        ) as make, mock.patch("tempfile.TemporaryDirectory") as temporary, mock.patch(
            "shutil.rmtree"
        ) as remove:
            with fixture_dir.fixture_directory("p-") as directory:
                self.assertEqual(directory, KEEP + "/p-1")
            make.assert_called_once_with(prefix="p-", dir=Path(KEEP))
            temporary.assert_not_called()
            remove.assert_not_called()

    def test_new_fixture_is_kept(self) -> None:
        with keeping(), mock.patch(
            "tempfile.mkdtemp", return_value=KEEP + "/q-1"
        ) as make, mock.patch("shutil.rmtree") as remove:
            path = fixture_dir.new_fixture("q-")
            fixture_dir.discard_fixture(path)
            make.assert_called_once_with(prefix="q-", dir=Path(KEEP))
            remove.assert_not_called()

    def test_an_exception_in_the_journey_still_removes_nothing(self) -> None:
        with keeping(), mock.patch("tempfile.mkdtemp", return_value=KEEP + "/p-2"), mock.patch(
            "shutil.rmtree"
        ) as remove:
            with self.assertRaises(RuntimeError):
                with fixture_dir.fixture_directory("p-"):
                    raise RuntimeError("journey failed")
            remove.assert_not_called()


class RefusalTests(unittest.TestCase):
    def test_a_relative_path_is_refused(self) -> None:
        with mock.patch.dict(os.environ, {fixture_dir.KEEP_ENV: "relative/dir"}):
            with self.assertRaises(ValueError):
                fixture_dir.keep_root()

    def test_a_missing_directory_is_refused_instead_of_falling_back(self) -> None:
        with keeping(), mock.patch("pathlib.Path.is_dir", return_value=False), mock.patch(
            "tempfile.TemporaryDirectory"
        ) as temporary:
            with self.assertRaises(ValueError):
                with fixture_dir.fixture_directory("p-"):
                    pass
            temporary.assert_not_called()


if __name__ == "__main__":
    unittest.main()
