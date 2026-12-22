"""Links between records: read from the text, shown after results, suggested."""

from __future__ import annotations

from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

from oldhand import active, cli, links
from oldhand.indexing import ensure_db
from oldhand.recall import prompt_links, prompt_matches, render_matches

RECORD = """---
schema_version: 1
id: {id}
type: lesson
status: {status}
importance: normal
scope: subsystem
risk: low
durability: situational
evidence: verified
topics:
{topics}
created_at: 2026-01-01T00:00:00+00:00
updated_at: 2026-01-01T00:00:00+00:00
expires_at: null
relations: {relations}
---

# {title}

## Summary

{summary}

## Knowledge

{body}

## Verification

Checked by hand.

## References

-
"""


class LinksTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        for key in ("OLDHAND_ROOT", "LORE_ROOT"):
            old = os.environ.pop(key, None)
            if old is not None:
                self.addCleanup(os.environ.__setitem__, key, old)

    def write(self, rid, title, summary, body="Nothing else.", *, status="current",
              relations="{}", topics=None, folder="lessons", age=86400):
        path = self.root / "memory" / folder / f"{rid.replace('_', '-')}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(RECORD.format(
            id=rid, title=title, summary=summary, body=body, status=status,
            relations=relations, topics="\n".join(f"- {t}" for t in topics or (f"topic-{rid}",))), encoding="utf-8")
        then = time.time() - age
        os.utime(path, (then, then))
        return path

    def payments(self):
        self.write("retry_limit", "Payment retries stop at three",
                   "The payment gateway bans clients that retry more than three times.",
                   "The delay between attempts is in `queue_backoff`.")
        self.write("queue_backoff", "Worker delay doubles", "Each worker waits twice as long.")
        self.write("ban_incident", "Outage in March", "Checkout was offline for an hour.",
                   "The cause was ignoring retry_limit.")
        self.write("lamp_colour", "Lamp colour", "The desk lamp is green.")

    def run_cli(self, *args):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            with mock.patch("sys.argv", ["oldhand", "--root", str(self.root), *args]):
                code = cli.main()
        return code, out.getvalue(), err.getvalue()

    def edges(self, rid):
        with closing(ensure_db(self.root)) as con:
            return links.mention_edges(con, rid)

    def test_text_mentions_are_found_in_both_directions(self):
        self.payments()
        self.assertEqual(self.edges("retry_limit"), ({"queue_backoff"}, {"ban_incident"}))

    def test_words_that_happen_to_be_ids_are_not_mentions(self):
        self.write("release", "Release", "How we release.")
        self.write("plain", "Plain prose", "x", "We release weekly. See old_release and release.md.")
        self.write("coded", "Code span", "x", "See `release`.")
        self.assertEqual(self.edges("release"), (set(), {"coded"}))

    def test_file_mentions_need_a_folder_or_a_markdown_link(self):
        self.write("target_note", "Target", "x")
        self.write("bare_name", "Bare", "x", "See target-note.md and docs/other-target-note.md.")
        self.write("with_folder", "Folder", "x", "See memory/lessons/target-note.md.")
        self.write("with_link", "Link", "x", "See [the target](target-note.md).")
        self.write("from_away", "Away", "x", "See [it](../lessons/target-note.md).", folder="fixes")
        self.assertEqual(self.edges("target_note")[1], {"with_folder", "with_link", "from_away"})

    def test_search_shows_linked_notes_without_changing_matches(self):
        self.payments()
        with closing(ensure_db(self.root)):
            pass
        plain = StringIO()
        with redirect_stdout(plain):
            cli.search(self.root, "payment gateway", False, 5, None, None,
                       json_output=True)
        code, out, _ = self.run_cli("search", "payment gateway", "--json")
        self.assertEqual(code, 0)
        found = json.loads(out)
        before = json.loads(plain.getvalue())
        self.assertNotIn("linked_notes", before)
        self.assertEqual(found["results"], before["results"])
        self.assertEqual([r["id"] for r in found["results"]], ["retry_limit"])
        self.assertEqual(
            [(n["id"], n["relation"], n["direction"]) for n in found["linked_notes"]],
            [("queue_backoff", "mentions", "outgoing"), ("ban_incident", "mentions", "incoming")])
        _, text, _ = self.run_cli("search", "payment gateway")
        self.assertIn("Worker delay doubles [queue_backoff]: named in result 1", text)
        self.assertIn("Outage in March [ban_incident]: names result 1", text)
        self.assertNotIn("Lamp", text)

    def test_linked_notes_never_cost_a_match_its_place_in_a_budget(self):
        self.payments()
        for extra in ((), ("--json",)):
            for budget in range(40, 700, 20):
                plain = StringIO()
                with redirect_stdout(plain):
                    cli.search(self.root, "payment gateway", False, 5, None, None,
                               json_output=bool(extra), budget=budget)
                _, out, _ = self.run_cli("search", "payment gateway", "--budget", str(budget), *extra)
                if extra:
                    a, b = json.loads(out), json.loads(plain.getvalue())
                    self.assertEqual(a["results"], b["results"])
                else:
                    self.assertTrue(out.startswith(plain.getvalue().rstrip("\n")))
                if budget >= 100:
                    self.assertLessEqual(cli.token_estimate(out.rstrip("\n")), budget)
        self.assertIn("Linked notes", self.run_cli(
            "search", "payment gateway", "--budget", "600")[1])

    def test_retired_notes_are_not_offered(self):
        self.write("retry_limit", "Payment retries stop at three", "The payment gateway limit.",
                   "Replaces old_limit.", relations="{supersedes: [old_limit]}")
        self.write("old_limit", "Payment limit was five", "Former payment gateway limit.",
                   status="superseded")
        _, out, _ = self.run_cli("search", "payment gateway", "--json")
        self.assertEqual(json.loads(out)["linked_notes"], [])
        _, out, _ = self.run_cli("search", "former payment", "--status", "superseded", "--json")
        self.assertEqual(
            [(n["id"], n["relation"], n["direction"]) for n in json.loads(out)["linked_notes"]],
            [("retry_limit", "supersedes", "incoming")])

    def test_opening_a_linked_note_is_counted(self):
        self.payments()
        self.run_cli("search", "payment gateway")
        self.run_cli("show", "queue_backoff")
        self.run_cli("show", "retry_limit")
        self.assertIn("linked notes listed: 2 (1 opened that search had not returned)",
                      self.run_cli("usage")[1])

    def test_backlinks_include_mentions(self):
        self.payments()
        _, out, _ = self.run_cli("backlinks", "retry_limit", "--json")
        graph = json.loads(out)
        self.assertEqual([(e["type"], e["id"]) for e in graph["incoming"]],
                         [("mentions", "ban_incident")])
        self.assertEqual([(e["type"], e["id"]) for e in graph["outgoing"]],
                         [("mentions", "queue_backoff")])

    def similar(self, body="Nothing else.", age=86400):
        self.write("kiln_ramp", "Kiln ramp speed cracks glaze",
                   "Heating the kiln quickly cracks the celadon glaze on tall vases.",
                   topics=("pottery", "kiln"))
        self.write("kiln_cooling", "Kiln cooling and celadon",
                   "Opening the kiln early dulls celadon glaze, shatters shelves and splits vases overnight.",
                   body, topics=("pottery", "kiln"), age=age)
        for n, word in enumerate(("lamp", "bicycle", "invoice", "router", "passport", "violin")):
            self.write(f"other_{word}", f"The {word}", f"Facts regarding {word} number {n}.",
                       topics=(word,))

    def test_suggests_similar_pairs_once_and_not_linked_ones(self):
        self.similar()
        code, out, _ = self.run_cli("links", "--json")
        self.assertEqual(code, 0)
        found = json.loads(out)["suggestions"]
        self.assertEqual([{s["source"], s["target"]} for s in found],
                         [{"kiln_ramp", "kiln_cooling"}])
        self.assertEqual(self.run_cli(*found[0]["command"].split()[1:])[0], 0)
        _, out, _ = self.run_cli("links", "--json")
        report = json.loads(out)
        self.assertEqual((report["suggestions"], report["linked_records"]), ([], 2))

    def test_a_mention_already_counts_as_a_link(self):
        self.similar(body="Compare kiln_ramp.")
        self.assertIn("No links to suggest", self.run_cli("links")[1])

    def test_near_duplicates_are_left_to_conflicts(self):
        text = "Heating the kiln quickly cracks celadon glaze on tall vases every single time."
        self.write("kiln_one", "Kiln ramp", text, topics=("kiln",))
        self.write("kiln_two", "Kiln ramp speed", text, topics=("kiln",))
        for word in ("lamp", "bicycle", "invoice", "router"):
            self.write(f"other_{word}", f"The {word}", f"Facts regarding {word}.", topics=(word,))
        report = links.suggest_links(self.root)
        self.assertEqual((report["suggestions"], report["left_to_conflicts"]), ([], 1))

    def test_links_writes_nothing_and_rejects_unknown_ids(self):
        self.similar()
        files = {p: p.read_bytes() for p in (self.root / "memory").rglob("*.md")}
        self.run_cli("links")
        self.run_cli("links", "kiln_ramp")
        for path, content in files.items():
            self.assertEqual(path.read_bytes(), content)
        code, _, err = self.run_cli("links", "nope")
        self.assertEqual(code, 1)
        self.assertIn("Unknown record id", err)

    def test_rebuild_offers_links_for_new_records_only(self):
        self.similar()
        self.assertNotIn("Possible links", self.run_cli("rebuild")[1])
        self.similar(age=0)
        out = self.run_cli("rebuild")[1]
        self.assertIn("oldhand relate kiln_cooling related_to kiln_ramp", out)
        for path in (self.root / "memory").rglob("*.md"):
            os.utime(path)
        self.assertNotIn("Possible links", self.run_cli("rebuild")[1])

    def test_automatic_search_adds_linked_notes(self):
        self.payments()
        hits = prompt_matches(self.root, "why does the payment gateway ban clients")
        self.assertEqual([h["id"] for h in hits], ["retry_limit"])
        text = render_matches(hits, "oldhand", prompt_links(self.root, hits))
        self.assertIn('Linked: Worker delay doubles [queue_backoff], named in '
                      '"Payment retries stop at three"', text)
        self.assertEqual(prompt_links(self.root / "absent", hits), [])
        self.write("queue_backoff", "Worker delay doubles", "Each worker waits twice as long.",
                   topics=("skill",))
        self.assertEqual([n["id"] for n in prompt_links(self.root, hits)], ["ban_incident"])
        self.assertTrue(callable(active.prompt_links))


if __name__ == "__main__":
    unittest.main()
