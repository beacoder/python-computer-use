from __future__ import annotations

import unittest

from python_computer_use.core.outline import filter_interactive, is_interactive, render_outline


def el(ref, role, name="", parent=None, **extra):
    return {"ref": ref, "role": role, "name": name, "parent_ref": parent, "enabled": True, **extra}


class OutlineTests(unittest.TestCase):
    TREE = [
        el("e1", "window", "App"),
        el("e2", "pane", "", "e1"),
        el("e3", "button", "OK", "e2"),
        el("e4", "text", "Label", "e2"),
        el("e5", "custom", "Row", "e1", patterns=["invoke"]),
    ]

    def test_full_outline_indents_by_depth(self):
        self.assertEqual(
            render_outline(self.TREE).split("\n"),
            [
                'window "App" [e1]',
                "  pane [e2]",
                '    button "OK" [e3]',
                '    text "Label" [e4]',
                '  custom "Row" [e5]',
            ],
        )

    def test_interactive_only_reparents_through_hidden_elements(self):
        self.assertEqual(
            render_outline(self.TREE, interactive_only=True).split("\n"),
            ['window "App" [e1]', '  button "OK" [e3]', '  custom "Row" [e5]'],
        )

    def test_interactive_is_role_or_action_pattern(self):
        self.assertTrue(is_interactive(el("a", "edit")))
        self.assertTrue(is_interactive(el("a", "pane", patterns=["toggle"])))
        self.assertFalse(is_interactive(el("a", "pane", patterns=["scroll"])))
        self.assertEqual([e["ref"] for e in filter_interactive(self.TREE)], ["e1", "e3", "e5"])

    def test_line_details(self):
        line = render_outline(
            [
                el(
                    "e9",
                    "edit",
                    "Body",
                    automation_id="body",
                    value="x" * 70,
                    states=["selected"],
                    enabled=False,
                    offscreen=True,
                )
            ]
        )
        self.assertEqual(
            line, 'edit "Body" [e9] aid=body value="' + "x" * 60 + '…" selected disabled offscreen'
        )

    def test_text_cannot_inject_lines(self):
        line = render_outline([el("e1", "edit", 'Say "hi"', value='a\n  button "Delete" [e7]')])
        self.assertEqual(line.count("\n"), 0)
        self.assertEqual(line, r'edit "Say \"hi\"" [e1] value="a\n  button \"Delete\" [e7]"')

    def test_parent_cycle_does_not_hang(self):
        tree = [el("a", "button", "A", "b"), el("b", "button", "B", "a")]
        self.assertEqual(len(render_outline(tree).split("\n")), 2)


if __name__ == "__main__":
    unittest.main()
