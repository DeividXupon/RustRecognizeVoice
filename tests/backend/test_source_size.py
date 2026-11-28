"""Keep documentation and whitespace outside the implementation budget."""

import runpy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

measure = runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts/check-size.py"))["implementation_lines"]


class SourceSizeTests(unittest.TestCase):
    def test_comments_docs_and_blank_lines_are_free_while_string_data_counts(self):
        examples = {
            "sample.py": ('"""multi\nline\ndoc"""\n\ndef run() -> str:\n    """Doc"""\n    return "# text"  # comment\n', 2),
            "sample.rs": ('//! module\n/* block\n   comment */\nfn run() {\n  println!("// text"); // note\n}\n', 3),
            "sample.sh": ('#!/usr/bin/env bash\n# explain\n\necho "# text" # note\n', 1),
        }
        with TemporaryDirectory() as directory:
            for name, (source, expected) in examples.items():
                with self.subTest(name=name):
                    path = Path(directory) / name
                    path.write_text(source)
                    self.assertEqual(measure(path), expected)
