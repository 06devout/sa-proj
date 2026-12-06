"""Explicit file environments, independently replayed in fresh temporary directories."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from analyzer import compare


class FileEnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def pair(self, source, other=None, **options):
        old, new = self.root / 'a.py', self.root / 'b.py'
        old.write_text(source)
        new.write_text(source if other is None else other)
        return compare(old, new, 'f', **options)

    def test_environment_is_explicit_and_literal_paths_are_required(self):
        source = 'import os\ndef f(x: int):\n return os.path.exists("a.txt")'
        self.assertEqual(self.pair(source)['status'], 'unsupported')
        self.assertEqual(self.pair(source, files={})['status'], 'unsupported')
        for files, expected in (({'a.txt': None}, False), ({'a.txt': ''}, True)):
            self.assertEqual(self.pair(source, f'def f(x: int):\n return {expected}', files=files)['status'], 'equivalent')
        self.assertEqual(self.pair(source, files={'a.txt': None, 'A.txt': None})['status'], 'unsupported')
        for name in ('../a', '/a', '.', '..', 'a\\b', '\x00'):
            self.assertEqual(self.pair(source, files={name: ''})['status'], 'unsupported')
        self.assertEqual(self.pair('def f(x: str):\n a=open(x,"r")\n return 0', files={'a.txt': ''})['status'], 'unsupported')

    def test_newline_read_positions_and_index_evaluation(self):
        source = 'def f(x: int):\n a=open("a.txt","r")\n first=a.readline()[0]\n second=a.readline()\n a.close()\n return first + second'
        result = self.pair(source, 'def f(x: int):\n return "ab\\n"', files={'a.txt': 'a\r\nb\rc'})
        self.assertEqual(result['status'], 'equivalent', result)
        source = 'def f(x: int):\n a=open("a.txt","r")\n return int(a.readline())'
        for contents, expected in (('4\n', 4), ('-4\r\n', -4), ('  +12\n', 12)):
            self.assertEqual(self.pair(source, f'def f(x: int):\n return {expected}', files={'a.txt': contents})['status'], 'equivalent')
        self.assertEqual(self.pair(source, 'def f(x: int):\n raise ValueError()', files={'a.txt': 'bad'})['status'], 'equivalent')

    def test_writes_closed_handles_and_aliases(self):
        source = 'def f(x: int):\n a=open("a.txt","w")\n b=a\n a.write("hi")\n b.write("!")\n a.close()\n a=open("a.txt","r")\n return a.readline()'
        self.assertEqual(self.pair(source, 'def f(x: int):\n return "hi!"', files={'a.txt': None})['status'], 'equivalent')
        closed = 'def f(x: int):\n a=open("a.txt","r")\n b=a\n a.close()\n return b.readline()'
        self.assertEqual(self.pair(closed, 'def f(x: int):\n raise ValueError()', files={'a.txt': 'ok'})['status'], 'equivalent')
        multiple = 'def f(x: int):\n a=open("a.txt","w")\n b=open("a.txt","w")\n return 0'
        self.assertEqual(self.pair(multiple, files={'a.txt': None})['status'], 'unsupported')

    def test_branch_isolation_missing_file_and_independent_replay(self):
        source = 'import os\ndef f(x: int):\n if x > 0:\n  a=open("a.txt","w")\n  a.close()\n return os.path.exists("a.txt")'
        result = self.pair(source, 'def f(x: int):\n return x > 0', files={'a.txt': None})
        self.assertEqual(result['status'], 'equivalent', result)
        missing = 'def f(x: int):\n a=open("a.txt","r")\n return a.readline()'
        result = self.pair(missing, 'def f(x: int):\n return ""', files={'a.txt': None})
        self.assertEqual(result['status'], 'different', result)
        self.assertEqual(result['replay']['old']['value'], 'FileNotFoundError')
        self.assertTrue(result['replay']['verified'])
        self.assertEqual(result['file_environment'], {'a.txt': None})
        self.assertFalse((self.root / 'a.txt').exists())

    def test_snapshot_adaptive_and_standalone_export(self):
        source = 'def f(x: int):\n a=open("a.txt","r")\n return int(a.readline()) + x'
        exported = self.root / 'regression.py'
        result = self.pair(source, 'def f(x: int):\n return x', files={'a.txt': '4\n'}, adaptive=True, total_timeout=5, export=exported)
        self.assertEqual(result['status'], 'different', result)
        process = subprocess.run([sys.executable, str(exported)], capture_output=True, text=True)
        self.assertEqual(process.returncode, 0, process.stderr)


if __name__ == '__main__':
    unittest.main()
