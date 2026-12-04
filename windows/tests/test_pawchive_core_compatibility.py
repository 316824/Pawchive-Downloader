"""The Pixiv source must never rewrite the existing Pawchive engines."""
import ast,hashlib,json
from pathlib import Path
import unittest

class CoreCompatibilityTests(unittest.TestCase):
    def test_original_engines_and_ui_download_branches_are_unchanged(self):
        directory=Path(__file__).resolve().parents[1]
        baseline=json.loads(Path(__file__).with_name('pawchive_core_baseline.json').read_text())
        for name,expected in baseline['files'].items():
            normalized=(directory/name).read_text(encoding='utf-8').replace('\r\n','\n').encode()
            self.assertEqual(hashlib.sha256(normalized).hexdigest(),expected,name)
        tree=ast.parse((directory/'download_pawchive_images.py').read_text(encoding='utf-8'))
        nodes={node.name:node for node in tree.body if isinstance(node,(ast.FunctionDef,ast.ClassDef))}
        for node in nodes['App'].body:
            if isinstance(node,ast.FunctionDef):nodes['App.'+node.name]=node
        for name,expected in baseline['syntax'].items():
            self.assertEqual(hashlib.sha256(ast.dump(nodes[name]).encode()).hexdigest(),expected,name)

if __name__=='__main__':unittest.main()
