"""Offline checks for the pinned package upgrade fixture."""
import io
import tarfile
import tempfile
import unittest
from pathlib import Path

from scripts.check_built_package import extract_source


class PackageArchiveTests(unittest.TestCase):
    def archive(self, root, name, kind=tarfile.REGTYPE):
        archive = root / "source.tar"
        with tarfile.open(archive, "w") as output:
            entry = tarfile.TarInfo(name)
            entry.type = kind
            if kind == tarfile.REGTYPE:
                entry.size = 4
                output.addfile(entry, io.BytesIO(b"data"))
            else:
                entry.linkname = "outside"
                output.addfile(entry)
        return archive

    def test_extracts_regular_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            extract_source(self.archive(root, "nested/file"), root / "source")
            self.assertEqual((root / "source/nested/file").read_bytes(), b"data")

    def test_rejects_unsafe_paths_and_links(self):
        for name, kind in (("../outside", tarfile.REGTYPE), ("/outside", tarfile.REGTYPE),
                           ("C:/outside", tarfile.REGTYPE), ("a\\b", tarfile.REGTYPE),
                           ("link", tarfile.SYMTYPE), ("link", tarfile.LNKTYPE)):
            with self.subTest(name=name, kind=kind), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                with self.assertRaises(RuntimeError):
                    extract_source(self.archive(root, name, kind), root / "source")
