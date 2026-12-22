"""From repo root: uv run --no-project --with resvg-py --with pyyaml docs/marketing/render.py"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from html import escape

import resvg_py

out = Path("docs/marketing/kling")
ink, muted, mint, cyan, violet = "#edf3fa", "#a8b9cc", "#69e3a2", "#62dbe6", "#c29aff"


def line(x, y, s, size=20, color=ink, bold=False, mono=False):
    font = "Menlo, monospace" if mono else "Arial, sans-serif"
    svg.append(f'<text x="{x}" y="{y}" fill="{color}" font-family="{font}" '
               f'font-size="{size}" font-weight="{700 if bold else 400}">{escape(s)}</text>')


def box(x, y, w, h, fill="#121c28", stroke="#273548", r=14):
    svg.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" fill="{fill}" stroke="{stroke}"/>')


def start(n, label, headline, sub):
    svg.clear()
    svg.append(f'<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="800" viewBox="0 0 1000 800" role="img" aria-label="{headline}">')
    box(0, 0, 1000, 800, "#0d1117", "#0d1117", 0)
    for i, c in enumerate((violet, cyan, mint)):
        box(52+i*6, 40-i*6, 22, 19, "#0d1117", c, 4)
    line(100, 55, "Oldhand", 28, ink, True)
    line(630, 52, f"0{n}  /  {label}", 17, cyan, mono=True)
    line(50, 137, headline, 45, ink, True)
    line(52, 183, sub, 23, muted)
    line(52, 762, "OLDHAND   /   0.10.0b3", 16, muted, mono=True)


def save(name, file, footer):
    line(393, 762, footer, 16, mint, mono=True)
    data = "\n".join(svg + ["</svg>"])
    Path(f"docs/img/{name}.svg").write_text(data + "\n")
    (out / f"{file}.png").write_bytes(resvg_py.svg_to_bytes(svg_string=data, zoom=2.5))


def flow(rows):
    for i, ((title, tag, steps, detail), color) in enumerate(zip(rows, (mint, cyan, violet))):
        y = 221 + 167*i
        box(50, y, 900, 148)
        box(73, y+24, 5, 23, color, color, 2)
        line(94, y+45, title, 26, color, True)
        line(680, y+43, tag, 17, muted, mono=True)
        for j, step in enumerate(steps):
            x = 94 + j*290
            line(x, y+86, step, 21, ink, True)
            if j < 2:
                svg.append(f'<path d="M{x+217} {y+79}h45m-8 -7l8 7 -8 7" stroke="{color}" stroke-width="2" fill="none"/>')
        line(94, y+123, detail, 19, muted)


svg = []
start(1, "SYSTEM ARCHITECTURE", "Keep the reason behind the code.",
      "Local engineering memory for coding agents. Review the evidence in Git.")
flow([
    ("Knowledge", "memory/", ["Markdown records", "SQLite FTS5", "Ranked summaries"],
     "Rebuild the index from your notes. Open the full record when the summary fits."),
    ("Experience", "experience/runs/", ["Scored attempts", "Offline replay", "Policy comparison"],
     "Compare search strategies on recorded branches. Distill a lesson for review."),
    ("Session signals", ".oldhand/", ["Optional hooks", "Local events", "AutoDream review"],
     "Bring relevant constraints into a session and flag aging guidance for a second look."),
])
save("architecture", "01-architecture", "Markdown is canonical. The search index is disposable.")
start(2, "MEMORY LIFECYCLE", "Bring constraints into the next session.",
      "Start with a reviewed record. Add project hooks when the harness supports them.")
flow([
    ("Maintain the archive", "CLI", ["Search and inspect", "Write or import", "Validate and rebuild"],
     "Use sync-skills for SKILL.md files. Supersede outdated records to preserve history."),
    ("Active hooks", "OPTIONAL", ["session-start", "post-tool", "stop"],
     "Brief on changes and invariants, log touches and errors, then check if review is due."),
    ("AutoDream", "dream --if-due", ["Check readiness", "Stage proposals", "Apply or reject"],
     "Inspect the dossier. A stale procedure needs review before anyone changes it."),
])
save("workflow", "02-lifecycle", "Only expiry retirement and topic merges can auto-apply.")
with tempfile.TemporaryDirectory() as tmp:
    shutil.copytree("examples/sample-project/memory", Path(tmp)/"memory")

    def cli(*args):
        return subprocess.check_output(
            [sys.executable, "-m", "oldhand.cli", "--root", tmp, *args],
            env={**os.environ, "PYTHONPATH": str(Path("src").resolve())}, text=True
        ).splitlines()

    cli("rebuild")
    import shlex
    recipe = Path("docs/advanced-replay.md").read_text().replace("\\\n", " ")
    for cmd in recipe.splitlines():
        if cmd.startswith("python src/oldhand/cli.py "):
            args = shlex.split(cmd.replace("config-loader-investigation", "config"))[2:]
            cli(*args)
            if args[0] == "run-validate":
                break
    start(3, "TERMINAL SESSION", "Find the rule. Replay the investigation.",
          "Synthetic config example   /   Selected lines from the local CLI")
    box(50, 223, 900, 491, "#090f16")
    for i, (cmd, count) in enumerate([
        ('search "config defaults" --min-coverage 0.5 --limit 1', 2),
        ("runs", 3),
        ("replay config --policy score-greedy --budget 2", 2),
    ]):
        y = 281 + 153*i
        line(78, y, "$ oldhand " + cmd, 19, (mint, cyan, violet)[i], mono=True)
        for j, s in enumerate(cli(*shlex.split(cmd))[:count]):
            line(78, y+36+j*27, s, min(17, 1340/len(s)), ink, mono=True)
    save("cli-tour", "03-terminal", "Replay uses saved outcomes. No code is re-executed.")
