"""Install and exercise the built wheel on the current native platform."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import venv


ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    wheels = list((ROOT / "dist").glob("*.whl"))
    if len(wheels) != 1:
        raise SystemExit("Expected exactly one built wheel in dist/")
    for artifact in sorted((ROOT / "dist").iterdir()):
        if artifact.is_file():
            print(hashlib.sha256(artifact.read_bytes()).hexdigest(), artifact.name)
    # Exercise real Windows Unicode/space paths through pip's console entry
    # point, without relying on a checkout import or a developer-mode symlink.
    with tempfile.TemporaryDirectory(prefix="oldhand-package-") as temporary:
        base = Path(temporary) / "环境 with spaces"
        environment = base / "venv"
        venv.create(environment, with_pip=True)
        binaries = environment / ("Scripts" if os.name == "nt" else "bin")
        python = binaries / ("python.exe" if os.name == "nt" else "python")
        cli = binaries / ("oldhand.exe" if os.name == "nt" else "oldhand")
        env = {key: value for key, value in os.environ.items()
               if key not in {"PYTHONPATH", "OLDHAND_ROOT", "LORE_ROOT"}}
        subprocess.run([str(python), "-m", "pip", "install", str(wheels[0])],
                       env=env, check=True)
        archive = base / "记忆 archive"

        def run(*args: str, input_text: str | None = None) -> str:
            result = subprocess.run([str(cli), "--root", str(archive), *args],
                                    cwd=base, env=env, input=input_text,
                                    capture_output=True, encoding="utf-8", check=True)
            return result.stdout

        print(run("--version").strip())
        guide = run("guide", "lifecycle")
        if "status guide-example historical" not in guide or archive.exists():
            raise RuntimeError("Installed guide is missing or accessed the archive")
        run("init", str(archive))
        run("obsidian")
        note = json.loads(run("new", "--id", "unicode-note", "--title", "认证 memory",
                              "--type", "lesson", "--importance", "normal",
                              "--topics", "跨平台", "--json"))
        shown = json.loads(run("show", "unicode-note", "--json"))
        if shown["title"] != "认证 memory":
            raise RuntimeError("Installed CLI lost Unicode record content")
        results = json.loads(run("search", "认证", "--budget", "300", "--json"))
        if results["results"][0]["id"] != "unicode-note" or "event_id" not in results:
            raise RuntimeError("Installed CLI could not retrieve Unicode record with budget")
        run("anchor", "unicode-note", "--add", "src/auth.py")
        ctx = json.loads(run("context", "--files", "src/auth.py", "--json"))
        if ctx["results"][0]["id"] != "unicode-note" or "anchor" not in ctx["results"][0]["match_reasons"]:
            raise RuntimeError("Installed CLI context retrieval did not match anchor")
        sec = json.loads(run("show", "unicode-note", "--section", "Knowledge", "--budget", "120", "--json"))
        if not sec.get("partial") or sec["id"] != "unicode-note":
            raise RuntimeError("Installed CLI section read with budget failed")
        eval_file = archive / "eval" / "queries.jsonl"
        eval_file.parent.mkdir(parents=True, exist_ok=True)
        eval_file.write_text('{"q":"认证","expect":["unicode-note"]}\n', encoding="utf-8")
        run("eval", "--save", "base")
        saved_eval = json.loads((archive / "eval" / "runs" / "base.json").read_text(encoding="utf-8"))
        if "corpus_sha256" not in saved_eval or "ranker_sha256" not in saved_eval:
            raise RuntimeError("Installed CLI eval did not save corpus/ranker provenance")
        if "fixed-input" not in run("eval", "--against", "base"):
            raise RuntimeError("Installed CLI eval comparison did not classify fixed-input")
        fb = json.loads(run("feedback", results["event_id"], "--label", "missed",
                            "--judge", "human", "--json"))
        if fb["label"] != "missed":
            raise RuntimeError("Installed CLI feedback failed")
        if json.loads(run("feedback-summary", "--json"))["judgments"] != 1:
            raise RuntimeError("Installed CLI feedback-summary count mismatch")
        before_eval = eval_file.read_bytes()
        prop = json.loads(run("feedback-propose", "--json"))
        if prop["mutated"] or prop["count"] != 1 or not prop["proposals"][0]["human_confirmed"]:
            raise RuntimeError("Installed CLI feedback-propose failed")
        if eval_file.read_bytes() != before_eval:
            raise RuntimeError("Installed CLI feedback-propose unexpectedly mutated eval set")
        exported_fb = base / "metrics-feedback.json"
        run("metrics", "--export", str(exported_fb))
        fb_bundle_text = exported_fb.read_text(encoding="utf-8")
        fb_bundle = json.loads(fb_bundle_text)
        if fb_bundle["latest"]["feedback"]["judgments"] != 1 or results["event_id"] in fb_bundle_text:
            raise RuntimeError("Installed metrics feedback export invalid or leaked event_id")
        text = (archive / note["path"]).read_text(encoding="utf-8")
        if "## Obsidian graph" not in text:
            raise RuntimeError("Installed CLI did not generate native graph links")
        if not json.loads(run("validate", "--json"))["valid"]:
            raise RuntimeError("Installed CLI generated an invalid archive")
        run("new", "--id", "guide-example", "--title", "Fixture cache invalidation",
            "--type", "lesson", "--importance", "normal", "--topics", "fixture-cache",
            "--summary", "Fixture cache entries must be invalidated when their source changes.")
        if "guide-example" not in run("search", "fixture cache"):
            raise RuntimeError("Installed guide walkthrough could not find its record")
        run("status", "guide-example", "historical")
        shown = json.loads(run("show", "guide-example", "--json"))
        if shown["status"] != "historical":
            raise RuntimeError("Installed guide walkthrough did not retire its record")
        if "guide-example" not in run("search", "--history", "fixture cache"):
            raise RuntimeError("Installed guide walkthrough lost retired history")
        hook_out = json.loads(run("hook", "session-start", "--harness", "claude",
                                  input_text='{"session_id":"dist-smoke"}'))
        if "hookSpecificOutput" not in hook_out:
            raise RuntimeError("Installed CLI hook session-start failed")
        dream_out = json.loads(run("dream", "--json"))
        if dream_out["summary"]["pending_total"] < 1:
            raise RuntimeError("Installed CLI dream staged no proposals")
        dream_stat = json.loads(run("dream-status", "--json"))
        if dream_stat["counts"]["pending"] != dream_out["summary"]["pending_total"]:
            raise RuntimeError("Installed CLI dream-status count mismatch")
        weak_prop = next(
            (p for p in dream_out["pending_proposals"] if p["kind"] == "weak_summary"),
            None,
        )
        if weak_prop is None or not json.loads(
            run("dream-apply", weak_prop["id"], "--mark-done", "--json")
        )["applied"]:
            raise RuntimeError("Installed CLI dream-apply --mark-done failed")
        run("setup", "claude", "--active", "--apply")
        if not (archive / ".claude" / "settings.json").is_file():
            raise RuntimeError("Installed CLI setup claude --active failed")
        run("setup", "claude", "--undo", "--apply")
        if (archive / ".claude" / "settings.json").exists():
            raise RuntimeError("Installed CLI setup claude --undo failed")
        skill_src = base / "skills_src" / "demo-plugin" / "skills" / "sample-skill"
        skill_src.mkdir(parents=True)
        (skill_src / "SKILL.md").write_text(
            "---\nname: sample-skill\ndescription: Smoke test skill.\n---\n\n# Sample\n\nDetails.\n",
            encoding="utf-8",
        )
        sync_out = json.loads(
            run("sync-skills", "--source", str(base / "skills_src"), "--trust", "local", "--json")
        )
        if sync_out["synced_count"] != 1:
            raise RuntimeError("Installed CLI sync-skills failed")
        cov_empty = json.loads(
            run("search", "unrelated zzzqwerty", "--min-coverage", "0.8", "--json")
        )
        if cov_empty["count"] != 0:
            raise RuntimeError("Installed CLI search --min-coverage failed")
        log = archive / ".oldhand" / "retrieval.jsonl"
        log.write_text(json.dumps({"at": "2026-11-15", "action": "search",
                                   "query": "private fixture query", "returned": []})
                       + "\nmalformed fixture row\n\n", encoding="utf-8")
        exported = base / "metrics-export.json"
        run("metrics", "--export", str(exported))
        metrics = json.loads(exported.read_text(encoding="utf-8"))
        if (metrics["metrics_schema"] != 2
                or "zero_result_searches" not in metrics["latest"]["retrieval"]):
            raise RuntimeError("Installed wheel did not export schema-2 rate counters")
        retrieval = metrics["latest"]["retrieval"]
        if (not retrieval["log_available"]
                or (retrieval["valid_events"], retrieval["malformed_events"],
                    retrieval["blank_lines"]) != (1, 1, 1)
                or retrieval["first_event_date"] != "2026-11-15"
                or retrieval["last_event_date"] != "2026-11-15"):
            raise RuntimeError("Installed wheel exported incorrect log provenance")
        if "private fixture query" in exported.read_text(encoding="utf-8"):
            raise RuntimeError("Installed metrics export leaked query content")
        run("metrics", "--since", "2026-11-14", "--until", "2026-11-16",
            "--export", str(exported))
        metrics = json.loads(exported.read_text(encoding="utf-8"))
        coverage = metrics["snapshot_coverage"]
        window = metrics["observation_window"]["retrieval"]
        if (window["searches"] != 1 or window["first_event_date"] != "2026-11-15"
                or coverage["snapshot_days"] != 0 or coverage["unknown_days"] != 3
                or coverage["missing_ranges"] != [
                    {"start_date": "2026-11-14", "end_date": "2026-11-16"}
                ]):
            raise RuntimeError("Installed wheel exported incorrect metrics window or coverage")
        print("Installed wheel passed offline guide, create/find/retire, native console, "
              "Unicode, Obsidian, anchors/context/sections, eval provenance, budgets, "
              "feedback/propose, and metrics window/provenance checks.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
