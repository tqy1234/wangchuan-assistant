"""Static checks that Tk button callbacks match their handler signatures (no tkinter needed)."""
from __future__ import annotations

import ast
import inspect
from pathlib import Path
import unittest

SRC = Path(__file__).resolve().parents[1] / 'src'
GUI = SRC / 'wangchuan_research' / 'gui.py'
WORKSPACE = SRC / 'wangchuan_research' / 'workspace.py'


def _methods(path, class_name):
    tree = ast.parse(path.read_text(encoding='utf-8'))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == class_name)
    return {n.name: n for n in cls.body if isinstance(n, ast.FunctionDef)}


def _signature(node):
    args = node.args
    positional = [a.arg for a in args.posonlyargs + args.args if a.arg != 'self']
    parameters = [inspect.Parameter(n, inspect.Parameter.POSITIONAL_OR_KEYWORD,
                                    default=None if i >= len(positional) - len(args.defaults) else
                                    inspect.Parameter.empty)
                  for i, n in enumerate(positional)]
    if args.vararg:
        parameters.append(inspect.Parameter('args', inspect.Parameter.VAR_POSITIONAL))
    parameters += [inspect.Parameter(a.arg, inspect.Parameter.KEYWORD_ONLY,
                                     default=None if d is not None else inspect.Parameter.empty)
                   for a, d in zip(args.kwonlyargs, args.kw_defaults)]
    if args.kwarg:
        parameters.append(inspect.Parameter('kwargs', inspect.Parameter.VAR_KEYWORD))
    return inspect.Signature(parameters)


def _button_callbacks(methods):
    for method in methods.values():
        for call in ast.walk(method):
            if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                    and call.func.attr == 'button' and len(call.args) == 4):
                yield ast.literal_eval(call.args[1]), call.args[3]


class GuiCallbackSignatureTests(unittest.TestCase):
    def test_review_buttons_call_review_with_supported_arguments(self):
        methods = _methods(GUI, 'ResearchPanel')
        review = _signature(methods['review'])
        seen = {}
        for key, callback in _button_callbacks(methods):
            if key in ('approve', 'approve-mechanic', 'reject'):
                self.assertIsInstance(callback, ast.Lambda)
                body = callback.body
                self.assertIsInstance(body, ast.Call)
                self.assertEqual(ast.unparse(body.func), 'self.review')
                review.bind(*[None] * len(body.args), **{k.arg: None for k in body.keywords})
                seen[key] = {k.arg: ast.literal_eval(k.value) for k in body.keywords}
        self.assertEqual(set(seen), {'approve', 'approve-mechanic', 'reject'})
        self.assertEqual(seen['approve-mechanic'], {'kind': 'mechanic'})
        self.assertNotIn('kind', seen['approve'])

    def test_panel_forwards_kind_to_workspace_review(self):
        panel = _methods(GUI, 'ResearchPanel')['review']
        workspace = _signature(_methods(WORKSPACE, 'ResearchWorkspace')['review'])
        forwarded = [c for c in ast.walk(panel) if isinstance(c, ast.Call)
                     and ast.unparse(c.func) == 'self.workspace.review']
        self.assertEqual(len(forwarded), 1)
        call = forwarded[0]
        workspace.bind(*[None] * len(call.args), **{k.arg: None for k in call.keywords})
        self.assertIn('kind', {k.arg for k in call.keywords})


if __name__ == '__main__':
    unittest.main()
