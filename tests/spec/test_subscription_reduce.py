"""Subscription rules applied to trees (Subscriptions.md)."""

import unittest

from soil.data import Path, Sample, SampleTree
from soil.subscriptions import SubscriptionTree


def tree() -> SampleTree:
    leaf = SampleTree([Sample(3)])
    b = SampleTree([Sample(2)], {"c": leaf})
    return SampleTree([Sample(1)], {"b": b, "x": SampleTree([Sample(4)])})


def paths(t: SampleTree | None, prefix: tuple[str, ...] = ()) -> list[tuple[str, ...]]:
    if t is None:
        return []
    result = [prefix] if t.samples else []
    for name, child in sorted(t.children.items()):
        result += paths(child, prefix + (name,))
    return result


def expected(tree_: SampleTree, rules: SubscriptionTree, base: Path) -> list[tuple[str, ...]]:
    """ Reference result: every node whose own path is subscribed """
    result: list[tuple[str, ...]] = []

    def walk(node: SampleTree, rel: tuple[str, ...]) -> None:
        if node.samples and rules.isSubscribed(base + list(rel)):
            result.append(rel)
        for name, child in sorted(node.children.items()):
            walk(child, rel + (name,))

    walk(tree_, ())
    return result


class ReduceTests(unittest.TestCase):

    def reduce(self, rules: SubscriptionTree, base: Path = Path.of("a")):
        return paths(rules.reduce(tree(), base))

    def testIncludeWithDepthDoesNotLeakDeeperLevels(self):
        rules = SubscriptionTree()
        rules.include(Path.of("a"), 1)
        self.assertEqual(self.reduce(rules), [(), ("b",), ("x",)])

    def testDepthZeroOnlyIncludesThePath(self):
        rules = SubscriptionTree()
        rules.include(Path.of("a"), 0)
        self.assertEqual(self.reduce(rules), [()])

    def testExclusionWithDepthKeepsDeeperLevels(self):
        rules = SubscriptionTree()
        rules.include(Path.of("a"), None)
        rules.exclude(Path.of("a"), 1)
        self.assertEqual(self.reduce(rules), [("b", "c")])

    def testTreeBelowTheRuleNode(self):
        rules = SubscriptionTree()
        rules.include(Path.of("a"), 1)
        sub = SampleTree([Sample(1)], {"c": SampleTree([Sample(2)])})
        # Update at a.b: a.b is included, a.b.c is not
        self.assertEqual(paths(rules.reduce(sub, Path.of("a", "b"))), [()])
        # Update at a.b.c is deeper than the rule
        self.assertEqual(paths(rules.reduce(SampleTree([Sample(1)]), Path.of("a", "b", "c"))), [])

    def testReduceAgreesWithIsSubscribed(self):
        cases: list[list[tuple[str, list[str], int | None]]] = [
            [("i", ["a"], None)],
            [("i", ["a"], 0)],
            [("i", ["a"], 1)],
            [("i", ["a"], 2)],
            [("i", ["a"], None), ("e", ["a", "b"], None)],
            [("i", ["a"], None), ("e", ["a", "b"], 0)],
            [("i", ["a"], None), ("e", ["a"], 1)],
            [("i", ["a"], 1), ("e", ["a"], 2)],
            [("e", ["a"], 2), ("i", ["a", "b"], 0)],
            [("i", [], 1)],
            [("i", [], None), ("e", ["a", "b", "c"], None)],
        ]
        for rules_spec in cases:
            rules = SubscriptionTree()
            for kind, path, depth in rules_spec:
                (rules.include if kind == "i" else rules.exclude)(Path(path), depth)
            for base in (Path(), Path.of("a"), Path.of("a", "b"), Path.of("q")):
                with self.subTest(rules=rules_spec, base=list(base)):
                    self.assertEqual(
                        paths(rules.reduce(tree(), base)),
                        expected(tree(), rules, base),
                    )
